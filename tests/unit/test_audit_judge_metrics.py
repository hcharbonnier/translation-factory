"""Tests unitaires de l'audit independant des metriques juge (sans LLM)."""

from __future__ import annotations

from factory.evaluation import judge_audit as audit
from factory.evaluation.judge_audit import Params


def _row(
    segment_id: str,
    human: str,
    confidence: float = 0.9,
    *,
    issues: list[dict[str, object]] | None = None,
    checks: list[dict[str, object]] | None = None,
) -> dict[str, object]:
    return {
        "segment_id": segment_id,
        "human": human,
        "confidence": confidence,
        "issues": issues or [],
        "checks": checks or [],
    }


def test_accuracy_and_confusion_perfect() -> None:
    human = ["accepted", "flagged", "repair"]
    machine = ["accepted", "flagged", "repair"]
    assert audit.accuracy(human, machine) == 1.0
    assert audit.cohen_kappa(human, machine) == 1.0
    matrix = audit.confusion(human, machine).to_dict()
    assert matrix["accepted"]["accepted"] == 1
    assert matrix["flagged"]["flagged"] == 1
    assert matrix["repair"]["repair"] == 1


def test_accuracy_empty_is_none() -> None:
    assert audit.accuracy([], []) is None
    assert audit.cohen_kappa([], []) is None


def test_kappa_single_class_both_sides_is_undefined() -> None:
    human = ["accepted", "accepted"]
    machine = ["accepted", "accepted"]
    assert audit.cohen_kappa(human, machine) is None


def test_kappa_single_class_one_side_is_zero() -> None:
    human = ["accepted", "accepted", "repair"]
    machine = ["accepted", "accepted", "accepted"]
    value = audit.cohen_kappa(human, machine)
    assert value is not None
    assert value == 0.0


def test_kappa_inverted_labels_are_not_rewarded() -> None:
    human = ["accepted", "accepted", "repair", "repair"]
    machine = ["repair", "repair", "accepted", "accepted"]
    value = audit.cohen_kappa(human, machine)
    assert value is not None
    assert value < 0.0


def test_confusion_rejects_length_mismatch() -> None:
    try:
        audit.confusion(["accepted"], ["accepted", "flagged"])
    except ValueError:
        return
    raise AssertionError("une longueur incoherente doit lever")


def test_binary_metrics_repair() -> None:
    human = ["repair", "repair", "accepted", "flagged"]
    machine = ["repair", "accepted", "accepted", "repair"]
    value = audit.binary_metrics(human, machine, positive="repair")
    assert (value.tp, value.fp, value.fn, value.tn) == (1, 1, 1, 1)
    assert value.sensitivity == 0.5
    assert value.specificity == 0.5
    assert value.precision == 0.5


def test_binary_metrics_not_accepted() -> None:
    human = ["repair", "accepted", "flagged", "accepted"]
    machine = ["repair", "accepted", "accepted", "flagged"]
    value = audit.binary_metrics(human, machine, positive="not_accepted")
    assert (value.tp, value.fp, value.fn, value.tn) == (1, 1, 1, 1)


def test_ece_perfect_calibration_is_zero() -> None:
    # 10 segments dans [0,0.2) avec 10 % acceptes, 10 dans [0.8,1] avec 90 %
    # acceptes : confiance = taux observe dans chaque tranche.
    human = ["accepted"] + ["repair"] * 9 + ["accepted"] * 9 + ["repair"]
    confidences = [0.1] * 10 + [0.9] * 10
    table = audit.reliability(human, confidences)
    assert table.ece is not None
    assert abs(table.ece) < 1e-12
    assert table.empty_bins == 3
    assert abs(table.weight_sum - 1.0) < 1e-12


def test_ece_worst_case_is_one() -> None:
    human = ["repair"] * 10
    confidences = [0.95] * 10
    table = audit.reliability(human, confidences)
    assert table.ece is not None
    assert abs(table.ece - 0.95) < 1e-12
    assert table.top_bin_share == 1.0


def test_ece_empty_is_none() -> None:
    table = audit.reliability([], [])
    assert table.ece is None
    assert table.empty_bins == len(audit.CONFIDENCE_BINS)


def test_ece_bin_edge_inclusive_last() -> None:
    table = audit.reliability(["accepted"], [1.0])
    assert table.bins[-1]["n"] == 1
    assert table.bins[-1]["accepted_rate"] == 1.0


def test_bootstrap_is_deterministic_and_bounded() -> None:
    human = ["accepted", "flagged", "repair", "accepted", "repair"]
    machine = ["accepted", "accepted", "repair", "repair", "repair"]
    confidences = [0.9, 0.7, 0.8, 0.6, 0.95]
    first = audit.bootstrap(human, machine, confidences, replicates=200, seed=7)
    second = audit.bootstrap(human, machine, confidences, replicates=200, seed=7)
    assert first == second
    for name in ("accuracy", "kappa", "ece", "sensitivity", "specificity"):
        interval = first[name]
        assert interval["low"] is not None
        assert interval["high"] is not None
        assert float(interval["low"]) <= float(interval["high"])
        if name == "kappa":
            assert -1.0 <= float(interval["low"]) <= 1.0
            assert -1.0 <= float(interval["high"]) <= 1.0
        else:
            assert 0.0 <= float(interval["low"]) <= 1.0
            assert 0.0 <= float(interval["high"]) <= 1.0


def test_bootstrap_empty_is_empty() -> None:
    assert audit.bootstrap([], [], [], replicates=10, seed=1) == {}


def test_machine_decision_confidence_threshold_direction() -> None:
    params = Params(confidence_threshold=0.8)
    low = _row("w.c0001.p00001", "flagged", confidence=0.79)
    high = _row("w.c0001.p00002", "accepted", confidence=0.81)
    assert audit.machine_decision(low, params) == "flagged"
    assert audit.machine_decision(high, params) == "accepted"


def test_machine_decision_penalty_and_blocking() -> None:
    params = Params(fail_threshold=10.0, confidence_threshold=0.8)
    major = _row(
        "w.c0001.p00001",
        "repair",
        confidence=0.9,
        issues=[{"segment_id": "w.c0001.p00001", "category": "accuracy", "severity": "major"}],
    )
    blocking = _row(
        "w.c0001.p00002",
        "repair",
        confidence=0.9,
        checks=[{"name": "numbers", "passed": False, "severity": "blocking", "segment_ids": []}],
    )
    assert audit.machine_decision(major, params) == "accepted"
    assert audit.machine_decision(major, Params(fail_threshold=5.0, confidence_threshold=0.8)) == "repair"
    assert audit.machine_decision(blocking, params) == "repair"


def test_operational_decision_judge_is_advisory() -> None:
    """D-J30 : le comparateur operationnel ne repare que sur le deterministe."""
    params = Params()
    major = _row(
        "w.c0001.p00001",
        "repair",
        confidence=0.9,
        issues=[{"segment_id": "w.c0001.p00001", "category": "accuracy", "severity": "major"}],
    )
    blocking = _row(
        "w.c0001.p00002",
        "repair",
        confidence=0.9,
        checks=[{"name": "numbers", "passed": False, "severity": "blocking", "segment_ids": []}],
    )
    assert audit.operational_decision(major, params) == "flagged"
    assert audit.operational_decision(blocking, params) == "repair"


def test_major_decision_ignores_confidence_and_minor() -> None:
    params = Params(confidence_threshold=0.99)
    minor = _row(
        "w.c0001.p00001",
        "accepted",
        confidence=0.1,
        issues=[{"segment_id": "w.c0001.p00001", "category": "style", "severity": "minor"}],
    )
    major = _row(
        "w.c0001.p00002",
        "repair",
        confidence=0.99,
        issues=[{"segment_id": "w.c0001.p00002", "category": "accuracy", "severity": "major"}],
    )
    assert audit.machine_decision(minor, params, bar="major") == "accepted"
    assert audit.machine_decision(major, params, bar="major") == "repair"


def test_label_inversion_test_detects_swap() -> None:
    rows = [
        _row("w.c0001.p00001", "repair", 0.9,
             issues=[{"segment_id": "w.c0001.p00001", "category": "accuracy", "severity": "major"}]),
        _row("w.c0001.p00002", "accepted", 0.9),
        _row("w.c0001.p00003", "accepted", 0.9),
    ]
    result = audit.label_inversion_test(rows, Params(), bar="major")
    assert result["identity"] == 1.0
    assert result["accepted_repair_swap"] is not None
    assert float(result["accepted_repair_swap"]) < 0.0


def test_localization_counts_foreign_issue() -> None:
    rows = [
        _row(
            "w.c0001.p00001",
            "repair",
            0.9,
            issues=[
                {"segment_id": "w.c0001.p00001", "category": "accuracy", "severity": "major"},
                {"segment_id": "w.c0001.p00002", "category": "accuracy", "severity": "major"},
                {"segment_id": "", "category": "accuracy", "severity": "minor"},
            ],
        )
    ]
    report = audit.localization(rows, Params(), bar="major")
    assert report["issues_total"] == 3
    assert report["issues_without_segment"] == 1
    assert report["issues_foreign_segment"] == 1
    assert report["human_repair_rows_with_localized_issue"] == 1


def test_window_report_uses_chapter_denominator() -> None:
    rows = [
        _row("w.c0001.p00001", "accepted", 0.9),
        _row("w.c0001.p00002", "accepted", 0.9),
        _row("w.c0002.p00001", "repair", 0.9,
             issues=[{"segment_id": "w.c0002.p00001", "category": "accuracy", "severity": "major"}]),
    ]
    report = audit.window_report(rows, Params(), bar="major")
    assert report["n_windows"] == 2
    assert report["human_counts"]["repair"] == 1
    assert report["machine_counts"]["repair"] == 1
    assert report["accuracy"] == 1.0


def test_compare_reported_exact_and_rounded() -> None:
    rows = [
        _row("w.c0001.p00001", "accepted", 0.9),
        _row("w.c0001.p00002", "repair", 0.9,
             issues=[{"segment_id": "w.c0001.p00002", "category": "accuracy", "severity": "major"}]),
    ]
    metrics = audit.split_metrics(rows, Params(), bar="major", split="test", replicates=0, seed=1)
    comparisons = audit.compare_reported(
        {"major_test": {"accuracy": 1.0, "kappa": 1.0}},
        e6_dev=metrics,
        e6_test=metrics,
        major_dev=metrics,
        major_test=metrics,
    )
    assert all(item["status"] in ("EXACT", "ROUNDED") for item in comparisons)
    assert any(item["metric"] == "major_test.accuracy" for item in comparisons)


def test_injection_validation_is_clean() -> None:
    report = audit.injection_validation()
    assert report["n_cases"] == 16
    assert report["fp"] == 0
    assert report["fn"] == 0
    assert report["sensitivity"] == 1.0
    assert report["specificity"] == 1.0
