"""V-12 bench helpers: positional pairing, monotonicity, length deviation."""

from __future__ import annotations

import pytest

from scripts.eval_v12_aligner import (
    _summarise,
    length_deviation,
    monotonicity_violations,
    paragraph_units,
    positional_pairs,
)


def test_paragraph_units_ignores_blank_lines() -> None:
    assert paragraph_units("a\n\n b \n\t\nc") == ["a", "b", "c"]
    assert paragraph_units("  \n\t") == []


def test_positional_pairs_truncates_to_shorter_side() -> None:
    assert positional_pairs(3, 5) == [(0, 0), (1, 1), (2, 2)]
    assert positional_pairs(4, 2) == [(0, 0), (1, 1)]
    assert positional_pairs(0, 3) == []


def test_monotonicity_violations_detects_backward_and_repeated_targets() -> None:
    assert monotonicity_violations([(0, 0), (1, 1), (2, 2)]) == 0
    assert monotonicity_violations([(0, 0), (1, 2), (2, 3)]) == 0
    assert monotonicity_violations([(0, 1), (1, 1)]) == 1
    assert monotonicity_violations([(0, 2), (1, 1)]) == 1


def test_length_deviation_uses_fixed_global_ratio() -> None:
    deviations = length_deviation(
        [(0, 0), (1, 1)],
        source_lens=[10, 20],
        target_lens=[20, 20],
        ratio=2.0,
    )
    assert deviations[0] == pytest.approx(0.0)
    assert deviations[1] == pytest.approx(abs(20 - 40) / 40)


def test_length_deviation_of_empty_pairs_is_empty() -> None:
    assert length_deviation([], [], [], 1.0) == []


def test_summary_reports_mean_median_and_p90() -> None:
    summary = _summarise([0.0, 1.0, 2.0, 3.0])
    assert summary["mean"] == pytest.approx(1.5)
    assert summary["median"] == pytest.approx(1.5)
    assert summary["p90"] == pytest.approx(3.0)


def test_summary_of_empty_values_is_nan() -> None:
    summary = _summarise([])
    assert all(value != value for value in summary.values())
