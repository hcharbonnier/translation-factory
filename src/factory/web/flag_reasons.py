"""Readable reasons for a `flagged` translation (review).

The helper is **pure**: it only reads the current status and the already loaded
QA rows. It changes neither routing nor verdicts, and never exposes a
prompt, a secret or the full source/target text: only control
names, MQM categories, threshold values and **short review snippets**
are included (expected bible form, stray token, judge quote).
Per-segment evidence is bounded and folded (Unicode preserved).
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from typing import Any

from factory.db.qa_payload import decode_qa_payload
from factory.qa import routing
from factory.web.schemas import FlagReasonOut, QaOut

#: Reasonable bound of displayed reasons (most severe first).
MAX_FLAG_REASONS = 20

_SOURCE_RANK: dict[str, int] = {
    "status": 0,
    "deterministic": 1,
    "judge": 2,
    "confidence": 3,
    "minor_count": 4,
}
_VERDICT_SOURCE_RANK = 5

_SEVERITY_RANK: dict[str, int] = {
    "critical": 0,
    "blocking": 0,
    "major": 1,
    "warning": 1,
    "minor": 2,
    "cosmetic": 3,
}

_KNOWN_SEVERITIES = frozenset(_SEVERITY_RANK)


def _safe_detail(value: object, *, limit: int = 120) -> str:
    """Short, ASCII text without line breaks (never narrative text)."""
    if not isinstance(value, str):
        return ""
    text = " ".join(value.split())
    ascii_text = text.encode("ascii", "ignore").decode("ascii")
    return ascii_text[:limit]


def _safe_text(value: object, limit: int = 200) -> str:
    """Short evidence snippet: Unicode preserved, spaces/controls folded.

    Reserved for the `expected`/`quote` fields (bible form, stray token,
    judge quote): accents and non-Latin scripts stay readable,
    control characters and line breaks become spaces,
    then the length is bounded. No full narrative text is exposed.
    """
    if not isinstance(value, str):
        return ""
    cleaned = "".join(" " if not char.isprintable() else char for char in value)
    return " ".join(cleaned.split())[:limit]


def _safe_severity(value: object, default: str) -> str:
    cleaned = _safe_detail(value).lower()
    return cleaned if cleaned in _KNOWN_SEVERITIES else default


def _safe_segment_id(value: object) -> str | None:
    cleaned = _safe_detail(value, limit=64).strip()
    if not cleaned or cleaned.lower() in {"unknown", "none", "null", "n/a"}:
        return None
    return cleaned


def _iter_checks(payload: object) -> Iterable[dict[str, Any]]:
    """Dicts of deterministic checks, tolerating historical shapes."""
    if isinstance(payload, dict):
        if "passed" in payload:
            yield payload
            return
        nested = payload.get("checks")
        if isinstance(nested, list):
            payload = nested
        else:
            return
    if isinstance(payload, list):
        for item in payload:
            if isinstance(item, dict):
                yield item


def _judge_payload(payload: object) -> dict[str, Any] | None:
    return payload if isinstance(payload, dict) else None


def _iter_evidence(value: object) -> Iterable[dict[str, Any]]:
    """Structured evidence items, tolerating historical shapes."""
    if isinstance(value, dict):
        yield value
        return
    if isinstance(value, list):
        for item in value:
            if isinstance(item, dict):
                yield item


def _is_non_defect(issue: dict[str, Any]) -> bool:
    """Entry explicitly marked as non-defect (`is_defect: false`).

    The judge hygiene is **structural**: the boolean mark is filtered at
    verdict parsing and ignored when reading historical payloads - never a
    sentence match ("no defect") dependent on the language.
    """
    return issue.get("is_defect") is False


def _flag_level(reasons: list[FlagReasonOut]) -> str:
    """Flag level: `blocking` only if a blocking deterministic check failed.

    The judge is advisory (D-J30): its `critical`/`major` never make a
    flag blocking. Only a deterministic `blocking` failure authorizes a targeted
    repair - this is the level the review must show.
    """
    if any(r.source == "deterministic" and r.severity == "blocking" for r in reasons):
        return "blocking"
    return "warning"


def derive_flag_severity(
    status: str | None,
    qa: Sequence[QaOut],
    *,
    segment_id: str | None = None,
) -> str | None:
    """`blocking` / `warning` of a `flagged` status, or `None` outside a flag.

    Pure read: only failing **blocking** deterministic checks
    produce `blocking`; everything else (warning checks, judge issues,
    low confidence, minor count, judge unavailable) is `warning`. The binary
    status `translations.status` stays unchanged (compatibility): the
    distinction is derived for review, never persisted. `segment_id`
    restricts deterministic evidence to the displayed segment, so that the level
    matches the reasons of that line.
    """
    if status != "flagged":
        return None
    return _flag_level(build_flag_reasons(status, qa, segment_id=segment_id))


def _reason_order(reason: FlagReasonOut) -> tuple[int, int, str, str, str, str, str]:
    source_rank = (
        _VERDICT_SOURCE_RANK
        if reason.code == "judge_verdict"
        else _SOURCE_RANK.get(reason.source, _VERDICT_SOURCE_RANK)
    )
    return (
        source_rank,
        _SEVERITY_RANK.get(reason.severity or "", 99),
        reason.segment_id or "",
        reason.code,
        reason.detail or "",
        reason.expected or "",
        reason.quote or "",
    )


def _dedupe_sort_cap(reasons: list[FlagReasonOut]) -> list[FlagReasonOut]:
    seen: set[tuple[object, ...]] = set()
    unique: list[FlagReasonOut] = []
    for reason in reasons:
        key = (
            reason.source,
            reason.code,
            reason.severity,
            reason.segment_id,
            reason.confidence,
            reason.count,
            reason.detail,
            reason.expected,
            reason.quote,
        )
        if key in seen:
            continue
        seen.add(key)
        unique.append(reason)
    unique.sort(key=_reason_order)
    return unique[:MAX_FLAG_REASONS]


def build_flag_reasons(
    status: str | None,
    qa: Sequence[QaOut],
    *,
    confidence_threshold: float = routing.CONFIDENCE_THRESHOLD,
    minor_issue_threshold: int = routing.MINOR_ISSUE_THRESHOLD,
    segment_id: str | None = None,
) -> list[FlagReasonOut]:
    """Deterministic reasons of a `flagged` status, in a stable order.

    Returns an empty list for any status other than `flagged` (accepted,
    draft, stale, superseded...). Malformed QA rows are ignored:
    the caller never has to fear a 500 on a historical payload.

    `segment_id` localizes the deterministic **evidence** of the name check: the
    line only displays its own evidence. A historical payload without evidence
    keeps the generic reason (`deterministic_check_failed`), since its
    localization is then unknown.
    """
    if status != "flagged":
        return []

    reasons: list[FlagReasonOut] = []
    verdicts: list[str] = []

    for row in qa:
        payload = decode_qa_payload(row.checks)
        if row.kind == "deterministic":
            for check in _iter_checks(payload):
                if check.get("passed") is not False:
                    continue
                name = _safe_detail(check.get("name")) or "check"
                severity = _safe_severity(check.get("severity"), "blocking")
                parsed_evidence: list[tuple[str, str, dict[str, Any]]] = []
                for item in _iter_evidence(check.get("evidence")):
                    kind = item.get("kind")
                    raw_segment = item.get("segment_id")
                    if kind in {"missing", "stray"} and isinstance(raw_segment, str):
                        parsed_evidence.append((kind, raw_segment, item))
                if parsed_evidence:
                    for kind, item_segment, item in parsed_evidence:
                        if segment_id is not None and item_segment != segment_id:
                            continue
                        expected = _safe_text(item.get("expected")) or None
                        found = _safe_text(item.get("found")) or None
                        if kind != "stray":
                            found = None
                        reasons.append(
                            FlagReasonOut(
                                source="deterministic",
                                code=(
                                    "bible_name_missing"
                                    if kind == "missing"
                                    else "bible_name_stray"
                                ),
                                severity=severity,
                                segment_id=_safe_segment_id(item_segment),
                                detail=name,
                                expected=expected,
                                quote=found,
                            )
                        )
                    continue
                reasons.append(
                    FlagReasonOut(
                        source="deterministic",
                        code="deterministic_check_failed",
                        severity=severity,
                        detail=name,
                    )
                )
            continue

        if row.kind != "judge":
            continue
        judge = _judge_payload(payload)
        if judge is None:
            continue
        unavailable = judge.get("unavailable")
        if isinstance(unavailable, str) and unavailable:
            # Judge unavailable: explicit mark, distinct from a clean verdict.
            reasons.append(
                FlagReasonOut(
                    source="judge",
                    code="judge_unavailable",
                    severity="warning",
                    detail=_safe_detail(unavailable) or "unavailable",
                )
            )
            continue
        issues = judge.get("issues")
        issue_items = (
            [
                issue
                for issue in issues
                if isinstance(issue, dict) and not _is_non_defect(issue)
            ]
            if isinstance(issues, list)
            else []
        )
        confidence = judge.get("confidence")
        if (
            isinstance(confidence, (int, float))
            and not isinstance(confidence, bool)
            and float(confidence) <= 0.0
            and not issue_items
        ):
            # Historical empty pass (confidence 0.0, no issue): generation
            # failure, not a clean verdict - same reading as an explicit
            # unavailability, without a fabricated score.
            reasons.append(
                FlagReasonOut(
                    source="judge",
                    code="judge_unavailable",
                    severity="warning",
                    detail="empty",
                )
            )
            continue
        for issue in issue_items:
            severity = _safe_detail(issue.get("severity")).lower()
            if severity not in {"critical", "major"}:
                continue
            reasons.append(
                FlagReasonOut(
                    source="judge",
                    code="judge_issue",
                    severity=severity,
                    segment_id=_safe_segment_id(issue.get("segment_id")),
                    detail=_safe_detail(issue.get("category")) or "issue",
                    quote=_safe_text(issue.get("quote")) or None,
                )
            )
        if (
            isinstance(confidence, (int, float))
            and not isinstance(confidence, bool)
            and float(confidence) < confidence_threshold
        ):
            value = float(confidence)
            reasons.append(
                FlagReasonOut(
                    source="confidence",
                    code="judge_low_confidence",
                    severity="warning",
                    confidence=value,
                    detail=(
                        f"confidence {value:.2f} below {confidence_threshold:.2f}"
                    ),
                )
            )
        minor = sum(
            1
            for issue in issue_items
            if isinstance(issue, dict)
            and _safe_detail(issue.get("severity")).lower() == "minor"
        )
        if minor > minor_issue_threshold:
            reasons.append(
                FlagReasonOut(
                    source="minor_count",
                    code="judge_minor_issues",
                    severity="minor",
                    count=minor,
                    detail=f"{minor} minor issues (threshold {minor_issue_threshold})",
                )
            )
        verdict = _safe_detail(row.verdict).lower()
        if verdict in {"repair", "flagged"}:
            verdicts.append(verdict)

    # The verdict is a reason only if no more precise defect exists
    # (failing check, issue, confidence or minor count).
    if not reasons:
        for verdict in verdicts:
            reasons.append(
                FlagReasonOut(
                    source="judge",
                    code="judge_verdict",
                    severity="major" if verdict == "repair" else "warning",
                    detail=verdict,
                )
            )

    reasons.insert(
        0,
        FlagReasonOut(
            source="status",
            code="status_flagged",
            severity=_flag_level(reasons),
            detail="quality checks" if reasons else "reason not recorded",
        ),
    )
    return _dedupe_sort_cap(reasons)


__all__ = ["MAX_FLAG_REASONS", "build_flag_reasons", "derive_flag_severity"]
