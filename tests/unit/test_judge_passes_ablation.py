"""Deterministic tests for the judge pass-count ablation helpers (no network)."""

from __future__ import annotations

import argparse
import importlib.util
import json
import sys
from pathlib import Path
from typing import Any

import pytest


def _module() -> Any:
    path = Path(__file__).resolve().parents[2] / "scripts" / "audit" / "judge_passes_ablation.py"
    spec = importlib.util.spec_from_file_location("judge_passes_ablation", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def mod() -> Any:
    return _module()


def test_transform_messages_changes_only_pass_metadata(mod: Any) -> None:
    base = [
        {"role": "system", "content": "SYSTEM"},
        {"role": "user", "content": "SOURCE STORY SEED0 (passe 1/1) tail"},
    ]
    seeds = ("SEED0", "SEED1", "SEED2")
    out = mod.transform_messages(base, pass_index=2, passes=3, seeds=seeds)
    assert out[0] == {"role": "system", "content": "SYSTEM"}
    assert "SEED2" in out[1]["content"]
    assert "SEED0" not in out[1]["content"]
    assert "(passe 3/3)" in out[1]["content"]
    assert "SOURCE STORY" in out[1]["content"]
    assert base[1]["content"] == "SOURCE STORY SEED0 (passe 1/1) tail"


def test_transform_messages_rejects_missing_marker(mod: Any) -> None:
    with pytest.raises(mod.AblationError):
        mod.transform_messages(
            [{"role": "user", "content": "SEED0 only"}],
            pass_index=0,
            passes=1,
            seeds=("SEED0",),
        )


def test_fleiss_kappa_perfect_and_none(mod: Any) -> None:
    perfect = [["accepted"] * 3 for _ in range(3)] + [["repair"] * 3 for _ in range(3)]
    assert mod.fleiss_kappa(perfect) == pytest.approx(1.0)
    assert mod.fleiss_kappa([["accepted"] for _ in range(5)]) is None
    mixed = [
        ["accepted", "accepted", "repair"],
        ["repair", "repair", "accepted"],
    ]
    value = mod.fleiss_kappa(mixed)
    assert value is not None
    assert -1.0 <= value <= 1.0


def test_jaccard(mod: Any) -> None:
    assert mod._jaccard(set(), set()) == 1.0
    assert mod._jaccard({"a"}, {"a"}) == 1.0
    assert mod._jaccard({"a", "b"}, {"b", "c"}) == pytest.approx(1.0 / 3.0)


def test_projection_bounds(mod: Any) -> None:
    payloads = [
        {"passes": 1, "expected_input_tokens": 10_000},
        {"passes": 3, "expected_input_tokens": 10_000},
        {"passes": 3, "expected_input_tokens": 10_000},
        {"passes": 3, "expected_input_tokens": 10_000},
        {"passes": 10, "expected_input_tokens": 10_000},
    ]
    projection = mod.project_payloads(payloads)
    assert projection["by_arm"]["1"]["calls"] == 1
    assert projection["by_arm"]["3"]["calls"] == 3
    assert projection["by_arm"]["10"]["calls"] == 1
    assert projection["worst_case_cost_usd"] >= projection["projected_cost_usd"]
    assert projection["projected_cost_1_5x_usd"] == pytest.approx(
        1.5 * projection["projected_cost_usd"]
    )


def _parsed(issues: list[dict[str, Any]], confidence: float = 0.9) -> dict[str, Any]:
    return {"issues": issues, "confidence": confidence, "notes": None}


def _raw(
    audit_id: str,
    payload: dict[str, Any],
    parsed: dict[str, Any],
) -> dict[str, Any]:
    return {
        "audit_id": audit_id,
        "base_audit_id": payload["base_audit_id"],
        "arm": payload["passes"],
        "pass_index": payload["pass_index"],
        "passes": payload["passes"],
        "segment_ids": payload["segment_ids"],
        "audit_to_production": payload.get("audit_to_production") or {},
        "status": "ok",
        "parsed": parsed,
    }


def _payload(
    base_id: str,
    pass_index: int,
    passes: int,
    segment_ids: list[str],
    mapping: dict[str, str] | None = None,
) -> dict[str, Any]:
    return {
        "audit_id": f"{base_id}.p{pass_index + 1}of{passes}",
        "base_audit_id": base_id,
        "pass_index": pass_index,
        "passes": passes,
        "segment_ids": segment_ids,
        "audit_to_production": mapping or {},
    }


def test_records_use_production_majority_and_floor(mod: Any) -> None:
    sample = {
        "S1": {
            "segment_id": "S1",
            "proxy_full": "repair",
            "proxy_major": "repair",
            "judge_checks": [],
        },
        "S2": {
            "segment_id": "S2",
            "proxy_full": "accepted",
            "proxy_major": "accepted",
            "judge_checks": [],
        },
    }
    batch = [_payload("B1", index, 3, ["S1", "S2"]) for index in range(3)]
    issue = {
        "segment_id": "S1",
        "category": "accuracy",
        "severity": "major",
        "description": "d",
        "quote": None,
    }
    raws = [
        _raw(batch[0]["audit_id"], batch[0], _parsed([issue])),
        _raw(batch[1]["audit_id"], batch[1], _parsed([issue])),
        _raw(batch[2]["audit_id"], batch[2], _parsed([])),
    ]
    records, coverage = mod._records_for_arm(raws, batch, sample)
    assert coverage["complete_batches"] == 1
    assert coverage["batch_verdicts_semantic"] == {"repair": 1}
    assert coverage["batch_verdicts_operational"] == {"repair": 1}
    assert records["S1"]["judge_major_semantic"] == "repair"
    assert records["S1"]["judge_e6_semantic"] == "repair"
    assert records["S2"]["judge_major_semantic"] == "accepted"
    assert records["S2"]["judge_e6_semantic"] == "accepted"


def test_records_map_opaque_ids_to_production(mod: Any) -> None:
    sample = {
        "S1": {
            "segment_id": "S1",
            "proxy_full": "repair",
            "proxy_major": "repair",
            "judge_checks": [],
        },
    }
    payload = _payload("B1", 0, 1, ["S1"], mapping={"A": "S1"})
    issue = {
        "segment_id": "A",
        "category": "accuracy",
        "severity": "major",
        "description": "d",
        "quote": None,
    }
    raw = _raw(payload["audit_id"], payload, _parsed([issue]))
    records, coverage = mod._records_for_arm([raw], [payload], sample)
    assert coverage["complete_batches"] == 1
    assert records["S1"]["judge_major_semantic"] == "repair"
    assert records["S1"]["judge_e6_semantic"] == "repair"


def test_interpass_agreement_and_duplicates(mod: Any) -> None:
    sample = {
        "S1": {
            "segment_id": "S1",
            "proxy_full": "repair",
            "proxy_major": "repair",
            "judge_checks": [],
        },
    }
    batch = [_payload("B1", index, 3, ["S1"]) for index in range(3)]
    issue = {
        "segment_id": "S1",
        "category": "accuracy",
        "severity": "major",
        "description": "d",
        "quote": None,
    }
    raws = [
        _raw(batch[0]["audit_id"], batch[0], _parsed([issue])),
        _raw(batch[1]["audit_id"], batch[1], _parsed([issue])),
        _raw(batch[2]["audit_id"], batch[2], _parsed([])),
    ]
    result = mod._interpass(raws, batch, sample)
    assert result["n_segments"] == 1
    assert result["unanimous_rate"] == 0.0
    assert result["pairwise_agreement"] == pytest.approx(1.0 / 3.0)
    assert result["jaccard_mean"] == pytest.approx(1.0 / 3.0)
    assert result["duplicate_rate"] == pytest.approx(0.5)
    assert result["unique_issue_keys"] == 1
    assert result["issue_occurrences"] == 2


def test_paired_delta_ci_perfect_agreement(mod: Any) -> None:
    records_by_arm = {
        1: {
            "S1": {"proxy_full": "repair", "judge_e6_semantic": "repair"},
            "S2": {"proxy_full": "accepted", "judge_e6_semantic": "accepted"},
        },
        10: {
            "S1": {"proxy_full": "repair", "judge_e6_semantic": "repair"},
            "S2": {"proxy_full": "accepted", "judge_e6_semantic": "accepted"},
        },
    }
    result = mod._paired_delta_ci(
        records_by_arm,
        1,
        10,
        "proxy_full",
        "judge_e6_semantic",
        classes=mod.CLASSES,
        seed=7,
        iterations=50,
    )
    assert result["n"] == 2
    assert result["delta"] == pytest.approx(0.0)
    assert result["ci"]["low"] == pytest.approx(0.0)
    assert result["ci"]["high"] == pytest.approx(0.0)


def test_cost_latency_counts_finish_reason_truncation(mod: Any) -> None:
    rows = [
        {
            "status": "ok",
            "latency_ms": 10,
            "input_tokens": 100,
            "output_tokens": 50,
            "finish_reason": "stop",
        },
        {
            "status": "ok",
            "latency_ms": 30,
            "input_tokens": 100,
            "output_tokens": 10,
            "finish_reason": "length",
        },
        {
            "status": "error",
            "latency_ms": 20,
            "input_tokens": 0,
            "output_tokens": 0,
            "error": "x",
        },
    ]
    result = mod._cost_latency(rows)
    assert result["calls"] == 3
    assert result["ok"] == 2
    assert result["errors"] == 1
    assert result["truncations"] == 1
    assert result["latency_ms_total"] == 60
    assert result["latency_ms_p50"] == 20


def test_prepare_rejects_bad_shape(mod: Any, tmp_path: Path) -> None:
    sample_rows = [
        {
            "segment_id": "S1",
            "proxy_full": "repair",
            "proxy_major": "repair",
            "judge_checks": [],
            "decision_type": "dialogue",
        }
    ]
    payload = {
        "audit_id": "B1",
        "segment_ids": ["S1"],
        "audit_to_production": {"A": "S1"},
        "messages": [{"role": "user", "content": "SEED0 (passe 1/1)"}],
        "expected_input_tokens": 10,
    }
    sample_path = tmp_path / "sample.jsonl"
    payloads_path = tmp_path / "payloads.jsonl"
    protocol_path = tmp_path / "protocol.md"
    sample_path.write_text("\n".join(json.dumps(row) for row in sample_rows) + "\n", encoding="utf-8")
    payloads_path.write_text(json.dumps(payload) + "\n", encoding="utf-8")
    protocol_path.write_text("protocol\n", encoding="utf-8")
    args = argparse.Namespace(
        out=str(tmp_path / "out"),
        sample=str(sample_path),
        payloads=str(payloads_path),
        windows=None,
        protocol=str(protocol_path),
        cap_usd=25.0,
        seed=mod.SEED,
    )
    with pytest.raises(mod.AblationError):
        mod.prepare(args)


def test_prepare_preserves_sample_bytes(mod: Any, tmp_path: Path) -> None:
    sample_rows = [
        {
            "segment_id": f"S{index}",
            "proxy_full": "repair" if index == 0 else "accepted",
            "proxy_major": "repair" if index == 0 else "accepted",
            "judge_checks": [],
            "decision_type": "dialogue",
            "work_id": "W1",
            "chapter_index": 1,
            "split": "dev",
            "segment_type": "narration",
        }
        for index in range(60)
    ]
    base_seed = mod.judge_seeds()[0]
    payloads = [
        {
            "audit_id": f"B{index}",
            "segment_ids": [f"S{index * 3 + offset}" for offset in range(3)],
            "audit_to_production": {
                f"A{index * 3 + offset}": f"S{index * 3 + offset}" for offset in range(3)
            },
            "messages": [
                {"role": "system", "content": "SYSTEM"},
                {"role": "user", "content": f"{base_seed} (passe 1/1)"},
            ],
            "expected_input_tokens": 10,
            "work_id": "W1",
            "chapter_index": 1,
            "context_hash": "ctx",
            "prompt_sha256": "x",
            "prompt_fingerprint": "y",
            "bible_version": 88,
        }
        for index in range(20)
    ]
    sample_text = "\n".join(json.dumps(row) for row in sample_rows) + "\n"
    sample_path = tmp_path / "sample.jsonl"
    payloads_path = tmp_path / "payloads.jsonl"
    protocol_path = tmp_path / "protocol.md"
    sample_path.write_text(sample_text, encoding="utf-8")
    payloads_path.write_text(
        "\n".join(json.dumps(row) for row in payloads) + "\n", encoding="utf-8"
    )
    protocol_path.write_text("protocol\n", encoding="utf-8")
    out = tmp_path / "out"
    args = argparse.Namespace(
        out=str(out),
        sample=str(sample_path),
        payloads=str(payloads_path),
        windows=None,
        protocol=str(protocol_path),
        cap_usd=25.0,
        seed=mod.SEED,
    )
    manifest = mod.prepare(args)
    assert (out / "sample.jsonl").read_text(encoding="utf-8") == sample_text
    assert manifest["files"]["sample_sha256"] == manifest["inputs"]["sample_sha256"]
    assert manifest["protocol"]["calls"] == 280
    assert manifest["protocol"]["worst_case_cost_usd"] <= 25.0


def test_transform_messages_rejects_duplicate_marker(mod: Any) -> None:
    with pytest.raises(mod.AblationError):
        mod.transform_messages(
            [{"role": "user", "content": "SEED0 (passe 1/1) (passe 1/1)"}],
            pass_index=1,
            passes=3,
            seeds=("SEED0", "SEED1", "SEED2"),
        )


def test_seeds_match_production(mod: Any) -> None:
    from factory.qa.judge import _JUDGE_SEEDS

    assert mod.judge_seeds() == tuple(_JUDGE_SEEDS)
