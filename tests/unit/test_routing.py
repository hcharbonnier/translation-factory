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
