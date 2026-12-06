"""Raisons lisibles d'une traduction `flagged` (relecture).

Le helper est **pur** : il ne lit que le statut courant et les lignes QA deja
chargees. Il ne change ni le routage ni les verdicts, et n'expose jamais de
prompt, de secret ni le texte source/cible complet : seuls des noms de
controles, des categories MQM, des valeurs de seuil et de **courts extraits**
de relecture sont repris (forme de bible attendue, jeton parasite, citation du
juge). Les preuves par segment sont bornees et repliees (Unicode conserve).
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


def _safe_text(value: object, limit: int = 200) -> str:
    """Extrait court d'evidence : Unicode conserve, espaces/controles replies.

    Reserve aux champs `expected`/`quote` (forme de bible, jeton parasite,
    citation du juge) : les accents et les scripts non latins restent lisibles,
    les caracteres de controle et les sauts de ligne deviennent des espaces,
    puis la longueur est bornee. Aucun texte narratif complet n'est expose.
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


def _iter_evidence(value: object) -> Iterable[dict[str, Any]]:
    """Elements d'evidence structures, en tolerant les formes historiques."""
    if isinstance(value, dict):
        yield value
        return
    if isinstance(value, list):
        for item in value:
            if isinstance(item, dict):
                yield item


def _is_non_defect(issue: dict[str, Any]) -> bool:
    """Entrée explicitement marquée non-défaut (`is_defect: false`).

    L'hygiène du juge est **structurelle** : la marque booléenne est filtrée au
    parsing du verdict et ignorée à la lecture des charges historiques — jamais
    une correspondance de phrases (« pas de défaut ») dépendante de la langue.
    """
    return issue.get("is_defect") is False


def _flag_level(reasons: list[FlagReasonOut]) -> str:
    """Niveau du flag : `blocking` seulement si un contrôle déterministe bloquant a échoué.

    Le juge est consultatif (D-J30) : ses `critical`/`major` ne rendent jamais un
    flag bloquant. Seul un échec `blocking` déterministe autorise une réparation
    ciblée — c'est ce niveau que la relecture doit montrer.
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
    """`blocking` / `warning` d'un statut `flagged`, ou `None` hors flag.

    Lecture pure : seuls les contrôles déterministes **bloquants** en échec
    produisent `blocking` ; tout le reste (contrôles `warning`, issues du juge,
    confiance basse, compte de mineurs, juge indisponible) est `warning`. Le
    statut binaire `translations.status` reste inchangé (compatibilité) : la
    distinction est derivée pour la relecture, jamais persistée. `segment_id`
    restreint les preuves déterministes au segment affiché, pour que le niveau
    corresponde aux raisons de cette ligne.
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
    """Raisons deterministes d'un statut `flagged`, dans un ordre stable.

    Retourne une liste vide pour tout statut autre que `flagged` (accepted,
    draft, stale, superseded...). Les lignes QA malformees sont ignorees :
    l'appelant n'a jamais a craindre un 500 sur une charge historique.

    `segment_id` localise les **preuves** deterministes du controle de noms : la
    ligne n'affiche que ses propres preuves. Une charge historique sans preuve
    garde la raison generique (`deterministic_check_failed`), car sa
    localisation est alors inconnue.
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
                evidence_items = list(_iter_evidence(check.get("evidence")))
                if evidence_items:
                    for item in evidence_items:
                        kind = item.get("kind")
                        if kind not in {"missing", "stray"}:
                            continue
                        raw_segment = item.get("segment_id")
                        item_segment = (
                            raw_segment if isinstance(raw_segment, str) else None
                        )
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
            # Passe vide historique (confiance 0.0, aucune issue) : échec de
            # génération, pas un verdict propre — même lecture qu'une
            # indisponibilité explicite, sans score fabriqué.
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
            severity=_flag_level(reasons),
            detail="quality checks" if reasons else "reason not recorded",
        ),
    )
    return _dedupe_sort_cap(reasons)


__all__ = ["MAX_FLAG_REASONS", "build_flag_reasons", "derive_flag_severity"]
