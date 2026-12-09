"""Judge calibration regression - w002 finding (10 passes, 07/12/2026).

Finding measured read-only on the w002 production database: 59 windows,
116/118 ``qa_results`` ``flagged`` rows (two rows per window - deterministic +
judge), 169 judge issues (51 ``critical``, 98 ``major``, 20 ``minor``), mean
score 0.8836, 10 passes per batch.

This behavior is **compliant with the doctrine** (D-J30/D-J33: the judge is an
advisory opinion; ``flagged`` is a comparison datum) and is not an aggregation
or threshold defect:

- 56/59 windows carry at least one ``major``/``critical``; ``route`` flags on
  the **presence** of a major defect, regardless of the score;
- the MQM score is a **density** (points per 100 source units, failure
  threshold 10): a ``critical`` on a window of ~2,500 CJK characters is still
  worth ~0.90. The 0.8836 score is reproduced exactly by the formula over
  the 59 windows;
- 22 ``critical`` are seen only by a minority of passes and survive the B-4
  floor ``needs_confirmation`` (2 passes in reinforced mode), then are
  settled by the confirmation pass; reconciling the 59 rows gives back
  exactly the persisted issues;
- the five axes of the finding (``accuracy``, ``terminology``, ``fluency``,
  ``style``, ``locale_convention``) are all represented and none is lost by
  the aggregation; ``audience`` is at 0 on w002 but does not enter the
  finding.

The tests below freeze this operating point: they do not change the code,
they prevent a future change of the thresholds, the aggregation or the routing
from silently reclassifying the w002 finding.
"""

from __future__ import annotations

import pytest

from factory.config import Settings
from factory.models.qa import (
    JudgeResult,
    QaCategory,
    QaIssue,
    QaSeverity,
    RoutingDecision,
)
from factory.qa import routing
from factory.qa.judge import aggregate_judge_results

#: Thresholds pinned explicitly: the test depends neither on the environment
#: (`Settings` reads the `FACTORY_*` variables) nor on an admin setting. These
#: are the preregistered values that stamped w002
#: (`ts-2026-10-27-741463c09bb5`).
_SETTINGS = Settings(
    confidence_threshold=0.6,
    minor_issue_threshold=3,
    mqm_weight_critical=25.0,
    mqm_weight_major=5.0,
    mqm_weight_minor=1.0,
    mqm_weight_cosmetic=0.0,
    mqm_fail_threshold=10.0,
)


def _issue(
    severity: QaSeverity,
    category: QaCategory = QaCategory.ACCURACY,
    segment_id: str = "s1",
) -> QaIssue:
    return QaIssue(segment_id=segment_id, category=category, severity=severity, description="d")


def _pass(*issues: QaIssue, confidence: float = 0.95) -> JudgeResult:
    return JudgeResult(issues=list(issues), confidence=confidence)


def test_w002_density_score_and_presence_flag_coexist() -> None:
    """A typical w002 window: score ~0.88 and ``flagged`` verdict together.

    A ``critical`` carried by one pass out of ten (minority) with a majority
    ``major``, over 2,500 source units: the penalty (25 + 5) is worth
    0.88 of score, but the presence of a major defect is enough to ``flagged``.
    This divergence is the measured operating point, not a
    calculation inconsistency.
    """
    passes = [
        _pass(
            _issue(QaSeverity.CRITICAL if index == 0 else QaSeverity.MAJOR),
            _issue(QaSeverity.MAJOR, QaCategory.FLUENCY, "s2"),
        )
        for index in range(10)
    ]
    result = aggregate_judge_results(passes)
    critical = next(i for i in result.issues if i.segment_id == "s1")

    assert critical.severity == QaSeverity.CRITICAL
    assert critical.needs_confirmation is True
    assert critical.fallback_severity == QaSeverity.MAJOR
    assert routing.route([], result, settings=_SETTINGS) == RoutingDecision.FLAGGED
    assert routing.score(result, source_units=2500, settings=_SETTINGS) == pytest.approx(0.88)


def test_w002_reinforced_floor_keeps_minority_critical() -> None:
    """Two passes out of ten are enough for the reinforced B-4 floor (not one).

    A ``critical`` seen by a single pass falls (strict majority not reached,
    floor 2); seen by two passes, it survives marked
    ``needs_confirmation``, without a level majority (no fallback).
    """
    two = aggregate_judge_results(
        [
            _pass(_issue(QaSeverity.CRITICAL)) if index < 2 else _pass()
            for index in range(10)
        ]
    )
    assert len(two.issues) == 1
    assert two.issues[0].severity == QaSeverity.CRITICAL
    assert two.issues[0].needs_confirmation is True
    assert two.issues[0].fallback_severity is None
    assert routing.route([], two, settings=_SETTINGS) == RoutingDecision.FLAGGED

    one = aggregate_judge_results(
        [
            _pass(_issue(QaSeverity.CRITICAL)) if index == 0 else _pass()
            for index in range(10)
        ]
    )
    assert one.issues == []


def test_w002_all_axes_survive_ten_pass_aggregation() -> None:
    """No axis of the finding is lost by the multi-pass aggregation.

    The aggregation votes by key ``(segment_id, category)``: five categories
    emitted by each of the ten passes stay five distinct categories
    (no 0 % cluster due to merging).
    """
    axes = (
        QaCategory.ACCURACY,
        QaCategory.TERMINOLOGY,
        QaCategory.FLUENCY,
        QaCategory.STYLE,
        QaCategory.LOCALE_CONVENTION,
    )
    passes = [
        _pass(*(_issue(QaSeverity.MAJOR, category, f"s{index}") for index, category in enumerate(axes)))
        for _ in range(10)
    ]
    result = aggregate_judge_results(passes)

    assert {issue.category for issue in result.issues} == set(axes)
    assert len(result.issues) == len(axes)
    assert routing.route([], result, settings=_SETTINGS) == RoutingDecision.FLAGGED


def test_w002_clean_window_is_accepted_by_the_judge() -> None:
    """The flag is not unconditional: a clean window stays ``accepted``."""
    clean = aggregate_judge_results([_pass(confidence=0.95) for _ in range(10)])
    assert clean.issues == []
    assert routing.route([], clean, settings=_SETTINGS) == RoutingDecision.ACCEPTED
