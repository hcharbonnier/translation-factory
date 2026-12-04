"""Deterministic tests for the Opus enrichment script (no network, no DB)."""

from __future__ import annotations

import json
from argparse import Namespace
from pathlib import Path

import pytest

from scripts.audit.judge_second_rater import Pop
from scripts.audit.opus_adjudication import parse_packet
from scripts.audit.opus_enrichment import (
    EnrichmentError,
    _load_answers,
    _predictor_block,
    _rank,
    _redact,
    _row,
    build,
)


def _pop(index: int) -> Pop:
    work_id = "wpilot" if index < 60 else "wwitness"
    segment_id = f"{work_id}.c0001.p{index:05d}"
    return Pop(
        segment_id=segment_id,
        work_id=work_id,
        chapter_index=1,
        split="dev" if index % 2 == 0 else "test",
        segment_type="narration",
        decision_type="action",
        source=f"source {index}",
        target=f"target {index}",
        human_full="accepted",
        human_major="accepted",
        judge_issues=(),
        judge_checks=(),
        judge_confidence=0.8,
        judge_decision="accepted",
    )


def test_rank_is_deterministic_and_distinct() -> None:
    first = _rank("wpilot.c0001.p00001")
    second = _rank("wpilot.c0001.p00001")
    other = _rank("wpilot.c0001.p00002")
    assert first == second
    assert first != other
    assert len(first) == 64


def test_redact_replaces_titles_longest_first() -> None:
    titles = [("Long Title", "TITRE_OEUVRE"), ("Title", "TITRE_03")]
    assert _redact("Long Title and Title", titles) == "TITRE_OEUVRE and TITRE_03"


def test_load_answers_rejects_duplicates(tmp_path: Path) -> None:
    path = tmp_path / "responses.jsonl"
    row = {
        "answers": [
            {
                "id": "H061",
                "major_defect": "no",
                "severity": "none",
                "category": "none",
                "decision": "accept",
                "comment": "",
            }
        ]
    }
    path.write_text(json.dumps(row) + "\n" + json.dumps(row) + "\n", encoding="utf-8")
    with pytest.raises(EnrichmentError):
        _load_answers(path)


def test_build_creates_40_case_blind_packet(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    population = [_pop(index) for index in range(100)]
    sample_ids = [item.segment_id for item in population[:60]]
    sample_path = tmp_path / "sample.jsonl"
    sample_path.write_text(
        "".join(
            json.dumps({"segment_id": segment_id}) + "\n" for segment_id in sample_ids
        ),
        encoding="utf-8",
    )

    monkeypatch.setattr(
        "scripts.audit.opus_enrichment.load_population", lambda _annotations: population
    )
    monkeypatch.setattr(
        "scripts.audit.opus_enrichment.enrich_population", lambda _population, _db: None
    )
    monkeypatch.setattr("scripts.audit.opus_enrichment._load_titles", lambda _db: [])

    out = tmp_path / "out"
    result = build(
        Namespace(
            annotations=str(tmp_path / "annotations"),
            db=str(tmp_path / "pilot.db"),
            sample=str(sample_path),
            out=str(out),
        )
    )
    assert result["n_cases"] == 40
    assert result["n_windows"] == 10

    packet = (out / "packet.md").read_text(encoding="utf-8")
    windows = parse_packet(packet)
    assert len(windows) == 10
    assert sum(len(window.case_ids) for window in windows) == 40
    assert all(
        case_id.startswith("H") for window in windows for case_id in window.case_ids
    )

    key = json.loads((out / "heldout-answer-key.json").read_text(encoding="utf-8"))
    assert key["n_cases"] == 40
    assert all(
        "source" not in case and "target" not in case for case in key["cases"].values()
    )
    assert all(case["held_out"] for case in key["cases"].values())

    held_ids = {item.segment_id for item in population[60:]}
    assert not any(segment_id in packet for segment_id in held_ids)


def test_row_maps_proxy_and_omits_missing_kimi() -> None:
    case = {
        "segment_id": "wpilot.c0001.p00001",
        "split": "dev",
        "work_id": "wpilot",
        "segment_type": "narration",
        "decision_type": "action",
        "held_out": True,
        "judge_decision": "flagged",
        "judge_major": "accepted",
        "judge_issues": [{"category": "fluency", "severity": "minor"}],
        "judge_confidence": 0.7,
        "proxy_full": "flagged",
        "proxy_major": "accepted",
    }
    answer = {
        "id": "H061",
        "major_defect": "no",
        "severity": "minor",
        "category": "fluency",
        "decision": "flag",
        "comment": "",
    }
    row = _row("H061", case, answer, arm_records={}, has_kimi=False)
    assert row["opus_class"] == "flagged"
    assert row["opus_major"] == "accepted"
    assert row["proxy_class"] == "flagged"
    assert row["judge_class"] == "flagged"
    assert "kimi_class" not in row
    assert row["judge_severity"] == "minor"


def test_predictor_block_without_confidence_skips_ece() -> None:
    rows = [
        {
            "opus_major": "accepted",
            "opus_class": "accepted",
            "opus_severity": "none",
            "opus_issues": [],
            "proxy_major": "accepted",
            "proxy_full": "accepted",
            "proxy_class": "accepted",
            "split": "dev",
        }
        for _ in range(3)
    ]
    block = _predictor_block(
        rows, "proxy", include_semantic=False, has_confidence=False, has_issues=False
    )
    assert block["vs_opus"]["ece_acceptance"] is None
    assert block["vs_opus"]["capacity_gate"] is None
    assert block["vs_opus"]["localization"] is None
    assert block["vs_opus"]["major_operational"]["n"] == 3
