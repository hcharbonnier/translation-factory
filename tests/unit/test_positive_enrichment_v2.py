from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import pytest

from scripts.audit.positive_enrichment_v2 import (
    LIVE_DB,
    AuditError,
    _aggregate_judge,
    _assert_not_live,
    _assign_prefixed_ids,
    _wilson_ci,
    allocate_largest_remainder,
    judge_class,
    max_severity,
    primary_category,
    select_controls,
    select_primary,
    select_screening,
)


def test_allocate_largest_remainder_keeps_total_and_proportion() -> None:
    allocation = allocate_largest_remainder(10, {"a": 3, "b": 3, "c": 4})
    assert sum(allocation.values()) == 10
    assert allocation == {"a": 3, "b": 3, "c": 4}
    assert sum(allocate_largest_remainder(7, {"a": 1, "b": 1, "c": 1}).values()) == 7


def test_select_screening_is_deterministic_and_stratified() -> None:
    eligible = {
        "1": [f"w.c0001.p{i:05d}" for i in range(10)],
        "2": [f"w.c0002.p{i:05d}" for i in range(4)],
    }
    first = select_screening(eligible, 3, 20261203)
    second = select_screening(eligible, 3, 20261203)
    assert first == second
    assert len(first["1"]) == 3
    assert len(first["2"]) == 3
    assert set(first["1"]).issubset(set(eligible["1"]))


def test_select_primary_is_a_subset_of_screening() -> None:
    screening = {
        "1": [f"w.c0001.p{i:05d}" for i in range(20)],
        "2": [f"w.c0002.p{i:05d}" for i in range(20)],
    }
    primary = select_primary(screening, 10, 20261203)
    assert sum(len(ids) for ids in primary.values()) == 10
    assert all(set(ids).issubset(set(screening[chapter])) for chapter, ids in primary.items())


def test_select_controls_respects_per_chapter_targets() -> None:
    candidates = {
        "1": [f"w.c0001.p{i:05d}" for i in range(5)],
        "2": [f"w.c0002.p{i:05d}" for i in range(2)],
    }
    selected = select_controls(candidates, {"1": 2, "2": 4}, 20261203)
    assert len([sid for sid in selected if sid.startswith("w.c0001")]) == 2
    assert len([sid for sid in selected if sid.startswith("w.c0002")]) == 2


def test_severity_mapping() -> None:
    assert judge_class("critical") == "repair"
    assert judge_class("major") == "repair"
    assert judge_class("minor") == "flagged"
    assert judge_class("cosmetic") == "accepted"
    assert max_severity([]) == "none"
    assert max_severity([{"severity": "minor"}, {"severity": "major"}]) == "major"
    assert (
        primary_category(
            [{"severity": "minor", "category": "style"}, {"severity": "major", "category": "accuracy"}]
        )
        == "accuracy"
    )


def test_aggregate_judge_localizes_issues_and_ignores_out_of_batch() -> None:
    payloads = [
        {
            "audit_id": "p1",
            "chapter_index": 1,
            "context_hash": "h",
            "segment_ids": ["w001.c0001.p00001", "w001.c0001.p00002"],
        }
    ]
    raw = [
        {
            "audit_id": "p1",
            "status": "ok",
            "parsed": {
                "issues": [
                    {"segment_id": "w001.c0001.p00001", "category": "accuracy", "severity": "major"},
                    {"segment_id": "w001.c0001.p99999", "category": "style", "severity": "minor"},
                ]
            },
        }
    ]
    verdicts = _aggregate_judge(payloads, raw)
    assert [row["segment_id"] for row in verdicts] == ["w001.c0001.p00001", "w001.c0001.p00002"]
    assert verdicts[0]["judge_class"] == "repair"
    assert verdicts[1]["judge_class"] == "accepted"
    assert verdicts[0]["out_of_batch_issues"] == 1


def test_wilson_ci_bounds() -> None:
    assert _wilson_ci(0, 0) == {"low": None, "high": None}
    interval = _wilson_ci(5, 10)
    assert interval["low"] is not None and interval["high"] is not None
    assert 0.0 <= interval["low"] < 0.5 < interval["high"] <= 1.0


@dataclass(frozen=True)
class _FakeCase:
    opaque_id: str
    value: int


def test_assign_prefixed_ids_is_deterministic_and_unique() -> None:
    cases = [_FakeCase(opaque_id="", value=index) for index in range(5)]
    first = _assign_prefixed_ids(cases, "E", 20261204)
    second = _assign_prefixed_ids(cases, "E", 20261204)
    assert [case.opaque_id for case in first] == [case.opaque_id for case in second]
    assert [case.opaque_id for case in first] == [f"E{index:03d}" for index in range(1, 6)]
    assert sorted(case.value for case in first) == list(range(5))


def test_assert_not_live_refuses_the_live_path_and_accepts_other_paths() -> None:
    with pytest.raises(AuditError):
        _assert_not_live(LIVE_DB)
    _assert_not_live(Path("/tmp/pe2-disposable.db"))
