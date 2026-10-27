"""Routage QA (invariant 5) : accepted / flagged / réparation ciblée.

Règles :
- tout contrôle déterministe en échec → `repair` (défaut objectif) ;
- défaut `critical` ou `major` du juge → `repair` ;
- confiance du juge basse ou trop de défauts `minor` → `flagged` (score conservé) ;
- sinon → `accepted`.

Le `flagged` n'implique aucun humain : c'est une donnée de comparaison (invariant 5).
"""

from __future__ import annotations

from factory.models.qa import DeterministicCheck, JudgeResult, QaSeverity, RoutingDecision

CONFIDENCE_THRESHOLD = 0.6
MINOR_ISSUE_THRESHOLD = 3

_SEVERITY_WEIGHT: dict[QaSeverity, float] = {
    QaSeverity.CRITICAL: 5.0,
    QaSeverity.MAJOR: 2.0,
    QaSeverity.MINOR: 0.5,
    QaSeverity.COSMETIC: 0.1,
}


def route(
    deterministic: list[DeterministicCheck],
    judge: JudgeResult | None,
    *,
    confidence_threshold: float = CONFIDENCE_THRESHOLD,
) -> RoutingDecision:
    """Décide le routage d'une traduction candidate à partir des résultats QA.

    `confidence_threshold` est paramétrable pour la calibration (C2.1,
    `evaluation/calibration.py`) ; le défaut est le seuil opérationnel.
    """
    if any(not c.passed for c in deterministic):
        return RoutingDecision.REPAIR
    if judge is not None:
        if any(i.severity in (QaSeverity.CRITICAL, QaSeverity.MAJOR) for i in judge.issues):
            return RoutingDecision.REPAIR
        if judge.confidence < confidence_threshold:
            return RoutingDecision.FLAGGED
        minor = sum(1 for i in judge.issues if i.severity == QaSeverity.MINOR)
        if minor > MINOR_ISSUE_THRESHOLD:
            return RoutingDecision.FLAGGED
    return RoutingDecision.ACCEPTED


def score(judge: JudgeResult | None) -> float:
    """Score de confiance 0→1 : confiance du juge pénalisée par la gravité des défauts."""
    if judge is None:
        return 1.0
    penalty = sum(_SEVERITY_WEIGHT[i.severity] for i in judge.issues)
    return max(0.0, min(1.0, judge.confidence - penalty * 0.1))


#: Rang d'ordre de préférence entre deux candidats de traduction d'une fenêtre :
#: `accepted` > `flagged` > `repair` (un verdict qui demande encore une réparation
#: est le pire des trois : il n'est même pas publiable en l'état).
_DECISION_RANK: dict[RoutingDecision, int] = {
    RoutingDecision.REPAIR: 0,
    RoutingDecision.FLAGGED: 1,
    RoutingDecision.ACCEPTED: 2,
}


def is_better(
    decision: RoutingDecision,
    candidate_score: float,
    baseline: RoutingDecision,
    baseline_score: float,
    *,
    min_gain: float = 0.0,
) -> bool:
    """Un candidat est-il meilleur que le candidat de référence (seconde chance) ?

    Règle de sélection : on garde le **meilleur** candidat, jamais contre le
    verdict du juge. Ordre : `accepted` > `flagged` > `repair`. À décision égale,
    le score doit dépasser la référence d'au moins `min_gain` (à gain nul, toute
    amélioration stricte suffit). À stricte égalité, `False` : le candidat de
    référence (le premier traduit) est conservé — la seconde chance n'est
    retenue que si elle **améliore** quelque chose (statu quo sinon).
    """
    rank = _DECISION_RANK[decision] - _DECISION_RANK[baseline]
    if rank != 0:
        return rank > 0
    if min_gain > 0:
        return candidate_score >= baseline_score + min_gain
    return candidate_score > baseline_score
