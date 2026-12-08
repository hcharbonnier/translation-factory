"""Tests for the read-only QE-1 sample extractor."""

from __future__ import annotations

from pathlib import Path

from eval.qe1.sample import extract_sample, write_jsonl


def test_extract_sample_parses_labels_and_skips_missing_translation(sample_db: Path) -> None:
    mtime_before = sample_db.stat().st_mtime_ns
    sample, manifest = extract_sample(sample_db, limit=10, seed=1, strategy="rank")
    assert sample_db.stat().st_mtime_ns == mtime_before

    by_id = {record.segment_id: record for record in sample}
    assert set(by_id) == {
        "w1.c0001.p00001",
        "w1.c0001.p00002",
        "w1.c0001.p00003",
        "w1.c0001.p00004",
    }
    first = by_id["w1.c0001.p00001"]
    assert first.det_flags == ("names", "numbers")
    assert first.det_flag_count == 2
    assert first.det_nonname_count == 1
    assert first.judge_issue_count == 0

    second = by_id["w1.c0001.p00002"]
    assert second.det_flags == ("names",)
    assert second.det_nonname_count == 0

    third = by_id["w1.c0001.p00003"]
    assert third.det_flags == ()
    assert third.judge_issue_count == 1
    assert third.judge_max_severity == "minor"

    fourth = by_id["w1.c0001.p00004"]
    assert fourth.det_flag_count == 0
    assert fourth.judge_issue_count == 0

    assert manifest["selected"] == 4
    assert manifest["missing_translation"] == 1
    assert manifest["records_available"] == 4
    assert manifest["db_sha256"]


def test_extract_sample_is_deterministic(sample_db: Path) -> None:
    first, _ = extract_sample(sample_db, limit=2, seed=7, strategy="stratified")
    second, _ = extract_sample(sample_db, limit=2, seed=7, strategy="stratified")
    assert [record.segment_id for record in first] == [
        record.segment_id for record in second
    ]
    assert len(first) == 2


def test_write_jsonl_roundtrip(sample_db: Path, tmp_path: Path) -> None:
    sample, _ = extract_sample(sample_db, limit=10, seed=1, strategy="rank")
    output = tmp_path / "sample.jsonl"
    write_jsonl(output, [record.to_dict() for record in sample])
    lines = output.read_text(encoding="utf-8").splitlines()
    assert len(lines) == len(sample)
    assert all(line.startswith("{") for line in lines)
