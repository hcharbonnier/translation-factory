"""Offline tests for the experimental judge v8 harness (no network, no LLM)."""

from __future__ import annotations

import asyncio
import json
import math
import os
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
                    "== CAS À ÉVALUER ==\n"
                    "Évalue uniquement chaque case listée.\n\n"
                    "[C001]\nSource : un.\nTraduction candidate : deux.\n\n"
                    "[C002]\nSource : trois.\nTraduction candidate : quatre.\n\n"
                    "SEED0 (passe 1/3)\n\nLangue de sortie : français.\n"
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
    assert "(passe 1/3)" in left["messages"][1]["content"]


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
                    "== FENÊTRE SOURCE (à traduire) ==\n"
                    "[p1|narration] un.\n[p2|narration] deux.\n"
                    "\n== TRADUCTION CANDIDATE ==\n"
                    "[p1] one.\n[p2] two.\n"
                    "\nSEED0 (passe 1/3)\n\nLangue de sortie : français.\n"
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
    assert "(passe 1/3)" in right["messages"][1]["content"]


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
                    "== CAS À ÉVALUER ==\n"
                    "Évalue uniquement chaque case listée.\n\n"
                    f"{blocks}\n\n"
                    "SEED0 (passe 1/3)\n\nLangue de sortie : français.\n"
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
