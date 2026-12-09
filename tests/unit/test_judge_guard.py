"""Tests for the anti-loop guard on the judge output (invariant 5).

A judge pass that repeats the same issue dozens of times is a generation
artifact, not a signal: measured on the `judge` role, a degenerate generation
saturates the backend context. Without a guard, the truncated output is
"salvaged" by the adapter and the pipeline accepts a **false verdict**
(0 defect, confidence 1.0) - costlier than a crash, because invisible.
"""

from __future__ import annotations

from factory.models.qa import JudgeResult, QaCategory, QaIssue, QaSeverity
from factory.qa.judge import MAX_ISSUES_PER_PASS, sanitize_judge_result


def _issue(segment_id: str = "s1", category: QaCategory = QaCategory.ACCURACY) -> QaIssue:
    return QaIssue(
        segment_id=segment_id,
        category=category,
        severity=QaSeverity.MAJOR,
        description="description",
    )


def test_sanitize_dedupes_repeated_issues() -> None:
    """The same key (segment, category, severity) is counted only once."""
    result = JudgeResult(
        issues=[_issue() for _ in range(50)], confidence=1.0, notes="x"
    )
    bounded, dropped = sanitize_judge_result(result)
    assert len(bounded.issues) == 1
    assert dropped == 49


def test_sanitize_keeps_distinct_issues() -> None:
    """Distinct keys are kept - no loss of signal."""
    issues = [
        _issue("s1", QaCategory.ACCURACY),
        _issue("s1", QaCategory.TERMINOLOGY),
        _issue("s2", QaCategory.ACCURACY),
    ]
    bounded, dropped = sanitize_judge_result(result := JudgeResult(issues=issues, confidence=0.9))
    assert len(bounded.issues) == 3
    assert dropped == 0
    assert bounded is result, "une passe saine est renvoyée telle quelle"


def test_sanitize_caps_total_issues() -> None:
    """The number of issues is capped (window = whole chapter)."""
    issues = [
        _issue(f"s{i}", QaCategory.ACCURACY) for i in range(MAX_ISSUES_PER_PASS + 50)
    ]
    bounded, dropped = sanitize_judge_result(JudgeResult(issues=issues, confidence=0.5))
    assert len(bounded.issues) == MAX_ISSUES_PER_PASS
    assert dropped == 50


def test_sanitize_preserves_first_description() -> None:
    """The retained description is that of the first occurrence (like the aggregation)."""
    first = _issue()
    second = first.model_copy(update={"description": "autre formulation"})
    bounded, _dropped = sanitize_judge_result(JudgeResult(issues=[first, second], confidence=1.0))
    assert bounded.issues[0].description == "description"


def test_sanitize_dedupe_keeps_max_severity() -> None:
    """B-4 (lossless harmonization): the vote key no longer has a severity.

    A duplicate with the same key but more severe (`major` then `critical`)
    must not overwrite the severity - otherwise the aggregation would lose the
    `critical` signal.
    """
    first = _issue()
    graver = first.model_copy(update={"severity": QaSeverity.CRITICAL, "description": "contresens"})
    bounded, dropped = sanitize_judge_result(JudgeResult(issues=[first, graver], confidence=1.0))
    assert len(bounded.issues) == 1
    assert dropped == 1
    assert bounded.issues[0].severity == QaSeverity.CRITICAL, "sévérité = max des doublons"
    assert bounded.issues[0].description == "description", "première description conservée"
