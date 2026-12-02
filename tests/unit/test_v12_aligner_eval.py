"""V-12 bench helpers and per-chapter edge cases."""

from __future__ import annotations

import pytest

from scripts.eval_v12_aligner import (
    _digit_tokens,
    _summarise,
    compare_chapter,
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


def test_digit_tokens_keep_duplicates_for_set_dedup() -> None:
    assert _digit_tokens("rank 300 then 300 and 12") == ["300", "300", "12"]
    assert set(_digit_tokens("300 et 300")) == {"300"}


def test_compare_chapter_identical_counts_is_perfectly_1_1() -> None:
    sources = ["aaaa", "bbbb"]
    targets = ["aaaa", "bbbb"]
    row = compare_chapter(1, sources, targets, ratio=1.0)

    assert row["monotone"]["source_aligned"] == 2
    assert row["monotone"]["target_aligned"] == 2
    assert row["monotone"]["non_1_1_groups"] == 0
    assert row["monotone"]["violations"] == 0
    assert row["monotone"]["disagreement"] == 0
    assert row["positional"]["source_aligned"] == 2
    assert row["positional"]["violations"] == 0


def test_compare_chapter_single_paragraph() -> None:
    row = compare_chapter(1, ["aaaa"], ["aaaa"], ratio=1.0)

    assert row["kind_counts"] == {"1-1": 1}
    assert row["monotone"]["groups"] == 1
    assert row["monotone"]["target_aligned"] == 1


def test_compare_chapter_target_shorter_covers_all_sources() -> None:
    row = compare_chapter(
        1,
        ["aa", "bb", "cc", "dd"],
        ["aa bb cc dd"],
        ratio=1.0,
    )

    assert row["positional"]["source_aligned"] == 1
    assert row["monotone"]["source_aligned"] == 4
    assert row["monotone"]["target_aligned"] == 1
    assert row["monotone"]["violations"] == 0


def test_compare_chapter_empty_source_does_not_crash() -> None:
    row = compare_chapter(1, [], ["aaaa"], ratio=1.0)

    assert row["monotone"]["groups"] == 0
    assert row["monotone"]["source_aligned"] == 0
    assert row["monotone"]["target_aligned"] == 0
    assert row["positional"]["source_aligned"] == 0


def test_compare_chapter_empty_target_does_not_crash() -> None:
    row = compare_chapter(1, ["aaaa"], [], ratio=1.0)

    assert row["monotone"]["groups"] == 0
    assert row["monotone"]["source_aligned"] == 0
    assert row["monotone"]["target_aligned"] == 0
    assert row["positional"]["source_aligned"] == 0


def test_compare_chapter_numeric_anchor_on_1_1_pairs() -> None:
    sources = ["rank 300 and 300", "no anchor"]
    targets = ["rank 300 and 300", "no anchor"]
    row = compare_chapter(1, sources, targets, ratio=1.0)

    assert row["monotone"]["anchor_supported"] == 1
    assert row["monotone"]["anchor_positional_hits"] == 1
    assert row["monotone"]["anchor_monotone_hits"] == 1


def test_compare_chapter_is_deterministic_except_timing() -> None:
    sources = ["aa", "bb", "cc"]
    targets = ["aa", "bb cc"]
    first = compare_chapter(1, sources, targets, ratio=1.0)
    second = compare_chapter(1, sources, targets, ratio=1.0)

    first.pop("positional").pop("cost_ms")
    second.pop("positional").pop("cost_ms")
    first.pop("monotone").pop("cost_ms")
    second.pop("monotone").pop("cost_ms")
    assert first == second
