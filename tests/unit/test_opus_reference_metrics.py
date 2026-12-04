"""Deterministic aggregation tests for the Opus reference recomputation."""

from __future__ import annotations

from typing import Any

import pytest

from scripts.audit.opus_reference_metrics import (
    _capacity_gate,
    _compare,
    _ece,
    _highest_severity,
    _quadratic_weighted_kappa,
    _severity,
)


def _rows() -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for index in range(60):
        judge_repair = index == 0 or 2 <= index < 5
        rows.append(
            {
                "split": "test" if index < 35 else "dev",
                "opus_major": "repair" if index < 2 else "accepted",
                "judge_major": "repair" if judge_repair else "accepted",
                "opus_class": "repair" if index < 2 else "accepted",
                "judge_class": "repair" if judge_repair else "accepted",
                "opus_severity": "major" if index < 2 else "none",
                "judge_severity": "major" if judge_repair else "none",
                "judge_confidence": 0.8,
                "opus_accepted": index >= 2,
                "judge_correct": not judge_repair or index < 2,
            }
        )
    return rows


def test_compare_orients_opus_as_gold() -> None:
    block = _compare(_rows(), "opus_major", "judge_major", classes=("accepted", "repair"))
    binary = block["binary"]
    assert binary["tp"] == 1
    assert binary["fn"] == 1
    assert binary["fp"] == 3
    assert binary["tn"] == 55
    assert binary["sensitivity"] == 0.5
    assert binary["specificity"] == 55 / 58


def test_highest_severity_and_qwk() -> None:
    issues = [
        {"severity": "minor"},
        {"severity": "critical"},
        {"severity": "cosmetic"},
    ]
    labels = ("critical", "major", "minor", "cosmetic", "none")
    assert _highest_severity(issues) == "critical"
    assert _highest_severity([]) == "none"
    assert _quadratic_weighted_kappa(["none", "major"], ["none", "major"], labels) == 1.0
    assert _quadratic_weighted_kappa(["none"], ["none"], labels) is None


def test_severity_agreement_is_symmetric() -> None:
    rows = [
        {"opus_severity": "none", "judge_severity": "none"},
        {"opus_severity": "major", "judge_severity": "minor"},
        {"opus_severity": "critical", "judge_severity": "critical"},
    ]
    block = _severity(rows, "opus_severity", "judge_severity")
    assert block["exact"] == pytest.approx(2 / 3, abs=1e-6)
    assert block["qwk"] is not None


def test_ece_is_weighted_absolute_gap() -> None:
    rows = [
        {"confidence": 0.8, "accepted": True},
        {"confidence": 0.8, "accepted": False},
    ]
    block = _ece(rows, "confidence", "accepted")
    assert block is not None
    assert block["ece"] == 0.3


def test_capacity_gate_requires_both_metrics_and_ci() -> None:
    passing = {
        "kappa": 0.4,
        "ci": {"kappa": {"low": 0.35, "high": 0.6}},
    }
    assert _capacity_gate(passing, {"ece": 0.05})["verdict"] == "eligible"
    assert _capacity_gate(passing, {"ece": 0.2})["verdict"] == "not eligible"
    weak_ci = {
        "kappa": 0.4,
        "ci": {"kappa": {"low": 0.2, "high": 0.6}},
    }
    assert _capacity_gate(weak_ci, {"ece": 0.05})["verdict"] == "inconclusive"
    low_kappa = {
        "kappa": 0.2,
        "ci": {"kappa": {"low": 0.0, "high": 0.4}},
    }
    assert _capacity_gate(low_kappa, {"ece": 0.05})["verdict"] == "not eligible"
    assert _capacity_gate({"kappa": None, "ci": {}}, {"ece": 0.05})["verdict"] == "inconclusive"
