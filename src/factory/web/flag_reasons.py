"""Raisons lisibles d'une traduction `flagged` (relecture).

Le helper est **pur** : il ne lit que le statut courant et les lignes QA deja
chargees. Il ne change ni le routage ni les verdicts, et n'expose jamais de
prompt, de texte source/cible ni de secret : seuls des noms de controles, des
categories MQM et des valeurs de seuil sont repris.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from typing import Any

from factory.db.qa_payload import decode_qa_payload
from factory.qa import routing
from factory.web.schemas import FlagReasonOut, QaOut

#: Borne raisonnable de raisons affichees (les plus graves d'abord).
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
    """Texte court, ASCII et sans saut de ligne (jamais de texte narratif)."""
    if not isinstance(value, str):
        return ""
    text = " ".join(value.split())
    ascii_text = text.encode("ascii", "ignore").decode("ascii")
    return ascii_text[:limit]


def _safe_severity(value: object, default: str) -> str:
    cleaned = _safe_detail(value).lower()
    return cleaned if cleaned in _KNOWN_SEVERITIES else default


def _safe_segment_id(value: object) -> str | None:
    cleaned = _safe_detail(value, limit=64).strip()
    if not cleaned or cleaned.lower() in {"unknown", "none", "null", "n/a"}:
        return None
    return cleaned


def _iter_checks(payload: object) -> Iterable[dict[str, Any]]:
    """Dicts de controles deterministes, en tolerant les formes historiques."""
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


def _reason_order(reason: FlagReasonOut) -> tuple[int, int, str, str, str]:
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
) -> list[FlagReasonOut]:
    """Raisons deterministes d'un statut `flagged`, dans un ordre stable.

    Retourne une liste vide pour tout statut autre que `flagged` (accepted,
    draft, stale, superseded...). Les lignes QA malformees sont ignorees :
    l'appelant n'a jamais a craindre un 500 sur une charge historique.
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
            # Juge indisponible : marque explicite, distincte d'un verdict propre.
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
        issue_items = issues if isinstance(issues, list) else []
        for issue in issue_items:
            if not isinstance(issue, dict):
                continue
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
                )
            )
        confidence = judge.get("confidence")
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

    # Le verdict n'est une raison que s'il n'existe aucun defaut plus precis
    # (controle en echec, issue, confiance ou compte de mineurs).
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
            severity="warning",
            detail="quality checks" if reasons else "reason not recorded",
        ),
    )
    return _dedupe_sort_cap(reasons)


__all__ = ["MAX_FLAG_REASONS", "build_flag_reasons"]
