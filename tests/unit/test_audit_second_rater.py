"""Deterministic tests of the external judge audit (without network or clock)."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import pytest

from scripts.audit.judge_second_rater import (
    AuditError,
    Pop,
    _call_log_row,
    binary_metrics,
    blind_messages,
    bootstrap_ci,
    classify_decision_type,
    cohen_kappa,
    e6_verdict,
    estimate_cost,
    expected_calibration_error,
    localization_scores,
    major_verdict,
    make_opaque_ids,
    parse_json_object,
    select_sample,
)


def _pop(
    segment_id: str,
    *,
    work_id: str = "wpilot",
    chapter_index: int = 1,
    split: str = "dev",
    segment_type: str = "dialogue",
    decision_type: str = "dialogue",
    human_full: str = "accepted",
    human_major: str = "accepted",
    judge_decision: str = "accepted",
    judge_issues: tuple[dict[str, object], ...] = (),
    judge_checks: tuple[dict[str, object], ...] = (),
    judge_confidence: float = 0.9,
    term_count: int = 0,
) -> Pop:
    return Pop(
        segment_id=segment_id,
        work_id=work_id,
        chapter_index=chapter_index,
        split=split,
        segment_type=segment_type,
        decision_type=decision_type,
        source="source",
        target="target",
        human_full=human_full,
        human_major=human_major,
        judge_issues=judge_issues,
        judge_checks=judge_checks,
        judge_confidence=judge_confidence,
        term_count=term_count,
        judge_decision=judge_decision,
    )


def test_classify_decision_type_four_strata() -> None:
    assert classify_decision_type("dialogue", term_count=0, dense_lore_threshold=3) == "dialogue"
    assert classify_decision_type("poem", term_count=0, dense_lore_threshold=3) == "poetry"
    assert (
        classify_decision_type("narration", term_count=4, dense_lore_threshold=3) == "dense_lore"
    )
    assert classify_decision_type("narration", term_count=1, dense_lore_threshold=3) == "action"
    assert classify_decision_type("system", term_count=0, dense_lore_threshold=3) == "system"


def test_select_sample_deterministic_and_includes_all_proxy_positives() -> None:
    population = [
        _pop(
            f"wpilot.c0001.p{i:05d}",
            segment_type="dialogue" if i < 6 else "narration",
            decision_type="dialogue" if i < 6 else "action",
            human_major="repair" if i in (0, 3) else "accepted",
            judge_decision=("accepted", "flagged", "repair")[i % 3],
        )
        for i in range(12)
    ]
    first = select_sample(population, 8, seed=20261203)
    second = select_sample(population, 8, seed=20261203)
    assert [item.segment_id for item in first] == [item.segment_id for item in second]
    assert len(first) == 8
    positives = {item.segment_id for item in population if item.human_major == "repair"}
    assert positives <= {item.segment_id for item in first}
    assert {item.decision_type for item in first} == {"dialogue", "action"}
    assert {item.judge_decision for item in first} == {"accepted", "flagged", "repair"}


def test_select_sample_respects_n_and_positive_overflow() -> None:
    population = [
        _pop(f"wpilot.c0001.p{i:05d}", human_major="repair" if i < 5 else "accepted")
        for i in range(10)
    ]
    sample = select_sample(population, 3, seed=20261203)
    assert len(sample) == 3
    assert all(item.human_major == "repair" for item in sample)


def test_cohen_kappa_perfect_and_chance() -> None:
    assert cohen_kappa([("accepted", "accepted"), ("repair", "repair")]) == pytest.approx(1.0)
    pairs = [
        ("accepted", "accepted"),
        ("accepted", "accepted"),
        ("accepted", "accepted"),
        ("accepted", "accepted"),
        ("accepted", "repair"),
        ("accepted", "repair"),
        ("repair", "accepted"),
        ("repair", "accepted"),
        ("repair", "repair"),
        ("repair", "repair"),
    ]
    assert cohen_kappa(pairs) == pytest.approx(1.0 / 6.0)
    assert cohen_kappa([("accepted", "accepted")] * 3) is None


def test_binary_metrics_known_confusion() -> None:
    pairs = [
        ("repair", "repair"),
        ("repair", "repair"),
        ("repair", "accepted"),
        ("repair", "accepted"),
        ("accepted", "repair"),
        ("accepted", "repair"),
        ("accepted", "repair"),
        ("accepted", "accepted"),
        ("accepted", "accepted"),
        ("accepted", "accepted"),
    ]
    metrics = binary_metrics(pairs, positive="repair")
    assert metrics["tp"] == 2
    assert metrics["fn"] == 2
    assert metrics["fp"] == 3
    assert metrics["tn"] == 3
    assert metrics["sensitivity"] == pytest.approx(0.5)
    assert metrics["specificity"] == pytest.approx(0.5)
    assert metrics["ppv"] == pytest.approx(0.4)
    assert metrics["npv"] == pytest.approx(0.6)
    assert metrics["prevalence"] == pytest.approx(0.4)


def test_localization_scores_exact_and_fuzzy() -> None:
    gold = [
        {"segment_id": "a", "category": "accuracy", "severity": "major"},
        {"segment_id": "b", "category": "style", "severity": "minor"},
    ]
    pred = [
        {"segment_id": "a", "category": "accuracy", "severity": "major"},
        {"segment_id": "b", "category": "style", "severity": "major"},
    ]
    exact = localization_scores(gold, pred, exact=True)
    fuzzy = localization_scores(gold, pred, exact=False)
    assert exact["tp"] == 1
    assert exact["precision"] == pytest.approx(0.5)
    assert exact["recall"] == pytest.approx(0.5)
    assert exact["f1"] == pytest.approx(0.5)
    assert fuzzy["tp"] == 2
    assert fuzzy["f1"] == pytest.approx(1.0)
    assert localization_scores([], [], exact=True)["f1"] is None


def test_expected_calibration_error_perfect() -> None:
    result = expected_calibration_error([0.0, 1.0], [False, True], bins=2)
    assert result is not None
    assert result["ece"] == pytest.approx(0.0)


def test_bootstrap_ci_deterministic() -> None:
    records: list[dict[str, Any]] = [
        {"split": "dev", "value": 1.0},
        {"split": "dev", "value": 0.0},
        {"split": "test", "value": 1.0},
        {"split": "test", "value": 1.0},
    ]

    def metric(sample: Sequence[Mapping[str, Any]]) -> float | None:
        return sum(float(row["value"]) for row in sample) / len(sample)

    first = bootstrap_ci(records, metric, seed=20261203, resamples=50, stratify_by="split")
    second = bootstrap_ci(records, metric, seed=20261203, resamples=50, stratify_by="split")
    assert first == second
    assert first["low"] is not None
    assert first["high"] is not None


def test_make_opaque_ids_and_blind_messages() -> None:
    ids = ["wpilot.c0001.p00001", "wpilot.c0001.p00002"]
    mapping = make_opaque_ids(ids, seed=20261203)
    assert set(mapping) == set(ids)
    assert set(mapping.values()) == {"S0001", "S0002"}
    assert make_opaque_ids(ids, seed=20261203) == mapping
    messages = [
        {
            "role": "user",
            "content": "wpilot.c0001.p00001 et wpilot.c0001.p00002 dans Le Roman Test",
        }
    ]
    blinded = blind_messages(
        messages,
        id_map=mapping,
        titles=["Le Roman Test"],
    )
    content = blinded[0]["content"]
    assert "wpilot.c0001.p00001" not in content
    assert "wpilot.c0001.p00002" not in content
    assert "Le Roman Test" not in content
    assert "S0001" in content
    assert "S0002" in content


def test_estimate_cost() -> None:
    assert estimate_cost(1_000_000, 1_000_000) == pytest.approx(0.253 + 8.8)


def test_parse_json_object_accepts_fence_and_prose() -> None:
    assert parse_json_object('{"issues": [], "confidence": 0.9}') == {
        "issues": [],
        "confidence": 0.9,
    }
    fenced = '```json\n{"issues": [], "confidence": 0.9}\n```'
    assert parse_json_object(fenced)["confidence"] == 0.9
    prose = 'Voici le verdict : {"issues": [], "confidence": 0.9} fin.'
    assert parse_json_object(prose)["issues"] == []
    with pytest.raises(AuditError):
        parse_json_object("pas de json")


def test_major_and_e6_verdict_bars() -> None:
    blocking = [{"name": "numbers", "passed": False, "severity": "blocking"}]
    major = [{"segment_id": "a", "category": "accuracy", "severity": "major"}]
    minor = [{"segment_id": "a", "category": "style", "severity": "minor"}]
    assert major_verdict(major) == "repair"
    assert major_verdict((), blocking) == "repair"
    assert major_verdict(minor) == "accepted"
    assert e6_verdict([], confidence=0.9) == "accepted"
    assert e6_verdict([], confidence=0.5) == "flagged"
    assert e6_verdict(minor * 4, confidence=0.9) == "flagged"
    assert e6_verdict(major, confidence=0.5) == "repair"


def test_parse_jsonl_round_trip_helpers(tmp_path: Path) -> None:
    from scripts.audit.judge_second_rater import read_jsonl, write_jsonl

    path = tmp_path / "rows.jsonl"
    write_jsonl(path, [{"a": 1}, {"b": 2}])
    assert read_jsonl(path) == [{"a": 1}, {"b": 2}]
    assert json.loads(path.read_text(encoding="utf-8").splitlines()[0]) == {"a": 1}


def test_call_log_row_has_no_raw_content_or_mapping() -> None:
    row = {
        "audit_id": "b1",
        "segment_ids": ["p1"],
        "status": "ok",
        "content": "texte brut interdit",
        "messages": [{"role": "user", "content": "texte brut interdit"}],
        "audit_to_production": {"S0001": "p1"},
        "cost_usd": 0.01,
        "latency_ms": 12,
    }
    log = _call_log_row(row)
    assert log["audit_id"] == "b1"
    assert log["segment_ids"] == ["p1"]
    assert "content" not in log
    assert "messages" not in log
    assert "audit_to_production" not in log
