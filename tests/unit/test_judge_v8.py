"""Offline tests for the experimental judge v8 harness (no network, no LLM)."""

from __future__ import annotations

import asyncio
import json
import math
import os
import shutil
import sqlite3
from pathlib import Path

import pytest

from scripts.audit import judge_v8 as jv8

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "judge_v8"
SEEDS = ("SEED0", "SEED1", "SEED2")


def _spec(tmp_path: Path, *, tamper: str | None = None) -> Path:
    names = [
        "cases_panel_scored.csv",
        "cases_challenge_scored.csv",
        "metrics.json",
        "labels.jsonl",
        "judge_raw.jsonl",
        "manifest.json",
        "prompt_v7.md",
        "payloads_panel.jsonl",
        "payloads_challenge.jsonl",
        "judge_payloads.jsonl",
    ]
    hashes = {name: jv8.sha256_file(FIXTURES / name) for name in names}
    if tamper:
        hashes[tamper] = "0" * 64
    spec = {
        "hashes": hashes,
        "protocol_sha256": jv8.sha256_file_normalized(FIXTURES / "protocol.md"),
        "counts": {"panel_dev": 3, "test": 4, "challenge": 4, "enriched": 5},
        "batches": {"panel": 7, "challenge": 4, "enriched": 5},
        "calls": 48,
    }
    path = tmp_path / "spec.json"
    path.write_text(json.dumps(spec), encoding="utf-8")
    return path


def _prepare(tmp_path: Path) -> tuple[Path, dict, dict]:
    spec = _spec(tmp_path)
    out = tmp_path / "out"
    manifest = jv8.prepare(
        v7_dir=FIXTURES,
        enriched_dir=FIXTURES,
        out_dir=out,
        protocol_path=FIXTURES / "protocol.md",
        spec_path=spec,
        seeds=SEEDS,
    )
    return out, manifest, spec


def _datasets(spec: Path) -> jv8.Datasets:
    data = json.loads(spec.read_text(encoding="utf-8"))
    return jv8.load_datasets(FIXTURES, FIXTURES, data["hashes"], False)


def _write_raw(out: Path, payloads: list[dict], datasets: jv8.Datasets) -> Path:
    rows = []
    for payload in payloads:
        for prompt_id in payload["prompt_segment_ids"]:
            production_id = payload["id_map"][prompt_id]
            case = datasets.by_segment[production_id]
            probability = 0.9 if case.accepted else 0.1
            issues = []
            if case.opus_class == "repair":
                issues = [
                    {
                        "segment_id": prompt_id,
                        "category": "accuracy",
                        "severity": "major",
                        "description": "synthetic defect",
                        "quote": "synthetic quote",
                    }
                ]
            elif case.opus_class == "flagged":
                issues = [
                    {
                        "segment_id": prompt_id,
                        "category": "style",
                        "severity": "minor",
                        "description": "synthetic defect",
                        "quote": "synthetic quote",
                    }
                ]
            parsed = {
                "issues": issues,
                "confidence": 0.8,
                "segment_acceptance": [
                    {"segment_id": prompt_id, "accept_probability": probability}
                ],
                "notes": "",
            }
            rows.append(
                {
                    "audit_id": payload["audit_id"],
                    "base_id": payload["base_id"],
                    "set_name": payload["set_name"],
                    "pass_index": payload["pass_index"],
                    "status": "ok",
                    "parsed": parsed,
                    "prompt_sha256": payload["prompt_sha256"],
                    "cost_usd": 0.0,
                }
            )
    path = out / "raw.jsonl"
    jv8.write_jsonl(path, rows)
    return path


def _analysis(
    name: str,
    *,
    kappa: float | None,
    ece: float | None,
    bss: float | None,
    low: float | None,
    coverage: float = 1.0,
    exclusion: float = 0.0,
) -> jv8.SetAnalysis:
    return jv8.SetAnalysis(
        name=name,
        n=10,
        n_3of3=10,
        n_1plus=10,
        n_0of3=0,
        coverage=coverage,
        exclusion=exclusion,
        kappa=kappa,
        ece=ece,
        bss=bss,
        brier=None,
        auc=None,
        p_ref=0.5,
        reliability=[],
        ci={"bss": {"low": low, "high": 0.1}},
    )


def _record(
    segment_id: str,
    *,
    accepted: bool,
    probabilities: list[float],
    issues: list[dict] | None = None,
    base_id: str = "batch",
) -> jv8.SegmentRecord:
    case = jv8.LabeledCase(
        segment_id=segment_id,
        set_name="test",
        opus_class="accepted" if accepted else "repair",
        opus_major="accepted" if accepted else "repair",
        opus_severity="none" if accepted else "major",
        opus_category="none" if accepted else "accuracy",
    )
    return jv8.SegmentRecord(
        segment_id=segment_id,
        set_name="test",
        case=case,
        base_id=base_id,
        probabilities=list(probabilities),
        confidences=[0.8, 0.8, 0.8],
        issues_by_pass=issues or [[], [], []],
    )


# ---------------------------------------------------------------------------
# Metric tests
# ---------------------------------------------------------------------------
def test_bin_boundaries() -> None:
    assert [jv8.bin_index(value) for value in (0.0, 0.099, 0.1, 0.9, 1.0)] == [0, 0, 1, 9, 9]
    assert jv8.bin_index(0.3) == 3


def test_perfect_calibration_constant_map_and_overconfidence() -> None:
    perfect_p = [0.0, 1.0, 0.0, 1.0]
    labels = [False, True, False, True]
    assert jv8.ece_acceptance(perfect_p, labels) == 0.0
    assert jv8.bss_score(perfect_p, labels) == pytest.approx(1.0)

    constant = [0.5, 0.5, 0.5, 0.5]
    assert jv8.bss_score(constant, labels) == pytest.approx(0.0)
    assert jv8.ece_acceptance(constant, labels) == pytest.approx(0.0)

    overconfident = [1.0, 1.0, 1.0, 1.0]
    assert jv8.bss_score(overconfident, labels) == pytest.approx(-1.0)
    assert jv8.ece_acceptance(overconfident, labels) == pytest.approx(0.5)


def test_bss_recomputes_p_ref_and_handles_degenerate_labels() -> None:
    labels = [False, True, False, True]
    probabilities = [0.5, 0.5, 0.5, 0.5]
    assert jv8.bss_score(probabilities, labels) == pytest.approx(0.0)
    assert jv8.bss_score(probabilities, labels, p_ref=0.9) != pytest.approx(0.0)
    assert jv8.bss_score(probabilities, [True, True, True, True]) is None


def test_kappa() -> None:
    labels = ["accepted", "repair"]
    assert jv8.cohen_kappa(["accepted", "repair"], ["accepted", "repair"], labels) == pytest.approx(1.0)
    assert jv8.cohen_kappa(["accepted", "repair"], ["repair", "accepted"], labels) < 0
    assert jv8.cohen_kappa(["accepted", "accepted"], ["accepted", "accepted"], labels) is None
    gold = ["accepted", "accepted", "repair"]
    pred = ["accepted", "accepted", "accepted"]
    assert jv8.cohen_kappa(gold, pred, labels) == pytest.approx(0.0)


def test_auc_ties_and_direction() -> None:
    assert jv8.roc_auc([0.1, 0.2, 0.8, 0.9], [False, False, True, True]) == pytest.approx(1.0)
    assert jv8.roc_auc([0.9, 0.8, 0.2, 0.1], [False, False, True, True]) == pytest.approx(0.0)
    assert jv8.roc_auc([0.5, 0.5], [False, True]) == pytest.approx(0.5)
    assert jv8.roc_auc([0.5, 0.5], [True, True]) is None


def test_gate_truth_table() -> None:
    good = _analysis("test", kappa=0.30, ece=0.10, bss=0.01, low=0.001)
    assert jv8.gate_for_set(good)["pass"]
    assert not jv8.gate_for_set(_analysis("test", kappa=0.29, ece=0.10, bss=0.01, low=0.001))["pass"]
    assert not jv8.gate_for_set(_analysis("test", kappa=0.30, ece=0.1001, bss=0.01, low=0.001))["pass"]
    assert not jv8.gate_for_set(_analysis("test", kappa=0.30, ece=0.10, bss=0.0, low=0.001))["pass"]
    assert not jv8.gate_for_set(_analysis("test", kappa=0.30, ece=0.10, bss=0.01, low=0.0))["pass"]
    assert jv8.gate_for_set(_analysis("challenge", kappa=0.30, ece=0.10, bss=0.01, low=0.0))["pass"]
    assert not jv8.gate_for_set(_analysis("test", kappa=None, ece=0.10, bss=0.01, low=0.001))["pass"]


def test_classification_truth_table() -> None:
    success = jv8.classify_result(
        _analysis("test", kappa=0.4, ece=0.05, bss=0.1, low=0.01),
        _analysis("challenge", kappa=0.4, ece=0.05, bss=0.1, low=0.01),
    )
    assert success["verdict"] == "succes"
    coverage = jv8.classify_result(
        _analysis("test", kappa=0.4, ece=0.05, bss=0.1, low=0.01, coverage=0.94),
        _analysis("challenge", kappa=0.4, ece=0.05, bss=0.1, low=0.01),
    )
    assert coverage["verdict"] == "inconclusif_couverture"
    invalid = jv8.classify_result(
        _analysis("test", kappa=0.4, ece=0.05, bss=0.1, low=0.01, exclusion=0.06),
        _analysis("challenge", kappa=0.4, ece=0.05, bss=0.1, low=0.01),
    )
    assert invalid["verdict"] == "run_invalide"
    inconclusive = jv8.classify_result(
        _analysis("test", kappa=0.4, ece=0.15, bss=0.1, low=0.05),
        _analysis("challenge", kappa=0.4, ece=0.12, bss=0.1, low=0.05),
    )
    assert inconclusive["verdict"] == "inconclusif_calibration"
    negative = jv8.classify_result(
        _analysis("test", kappa=0.1, ece=0.05, bss=0.1, low=0.01),
        _analysis("challenge", kappa=0.4, ece=0.05, bss=0.1, low=0.01),
    )
    assert negative["verdict"] == "negatif_clair"


def test_bootstrap_determinism() -> None:
    records = [
        _record(f"s{i}", accepted=i % 2 == 0, probabilities=[0.9 if i % 2 == 0 else 0.1] * 3)
        for i in range(20)
    ]
    first = jv8.bootstrap_metrics(records, 42, 50)
    second = jv8.bootstrap_metrics(records, 42, 50)
    assert first == second
    other = jv8.bootstrap_metrics(records, 43, 50)
    assert other != first


def test_v8_b_unanimity() -> None:
    records = [
        _record("a", accepted=True, probabilities=[0.9, 0.8, 0.7]),
        _record("b", accepted=False, probabilities=[0.2, 0.3, 0.1]),
        _record("c", accepted=True, probabilities=[0.9, 0.2, 0.8]),
    ]
    block = jv8.v8_b(records)
    assert block["n_primary"] == 3
    assert block["n_retained"] == 2
    assert block["coverage"] == pytest.approx(2 / 3)


def test_cost_guard_stops_at_80_percent_and_refuses_at_cap() -> None:
    guard = jv8.CostGuard(cap_usd=25.0)
    assert guard.try_reserve(0.1)
    guard.settle(0.1, 20.0)
    assert guard.spent_usd == pytest.approx(20.0)
    assert guard.blocked
    assert guard.blocked_reason == "budget_80_percent"
    assert not guard.try_reserve(0.01)

    cap_guard = jv8.CostGuard(cap_usd=25.0, stop_fraction=1.0)
    assert cap_guard.try_reserve(0.1)
    cap_guard.settle(0.1, 25.0)
    assert cap_guard.blocked_reason == "budget_cap"
    assert not cap_guard.try_reserve(0.01)

    overrun = jv8.CostGuard(cap_usd=25.0, stop_fraction=1.0)
    overrun.spent_usd = 24.9
    assert not overrun.try_reserve(0.2)
    assert overrun.blocked_reason == "budget_cap"


def test_cost_guard_enforces_v81_cap_not_v8_default() -> None:
    guard = jv8.CostGuard(cap_usd=5.0, stop_fraction=0.80)
    assert guard.stop_at_usd == pytest.approx(4.0)
    guard.spent_usd = 3.99
    assert guard.try_reserve(0.02)
    guard.settle(0.02, 0.02)
    assert guard.spent_usd == pytest.approx(4.01)
    assert guard.blocked_reason == "budget_80_percent"
    assert not guard.try_reserve(0.01)

    hard = jv8.CostGuard(cap_usd=5.0, stop_fraction=1.0)
    hard.spent_usd = 4.99
    assert not hard.try_reserve(0.02)
    assert hard.blocked_reason == "budget_cap"


class _RetryCost:
    def __init__(self, *, first_cost: float = 1.0, second_cost: float = 1.0):
        self.first_cost = first_cost
        self.second_cost = second_cost
        self.calls = 0

    async def call(self, payload: dict) -> jv8.CallResult:
        self.calls += 1
        if self.calls == 1:
            return jv8.CallResult(
                status="error",
                error="invalid JSON",
                invalid_output=True,
                cost_usd=self.first_cost,
            )
        ids = payload["prompt_segment_ids"]
        return jv8.CallResult(
            status="ok",
            parsed={
                "issues": [],
                "confidence": 0.8,
                "segment_acceptance": [
                    {"segment_id": segment_id, "accept_probability": 0.5} for segment_id in ids
                ],
            },
            cost_usd=self.second_cost,
        )


def test_cost_guard_counts_every_retry_attempt() -> None:
    client = _RetryCost()
    guard = jv8.CostGuard(cap_usd=5.0, stop_fraction=1.0)
    summary = asyncio.run(
        jv8.execute_payloads([_one_payload()], client, guard, concurrency=1)
    )
    assert client.calls == 2
    assert summary["spent_usd"] == pytest.approx(2.0)
    assert summary["rows"][0]["attempts"] == 2
    assert guard.spent_usd == pytest.approx(2.0)


def test_cost_guard_refuses_retry_at_hard_cap() -> None:
    client = _RetryCost()
    guard = jv8.CostGuard(cap_usd=1.0, stop_fraction=1.0)
    summary = asyncio.run(
        jv8.execute_payloads([_one_payload()], client, guard, concurrency=1)
    )
    assert client.calls == 1
    assert summary["spent_usd"] == pytest.approx(1.0)
    assert guard.blocked_reason == "budget_cap"


class _FallbackCost:
    async def call(self, payload: dict) -> jv8.CallResult:
        ids = payload["prompt_segment_ids"]
        return jv8.CallResult(
            status="ok",
            parsed={
                "issues": [],
                "confidence": 0.8,
                "segment_acceptance": [
                    {"segment_id": segment_id, "accept_probability": 0.5} for segment_id in ids
                ],
            },
            cost_usd=2.0,
            model="fallback/model",
        )


def test_cost_guard_counts_fallback_model_cost() -> None:
    guard = jv8.CostGuard(cap_usd=5.0, stop_fraction=1.0)
    summary = asyncio.run(
        jv8.execute_payloads([_one_payload()], _FallbackCost(), guard, concurrency=1)
    )
    assert summary["spent_usd"] == pytest.approx(2.0)
    assert summary["rows"][0]["model"] == "fallback/model"
    assert guard.spent_usd == pytest.approx(2.0)


def test_response_model_and_fallback_pricing(monkeypatch: pytest.MonkeyPatch) -> None:
    assert jv8.response_model({"model": "fallback/x"}, jv8.MODEL) == "fallback/x"
    assert jv8.response_model({}, jv8.MODEL) == jv8.MODEL
    monkeypatch.setattr(
        jv8,
        "_sdk_model_cost",
        lambda model, input_tokens, output_tokens, cached_tokens: (
            3.0 if model == "fallback/x" else 0.0
        ),
    )
    assert jv8.resolve_cost(
        {},
        model="fallback/x",
        input_tokens=1,
        output_tokens=1,
        cached_tokens=0,
    ) == pytest.approx(3.0)


def test_card_cost_does_not_double_count_cached_tokens() -> None:
    card = {
        "input_cost_per_token": 1e-6,
        "output_cost_per_token": 2e-6,
        "cache_read_input_token_cost": 5e-7,
    }
    assert jv8._card_cost(card, 1000, 100, 400) == pytest.approx(
        600 * 1e-6 + 100 * 2e-6 + 400 * 5e-7
    )
    assert jv8._card_cost(card, 100, 0, 200) == pytest.approx(100 * 5e-7)


def test_usage_tokens_rejects_null_usage_and_reads_cached() -> None:
    with pytest.raises(jv8.CostUnavailable):
        jv8.usage_tokens(None)
    with pytest.raises(jv8.CostUnavailable):
        jv8.usage_tokens({})
    assert jv8.usage_tokens(
        {
            "prompt_tokens": 10,
            "completion_tokens": 2,
            "prompt_tokens_details": {"cached_tokens": 4},
        }
    ) == (10, 2, 4)
    assert jv8.usage_tokens({"input_tokens": 3, "output_tokens": 1}) == (3, 1, 0)


def test_cost_guard_rejects_invalid_stop_fraction() -> None:
    with pytest.raises(ValueError):
        jv8.CostGuard(cap_usd=5.0, stop_fraction=0.0)
    with pytest.raises(ValueError):
        jv8.CostGuard(cap_usd=5.0, stop_fraction=1.1)


def test_default_budget_is_v81_cap() -> None:
    budget = jv8.resolve_budget(
        protocol_path=None,
        judge_cap_usd=None,
        stop_fraction=None,
    )
    assert budget.judge_cap_usd == 5.0
    assert budget.stop_fraction == pytest.approx(0.8)
    assert budget.stop_at_usd == pytest.approx(4.0)
    assert budget.source == "default"


def test_protocol_budget_is_parsed_from_v81_and_v8(tmp_path: Path) -> None:
    v81 = tmp_path / "v81.md"
    v81.write_text(
        "- Plafond dur : **5 USD**. Arrêt à **80 % = 4 USD** ; au-delà, arrêt.\n",
        encoding="utf-8",
    )
    budget = jv8.parse_protocol_budget(v81)
    assert budget is not None
    assert budget.judge_cap_usd == 5.0
    assert budget.stop_fraction == pytest.approx(0.8)
    assert budget.stop_at_usd == pytest.approx(4.0)
    assert budget.source == "protocol"

    v8 = tmp_path / "v8.md"
    v8.write_text(
        "- Plafond de la phase juge : **25 USD**. Plafond du second annotateur :\n"
        "  **5 USD**. Plafond dur total : **30 USD**.\n",
        encoding="utf-8",
    )
    budget = jv8.parse_protocol_budget(v8)
    assert budget is not None
    assert budget.judge_cap_usd == 25.0
    assert budget.stop_fraction == pytest.approx(0.8)

    both = tmp_path / "both.md"
    both.write_text(
        "- Plafond de la phase juge : **25 USD**.\n"
        "- Plafond dur : **5 USD**. Arret a **80 % = 4 USD**.\n",
        encoding="utf-8",
    )
    budget = jv8.parse_protocol_budget(both)
    assert budget is not None
    assert budget.judge_cap_usd == 5.0
    assert budget.stop_at_usd == pytest.approx(4.0)

    judge_total = tmp_path / "judge_total.md"
    judge_total.write_text(
        "- Plafond de la phase juge (total) : **7 USD**.\n",
        encoding="utf-8",
    )
    budget = jv8.parse_protocol_budget(judge_total)
    assert budget is not None
    assert budget.judge_cap_usd == 7.0


def test_protocol_budget_parses_english_translation(tmp_path: Path) -> None:
    v81 = tmp_path / "v81.md"
    v81.write_text(
        "- Hard cap: **5 USD**. Stop at **80 % = 4 USD**; beyond, stop.\n",
        encoding="utf-8",
    )
    budget = jv8.parse_protocol_budget(v81)
    assert budget is not None
    assert budget.judge_cap_usd == 5.0
    assert budget.stop_fraction == pytest.approx(0.8)
    assert budget.stop_at_usd == pytest.approx(4.0)
    assert budget.source == "protocol"

    v8 = tmp_path / "v8.md"
    v8.write_text(
        "- Judge phase cap: **25 USD**. Second annotator cap:\n"
        "  **5 USD**. Total hard cap: **30 USD**.\n",
        encoding="utf-8",
    )
    budget = jv8.parse_protocol_budget(v8)
    assert budget is not None
    assert budget.judge_cap_usd == 25.0
    assert budget.stop_fraction == pytest.approx(0.8)


def test_protocol_budget_rejects_ambiguous_or_inconsistent_entries(tmp_path: Path) -> None:
    ambiguous = tmp_path / "ambiguous.md"
    ambiguous.write_text(
        "- Plafond de la phase juge : **25 USD**.\n"
        "- Plafond de la phase juge : **5 USD**.\n",
        encoding="utf-8",
    )
    with pytest.raises(jv8.JudgeV8Error, match="ambiguous protocol judge caps"):
        jv8.parse_protocol_budget(ambiguous)

    inconsistent = tmp_path / "inconsistent.md"
    inconsistent.write_text(
        "- Plafond dur : **5 USD**. Arret a **80 % = 3 USD**.\n",
        encoding="utf-8",
    )
    with pytest.raises(jv8.JudgeV8Error, match="stop amount"):
        jv8.parse_protocol_budget(inconsistent)

    missing = tmp_path / "missing.md"
    missing.write_text("# No budget here\n", encoding="utf-8")
    assert jv8.parse_protocol_budget(missing) is None


def test_run_budget_never_loosens_protocol_cap(tmp_path: Path) -> None:
    protocol = tmp_path / "v81.md"
    protocol.write_text(
        "- Plafond dur : **5 USD**. Arret a **80 % = 4 USD** ; au-dela, arret.\n",
        encoding="utf-8",
    )
    manifest = {"budget": {"judge_cap_usd": 25.0, "stop_fraction": 0.8}}
    budget = jv8.resolve_run_budget(
        manifest,
        protocol_path=protocol,
        judge_cap_usd=None,
        stop_fraction=None,
    )
    assert budget.judge_cap_usd == 5.0
    assert budget.stop_at_usd == pytest.approx(4.0)
    assert budget.source == "protocol"
    with pytest.raises(jv8.JudgeV8Error, match="protocol cap"):
        jv8.resolve_run_budget(
            manifest,
            protocol_path=protocol,
            judge_cap_usd=25.0,
            stop_fraction=None,
        )
    with pytest.raises(jv8.JudgeV8Error, match="stop fraction"):
        jv8.resolve_run_budget(
            manifest,
            protocol_path=protocol,
            judge_cap_usd=None,
            stop_fraction=1.0,
        )


def test_repair_run_budget_reads_repair_budget(tmp_path: Path) -> None:
    protocol = tmp_path / "v81.md"
    protocol.write_text(
        "- Plafond dur : **5 USD**. Arret a **80 % = 4 USD** ; au-dela, arret.\n",
        encoding="utf-8",
    )
    repair_dir = tmp_path / "repair"
    run_dir = repair_dir / "run"
    run_dir.mkdir(parents=True)
    (repair_dir / "repair_manifest.json").write_text(
        json.dumps({"budget": {"judge_cap_usd": 5.0, "stop_fraction": 0.8}}),
        encoding="utf-8",
    )
    budget = jv8.repair_budget(run_dir)
    assert budget is not None
    assert budget.judge_cap_usd == 5.0
    assert budget.stop_at_usd == pytest.approx(4.0)
    assert jv8.repair_budget(tmp_path / "missing") is None

    legacy_dir = tmp_path / "legacy"
    legacy_run = legacy_dir / "run"
    legacy_run.mkdir(parents=True)
    (legacy_dir / "repair_manifest.json").write_text(
        json.dumps({"repair_protocol_path": str(protocol)}),
        encoding="utf-8",
    )
    legacy = jv8.repair_budget(legacy_run)
    assert legacy is not None
    assert legacy.judge_cap_usd == 5.0

    manifest = {"budget": {"judge_cap_usd": 25.0, "stop_fraction": 0.8}}
    run_budget = jv8.resolve_run_budget(
        manifest,
        protocol_path=None,
        judge_cap_usd=None,
        stop_fraction=None,
        extra_budget=budget,
    )
    assert run_budget.judge_cap_usd == 5.0
    assert run_budget.stop_at_usd == pytest.approx(4.0)
    assert run_budget.source == "repair"
    with pytest.raises(jv8.JudgeV8Error, match="repair cap"):
        jv8.resolve_run_budget(
            manifest,
            protocol_path=None,
            judge_cap_usd=25.0,
            stop_fraction=None,
            extra_budget=budget,
        )


def test_prepare_freezes_protocol_budget(tmp_path: Path) -> None:
    spec = _spec(tmp_path)
    protocol = tmp_path / "v81.md"
    protocol.write_text(
        "- Plafond dur : **5 USD**. Arret a **80 % = 4 USD** ; au-dela, arret.\n",
        encoding="utf-8",
    )
    out = tmp_path / "out-v81"
    manifest = jv8.prepare(
        v7_dir=FIXTURES,
        enriched_dir=FIXTURES,
        out_dir=out,
        protocol_path=protocol,
        spec_path=spec,
        seeds=SEEDS,
    )
    assert manifest["budget"]["judge_cap_usd"] == 5.0
    assert manifest["budget"]["stop_fraction"] == pytest.approx(0.8)
    assert manifest["budget"]["stop_at_usd"] == pytest.approx(4.0)
    assert manifest["budget"]["source"] == "protocol"
    with pytest.raises(jv8.JudgeV8Error, match="stop fraction"):
        jv8.resolve_budget(
            protocol_path=protocol,
            judge_cap_usd=None,
            stop_fraction=1.0,
        )


def test_second_annotator_trigger() -> None:
    near = jv8.second_annotator_trigger(
        _analysis("test", kappa=0.4, ece=0.095, bss=0.1, low=0.05),
        _analysis("challenge", kappa=0.4, ece=0.05, bss=0.1, low=0.5),
    )
    assert near["triggered"]
    far = jv8.second_annotator_trigger(
        _analysis("test", kappa=0.4, ece=0.05, bss=0.1, low=0.5),
        _analysis("challenge", kappa=0.4, ece=0.05, bss=0.1, low=0.5),
    )
    assert not far["triggered"]
    assert far["cap_usd"] == 5.0
    assert far["enabled"] is False


# ---------------------------------------------------------------------------
# Prompt / schema / parsing / splitting
# ---------------------------------------------------------------------------
def test_prompt_preserves_v7_sections() -> None:
    v7 = (FIXTURES / "prompt_v7.md").read_text(encoding="utf-8")
    v8 = jv8.render_prompt_v8(v7)
    assert v8.splitlines()[0].startswith("# Prompt v8")
    confidence = v7[v7.index("## Confiance") : v7.index("## Verdict")]
    severity = v7[v7.index("## Barème") : v7.index("## Catégorie")]
    assert confidence in v8
    assert severity in v8
    assert "## Acceptation par segment" in v8
    assert "n'est **pas** `accepted`" in v8
    assert "## Verdict" in v8


def test_prompt_requires_v7_markers() -> None:
    with pytest.raises(jv8.JudgeV8Error):
        jv8.render_prompt_v8("# Prompt v7\n\nno verdict\n")


def test_schema_requires_segment_acceptance() -> None:
    schema = jv8.build_schema()["json_schema"]["schema"]
    assert "segment_acceptance" in schema["required"]
    item = schema["properties"]["segment_acceptance"]["items"]
    assert set(item["required"]) == {"segment_id", "accept_probability"}


def test_parse_output_missing_duplicate_unknown_and_range() -> None:
    expected = ["S1", "S2"]
    missing = jv8.parse_output(
        {
            "issues": [],
            "confidence": 0.5,
            "segment_acceptance": [{"segment_id": "S1", "accept_probability": 0.5}],
        },
        expected,
    )
    assert not missing.valid
    assert missing.missing == ["S2"]
    duplicate = jv8.parse_output(
        {
            "issues": [],
            "confidence": 0.5,
            "segment_acceptance": [
                {"segment_id": "S1", "accept_probability": 0.5},
                {"segment_id": "S1", "accept_probability": 0.6},
            ],
        },
        expected,
    )
    assert not duplicate.valid
    assert duplicate.duplicates == ["S1"]
    unknown = jv8.parse_output(
        {
            "issues": [],
            "confidence": 0.5,
            "segment_acceptance": [{"segment_id": "X", "accept_probability": 0.5}],
        },
        expected,
    )
    assert not unknown.valid
    out_of_range = jv8.parse_output(
        {
            "issues": [],
            "confidence": 0.5,
            "segment_acceptance": [{"segment_id": "S1", "accept_probability": 1.5}],
        },
        expected,
    )
    assert not out_of_range.valid
    assert out_of_range.invalid_probabilities == ["S1"]


def test_split_challenge_payload() -> None:
    payload = {
        "audit_id": "b.v8p1of3",
        "prompt_segment_ids": ["C001", "C002"],
        "id_map": {"C001": "p1", "C002": "p2"},
        "messages": [
            {"role": "system", "content": "sys"},
            {
                "role": "user",
                "content": (
                    "== CASES TO EVALUATE ==\n"
                    "Évalue uniquement chaque case listée.\n\n"
                    "[C001]\nSource : un.\nTraduction candidate : deux.\n\n"
                    "[C002]\nSource : trois.\nTraduction candidate : quatre.\n\n"
                    "SEED0 (pass 1/3)\n\nOutput language : français.\n"
                ),
            },
        ],
    }
    split = jv8.split_payload(payload)
    assert split is not None
    left, right = split
    assert left["prompt_segment_ids"] == ["C001"]
    assert right["prompt_segment_ids"] == ["C002"]
    assert "[C001]" in left["messages"][1]["content"]
    assert "[C002]" not in left["messages"][1]["content"]
    assert "(pass 1/3)" in left["messages"][1]["content"]


def test_split_enriched_payload() -> None:
    payload = {
        "audit_id": "e.v8p1of3",
        "prompt_segment_ids": ["p1", "p2"],
        "id_map": {"p1": "p1", "p2": "p2"},
        "messages": [
            {"role": "system", "content": "sys"},
            {
                "role": "user",
                "content": (
                    "== SOURCE WINDOW (to translate) ==\n"
                    "[p1|narration] un.\n[p2|narration] deux.\n"
                    "\n== CANDIDATE TRANSLATION ==\n"
                    "[p1] one.\n[p2] two.\n"
                    "\nSEED0 (pass 1/3)\n\nOutput language : français.\n"
                ),
            },
        ],
    }
    split = jv8.split_payload(payload)
    assert split is not None
    left, right = split
    assert left["prompt_segment_ids"] == ["p1"]
    assert "[p1|narration]" in left["messages"][1]["content"]
    assert "[p2|narration]" not in left["messages"][1]["content"]
    assert "[p1] one." in left["messages"][1]["content"]
    assert "[p2] two." not in left["messages"][1]["content"]
    assert "(pass 1/3)" in right["messages"][1]["content"]


def test_split_enriched_payload_english_headers() -> None:
    payload = {
        "audit_id": "e.v8p1of3",
        "prompt_segment_ids": ["p1", "p2"],
        "id_map": {"p1": "p1", "p2": "p2"},
        "messages": [
            {"role": "system", "content": "sys"},
            {
                "role": "user",
                "content": (
                    "== SOURCE WINDOW (to translate) ==\n"
                    "[p1|narration] un.\n[p2|narration] deux.\n"
                    "\n== CANDIDATE TRANSLATION ==\n"
                    "[p1] one.\n[p2] two.\n"
                    "\nSEED0 (pass 1/3)\n\nOutput language: English.\n"
                ),
            },
        ],
    }
    split = jv8.split_payload(payload)
    assert split is not None
    left, right = split
    assert left["prompt_segment_ids"] == ["p1"]
    assert "[p1|narration]" in left["messages"][1]["content"]
    assert "[p2|narration]" not in left["messages"][1]["content"]
    assert "[p1] one." in left["messages"][1]["content"]
    assert "[p2] two." not in left["messages"][1]["content"]
    assert "(pass 1/3)" in right["messages"][1]["content"]


# ---------------------------------------------------------------------------
# Inputs and integration dry-run
# ---------------------------------------------------------------------------
def test_hash_mismatch_refused(tmp_path: Path) -> None:
    spec = _spec(tmp_path, tamper="labels.jsonl")
    data = json.loads(spec.read_text(encoding="utf-8"))
    with pytest.raises(jv8.JudgeV8Error, match="hash mismatch"):
        jv8.load_datasets(FIXTURES, FIXTURES, data["hashes"], False)


def test_dataset_disjointness_and_counts(tmp_path: Path) -> None:
    datasets = _datasets(_spec(tmp_path))
    assert datasets.count("panel_dev") == 3
    assert datasets.count("test") == 4
    assert datasets.count("challenge") == 4
    assert datasets.count("enriched") == 5
    ids = [case.segment_id for cases in datasets.sets.values() for case in cases]
    assert len(ids) == len(set(ids))


def test_prepare_dry_run_and_score_fixture(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        jv8, "HttpJudgeClient", lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("network"))
    )
    out, manifest, spec = _prepare(tmp_path)
    payloads = jv8.read_jsonl(out / "payloads.jsonl")
    assert len(payloads) == 48
    assert manifest["calls"] == 48
    report = jv8.run_dry(out_dir=out, payloads=payloads, manifest=manifest)
    assert report["network_calls"] == 0
    assert report["judge_cap_usd"] == 5.0
    assert report["stop_at_usd"] == pytest.approx(4.0)
    assert report["metric_self_check"]["ok"]
    assert report["schema_has_segment_acceptance"]

    datasets = _datasets(spec)
    raw_path = _write_raw(out, payloads, datasets)
    metrics = jv8.score(
        v7_dir=FIXTURES,
        enriched_dir=FIXTURES,
        out_dir=out,
        protocol_path=FIXTURES / "protocol.md",
        raw_path=raw_path,
        resamples=20,
    )
    assert metrics["sets"]["test"]["n"] == 4
    assert metrics["sets"]["challenge"]["n"] == 4
    assert metrics["sets"]["test"]["coverage_3of3"] == pytest.approx(1.0)
    assert metrics["classification"]["verdict"] == "succes"
    assert (out / "metrics.md").exists()


def test_prepare_refuses_tampered_hash(tmp_path: Path) -> None:
    spec = _spec(tmp_path, tamper="cases_panel_scored.csv")
    with pytest.raises(jv8.JudgeV8Error, match="hash mismatch"):
        jv8.prepare(
            v7_dir=FIXTURES,
            enriched_dir=FIXTURES,
            out_dir=tmp_path / "out",
            protocol_path=FIXTURES / "protocol.md",
            spec_path=spec,
            seeds=SEEDS,
        )


# ---------------------------------------------------------------------------
# Attempt 2 review additions
# ---------------------------------------------------------------------------
def test_partial_coverage_never_computes_range_or_median() -> None:
    partial = _record("p", accepted=True, probabilities=[0.8, 0.2, None])
    assert partial.coverage == 2
    assert partial.p_med_primary is None
    assert partial.p_min is None
    assert partial.p_max is None
    assert partial.p_range is None
    assert partial.p_med_sensitivity == pytest.approx(0.5)
    complete = _record("q", accepted=True, probabilities=[0.8, 0.2, 0.5])
    assert complete.p_min == pytest.approx(0.2)
    assert complete.p_max == pytest.approx(0.8)
    assert complete.p_range == pytest.approx(0.6)


def test_coverage_and_exclusion_boundaries() -> None:
    at_limit = jv8.classify_result(
        _analysis("test", kappa=0.4, ece=0.05, bss=0.1, low=0.01, coverage=0.95, exclusion=0.05),
        _analysis("challenge", kappa=0.4, ece=0.05, bss=0.1, low=0.01),
    )
    assert at_limit["verdict"] == "succes"
    below = jv8.classify_result(
        _analysis("test", kappa=0.4, ece=0.05, bss=0.1, low=0.01, coverage=0.949),
        _analysis("challenge", kappa=0.4, ece=0.05, bss=0.1, low=0.01),
    )
    assert below["verdict"] == "inconclusif_couverture"
    over = jv8.classify_result(
        _analysis("test", kappa=0.4, ece=0.05, bss=0.1, low=0.01, exclusion=0.051),
        _analysis("challenge", kappa=0.4, ece=0.05, bss=0.1, low=0.01),
    )
    assert over["verdict"] == "run_invalide"


def test_secondary_metrics() -> None:
    assert jv8.log_loss([1.0, 0.0], [True, False]) < 1e-9
    assert jv8.log_loss([0.5], [True]) == pytest.approx(math.log(2.0))
    matrix = jv8.confusion_matrix(["accepted", "repair"], ["accepted", "repair"])
    assert matrix["accepted"]["accepted"] == 1
    assert matrix["repair"]["repair"] == 1
    binary = jv8.binary_stats(["repair", "accepted"], ["repair", "accepted"])
    assert (binary["tp"], binary["fp"], binary["fn"], binary["tn"]) == (1, 0, 0, 1)
    assert jv8.quadratic_weighted_kappa(["none", "critical"], ["none", "critical"]) == pytest.approx(1.0)
    inverted = jv8.quadratic_weighted_kappa(
        ["none", "none", "critical", "critical"],
        ["critical", "critical", "none", "none"],
    )
    assert inverted is not None and inverted < 0


def test_split_children_are_merged_per_pass() -> None:
    cases = [
        jv8.LabeledCase(
            segment_id="p1",
            set_name="test",
            opus_class="accepted",
            opus_major="accepted",
            opus_severity="none",
            opus_category="none",
        ),
        jv8.LabeledCase(
            segment_id="p2",
            set_name="test",
            opus_class="repair",
            opus_major="repair",
            opus_severity="major",
            opus_category="accuracy",
        ),
    ]
    datasets = jv8.Datasets(
        sets={"test": cases},
        by_segment={case.segment_id: case for case in cases},
        input_hashes={},
        stats={},
    )
    payload = {
        "base_id": "b",
        "prompt_segment_ids": ["S1", "S2"],
        "id_map": {"S1": "p1", "S2": "p2"},
    }

    def raw(pass_index: int, ids: list[str], probabilities: dict[str, float]) -> dict:
        return {
            "base_id": "b",
            "pass_index": pass_index,
            "prompt_segment_ids": ids,
            "status": "ok",
            "parsed": {
                "issues": [],
                "confidence": 0.8,
                "segment_acceptance": [
                    {"segment_id": sid, "accept_probability": probabilities[sid]} for sid in ids
                ],
            },
        }

    raw_rows = [
        raw(0, ["S1"], {"S1": 0.9}),
        raw(0, ["S2"], {"S2": 0.1}),
        raw(1, ["S1", "S2"], {"S1": 0.8, "S2": 0.2}),
        raw(2, ["S1", "S2"], {"S1": 0.7, "S2": 0.3}),
    ]
    built = jv8.build_records(datasets, [payload], raw_rows)["test"]
    records = {record.segment_id: record for record in built}
    assert records["p1"].coverage == 3
    assert records["p2"].coverage == 3
    assert records["p1"].p_med_primary == pytest.approx(0.8)
    assert records["p2"].p_med_primary == pytest.approx(0.2)


class _InvalidClient:
    async def call(self, payload: dict) -> jv8.CallResult:
        return jv8.CallResult(
            status="ok",
            parsed={
                "issues": [],
                "confidence": 0.5,
                "segment_acceptance": [{"segment_id": "UNKNOWN", "accept_probability": 0.5}],
            },
        )


class _RaisingClient:
    async def call(self, payload: dict) -> jv8.CallResult:
        raise RuntimeError("transport exploded")


def _one_payload() -> dict:
    return {
        "audit_id": "b.v8p1of3",
        "base_id": "b",
        "set_name": "test",
        "pass_index": 0,
        "prompt_segment_ids": ["S1"],
        "id_map": {"S1": "p1"},
        "messages": [
            {"role": "system", "content": "system"},
            {"role": "user", "content": "user"},
        ],
        "prompt_sha256": "0" * 64,
        "expected_input_tokens": 10,
    }


def test_execute_records_invalid_output_without_crashing() -> None:
    summary = asyncio.run(
        jv8.execute_payloads([_one_payload()], _InvalidClient(), jv8.CostGuard(cap_usd=25.0))
    )
    assert summary["errors"] == 1
    assert summary["rows"][0]["status"] == "error"


def test_execute_records_client_exception_without_crashing() -> None:
    summary = asyncio.run(
        jv8.execute_payloads([_one_payload()], _RaisingClient(), jv8.CostGuard(cap_usd=25.0))
    )
    assert summary["errors"] == 1
    assert "client exception" in summary["rows"][0]["error"]


@pytest.mark.skipif(os.name != "posix", reason="POSIX permission bits")
def test_key_file_requires_mode_0600(tmp_path: Path) -> None:
    key = tmp_path / "key"
    key.write_text("secret", encoding="utf-8")
    key.chmod(0o644)
    with pytest.raises(jv8.JudgeV8Error, match="0600"):
        jv8._check_key_file(key)
    key.chmod(0o600)
    jv8._check_key_file(key)


def test_out_dir_refuses_prompts() -> None:
    repo = Path(__file__).resolve().parents[2]
    with pytest.raises(jv8.JudgeV8Error, match="refusing"):
        jv8._assert_safe_out_dir(repo / "prompts" / "judge-v8")


def test_verify_prepared_detects_tampering(tmp_path: Path) -> None:
    out, manifest, _spec = _prepare(tmp_path)
    payloads = jv8.read_jsonl(out / "payloads.jsonl")
    (out / "prompt_v8.md").write_text("tampered", encoding="utf-8")
    with pytest.raises(jv8.JudgeV8Error, match="prompt artifact"):
        jv8._verify_prepared(out, manifest, payloads)


def test_bss_uses_each_population_base_rate() -> None:
    labels = [True, False, False, False, False]
    at_base = [0.2] * 5
    assert jv8.bss_score(at_base, labels) == pytest.approx(0.0)
    too_high = [0.5] * 5
    assert jv8.bss_score(too_high, labels) < 0
    other_labels = [True, True, False, False]
    assert jv8.bss_score([0.5] * 4, other_labels) == pytest.approx(0.0)


# ---------------------------------------------------------------------------
# Attempt 3 review additions
# ---------------------------------------------------------------------------
def _challenge_payload(audit_id: str, ids: list[str], set_name: str = "challenge") -> dict:
    blocks = "\n\n".join(
        f"[{sid}]\nSource : source.\nTraduction candidate : target." for sid in ids
    )
    return {
        "audit_id": audit_id,
        "base_id": "base",
        "set_name": set_name,
        "pass_index": 0,
        "prompt_segment_ids": ids,
        "id_map": {sid: f"p{sid}" for sid in ids},
        "messages": [
            {"role": "system", "content": "system"},
            {
                "role": "user",
                "content": (
                    "== CASES TO EVALUATE ==\n"
                    "Évalue uniquement chaque case listée.\n\n"
                    f"{blocks}\n\n"
                    "SEED0 (pass 1/3)\n\nOutput language : français.\n"
                ),
            },
        ],
        "prompt_sha256": "0" * 64,
        "expected_input_tokens": 10,
    }


class _AlwaysInvalidJson:
    async def call(self, payload: dict) -> jv8.CallResult:
        return jv8.CallResult(
            status="error", error="invalid JSON", invalid_output=True, cost_usd=0.0
        )


class _SplitThenValid:
    def __init__(self, *, truncate: bool = False):
        self.truncate = truncate
        self.calls = 0

    async def call(self, payload: dict) -> jv8.CallResult:
        self.calls += 1
        ids = payload["prompt_segment_ids"]
        if self.calls <= 2:
            if self.truncate:
                parsed = {
                    "issues": [],
                    "confidence": 0.8,
                    "segment_acceptance": [
                        {"segment_id": ids[0], "accept_probability": 0.5}
                    ],
                }
                return jv8.CallResult(
                    status="ok",
                    parsed=parsed,
                    cost_usd=0.0,
                    finish_reason="length",
                    truncated=True,
                )
            return jv8.CallResult(
                status="error",
                cost_usd=0.0,
                error="invalid JSON",
                invalid_output=True,
            )
        return jv8.CallResult(
            status="ok",
            parsed={
                "issues": [],
                "confidence": 0.8,
                "segment_acceptance": [
                    {"segment_id": sid, "accept_probability": 0.5} for sid in ids
                ],
            },
            cost_usd=0.0,
        )


def test_consecutive_failures_stop() -> None:
    payloads = []
    for index in range(12):
        payload = _one_payload()
        payload["audit_id"] = f"b{index}.v8p1of3"
        payload["base_id"] = f"b{index}"
        payloads.append(payload)
    summary = asyncio.run(
        jv8.execute_payloads(
            payloads, _AlwaysInvalidJson(), jv8.CostGuard(25.0), concurrency=1
        )
    )
    assert summary["failed"] is True
    assert summary["stop_reason"] == "consecutive_failures"
    assert summary["consecutive_failures"] == 10
    assert summary["calls"] == 10
    assert summary["not_run_count"] == 2


def test_invalid_json_is_split() -> None:
    payload = _challenge_payload("b.v8p1of3", ["C001", "C002"])
    client = _SplitThenValid()
    summary = asyncio.run(
        jv8.execute_payloads([payload], client, jv8.CostGuard(25.0), concurrency=1)
    )
    assert summary["split"] == 1
    assert summary["ok"] == 2
    assert summary["calls"] == 3
    assert client.calls == 4


def test_truncation_with_missing_entries_is_split() -> None:
    payload = _challenge_payload("b.v8p1of3", ["C001", "C002"])
    summary = asyncio.run(
        jv8.execute_payloads(
            [payload],
            _SplitThenValid(truncate=True),
            jv8.CostGuard(25.0),
            concurrency=1,
        )
    )
    assert summary["split"] == 1
    assert summary["ok"] == 2


def test_panel_lot_is_never_split() -> None:
    payload = _challenge_payload("b.v8p1of3", ["C001", "C002"], set_name="panel")
    summary = asyncio.run(
        jv8.execute_payloads(
            [payload], _AlwaysInvalidJson(), jv8.CostGuard(25.0), concurrency=1
        )
    )
    assert summary["split"] == 0
    assert summary["errors"] == 1
    assert jv8.split_payload(payload) is None


def test_resolve_cost_rejects_untrusted_and_falls_back() -> None:
    fallback = jv8.estimate_cost(1000, 100)
    assert jv8.resolve_cost(
        {"cost": float("nan")},
        model=jv8.MODEL,
        input_tokens=1000,
        output_tokens=100,
        cached_tokens=0,
    ) == pytest.approx(fallback)
    assert jv8.resolve_cost(
        {"cost": -1.0},
        model=jv8.MODEL,
        input_tokens=1000,
        output_tokens=100,
        cached_tokens=0,
    ) == pytest.approx(fallback)
    assert jv8.resolve_cost(
        {},
        model=jv8.MODEL,
        input_tokens=1000,
        output_tokens=100,
        cached_tokens=0,
    ) == pytest.approx(fallback)
    assert jv8.resolve_cost(
        {"cost": 1e9},
        model=jv8.MODEL,
        input_tokens=1,
        output_tokens=1,
        cached_tokens=0,
    ) == pytest.approx(1e9)
    with pytest.raises(jv8.CostUnavailable):
        jv8.resolve_cost(
            {},
            model="no-such-model-xyz",
            input_tokens=10,
            output_tokens=1,
            cached_tokens=0,
        )


def test_cost_guard_uses_spent_plus_committed_for_80_percent() -> None:
    guard = jv8.CostGuard(cap_usd=25.0)
    assert guard.try_reserve(0.1)
    guard.settle(0.1, 19.9)
    assert guard.try_reserve(0.1)
    assert not guard.try_reserve(0.01)
    assert guard.blocked_reason == "budget_80_percent"


def test_sensitivity_single_pass_major_is_not_dropped() -> None:
    case = jv8.LabeledCase(
        segment_id="s",
        set_name="test",
        opus_class="repair",
        opus_major="repair",
        opus_severity="major",
        opus_category="accuracy",
    )
    major = {
        "segment_id": "S1",
        "category": "accuracy",
        "severity": "major",
        "description": "",
        "quote": "",
    }
    record = jv8.SegmentRecord(
        segment_id="s",
        set_name="test",
        case=case,
        base_id="b",
        probabilities=[0.4, None, None],
        confidences=[0.8, None, None],
        issues_by_pass=[[major], [], []],
        passes_present=[True, False, False],
    )
    assert record.machine_major_class == "repair"


def test_p6_minor_population_includes_any_minor_issue() -> None:
    case = jv8.LabeledCase(
        segment_id="s",
        set_name="test",
        opus_class="repair",
        opus_major="repair",
        opus_severity="major",
        opus_category="accuracy",
    )
    major = {
        "segment_id": "S1",
        "category": "accuracy",
        "severity": "major",
        "description": "",
        "quote": "",
    }
    minor = {
        "segment_id": "S1",
        "category": "style",
        "severity": "minor",
        "description": "",
        "quote": "",
    }
    record = jv8.SegmentRecord(
        segment_id="s",
        set_name="test",
        case=case,
        base_id="b",
        probabilities=[0.2, 0.2, 0.2],
        confidences=[0.8, 0.8, 0.8],
        issues_by_pass=[[major, minor], [major, minor], [major, minor]],
    )
    diag = jv8._diagnostics("test", [record], [record])
    assert diag["p6_coherence"]["minor_n"] == 1


def test_p4_groups_the_real_lot_across_sets() -> None:
    test_case = jv8.LabeledCase(
        segment_id="t",
        set_name="test",
        opus_class="accepted",
        opus_major="accepted",
        opus_severity="none",
        opus_category="none",
    )
    dev_case = jv8.LabeledCase(
        segment_id="d",
        set_name="panel_dev",
        opus_class="accepted",
        opus_major="accepted",
        opus_severity="none",
        opus_category="none",
    )
    test_record = jv8.SegmentRecord(
        segment_id="t",
        set_name="test",
        case=test_case,
        base_id="lot",
        probabilities=[0.8, 0.8, 0.8],
        confidences=[0.8, 0.8, 0.8],
        issues_by_pass=[[], [], []],
    )
    dev_record = jv8.SegmentRecord(
        segment_id="d",
        set_name="panel_dev",
        case=dev_case,
        base_id="lot",
        probabilities=[0.2, 0.2, 0.2],
        confidences=[0.8, 0.8, 0.8],
        issues_by_pass=[[], [], []],
    )
    diag = jv8._diagnostics("test", [test_record], [test_record, dev_record])
    assert diag["p4_resolution"]["batches_size_ge_2"] == 1
    assert diag["p4_resolution"]["batches_with_positive_std"] == 1


def test_parse_output_drops_unknown_issue_segment_ids() -> None:
    parsed = jv8.parse_output(
        {
            "issues": [
                {
                    "segment_id": "X",
                    "category": "accuracy",
                    "severity": "major",
                    "description": "",
                    "quote": "",
                }
            ],
            "confidence": 0.5,
            "segment_acceptance": [{"segment_id": "S1", "accept_probability": 0.5}],
        },
        ["S1"],
    )
    assert parsed.issues == []
    assert parsed.unknown_issue_ids == ["X"]


def test_v8b_failure_downgrades_to_final_negative() -> None:
    classification = {"verdict": "inconclusif_calibration"}
    failed = jv8.apply_v8b_result(classification, {"eligible": False})
    assert failed["verdict"] == "negatif_clair"
    assert failed["v8_b_failed"] is True
    assert failed["v8_b_verdict"] == "negatif_clair"
    passed = jv8.apply_v8b_result(classification, {"eligible": True})
    assert passed["verdict"] == "inconclusif_calibration"
    assert passed["v8_b_failed"] is False


def test_raw_journal_rehydrates_spend_and_ignores_trailing_partial_line(tmp_path: Path) -> None:
    path = tmp_path / "raw.jsonl"
    journal = jv8.RawJournal(path)
    journal.append({"audit_id": "a", "status": "ok", "cost_usd": 0.01})
    journal.append({"audit_id": "b", "status": "ok", "cost_usd": 0.02})
    with path.open("a", encoding="utf-8") as handle:
        handle.write('{"partial":')
    restarted = jv8.RawJournal(path)
    assert len(restarted.rows) == 2
    assert restarted.spent_usd == pytest.approx(0.03)
    assert restarted.ok_ids == {"a", "b"}
    assert jv8.pending_payloads([{"audit_id": "a"}, {"audit_id": "b"}], restarted) == []


def test_pending_payloads_rebuilds_failed_split_child(tmp_path: Path) -> None:
    path = tmp_path / "raw.jsonl"
    parent = _challenge_payload("b.v8p1of3", ["C001", "C002"])
    journal = jv8.RawJournal(path)
    journal.append({"audit_id": "b.v8p1of3", "status": "split", "cost_usd": 0.0})
    journal.append({"audit_id": "b.v8p1of3.s1", "status": "ok", "cost_usd": 0.01})
    pending = jv8.pending_payloads([parent], journal)
    assert [payload["audit_id"] for payload in pending] == ["b.v8p1of3.s2"]


def test_class_count_policy_totals_and_repairs_only() -> None:
    sets = {
        "panel_dev": [None] * 39,
        "test": [None] * 61,
        "challenge": [None] * 32,
        "enriched": [None] * 587,
    }
    stats = {
        "panel_dev": {"accepted": 20, "flagged": 17, "repair": 2},
        "test": {"accepted": 26, "flagged": 32, "repair": 3},
        "challenge": {"accepted": 13, "flagged": 13, "repair": 6},
        "enriched": {"accepted": 400, "flagged": 169, "repair": 18},
    }
    jv8.validate_frozen_counts(stats, sets)  # accepted/flagged split may differ
    stats["challenge"]["repair"] = 7
    with pytest.raises(jv8.JudgeV8Error, match="repairs"):
        jv8.validate_frozen_counts(stats, sets)


def test_out_dir_refuses_docs_and_repo_root() -> None:
    repo = Path(__file__).resolve().parents[2]
    with pytest.raises(jv8.JudgeV8Error, match="refusing"):
        jv8._assert_safe_out_dir(repo / "docs" / "judge-v8")
    with pytest.raises(jv8.JudgeV8Error, match="refusing"):
        jv8._assert_safe_out_dir(repo)


def test_execute_gating_confirm_key_and_frozen_spec(tmp_path: Path) -> None:
    out, _manifest, _spec = _prepare(tmp_path)
    key = tmp_path / "key"
    key.write_text("secret", encoding="utf-8")
    if os.name == "posix":
        key.chmod(0o600)
    with pytest.raises(jv8.JudgeV8Error, match="confirm"):
        jv8.main(["run", "--out", str(out), "--execute", "--key-file", str(key)])
    with pytest.raises(jv8.JudgeV8Error, match="key-file"):
        jv8.main(["run", "--out", str(out), "--execute", "--confirm"])
    with pytest.raises(jv8.JudgeV8Error, match="non-frozen"):
        jv8.main(
            [
                "run",
                "--out",
                str(out),
                "--execute",
                "--confirm",
                "--key-file",
                str(key),
            ]
        )


def test_cli_dry_run_has_no_network(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    spec = _spec(tmp_path)
    monkeypatch.setattr(jv8, "default_pass_seeds", lambda: SEEDS)
    constructed: list[bool] = []

    class _ForbiddenClient:
        def __init__(self, *args, **kwargs):
            constructed.append(True)
            raise AssertionError("network client constructed")

    monkeypatch.setattr(jv8, "HttpJudgeClient", _ForbiddenClient)
    code = jv8.main(
        [
            "dry-run",
            "--v7-dir",
            str(FIXTURES),
            "--enriched-dir",
            str(FIXTURES),
            "--out",
            str(tmp_path / "cli"),
            "--spec",
            str(spec),
            "--protocol",
            str(FIXTURES / "protocol.md"),
        ]
    )
    assert code == 0
    assert constructed == []


def test_manifest_records_backend_protocol_commit_and_lot_composition(tmp_path: Path) -> None:
    _out, manifest, _spec = _prepare(tmp_path)
    assert manifest["backend"]["concurrency"] == 5
    assert manifest["max_attempts"] == 2
    assert manifest["consecutive_failure_limit"] == 10
    assert manifest["gate"]["ece_negative_max"] == 0.20
    assert manifest["gate"]["exclusion_max"] == 0.05
    assert len(manifest["lot_composition"]) == 16
    assert manifest["lot_composition_sha256"]
    assert "harness_commit" in manifest
    assert "protocol_commit" in manifest


def test_spec_from_manifest_refuses_tampering(tmp_path: Path) -> None:
    _out, manifest, spec = _prepare(tmp_path)
    spec.write_text(spec.read_text(encoding="utf-8") + " ", encoding="utf-8")
    with pytest.raises(jv8.JudgeV8Error, match="spec hash"):
        jv8.spec_from_manifest(manifest)


def test_second_annotator_selection_and_run(tmp_path: Path) -> None:
    _out, _manifest, spec = _prepare(tmp_path)
    datasets = _datasets(spec)
    cases = jv8.select_second_annotator_cases(datasets)
    assert cases == jv8.select_second_annotator_cases(datasets)
    assert all(case.set_name in ("challenge", "enriched") for case in cases)
    assert len(cases) <= 60
    payloads = jv8.read_jsonl(_out / "payloads.jsonl")

    class _Ok:
        async def call(self, payload: dict) -> jv8.CallResult:
            ids = payload["prompt_segment_ids"]
            return jv8.CallResult(
                status="ok",
                parsed={
                    "issues": [],
                    "confidence": 0.8,
                    "segment_acceptance": [
                        {"segment_id": sid, "accept_probability": 0.5} for sid in ids
                    ],
                },
                cost_usd=0.0,
            )

    summary = asyncio.run(
        jv8.run_second_annotator(
            payloads, cases, _Ok(), jv8.CostGuard(cap_usd=5.0), concurrency=1
        )
    )
    assert summary["cases"] == len(cases)
    assert summary["payloads"] >= 1
    assert summary["calls"] == summary["payloads"]
    assert summary["blocked"] is False


class _InterruptAfter:
    def __init__(self, after: int):
        self.after = after
        self.calls = 0

    async def call(self, payload: dict) -> jv8.CallResult:
        self.calls += 1
        if self.calls > self.after:
            raise KeyboardInterrupt("simulated kill")
        ids = payload["prompt_segment_ids"]
        return jv8.CallResult(
            status="ok",
            parsed={
                "issues": [],
                "confidence": 0.8,
                "segment_acceptance": [
                    {"segment_id": sid, "accept_probability": 0.5} for sid in ids
                ],
            },
            cost_usd=0.01,
        )


def test_interrupted_run_rehydrates_spend_and_skips_completed_calls(tmp_path: Path) -> None:
    path = tmp_path / "raw.jsonl"
    journal = jv8.RawJournal(path)
    payloads = []
    for index in range(3):
        payload = _one_payload()
        payload["audit_id"] = f"b{index}.v8p1of3"
        payload["base_id"] = f"b{index}"
        payloads.append(payload)
    with pytest.raises(KeyboardInterrupt):
        asyncio.run(
            jv8.execute_payloads(
                payloads,
                _InterruptAfter(2),
                jv8.CostGuard(25.0),
                concurrency=1,
                journal=journal,
            )
        )
    restarted = jv8.RawJournal(path)
    assert restarted.spent_usd >= 0.02
    assert restarted.ok_ids == {"b0.v8p1of3", "b1.v8p1of3"}
    # The third call was interrupted after its durable reservation; it is
    # counted at the reserved bound and never re-spent automatically.
    assert "b2.v8p1of3" in restarted.done_ids
    assert jv8.pending_payloads(payloads, restarted) == []
    restarted.finalize_abandoned()
    settled = jv8.RawJournal(path)
    assert settled.spent_usd == pytest.approx(restarted.spent_usd)
    assert settled.done_ids >= {"b0.v8p1of3", "b1.v8p1of3", "b2.v8p1of3"}


def test_journal_compaction_drops_rows_from_a_different_prompt(tmp_path: Path) -> None:
    path = tmp_path / "raw.jsonl"
    journal = jv8.RawJournal(path)
    journal.append({"audit_id": "old", "status": "ok", "cost_usd": 0.01, "prompt_sha256": "old"})
    journal.append({"audit_id": "new", "status": "ok", "cost_usd": 0.02, "prompt_sha256": "new"})
    journal.compact(
        [row for row in journal.rows if row.get("prompt_sha256") == "new"]
    )
    restarted = jv8.RawJournal(path)
    assert restarted.spent_usd == pytest.approx(0.02)
    assert restarted.ok_ids == {"new"}


class _NoCostClient:
    async def call(self, payload: dict) -> jv8.CallResult:
        ids = payload["prompt_segment_ids"]
        return jv8.CallResult(
            status="ok",
            parsed={
                "issues": [],
                "confidence": 0.8,
                "segment_acceptance": [
                    {"segment_id": sid, "accept_probability": 0.5} for sid in ids
                ],
            },
            cost_usd=None,
        )


def test_untrusted_cost_fails_closed() -> None:
    guard = jv8.CostGuard(25.0)
    summary = asyncio.run(
        jv8.execute_payloads([_one_payload()], _NoCostClient(), guard, concurrency=1)
    )
    assert summary["failed"] is True
    assert summary["stop_reason"] == "untrusted_cost"
    assert guard.blocked_reason == "untrusted_cost"
    assert guard.committed_usd == 0
    assert guard.spent_usd == 0


def test_inflight_reservation_is_durable_and_not_respent(tmp_path: Path) -> None:
    path = tmp_path / "raw.jsonl"
    payload = _one_payload()
    journal = jv8.RawJournal(path)
    journal.reserve(payload, 0.75)
    restarted = jv8.RawJournal(path)
    assert restarted.spent_usd >= 0.75
    assert payload["audit_id"] in restarted.done_ids
    restarted.finalize_abandoned()
    settled = jv8.RawJournal(path)
    assert settled.spent_usd == pytest.approx(0.75)
    assert payload["audit_id"] in settled.done_ids
    assert jv8.pending_payloads([payload], settled) == []


def test_stop_with_missing_entry_is_schema_invalid() -> None:
    parsed = jv8.parse_output(
        {
            "issues": [],
            "confidence": 0.5,
            "segment_acceptance": [{"segment_id": "S1", "accept_probability": 0.5}],
        },
        ["S1", "S2"],
    )
    assert parsed.valid is False
    assert parsed.missing == ["S2"]

    class _StopMissing:
        def __init__(self) -> None:
            self.calls = 0

        async def call(self, payload: dict) -> jv8.CallResult:
            self.calls += 1
            ids = payload["prompt_segment_ids"]
            if self.calls <= 2:
                return jv8.CallResult(
                    status="ok",
                    parsed={
                        "issues": [],
                        "confidence": 0.5,
                        "segment_acceptance": [
                            {"segment_id": ids[0], "accept_probability": 0.5}
                        ],
                    },
                    finish_reason="stop",
                    cost_usd=0.0,
                )
            return jv8.CallResult(
                status="ok",
                parsed={
                    "issues": [],
                    "confidence": 0.5,
                    "segment_acceptance": [
                        {"segment_id": sid, "accept_probability": 0.5} for sid in ids
                    ],
                },
                finish_reason="stop",
                cost_usd=0.0,
            )

    payload = _challenge_payload("b.v8p1of3", ["C001", "C002"])
    summary = asyncio.run(
        jv8.execute_payloads(
            [payload], _StopMissing(), jv8.CostGuard(25.0), concurrency=1
        )
    )
    assert summary["split"] == 1
    assert summary["ok"] == 2


def test_frozen_spec_hash_is_recorded_and_verified(tmp_path: Path) -> None:
    spec = jv8.frozen_spec()
    assert spec["sha256"]
    with pytest.raises(jv8.JudgeV8Error, match="frozen spec hash"):
        jv8.spec_from_manifest(
            {"spec": {"frozen": True, "sha256": "0" * 64}}
        )


def test_bootstrap_seeds_and_p_ref_are_frozen() -> None:
    assert jv8.BOOTSTRAP_SEEDS["test"] == 20261203
    assert jv8.BOOTSTRAP_SEEDS["challenge"] == 20261203 + 1000
    records = [
        _record(f"s{i}", accepted=i % 2 == 0, probabilities=[0.8 if i % 2 == 0 else 0.2] * 3)
        for i in range(10)
    ]
    recorded: list[float | None] = []
    original = jv8.bss_score

    def wrapper(probabilities, labels, p_ref=None):
        recorded.append(p_ref)
        return original(probabilities, labels, p_ref)

    original_bss = jv8.bss_score
    jv8.bss_score = wrapper
    try:
        jv8.bootstrap_metrics(records, 20261203, 10)
    finally:
        jv8.bss_score = original_bss
    assert recorded
    assert all(p_ref is not None for p_ref in recorded)


def test_major_from_class_maps_flagged_to_accepted() -> None:
    assert jv8._major_from_class("accepted") == "accepted"
    assert jv8._major_from_class("flagged") == "accepted"
    assert jv8._major_from_class("repair") == "repair"


def test_harness_commit_uses_script_repository(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[list[str]] = []

    class _Result:
        stdout = "abc123\n"

    def fake_run(args, **kwargs):
        calls.append(list(args))
        return _Result()

    monkeypatch.setattr(jv8.subprocess, "run", fake_run)
    assert jv8._git_commit() == "abc123"
    assert calls and calls[0][:2] == ["git", "-C"]
    assert str(jv8._repo_root()) in calls[0]


def test_protocol_commit_is_asserted() -> None:
    jv8.verify_protocol_commit(jv8.PROTOCOL_COMMIT_FULL)
    with pytest.raises(jv8.JudgeV8Error, match="protocol commit"):
        jv8.verify_protocol_commit("deadbeef")

# ---------------------------------------------------------------------------
# v8.1 payload repair
# ---------------------------------------------------------------------------
REPAIR_MISSING_COUNTS = (1, 3, 2, 2, 2, 1, 2, 1, 1, 1, 1)


def _repair_content(
    source_ids: list[str], candidate_ids: list[str], texts: dict[str, str]
) -> str:
    lines = [jv8.SOURCE_WINDOW_HEADER]
    for segment_id in source_ids:
        lines.append(f"[{segment_id}|narration] {texts[segment_id]}")
    lines.append("")
    lines.append(jv8.CANDIDATE_WINDOW_HEADER)
    for segment_id in candidate_ids:
        lines.append(f"[{segment_id}] Cible {segment_id}.")
    lines.append("")
    lines.append("Angle d'abord l'exactitude du sens et la completude.")
    lines.append("")
    lines.append("Output language : francais.")
    return "\n".join(lines) + "\n"


def _repair_payload(
    base_id: str,
    pass_index: int,
    source_ids: list[str],
    candidate_ids: list[str],
    texts: dict[str, str],
    id_map: dict[str, str],
) -> dict:
    return {
        "audit_id": f"{base_id}.v8p{pass_index + 1}of{jv8.PASSES}",
        "base_id": base_id,
        "set_name": "panel",
        "pass_index": pass_index,
        "passes": jv8.PASSES,
        "segment_ids": [id_map[segment_id] for segment_id in candidate_ids],
        "prompt_segment_ids": list(candidate_ids),
        "id_map": dict(id_map),
        "messages": [
            {"role": "system", "content": "prompt v8"},
            {
                "role": "user",
                "content": _repair_content(source_ids, candidate_ids, texts),
            },
        ],
        "prompt_sha256": "p" * 64,
    }


def _build_repair_fixture(
    root: Path, *, tamper: bool = False
) -> tuple[Path, Path, list[dict]]:
    root.mkdir(parents=True, exist_ok=True)
    db_path = root / "pilot.db"
    connection = sqlite3.connect(db_path)
    connection.execute(
        "CREATE TABLE segments ("
        "id TEXT PRIMARY KEY, source_text TEXT, source_hash TEXT, type TEXT)"
    )
    payloads: list[dict] = []
    missing_seen = 0
    lot_index = 0
    for count in REPAIR_MISSING_COUNTS:
        base_id = f"lot{lot_index:02d}"
        source_ids = ["S0001"]
        missing = [f"S{2 + offset:04d}" for offset in range(count)]
        candidate_ids = source_ids + missing
        texts: dict[str, str] = {}
        id_map: dict[str, str] = {}
        for offset, segment_id in enumerate(candidate_ids):
            production_id = f"wfake.c{lot_index:03d}.p{offset + 1:05d}"
            id_map[segment_id] = production_id
            text = f"Texte source {production_id}."
            texts[segment_id] = text
            digest = jv8.sha256_text(text)
            if tamper and missing_seen == 0 and segment_id == missing[0]:
                digest = "0" * 64
            connection.execute(
                "INSERT INTO segments VALUES (?, ?, ?, ?)",
                (production_id, text, digest, "narration"),
            )
            if segment_id in missing:
                missing_seen += 1
        for pass_index in range(jv8.PASSES):
            payloads.append(
                _repair_payload(
                    base_id, pass_index, source_ids, candidate_ids, texts, id_map
                )
            )
        lot_index += 1
    for lot in range(lot_index, lot_index + 152):
        base_id = f"lot{lot:03d}"
        production_id = f"wfake.c{lot:03d}.p00001"
        text = f"Texte source {production_id}."
        connection.execute(
            "INSERT INTO segments VALUES (?, ?, ?, ?)",
            (production_id, text, jv8.sha256_text(text), "narration"),
        )
        texts = {"S0001": text}
        id_map = {"S0001": production_id}
        for pass_index in range(jv8.PASSES):
            payloads.append(
                _repair_payload(
                    base_id, pass_index, ["S0001"], ["S0001"], texts, id_map
                )
            )
    connection.commit()
    connection.close()

    in_dir = root / "in"
    in_dir.mkdir()
    jv8.write_jsonl(in_dir / "payloads.jsonl", payloads)
    (in_dir / "prompt_v8.md").write_text("prompt v8", encoding="utf-8")
    jv8.write_json(
        in_dir / "manifest.json",
        {
            "unit": "judge-v8-harness",
            "prompt_sha256": "p" * 64,
            "protocol_commit": jv8.PROTOCOL_COMMIT_FULL,
            "protocol_sha256": "q" * 64,
            "harness_commit": "c6c96677abb5c37870a1a705dc4b043199417f18",
            "calls": len(payloads),
            "spec": {"frozen": True, "sha256": "x" * 64},
            "inputs": {},
            "datasets": {},
            "batches": {"panel": 163},
            "lot_composition": [],
            "lot_composition_sha256": "y" * 64,
        },
    )
    return in_dir, db_path, payloads


@pytest.fixture(scope="module")
def repair_fixture(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, Path, list[dict]]:
    return _build_repair_fixture(tmp_path_factory.mktemp("judge_v8_repair"))


def _user_content(payload: dict) -> str:
    return next(
        message["content"]
        for message in payload["messages"]
        if message["role"] == "user"
    )


def test_repair_counts_and_inventory(repair_fixture, tmp_path: Path) -> None:
    in_dir, db_path, payloads = repair_fixture
    out_dir = tmp_path / "out"
    report = jv8.repair_payloads(
        in_dir=in_dir,
        out_dir=out_dir,
        pilot_db=db_path,
        harness_commit="h" * 40,
        repair_protocol_commit="r" * 40,
    )
    assert report["network_calls"] == 0
    assert report["input_payloads"] == 489
    assert report["repaired_payloads"] == 489
    assert report["changed_payloads"] == 33
    assert report["identical_payloads"] == 456
    assert report["affected_lots"] == 11
    assert report["missing_source_lines"] == 17
    assert report["inserted_lines"] == 17
    assert report["inserted_line_occurrences"] == 51
    assert len(jv8.read_jsonl(out_dir / "payloads.jsonl")) == 489
    assert len(jv8.read_jsonl(out_dir / "payloads_repair.jsonl")) == 33
    manifest = jv8.read_json(out_dir / "repair_manifest.json")
    assert len(manifest["changed_payload_ids"]) == 33
    assert len(manifest["affected_lots"]) == 11
    assert len(manifest["segments"]) == 17
    assert manifest["input_payloads_count"] == 489
    assert manifest["repaired_payloads_count"] == 489
    assert manifest["harness_commit"] == "h" * 40
    assert manifest["repair_protocol_commit"] == "r" * 40
    assert manifest["budget"]["judge_cap_usd"] == 5.0
    assert manifest["budget"]["stop_at_usd"] == pytest.approx(4.0)


def test_repair_inserts_exactly_17_source_lines(repair_fixture, tmp_path: Path) -> None:
    in_dir, db_path, payloads = repair_fixture
    out_dir = tmp_path / "out"
    jv8.repair_payloads(in_dir=in_dir, out_dir=out_dir, pilot_db=db_path)
    repaired = {
        payload["audit_id"]: payload
        for payload in jv8.read_jsonl(out_dir / "payloads.jsonl")
    }
    inserted: dict[str, int] = {}
    for payload in payloads:
        after = repaired[payload["audit_id"]]
        source_before, candidate_before = jv8.window_ids(_user_content(payload))
        source_after, candidate_after = jv8.window_ids(_user_content(after))
        assert candidate_before == candidate_after
        inserted[payload["base_id"]] = len(source_after) - len(source_before)
        assert set(source_after) == set(candidate_after)
    assert sum(inserted.values()) == 17


def test_repair_unaffected_payloads_are_byte_identical(
    repair_fixture, tmp_path: Path
) -> None:
    in_dir, db_path, _ = repair_fixture
    out_dir = tmp_path / "out"
    jv8.repair_payloads(in_dir=in_dir, out_dir=out_dir, pilot_db=db_path)
    manifest = jv8.read_json(out_dir / "repair_manifest.json")
    affected = set(manifest["affected_lots"])
    input_lines = {
        row["audit_id"]: line
        for line, row in jv8._read_payload_lines(in_dir / "payloads.jsonl")
    }
    output_lines = {
        row["audit_id"]: line
        for line, row in jv8._read_payload_lines(out_dir / "payloads.jsonl")
    }
    identical = 0
    for audit_id, line in input_lines.items():
        base_id = audit_id.split(".v8p", 1)[0]
        if base_id in affected:
            assert output_lines[audit_id] != line
        else:
            assert output_lines[audit_id] == line
            identical += 1
    assert identical == 456


def test_repair_manifest_hashes_are_stable(repair_fixture, tmp_path: Path) -> None:
    in_dir, db_path, _ = repair_fixture
    first = tmp_path / "first"
    second = tmp_path / "second"
    jv8.repair_payloads(in_dir=in_dir, out_dir=first, pilot_db=db_path)
    jv8.repair_payloads(in_dir=in_dir, out_dir=second, pilot_db=db_path)
    assert jv8.sha256_file(first / "payloads.jsonl") == jv8.sha256_file(
        second / "payloads.jsonl"
    )
    left = jv8.read_json(first / "repair_manifest.json")
    right = jv8.read_json(second / "repair_manifest.json")
    for key in (
        "input_payloads_sha256",
        "repaired_payloads_sha256",
        "changed_payload_ids",
        "affected_lots",
        "segments",
        "inserted_line_count",
        "missing_source_count",
    ):
        assert left[key] == right[key]


def test_repair_source_hash_mismatch_fails_closed(tmp_path: Path) -> None:
    in_dir, db_path, _ = _build_repair_fixture(tmp_path, tamper=True)
    out_dir = tmp_path / "out"
    with pytest.raises(jv8.JudgeV8Error, match="source_hash mismatch"):
        jv8.repair_payloads(in_dir=in_dir, out_dir=out_dir, pilot_db=db_path)
    assert not (out_dir / "payloads.jsonl").exists()
    assert not (out_dir / "payloads_repair.jsonl").exists()


def test_repair_dry_run_has_no_network(
    repair_fixture, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    in_dir, db_path, _ = repair_fixture
    constructed: list[bool] = []

    class _NoClient:
        def __init__(self, *args, **kwargs):
            constructed.append(True)
            raise AssertionError("network client must not be constructed")

    monkeypatch.setattr(jv8, "HttpJudgeClient", _NoClient)
    out_dir = tmp_path / "out"
    report = jv8.repair_payloads(
        in_dir=in_dir, out_dir=out_dir, pilot_db=db_path, dry_run=True
    )
    assert report["network_calls"] == 0
    assert constructed == []
    assert not (out_dir / "run").exists()


def test_repair_population_ids_unchanged(repair_fixture, tmp_path: Path) -> None:
    in_dir, db_path, payloads = repair_fixture
    out_dir = tmp_path / "out"
    jv8.repair_payloads(in_dir=in_dir, out_dir=out_dir, pilot_db=db_path)
    repaired = {
        payload["audit_id"]: payload
        for payload in jv8.read_jsonl(out_dir / "payloads.jsonl")
    }
    assert len(repaired) == len(payloads)
    for payload in payloads:
        after = repaired[payload["audit_id"]]
        for key in (
            "audit_id",
            "base_id",
            "set_name",
            "pass_index",
            "segment_ids",
            "prompt_segment_ids",
            "id_map",
        ):
            assert after[key] == payload[key]


def test_merge_discards_old_affected_rows(repair_fixture, tmp_path: Path) -> None:
    in_dir, db_path, payloads = repair_fixture
    repair_dir = tmp_path / "repair"
    jv8.repair_payloads(in_dir=in_dir, out_dir=repair_dir, pilot_db=db_path)
    manifest = jv8.read_json(repair_dir / "repair_manifest.json")
    affected = set(manifest["affected_lots"])
    changed = list(manifest["changed_payload_ids"])

    old_rows = [
        {
            "audit_id": payload["audit_id"],
            "base_id": payload["base_id"],
            "status": "ok",
            "marker": "old",
        }
        for payload in payloads
    ]
    new_rows = [
        {
            "audit_id": payload["audit_id"],
            "base_id": payload["base_id"],
            "status": "ok",
            "marker": "new",
        }
        for payload in payloads
        if payload["base_id"] in affected
    ]
    merged = jv8.merge_raw_rows(old_rows, new_rows, affected, changed)
    assert len(merged) == 489
    assert not any(
        row["base_id"] in affected and row["marker"] == "old" for row in merged
    )
    for row in merged:
        if row["base_id"] in affected:
            assert row["marker"] == "new"
        else:
            assert row["marker"] == "old"
    assert {row["audit_id"] for row in merged} == {
        payload["audit_id"] for payload in payloads
    }

    jv8.write_jsonl(in_dir / "raw.jsonl", old_rows)
    new_raw = tmp_path / "new_raw.jsonl"
    jv8.write_jsonl(new_raw, new_rows)
    merged_raw = tmp_path / "merged.jsonl"
    report = jv8.merge(
        in_dir=in_dir,
        repair_dir=repair_dir,
        new_raw=new_raw,
        merged_raw=merged_raw,
    )
    assert report["old_rows_discarded"] == 33
    assert report["old_rows_kept"] == 456
    assert report["new_raw_rows"] == 33
    assert report["merged_raw_rows"] == 489
    assert len(jv8.read_jsonl(merged_raw)) == 489


def test_merge_refuses_new_rows_outside_affected_lots(
    repair_fixture, tmp_path: Path
) -> None:
    in_dir, db_path, payloads = repair_fixture
    repair_dir = tmp_path / "repair"
    jv8.repair_payloads(in_dir=in_dir, out_dir=repair_dir, pilot_db=db_path)
    manifest = jv8.read_json(repair_dir / "repair_manifest.json")
    affected = set(manifest["affected_lots"])
    unchanged = next(
        payload for payload in payloads if payload["base_id"] not in affected
    )
    with pytest.raises(jv8.JudgeV8Error, match="non-affected lot"):
        jv8.merge_raw_rows(
            [],
            [
                {
                    "audit_id": unchanged["audit_id"],
                    "base_id": unchanged["base_id"],
                    "status": "ok",
                }
            ],
            affected,
        )

def test_insert_missing_source_lines_order_and_blank_lines() -> None:
    content = "\n".join(
        [
            jv8.SOURCE_WINDOW_HEADER,
            "[S0004|dialogue] four",
            "[S0017|narration] seventeen",
            "[S0003|narration] three",
            "",
            "",
            jv8.CANDIDATE_WINDOW_HEADER,
            "[S0004] c4",
            "[S0017] c17",
            "[S0003] c3",
            "[S0009] c9",
            "[S0007] c7",
            "[S0005] c5",
            "",
            "tail",
        ]
    ) + "\n"
    missing = [
        jv8.SegmentSource("S0009", "nine", "h9", "narration"),
        jv8.SegmentSource("S0007", "seven", "h7", "narration"),
        jv8.SegmentSource("S0005", "five", "h5", "dialogue"),
    ]
    result = jv8.insert_missing_source_lines(content, missing)
    expected = "\n".join(
        [
            jv8.SOURCE_WINDOW_HEADER,
            "[S0004|dialogue] four",
            "[S0005|dialogue] five",
            "[S0007|narration] seven",
            "[S0009|narration] nine",
            "[S0017|narration] seventeen",
            "[S0003|narration] three",
            "",
            "",
            jv8.CANDIDATE_WINDOW_HEADER,
            "[S0004] c4",
            "[S0017] c17",
            "[S0003] c3",
            "[S0009] c9",
            "[S0007] c7",
            "[S0005] c5",
            "",
            "tail",
        ]
    ) + "\n"
    assert result == expected


def _first_missing_production_id(payloads: list[dict]) -> str:
    payload = next(payload for payload in payloads if payload["base_id"] == "lot00")
    return payload["id_map"]["S0002"]


def _repair_failure_fixture(tmp_path: Path) -> tuple[Path, Path, str]:
    in_dir, db_path, payloads = _build_repair_fixture(tmp_path)
    return in_dir, db_path, _first_missing_production_id(payloads)


def test_repair_source_missing_row_fails_closed(tmp_path: Path) -> None:
    in_dir, db_path, production_id = _repair_failure_fixture(tmp_path)
    connection = sqlite3.connect(db_path)
    connection.execute("DELETE FROM segments WHERE id = ?", (production_id,))
    connection.commit()
    connection.close()
    out_dir = tmp_path / "out"
    with pytest.raises(jv8.JudgeV8Error, match="segment not found"):
        jv8.repair_payloads(
            in_dir=in_dir,
            out_dir=out_dir,
            pilot_db=db_path,
            harness_commit="h" * 40,
        )
    assert not (out_dir / "payloads.jsonl").exists()


def test_repair_source_empty_text_fails_closed(tmp_path: Path) -> None:
    in_dir, db_path, production_id = _repair_failure_fixture(tmp_path)
    connection = sqlite3.connect(db_path)
    connection.execute(
        "UPDATE segments SET source_text = '' WHERE id = ?", (production_id,)
    )
    connection.commit()
    connection.close()
    out_dir = tmp_path / "out"
    with pytest.raises(jv8.JudgeV8Error, match="empty source_text"):
        jv8.repair_payloads(
            in_dir=in_dir,
            out_dir=out_dir,
            pilot_db=db_path,
            harness_commit="h" * 40,
        )
    assert not (out_dir / "payloads.jsonl").exists()


def test_repair_source_multiline_text_fails_closed(tmp_path: Path) -> None:
    in_dir, db_path, production_id = _repair_failure_fixture(tmp_path)
    text = "first line\nsecond line"
    connection = sqlite3.connect(db_path)
    connection.execute(
        "UPDATE segments SET source_text = ?, source_hash = ? WHERE id = ?",
        (text, jv8.sha256_text(text), production_id),
    )
    connection.commit()
    connection.close()
    out_dir = tmp_path / "out"
    with pytest.raises(jv8.JudgeV8Error, match="multi-line source_text"):
        jv8.repair_payloads(
            in_dir=in_dir,
            out_dir=out_dir,
            pilot_db=db_path,
            harness_commit="h" * 40,
        )
    assert not (out_dir / "payloads.jsonl").exists()


def test_repair_input_calls_mismatch_fails_closed(tmp_path: Path) -> None:
    in_dir, db_path, _ = _build_repair_fixture(tmp_path)
    manifest = jv8.read_json(in_dir / "manifest.json")
    manifest["calls"] = int(manifest["calls"]) - 1
    jv8.write_json(in_dir / "manifest.json", manifest)
    out_dir = tmp_path / "out"
    with pytest.raises(jv8.JudgeV8Error, match="prepared payload count"):
        jv8.repair_payloads(
            in_dir=in_dir,
            out_dir=out_dir,
            pilot_db=db_path,
            harness_commit="h" * 40,
        )
    assert not (out_dir / "payloads.jsonl").exists()


def test_repair_missing_prompt_fails_closed(tmp_path: Path) -> None:
    in_dir, db_path, _ = _build_repair_fixture(tmp_path)
    (in_dir / "prompt_v8.md").unlink()
    out_dir = tmp_path / "out"
    with pytest.raises(jv8.JudgeV8Error, match="missing prepared prompt"):
        jv8.repair_payloads(
            in_dir=in_dir,
            out_dir=out_dir,
            pilot_db=db_path,
            harness_commit="h" * 40,
        )
    assert not (out_dir / "payloads.jsonl").exists()


def test_repair_leaves_non_panel_payloads_untouched(
    repair_fixture, tmp_path: Path
) -> None:
    in_dir, db_path, _ = repair_fixture
    extra = {
        "audit_id": "challenge-1.v8p1of3",
        "base_id": "challenge-1",
        "set_name": "challenge",
        "pass_index": 0,
        "passes": jv8.PASSES,
        "segment_ids": ["wfake.c999.p00001", "wfake.c999.p00002"],
        "prompt_segment_ids": ["S0001", "S0002"],
        "id_map": {
            "S0001": "wfake.c999.p00001",
            "S0002": "wfake.c999.p00002",
        },
        "messages": [
            {"role": "system", "content": "prompt v8"},
            {
                "role": "user",
                "content": _repair_content(
                    ["S0001"], ["S0001", "S0002"], {"S0001": "one"}
                ),
            },
        ],
        "prompt_sha256": "p" * 64,
    }
    custom_in = tmp_path / "custom_in"
    custom_in.mkdir()
    payload_text = (in_dir / "payloads.jsonl").read_text(encoding="utf-8")
    (custom_in / "payloads.jsonl").write_text(
        payload_text + jv8._payload_line(extra) + "\n", encoding="utf-8"
    )
    (custom_in / "prompt_v8.md").write_text("prompt v8", encoding="utf-8")
    manifest = jv8.read_json(in_dir / "manifest.json")
    manifest["calls"] = int(manifest["calls"]) + 1
    jv8.write_json(custom_in / "manifest.json", manifest)
    out_dir = tmp_path / "out"
    report = jv8.repair_payloads(
        in_dir=custom_in,
        out_dir=out_dir,
        pilot_db=db_path,
        harness_commit="h" * 40,
    )
    assert report["changed_payloads"] == 33
    assert report["identical_payloads"] == 457
    output_lines = {
        row["audit_id"]: line
        for line, row in jv8._read_payload_lines(out_dir / "payloads.jsonl")
    }
    assert output_lines[extra["audit_id"]] == jv8._payload_line(extra)


def test_merge_is_idempotent_and_total_is_489(
    repair_fixture, tmp_path: Path
) -> None:
    in_dir, db_path, payloads = repair_fixture
    repair_dir = tmp_path / "repair"
    jv8.repair_payloads(
        in_dir=in_dir, out_dir=repair_dir, pilot_db=db_path, harness_commit="h" * 40
    )
    manifest = jv8.read_json(repair_dir / "repair_manifest.json")
    affected = set(manifest["affected_lots"])
    changed = list(manifest["changed_payload_ids"])
    old_rows = [
        {
            "audit_id": payload["audit_id"],
            "base_id": payload["base_id"],
            "status": "ok",
            "marker": "old",
        }
        for payload in payloads
    ]
    new_rows = [
        {
            "audit_id": payload["audit_id"],
            "base_id": payload["base_id"],
            "status": "ok",
            "marker": "new",
        }
        for payload in payloads
        if payload["base_id"] in affected
    ]
    jv8.write_jsonl(in_dir / "raw.jsonl", old_rows)
    new_raw = tmp_path / "new_raw.jsonl"
    jv8.write_jsonl(new_raw, new_rows)
    first = tmp_path / "first.jsonl"
    report = jv8.merge(
        in_dir=in_dir,
        repair_dir=repair_dir,
        new_raw=new_raw,
        merged_raw=first,
    )
    assert report["merged_raw_rows"] == 489
    second_in = tmp_path / "second_in"
    second_in.mkdir()
    shutil.copyfile(first, second_in / "raw.jsonl")
    second = tmp_path / "second.jsonl"
    report = jv8.merge(
        in_dir=second_in,
        repair_dir=repair_dir,
        new_raw=new_raw,
        merged_raw=second,
    )
    assert report["merged_raw_rows"] == 489
    assert jv8.sha256_file(first) == jv8.sha256_file(second)
    assert {row["audit_id"] for row in jv8.read_jsonl(second)} == {
        payload["audit_id"] for payload in payloads
    }
    assert changed


def test_merge_unaffected_rows_are_byte_identical(
    repair_fixture, tmp_path: Path
) -> None:
    in_dir, db_path, payloads = repair_fixture
    repair_dir = tmp_path / "repair"
    jv8.repair_payloads(
        in_dir=in_dir, out_dir=repair_dir, pilot_db=db_path, harness_commit="h" * 40
    )
    manifest = jv8.read_json(repair_dir / "repair_manifest.json")
    affected = set(manifest["affected_lots"])
    old_rows = [
        {
            "audit_id": payload["audit_id"],
            "base_id": payload["base_id"],
            "status": "ok",
            "marker": "old",
        }
        for payload in payloads
    ]
    new_rows = [
        {
            "audit_id": payload["audit_id"],
            "base_id": payload["base_id"],
            "status": "ok",
            "marker": "new",
        }
        for payload in payloads
        if payload["base_id"] in affected
    ]
    jv8.write_jsonl(in_dir / "raw.jsonl", old_rows)
    new_raw = tmp_path / "new_raw.jsonl"
    jv8.write_jsonl(new_raw, new_rows)
    merged_raw = tmp_path / "merged.jsonl"
    jv8.merge(
        in_dir=in_dir,
        repair_dir=repair_dir,
        new_raw=new_raw,
        merged_raw=merged_raw,
    )
    old_lines = {
        row["audit_id"]: line
        for line, row in jv8._read_payload_lines(in_dir / "raw.jsonl")
    }
    merged_lines = {
        row["audit_id"]: line
        for line, row in jv8._read_payload_lines(merged_raw)
    }
    for audit_id, line in old_lines.items():
        base_id = audit_id.split(".v8p", 1)[0]
        if base_id not in affected:
            assert merged_lines[audit_id] == line


def test_merge_rejects_wrong_total(repair_fixture, tmp_path: Path) -> None:
    in_dir, db_path, payloads = repair_fixture
    repair_dir = tmp_path / "repair"
    jv8.repair_payloads(
        in_dir=in_dir, out_dir=repair_dir, pilot_db=db_path, harness_commit="h" * 40
    )
    manifest = jv8.read_json(repair_dir / "repair_manifest.json")
    affected = set(manifest["affected_lots"])
    removed = next(
        payload for payload in payloads if payload["base_id"] not in affected
    )
    old_rows = [
        {
            "audit_id": payload["audit_id"],
            "base_id": payload["base_id"],
            "status": "ok",
        }
        for payload in payloads
        if payload["audit_id"] != removed["audit_id"]
    ]
    new_rows = [
        {
            "audit_id": payload["audit_id"],
            "base_id": payload["base_id"],
            "status": "ok",
        }
        for payload in payloads
        if payload["base_id"] in affected
    ]
    jv8.write_jsonl(in_dir / "raw.jsonl", old_rows)
    new_raw = tmp_path / "new_raw.jsonl"
    jv8.write_jsonl(new_raw, new_rows)
    with pytest.raises(jv8.JudgeV8Error, match="merged raw has"):
        jv8.merge(
            in_dir=in_dir,
            repair_dir=repair_dir,
            new_raw=new_raw,
            merged_raw=tmp_path / "merged.jsonl",
        )

def test_merge_ignores_reserve_rows(repair_fixture, tmp_path: Path) -> None:
    in_dir, db_path, payloads = repair_fixture
    repair_dir = tmp_path / "repair"
    jv8.repair_payloads(
        in_dir=in_dir, out_dir=repair_dir, pilot_db=db_path, harness_commit="h" * 40
    )
    manifest = jv8.read_json(repair_dir / "repair_manifest.json")
    affected = set(manifest["affected_lots"])
    old_journal: list[dict] = []
    for payload in payloads:
        old_journal.append(
            {
                "record_type": "reserve",
                "audit_id": payload["audit_id"],
                "reserved_usd": 0.01,
                "prompt_sha256": payload["prompt_sha256"],
            }
        )
        old_journal.append(
            {
                "audit_id": payload["audit_id"],
                "base_id": payload["base_id"],
                "status": "ok",
                "marker": "old",
            }
        )
    new_journal: list[dict] = []
    for payload in payloads:
        if payload["base_id"] in affected:
            new_journal.append(
                {
                    "record_type": "reserve",
                    "audit_id": payload["audit_id"],
                    "reserved_usd": 0.01,
                    "prompt_sha256": payload["prompt_sha256"],
                }
            )
            new_journal.append(
                {
                    "audit_id": payload["audit_id"],
                    "base_id": payload["base_id"],
                    "status": "ok",
                    "marker": "new",
                }
            )
    jv8.write_jsonl(in_dir / "raw.jsonl", old_journal)
    new_raw = tmp_path / "new_raw.jsonl"
    jv8.write_jsonl(new_raw, new_journal)
    merged_raw = tmp_path / "merged.jsonl"
    report = jv8.merge(
        in_dir=in_dir,
        repair_dir=repair_dir,
        new_raw=new_raw,
        merged_raw=merged_raw,
    )
    assert report["old_raw_rows"] == 489
    assert report["new_raw_rows"] == 33
    assert report["old_rows_discarded"] == 33
    assert report["old_rows_kept"] == 456
    assert report["merged_raw_rows"] == 489
    merged_rows = jv8.read_jsonl(merged_raw)
    assert len(merged_rows) == 489
    assert all(row.get("record_type") != "reserve" for row in merged_rows)
