"""Deterministic correlation analysis for the QE-1 prototype.

The analysis is deliberately dependency-free (standard library only). It
reports rank and linear correlation, a bootstrap confidence interval, a
permutation p-value, and the area under the ROC curve for binary labels.

Higher MetricX scores mean *more errors*. The AUC helper therefore treats the
QE error score as the positive-class score directly; a useful instrument has
an AUC above 0.5. The analysis gate is evaluation-only and never routes.
"""

from __future__ import annotations

import math
import random
from collections.abc import Callable, Mapping, Sequence
from typing import Any

ANALYSIS_MIN_N = 30
ANALYSIS_MIN_ABS_SPEARMAN = 0.30
ANALYSIS_MIN_AUC = 0.65
ANALYSIS_MAX_P_VALUE = 0.05
BOOTSTRAP_REPLICATES = 2000
PERMUTATION_REPLICATES = 2000

Statistic = Callable[[Sequence[float], Sequence[float]], float | None]


def rankdata(values: Sequence[float]) -> list[float]:
    """Average ranks, with ties receiving the mean of their positions."""
    n = len(values)
    order = sorted(range(n), key=lambda index: values[index])
    ranks = [0.0] * n
    start = 0
    while start < n:
        end = start
        while end + 1 < n and values[order[end + 1]] == values[order[start]]:
            end += 1
        average = (start + end) / 2.0 + 1.0
        for position in range(start, end + 1):
            ranks[order[position]] = average
        start = end + 1
    return ranks


def pearson(x: Sequence[float], y: Sequence[float]) -> float | None:
    if len(x) != len(y) or len(x) < 2:
        return None
    mean_x = sum(x) / len(x)
    mean_y = sum(y) / len(y)
    numerator = sum((a - mean_x) * (b - mean_y) for a, b in zip(x, y, strict=True))
    var_x = sum((a - mean_x) ** 2 for a in x)
    var_y = sum((b - mean_y) ** 2 for b in y)
    denominator = math.sqrt(var_x * var_y)
    if denominator == 0.0:
        return None
    return max(-1.0, min(1.0, numerator / denominator))


def spearman(x: Sequence[float], y: Sequence[float]) -> float | None:
    if len(x) != len(y) or len(x) < 2:
        return None
    return pearson(rankdata(x), rankdata(y))


def auc_higher_is_positive(scores: Sequence[float], labels: Sequence[bool]) -> float | None:
    """ROC AUC where a higher score means "more likely positive"."""
    if len(scores) != len(labels):
        return None
    positives = [score for score, label in zip(scores, labels, strict=True) if label]
    negatives = [score for score, label in zip(scores, labels, strict=True) if not label]
    if not positives or not negatives:
        return None
    ranks = rankdata(scores)
    rank_sum = sum(rank for rank, label in zip(ranks, labels, strict=True) if label)
    n_pos = len(positives)
    n_neg = len(negatives)
    value = (rank_sum - n_pos * (n_pos + 1) / 2.0) / (n_pos * n_neg)
    return max(0.0, min(1.0, value))


def point_biserial(values: Sequence[float], labels: Sequence[bool]) -> float | None:
    return pearson(values, [1.0 if label else 0.0 for label in labels])


def _percentile(ordered: Sequence[float], quantile: float) -> float:
    if not ordered:
        raise ValueError("empty sequence")
    position = (len(ordered) - 1) * quantile
    lower = int(math.floor(position))
    upper = int(math.ceil(position))
    if lower == upper:
        return ordered[lower]
    weight = position - lower
    return ordered[lower] * (1.0 - weight) + ordered[upper] * weight


def bootstrap_ci(
    x: Sequence[float],
    y: Sequence[float],
    statistic: Statistic,
    *,
    replicates: int = BOOTSTRAP_REPLICATES,
    seed: int = 20261208,
) -> tuple[float | None, float | None]:
    if len(x) != len(y) or len(x) < 3:
        return None, None
    rng = random.Random(seed)
    values: list[float] = []
    n = len(x)
    for _ in range(replicates):
        indices = [rng.randrange(n) for _ in range(n)]
        sample_x = [x[index] for index in indices]
        sample_y = [y[index] for index in indices]
        value = statistic(sample_x, sample_y)
        if value is not None:
            values.append(value)
    if not values:
        return None, None
    values.sort()
    return _percentile(values, 0.025), _percentile(values, 0.975)


def permutation_p_value(
    x: Sequence[float],
    y: Sequence[float],
    statistic: Statistic,
    *,
    replicates: int = PERMUTATION_REPLICATES,
    seed: int = 20261208,
) -> float | None:
    observed = statistic(x, y)
    if observed is None or len(x) < 3:
        return None
    rng = random.Random(seed)
    shuffled = list(y)
    extreme = 0
    for _ in range(replicates):
        rng.shuffle(shuffled)
        value = statistic(x, shuffled)
        if value is not None and abs(value) >= abs(observed):
            extreme += 1
    return (extreme + 1.0) / (replicates + 1.0)


def best_f1(
    scores: Sequence[float], labels: Sequence[bool]
) -> dict[str, float | None]:
    """Best F1 over thresholds; higher score predicts a positive label."""
    if len(scores) != len(labels) or not scores:
        return {"threshold": None, "f1": None, "precision": None, "recall": None}
    thresholds = sorted(set(scores), reverse=True)
    best: dict[str, float | None] = {
        "threshold": None,
        "f1": None,
        "precision": None,
        "recall": None,
    }
    best_f1_value = -1.0
    for threshold in thresholds:
        predicted = [score >= threshold for score in scores]
        tp = sum(1 for pred, label in zip(predicted, labels, strict=True) if pred and label)
        fp = sum(1 for pred, label in zip(predicted, labels, strict=True) if pred and not label)
        fn = sum(
            1 for pred, label in zip(predicted, labels, strict=True) if not pred and label
        )
        precision = tp / (tp + fp) if tp + fp else 0.0
        recall = tp / (tp + fn) if tp + fn else 0.0
        f1 = (
            2.0 * precision * recall / (precision + recall)
            if precision + recall
            else 0.0
        )
        if f1 > best_f1_value:
            best_f1_value = f1
            best = {
                "threshold": threshold,
                "f1": f1,
                "precision": precision,
                "recall": recall,
            }
    return best


def _target_report(
    qe_error: Sequence[float],
    values: Sequence[float],
    labels: Sequence[bool] | None,
    *,
    seed: int,
) -> dict[str, Any]:
    rho = spearman(qe_error, values)
    p_value = permutation_p_value(qe_error, values, spearman, seed=seed)
    ci_low, ci_high = bootstrap_ci(qe_error, values, spearman, seed=seed)
    report: dict[str, Any] = {
        "n": len(qe_error),
        "spearman": rho,
        "spearman_ci95": [ci_low, ci_high],
        "spearman_p_permutation": p_value,
        "pearson": pearson(qe_error, values),
        "direction": "lower_qe_error_expected_for_lower_label",
    }
    if labels is not None:
        report["auc"] = auc_higher_is_positive(qe_error, labels)
        report["point_biserial"] = point_biserial(qe_error, labels)
        report["best_f1"] = best_f1(qe_error, labels)
        report["prevalence"] = sum(1 for label in labels if label) / len(labels)
    return report


def summarize_correlations(
    records: Sequence[Mapping[str, Any]], *, seed: int = 20261208
) -> dict[str, Any]:
    if not records:
        return {
            "sample_size": 0,
            "verdict": "report_only",
            "reason": "empty_sample",
            "routing": "none",
        }
    qe_error = [float(record["qe_error"]) for record in records]
    judge_count = [float(record["judge_issue_count"]) for record in records]
    det_count = [float(record["det_flag_count"]) for record in records]
    det_nonname = [float(record["det_nonname_count"]) for record in records]
    judge_labels = [bool(record["judge_issue_count"]) for record in records]
    det_nonname_labels = [bool(record["det_nonname_count"]) for record in records]
    det_names_labels = ["names" in list(record.get("det_flags", [])) for record in records]

    targets: dict[str, dict[str, Any]] = {
        "judge_issue_count": _target_report(qe_error, judge_count, None, seed=seed),
        "judge_any": _target_report(
            qe_error,
            [1.0 if label else 0.0 for label in judge_labels],
            judge_labels,
            seed=seed,
        ),
        "det_nonname_count": _target_report(qe_error, det_nonname, None, seed=seed),
        "det_nonname_any": _target_report(
            qe_error,
            [1.0 if label else 0.0 for label in det_nonname_labels],
            det_nonname_labels,
            seed=seed,
        ),
        "det_names_any": _target_report(
            qe_error,
            [1.0 if label else 0.0 for label in det_names_labels],
            det_names_labels,
            seed=seed,
        ),
        "det_all_count": _target_report(qe_error, det_count, None, seed=seed),
    }
    primary = targets["judge_any"]
    n = len(records)
    primary_spearman = primary.get("spearman")
    primary_auc = primary.get("auc")
    primary_p = primary.get("spearman_p_permutation")
    gate_met = (
        n >= ANALYSIS_MIN_N
        and isinstance(primary_spearman, float)
        and abs(primary_spearman) >= ANALYSIS_MIN_ABS_SPEARMAN
        and isinstance(primary_auc, float)
        and primary_auc >= ANALYSIS_MIN_AUC
        and isinstance(primary_p, float)
        and primary_p <= ANALYSIS_MAX_P_VALUE
    )
    return {
        "schema": "qe1-correlation",
        "schema_version": 1,
        "sample_size": n,
        "seed": seed,
        "targets": targets,
        "analysis_gate": {
            "min_n": ANALYSIS_MIN_N,
            "min_abs_spearman": ANALYSIS_MIN_ABS_SPEARMAN,
            "min_auc": ANALYSIS_MIN_AUC,
            "max_p_value": ANALYSIS_MAX_P_VALUE,
            "primary_target": "judge_any",
            "met": gate_met,
        },
        "verdict": "triage_candidate" if gate_met else "report_only",
        "routing": "none",
    }
