"""Tests du routage QA (invariant 5) : accepted / flagged / repair."""

from __future__ import annotations

from factory.models.qa import (
    DeterministicCheck,
    JudgeResult,
    QaCategory,
    QaIssue,
    QaSeverity,
    RoutingDecision,
)
from factory.qa import routing


def _ok() -> DeterministicCheck:
    return DeterministicCheck(name="x", passed=True)


def _fail() -> DeterministicCheck:
    return DeterministicCheck(name="x", passed=False, details="boom")


def _issue(severity: QaSeverity, category: QaCategory = QaCategory.ACCURACY) -> QaIssue:
    return QaIssue(segment_id="s1", category=category, severity=severity, description="d")


def test_accepted_when_all_pass() -> None:
    assert routing.route([_ok()], JudgeResult(issues=[], confidence=0.9)) == RoutingDecision.ACCEPTED


def test_repair_on_deterministic_failure() -> None:
    assert routing.route([_ok(), _fail()], None) == RoutingDecision.REPAIR


def test_repair_on_critical() -> None:
    judge = JudgeResult(issues=[_issue(QaSeverity.CRITICAL)], confidence=0.9)
    assert routing.route([_ok()], judge) == RoutingDecision.REPAIR


def test_repair_on_major() -> None:
    judge = JudgeResult(issues=[_issue(QaSeverity.MAJOR)], confidence=0.9)
    assert routing.route([_ok()], judge) == RoutingDecision.REPAIR


def test_flagged_on_low_confidence() -> None:
    judge = JudgeResult(issues=[], confidence=0.3)
    assert routing.route([_ok()], judge) == RoutingDecision.FLAGGED


def test_flagged_on_many_minor() -> None:
    issues = [_issue(QaSeverity.MINOR) for _ in range(4)]
    judge = JudgeResult(issues=issues, confidence=0.9)
    assert routing.route([_ok()], judge) == RoutingDecision.FLAGGED


def test_accepted_on_few_minor() -> None:
    issues = [_issue(QaSeverity.MINOR) for _ in range(2)]
    judge = JudgeResult(issues=issues, confidence=0.9)
    assert routing.route([_ok()], judge) == RoutingDecision.ACCEPTED


def test_accepted_without_judge() -> None:
    assert routing.route([_ok()], None) == RoutingDecision.ACCEPTED


def test_score_high_when_clean() -> None:
    assert routing.score(JudgeResult(issues=[], confidence=0.95)) == 0.95


def test_score_penalized_by_issues() -> None:
    clean = routing.score(JudgeResult(issues=[], confidence=0.9))
    with_issues = routing.score(JudgeResult(issues=[_issue(QaSeverity.MAJOR)], confidence=0.9))
    assert with_issues < clean


def test_score_none_judge_is_one() -> None:
    assert routing.score(None) == 1.0


# ---------------------------------------------------------------------------
# Sélection entre deux candidats d'une fenêtre (seconde chance) : on garde le
# meilleur candidat, jamais contre le verdict du juge (ordre accepted > flagged
# > repair ; à décision égale, le score le plus haut ; sinon statu quo).
# ---------------------------------------------------------------------------


def test_is_better_decision_outranks_score() -> None:
    """Un `accepted` l'emporte sur un `flagged` même avec un score inférieur."""
    assert routing.is_better(
        RoutingDecision.ACCEPTED, 0.4, RoutingDecision.FLAGGED, 0.95
    )
    assert not routing.is_better(
        RoutingDecision.FLAGGED, 0.95, RoutingDecision.ACCEPTED, 0.4
    )


def test_is_better_never_against_the_judge() -> None:
    """Jamais contre le verdict du juge : un score plus haut ne rattrape pas une
    décision moins bonne."""
    assert not routing.is_better(
        RoutingDecision.REPAIR, 1.0, RoutingDecision.FLAGGED, 0.2
    )
    assert not routing.is_better(
        RoutingDecision.FLAGGED, 1.0, RoutingDecision.ACCEPTED, 0.2
    )
    assert routing.is_better(
        RoutingDecision.FLAGGED, 0.2, RoutingDecision.REPAIR, 1.0
    )


def test_is_better_same_decision_higher_score() -> None:
    """À décision égale : le `routing.score()` le plus haut l'emporte."""
    assert routing.is_better(
        RoutingDecision.FLAGGED, 0.7, RoutingDecision.FLAGGED, 0.6
    )
    assert not routing.is_better(
        RoutingDecision.FLAGGED, 0.6, RoutingDecision.FLAGGED, 0.7
    )


def test_is_better_requires_the_configured_score_margin() -> None:
    """Une amélioration infime ne remplace pas un candidat déjà publié."""
    assert not routing.is_better(
        RoutingDecision.FLAGGED, 0.64, RoutingDecision.FLAGGED, 0.6, min_gain=0.05
    )
    assert routing.is_better(
        RoutingDecision.FLAGGED, 0.65, RoutingDecision.FLAGGED, 0.6, min_gain=0.05
    )


def test_is_better_tie_keeps_baseline() -> None:
    """À stricte égalité : statu quo — le candidat initial est conservé."""
    assert not routing.is_better(
        RoutingDecision.FLAGGED, 0.5, RoutingDecision.FLAGGED, 0.5
    )
    assert not routing.is_better(
        RoutingDecision.ACCEPTED, 1.0, RoutingDecision.ACCEPTED, 1.0
    )
    assert not routing.is_better(
        RoutingDecision.REPAIR, 0.3, RoutingDecision.REPAIR, 0.3
    )
