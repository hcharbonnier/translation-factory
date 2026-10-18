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
    """Score de confiance 0–1 : confiance du juge pénalisée par la gravité des défauts."""
    if judge is None:
        return 1.0
    penalty = sum(_SEVERITY_WEIGHT[i.severity] for i in judge.issues)
    return max(0.0, min(1.0, judge.confidence - penalty * 0.1))
