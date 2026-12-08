"""Tests for the read-only QE-1 sample extractor."""

from __future__ import annotations

from pathlib import Path

import pytest

from eval.qe1.sample import (
    SampleSegment,
    _select_sample,
    extract_sample,
    write_jsonl,
)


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
    assert manifest["window_level_failures"] == ["window_check"]
    assert manifest["db_sha256"]
    assert manifest["strata"]["selected"]["judge_positive"] == 1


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


def _synthetic_segment(
    segment_id: str, *, judge_issue_count: int, det_nonname_count: int
) -> SampleSegment:
    return SampleSegment(
        segment_id=segment_id,
        window_id=1,
        chapter_id="w1.c0001",
        segment_type="narration",
        source="source",
        target="target",
        det_flags=("numbers",) if det_nonname_count else (),
        det_flag_count=det_nonname_count,
        det_nonname_count=det_nonname_count,
        judge_issues=({"category": "fluency", "severity": "minor", "description": ""},)
        if judge_issue_count
        else (),
        judge_issue_count=judge_issue_count,
        judge_max_severity="minor" if judge_issue_count else "none",
        translation_id=1,
        model="model",
        prompt_version="v1",
        attempt=1,
        created_at="2026-10-28 14:39:07",
        source_chars=6,
        target_chars=6,
        length_ratio=1.0,
    )


def test_stratified_selection_respects_quotas_and_has_no_duplicates() -> None:
    records = [
        _synthetic_segment(f"j{index}", judge_issue_count=1, det_nonname_count=0)
        for index in range(10)
    ]
    records += [
        _synthetic_segment(f"d{index}", judge_issue_count=0, det_nonname_count=1)
        for index in range(10)
    ]
    records += [
        _synthetic_segment(f"n{index}", judge_issue_count=0, det_nonname_count=0)
        for index in range(10)
    ]
    first = _select_sample(records, 9, 5, "stratified")
    second = _select_sample(records, 9, 5, "stratified")
    first_ids = [record.segment_id for record in first]
    assert first_ids == [record.segment_id for record in second]
    assert len(first_ids) == len(set(first_ids)) == 9
    assert sum(1 for record in first if record.judge_issue_count) == 3
    assert sum(1 for record in first if record.det_nonname_count) == 3
    assert sum(
        1
        for record in first
        if record.judge_issue_count == 0 and record.det_nonname_count == 0
    ) == 3
    other = _select_sample(records, 9, 6, "stratified")
    assert [record.segment_id for record in other] != first_ids
    for limit in (1, 2):
        assert len(_select_sample(records, limit, 5, "stratified")) == limit


def test_select_sample_rejects_zero_limit(sample_db: Path) -> None:
    with pytest.raises(ValueError, match="limit"):
        extract_sample(sample_db, limit=0, seed=1, strategy="rank")
    with pytest.raises(ValueError, match="limit"):
        _select_sample([], 0, 1, "rank")


def test_select_sample_rejects_unknown_strategy() -> None:
    with pytest.raises(ValueError, match="strategy"):
        _select_sample([], 1, 1, "bogus")
