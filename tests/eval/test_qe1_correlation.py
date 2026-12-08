"""Tests for the deterministic QE-1 correlation helpers."""

from __future__ import annotations

import pytest

from eval.qe1.correlation import (
    auc_higher_is_positive,
    best_f1,
    bootstrap_ci,
    pearson,
    permutation_p_value,
    rankdata,
    spearman,
    summarize_correlations,
)


def test_rankdata_average_ranks() -> None:
    assert rankdata([10.0, 20.0, 20.0, 30.0]) == [1.0, 2.5, 2.5, 4.0]


def test_pearson_and_spearman() -> None:
    x = [1.0, 2.0, 3.0, 4.0]
    assert pearson(x, x) == 1.0
    assert spearman(x, [4.0, 3.0, 2.0, 1.0]) == -1.0
    assert spearman(x, x) == 1.0
    assert spearman([1.0, 1.0], [2.0, 2.0]) is None


def test_auc_higher_is_positive() -> None:
    labels = [False, False, True, True]
    assert auc_higher_is_positive([1.0, 2.0, 3.0, 4.0], labels) == 1.0
    assert auc_higher_is_positive([4.0, 3.0, 2.0, 1.0], labels) == 0.0
    assert auc_higher_is_positive([1.0, 1.0, 1.0, 1.0], labels) == 0.5
    assert auc_higher_is_positive([1.0, 2.0], [True, True]) is None


def test_best_f1_perfect_separation() -> None:
    result = best_f1([1.0, 2.0, 3.0, 4.0], [False, False, True, True])
    assert result["f1"] == 1.0
    assert result["precision"] == 1.0
    assert result["recall"] == 1.0


def test_best_f1_no_positives_is_undefined() -> None:
    result = best_f1([1.0, 2.0, 3.0], [False, False, False])
    assert result["f1"] is None
    assert result["threshold"] is None


def test_bootstrap_grouped_is_deterministic() -> None:
    x = [0.0, 1.0, 2.0, 3.0, 4.0, 5.0]
    y = [0.0, 1.0, 2.0, 3.0, 4.0, 5.0]
    groups = ["w1", "w1", "w2", "w2", "w3", "w3"]
    first = bootstrap_ci(x, y, spearman, groups=groups, replicates=100, seed=13)
    second = bootstrap_ci(x, y, spearman, groups=groups, replicates=100, seed=13)
    assert first == second
    assert first[0] is not None and first[1] is not None
    assert bootstrap_ci(x, y, spearman, groups=["w1"], replicates=10, seed=1) == (
        None,
        None,
    )


def test_bootstrap_and_permutation_are_deterministic() -> None:
    x = [0.0, 1.0, 2.0, 3.0, 4.0, 5.0]
    y = [0.0, 1.0, 2.0, 3.0, 4.0, 5.0]
    first = bootstrap_ci(x, y, spearman, replicates=200, seed=11)
    second = bootstrap_ci(x, y, spearman, replicates=200, seed=11)
    assert first == second
    assert first[0] is not None and first[1] is not None
    p_first = permutation_p_value(x, y, spearman, replicates=200, seed=11)
    p_second = permutation_p_value(x, y, spearman, replicates=200, seed=11)
    assert p_first == p_second
    assert p_first is not None and p_first < 0.1


def _record(
    segment_id: str,
    qe_error: float,
    judge_issue_count: int,
    det_nonname_count: int,
    det_flags: list[str],
) -> dict[str, object]:
    return {
        "segment_id": segment_id,
        "qe_error": qe_error,
        "judge_issue_count": judge_issue_count,
        "det_nonname_count": det_nonname_count,
        "det_flag_count": len(det_flags),
        "det_flags": det_flags,
    }


def test_summarize_correlations_report_only_on_small_sample() -> None:
    records = [
        _record("a", 0.0, 0, 0, []),
        _record("b", 1.0, 0, 1, ["numbers"]),
        _record("c", 2.0, 1, 1, ["numbers", "names"]),
        _record("d", 3.0, 1, 0, ["names"]),
    ]
    report = summarize_correlations(records, seed=3)
    assert report["sample_size"] == 4
    assert report["verdict"] == "report_only"
    assert report["routing"] == "none"
    assert report["targets"]["judge_any"]["auc"] == 1.0
    assert report["targets"]["judge_any"]["spearman"] == pytest.approx(0.8944271909999159)
    assert report["analysis_gate"]["met"] is False


def test_summarize_correlations_empty_sample() -> None:
    report = summarize_correlations([], seed=3)
    assert report["verdict"] == "report_only"
    assert report["reason"] == "empty_sample"


def test_summarize_correlations_one_class_labels_are_undefined() -> None:
    negatives = [_record(f"n{index}", float(index), 0, 0, []) for index in range(6)]
    positives = [_record(f"p{index}", float(index), 1, 0, []) for index in range(6)]
    for records in (negatives, positives):
        report = summarize_correlations(records, seed=3)
        assert report["targets"]["judge_any"]["auc"] is None
        assert report["targets"]["judge_any"]["spearman"] is None
        assert report["verdict"] == "report_only"
        assert "undefined_auc" in report["analysis_gate"]["reasons"]


def test_summarize_correlations_missing_field_raises() -> None:
    record = _record("missing", 0.0, 0, 0, [])
    del record["qe_error"]
    with pytest.raises(ValueError, match="missing"):
        summarize_correlations([record], seed=3)


def test_summarize_correlations_uses_window_bootstrap() -> None:
    records = [
        _record("a", 0.0, 0, 0, []),
        _record("b", 1.0, 0, 0, []),
        _record("c", 2.0, 1, 0, []),
        _record("d", 3.0, 1, 0, []),
    ]
    for index, record in enumerate(records):
        record["window_id"] = index // 2
    report = summarize_correlations(records, seed=3)
    assert report["bootstrap_unit"] == "window"
    assert report["permutation_unit"] == "segment"
