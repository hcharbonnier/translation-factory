"""Tests for the deterministic paired ablation harness (no LLM)."""

from __future__ import annotations

import json
import math
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from factory.evaluation.paired_ablation import (
    compare_states,
    load_state,
    write_outputs,
)

REPO_ROOT = Path(__file__).resolve().parents[2]


def _write_state(
    path: Path,
    *,
    label: str,
    commit: str,
    segments: object,
    directions: dict[str, str] | None = None,
) -> Path:
    payload: dict[str, Any] = {
        "label": label,
        "git_commit": commit,
        "segments": segments,
    }
    if directions is not None:
        payload["metric_directions"] = directions
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def _report(
    tmp_path: Path,
    reference_segments: object,
    candidate_segments: object,
    *,
    reference_directions: dict[str, str] | None = None,
    candidate_directions: dict[str, str] | None = None,
    seed: int = 1234,
    replicates: int = 500,
    min_pairs: int = 2,
    alpha: float = 0.05,
    power: float = 0.80,
) -> dict[str, Any]:
    reference = load_state(
        _write_state(
            tmp_path / "reference.json",
            label="ref",
            commit="a" * 40,
            segments=reference_segments,
            directions=reference_directions,
        ),
        role="reference",
    )
    candidate = load_state(
        _write_state(
            tmp_path / "candidate.json",
            label="cand",
            commit="b" * 40,
            segments=candidate_segments,
            directions=candidate_directions,
        ),
        role="candidate",
    )
    return compare_states(
        reference,
        candidate,
        seed=seed,
        replicates=replicates,
        min_pairs=min_pairs,
        alpha=alpha,
        power=power,
    )


def _metric(report: dict[str, Any], name: str) -> dict[str, Any]:
    return next(metric for metric in report["metrics"] if metric["metric"] == name)


def test_null_effect_ci_covers_zero(tmp_path: Path) -> None:
    ids = [f"s{i:03d}" for i in range(30)]
    reference = {sid: {"score": 5.0, "flagged": 1.0} for sid in ids}
    candidate = {
        sid: {"score": 5.0 + (0.25 if index % 2 else -0.25), "flagged": 1.0}
        for index, sid in enumerate(ids)
    }

    report = _report(tmp_path, reference, candidate)

    score = _metric(report, "score")
    assert score["n_pairs"] == 30
    assert score["delta"]["mean"] == 0.0
    assert score["ci95"]["low"] < 0.0 < score["ci95"]["high"]
    assert score["sign"]["positive"] == 15
    assert score["sign"]["negative"] == 15
    assert score["sign"]["zero"] == 0
    assert score["verdict"] == "non_conclusive"
    assert score["mde"] is not None and score["mde"] > 0.0

    flagged = _metric(report, "flagged")
    assert flagged["ci95"]["low"] == 0.0
    assert flagged["ci95"]["high"] == 0.0
    assert flagged["sign"]["zero"] == 30
    assert flagged["verdict"] == "non_conclusive"


def test_known_positive_effect_is_conclusive(tmp_path: Path) -> None:
    ids = [f"s{i:03d}" for i in range(40)]
    reference = {
        sid: {"score": 4.0 + index * 0.01, "flagged": 3.0}
        for index, sid in enumerate(ids)
    }
    candidate = {
        sid: {
            "score": 4.0 + index * 0.01 + 1.0 + (index % 5) * 0.02,
            "flagged": 1.0,
        }
        for index, sid in enumerate(ids)
    }

    report = _report(
        tmp_path,
        reference,
        candidate,
        candidate_directions={"flagged": "lower_is_better"},
    )

    score = _metric(report, "score")
    assert score["delta"]["mean"] > 1.0
    assert score["ci95"]["low"] > 0.0
    assert score["sign"]["candidate_wins"] == 40
    assert score["verdict"] == "conclusive"

    flagged = _metric(report, "flagged")
    assert flagged["direction"] == "lower_is_better"
    assert flagged["delta"]["mean"] == -2.0
    assert flagged["ci95"]["high"] < 0.0
    assert flagged["sign"]["candidate_wins"] == 40
    assert flagged["sign"]["reference_wins"] == 0
    assert flagged["verdict"] == "conclusive"


def test_missing_and_extra_ids_are_reported_not_paired(tmp_path: Path) -> None:
    reference = {
        "s1": {"score": 1.0, "ratio": 3.0},
        "s2": {"score": 2.0, "ratio": 4.0},
        "s3": {"score": 3.0, "ratio": 5.0},
    }
    candidate = {
        "s2": {"score": 2.5, "ratio": 4.5},
        "s3": {"score": 3.5},
        "s4": {"score": 9.0},
    }

    report = _report(tmp_path, reference, candidate)

    coverage = report["coverage"]
    assert coverage["common_segments"] == 2
    assert coverage["only_reference"] == ["s1"]
    assert coverage["only_candidate"] == ["s4"]
    assert coverage["only_reference_count"] == 1
    assert coverage["only_candidate_count"] == 1

    score = _metric(report, "score")
    assert score["n_pairs"] == 2
    assert score["missing_reference"] == 0
    assert score["missing_candidate"] == 0

    ratio = _metric(report, "ratio")
    assert ratio["n_pairs"] == 1
    assert ratio["missing_candidate"] == 1
    assert ratio["coverage_of_common"] == 0.5
    assert ratio["verdict"] == "insufficient_data"


def test_unequal_state_coverage_still_compares_common_ids(tmp_path: Path) -> None:
    reference = {f"s{i:03d}": {"score": float(i)} for i in range(10)}
    candidate = {
        f"s{i:03d}": {"score": float(i) + 0.5}
        for i in range(5, 15)
    }

    report = _report(tmp_path, reference, candidate)

    assert report["coverage"]["common_segments"] == 5
    assert report["coverage"]["only_reference_count"] == 5
    assert report["coverage"]["only_candidate_count"] == 5
    assert report["coverage"]["jaccard"] == pytest.approx(1 / 3, abs=1e-6)
    score = _metric(report, "score")
    assert score["n_pairs"] == 5
    assert score["delta"]["mean"] == 0.5
    assert score["verdict"] == "conclusive"


def test_report_and_files_are_deterministic(tmp_path: Path) -> None:
    reference = {f"s{i:03d}": {"score": float(i), "flagged": i % 2} for i in range(20)}
    candidate = {
        f"s{i:03d}": {"score": float(i) + (0.1 if i % 3 else -0.1), "flagged": 0}
        for i in range(20)
    }

    first = _report(tmp_path, reference, candidate)
    second = _report(tmp_path, reference, candidate)

    assert json.dumps(first, sort_keys=True) == json.dumps(second, sort_keys=True)

    first_json, first_md = write_outputs(first, tmp_path / "a", name="report")
    second_json, second_md = write_outputs(second, tmp_path / "b", name="report")
    assert first_json.read_bytes() == second_json.read_bytes()
    assert first_md.read_bytes() == second_md.read_bytes()


def test_list_input_and_null_means_missing(tmp_path: Path) -> None:
    path = _write_state(
        tmp_path / "state.json",
        label="state",
        commit="c" * 40,
        segments=[
            {"segment_id": "s1", "metrics": {"flagged": True, "ratio": None}},
            {"segment_id": "s2", "metrics": {"flagged": False, "ratio": 4.0}},
        ],
    )

    state = load_state(path, role="reference")

    assert state.segments == {"s1": {"flagged": 1.0}, "s2": {"flagged": 0.0, "ratio": 4.0}}


def test_mde_matches_paired_normal_approximation(tmp_path: Path) -> None:
    reference = {f"s{i:03d}": {"score": 1.0} for i in range(20)}
    candidate = {
        f"s{i:03d}": {"score": 1.0 + (i % 4) * 0.1}
        for i in range(20)
    }

    report = _report(tmp_path, reference, candidate)
    score = _metric(report, "score")
    deltas = [(i % 4) * 0.1 for i in range(20)]
    average = sum(deltas) / len(deltas)
    stdev = math.sqrt(
        sum((delta - average) ** 2 for delta in deltas) / (len(deltas) - 1)
    )
    expected = (1.959963984540054 + 0.8416212335729143) * stdev / math.sqrt(
        len(deltas)
    )
    assert score["mde"] == pytest.approx(expected, abs=1e-6)
    assert score["mde_method"] == "paired_normal_approx_power_0.80_alpha_0.05"


def test_duplicate_segment_ids_are_rejected(tmp_path: Path) -> None:
    path = _write_state(
        tmp_path / "state.json",
        label="state",
        commit="c" * 40,
        segments=[
            {"segment_id": "s1", "metrics": {"score": 1.0}},
            {"segment_id": "s1", "metrics": {"score": 2.0}},
        ],
    )

    with pytest.raises(ValueError, match="duplique"):
        load_state(path, role="reference")


def test_non_finite_metric_is_rejected(tmp_path: Path) -> None:
    path = tmp_path / "state.json"
    path.write_text(
        '{"label": "x", "segments": {"s1": {"score": NaN}}}',
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="non finie"):
        load_state(path, role="reference")


def test_manifest_records_inputs_hashes_seed_and_commits(tmp_path: Path) -> None:
    reference = {"s1": {"score": 1.0}, "s2": {"score": 2.0}}
    candidate = {"s1": {"score": 2.0}, "s2": {"score": 3.0}}

    report = _report(tmp_path, reference, candidate, seed=77)

    manifest = report["manifest"]
    assert manifest["seed"] == 77
    assert [item["role"] for item in manifest["inputs"]] == ["reference", "candidate"]
    assert all(len(item["sha256"]) == 64 for item in manifest["inputs"])
    assert [item["git_commit"] for item in manifest["inputs"]] == ["a" * 40, "b" * 40]
    assert report["reference"]["sha256"] == manifest["inputs"][0]["sha256"]
    assert report["candidate"]["sha256"] == manifest["inputs"][1]["sha256"]


def test_empty_intersection_is_explicitly_insufficient(tmp_path: Path) -> None:
    report = _report(tmp_path, {"a": {"score": 1.0}}, {"b": {"score": 2.0}})

    coverage = report["coverage"]
    assert coverage["common_segments"] == 0
    assert coverage["only_reference"] == ["a"]
    assert coverage["only_candidate"] == ["b"]
    score = _metric(report, "score")
    assert score["n_pairs"] == 0
    assert score["ci95"]["low"] is None
    assert score["ci95"]["high"] is None
    assert score["mde"] is None
    assert score["verdict"] == "insufficient_data"


def test_single_pair_cannot_claim_conclusive(tmp_path: Path) -> None:
    report = _report(
        tmp_path,
        {"s1": {"score": 1.0}},
        {"s1": {"score": 3.0}},
        min_pairs=1,
    )

    score = _metric(report, "score")
    assert score["n_pairs"] == 1
    assert score["delta"]["mean"] == 2.0
    assert score["ci95"]["low"] == 2.0
    assert score["ci95"]["high"] == 2.0
    assert score["mde"] is None
    assert score["verdict"] == "insufficient_data"


def test_zero_variance_nonzero_effect_is_conclusive(tmp_path: Path) -> None:
    ids = [f"s{i}" for i in range(3)]
    reference = {sid: {"score": 1.0} for sid in ids}
    candidate = {sid: {"score": 3.0} for sid in ids}

    report = _report(tmp_path, reference, candidate)

    score = _metric(report, "score")
    assert score["delta"]["stdev"] == 0.0
    assert score["mde"] == 0.0
    assert score["ci95"]["low"] == 2.0
    assert score["ci95"]["high"] == 2.0
    assert score["verdict"] == "conclusive"


def test_sign_test_known_two_sided_value(tmp_path: Path) -> None:
    ids = [f"s{i:02d}" for i in range(10)]
    reference = {sid: {"score": 0.0} for sid in ids}
    candidate = {sid: {"score": 1.0} for sid in ids}

    report = _report(tmp_path, reference, candidate)

    score = _metric(report, "score")
    assert score["sign"]["positive"] == 10
    assert score["sign"]["negative"] == 0
    assert score["sign"]["sign_test_p_value"] == pytest.approx(
        2 / 1024, abs=1e-6
    )


def test_replicates_must_be_positive(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="replicates"):
        _report(
            tmp_path,
            {"s1": {"score": 1.0}, "s2": {"score": 2.0}},
            {"s1": {"score": 2.0}, "s2": {"score": 3.0}},
            replicates=0,
        )


def test_custom_alpha_updates_ci_and_mde_methods(tmp_path: Path) -> None:
    report = _report(
        tmp_path,
        {"s1": {"score": 1.0}, "s2": {"score": 2.0}},
        {"s1": {"score": 2.0}, "s2": {"score": 3.0}},
        alpha=0.10,
    )

    score = _metric(report, "score")
    assert score["ci95"]["method"] == "paired_bootstrap_percentile_5_95"
    assert score["mde_method"] == "paired_normal_approx_power_0.80_alpha_0.10"
    assert report["manifest"]["ci_method"] == "paired_bootstrap_percentile_5_95"


def test_write_outputs_rejects_path_traversal_name(tmp_path: Path) -> None:
    report = _report(
        tmp_path,
        {"s1": {"score": 1.0}, "s2": {"score": 2.0}},
        {"s1": {"score": 2.0}, "s2": {"score": 3.0}},
    )

    with pytest.raises(ValueError, match="name"):
        write_outputs(report, tmp_path / "out", name="../escape")
    assert not (tmp_path / "escape.json").exists()


def _cli_state_pair(tmp_path: Path) -> tuple[Path, Path]:
    reference = _write_state(
        tmp_path / "ref.json",
        label="ref",
        commit="a" * 40,
        segments={f"s{i}": {"score": float(i)} for i in range(6)},
    )
    candidate = _write_state(
        tmp_path / "cand.json",
        label="cand",
        commit="b" * 40,
        segments={f"s{i}": {"score": float(i) + 0.5} for i in range(6)},
    )
    return reference, candidate


def test_cli_writes_json_and_markdown(tmp_path: Path) -> None:
    reference, candidate = _cli_state_pair(tmp_path)

    result = subprocess.run(
        [
            sys.executable,
            "scripts/eval/paired_ablation.py",
            "--reference",
            str(reference),
            "--candidate",
            str(candidate),
            "--output-dir",
            str(tmp_path / "out"),
            "--name",
            "smoke",
            "--replicates",
            "50",
        ],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert (tmp_path / "out" / "smoke.json").exists()
    assert (tmp_path / "out" / "smoke.md").exists()


def test_cli_rejects_path_traversal_name(tmp_path: Path) -> None:
    reference, candidate = _cli_state_pair(tmp_path)

    result = subprocess.run(
        [
            sys.executable,
            "scripts/eval/paired_ablation.py",
            "--reference",
            str(reference),
            "--candidate",
            str(candidate),
            "--output-dir",
            str(tmp_path / "out"),
            "--name",
            "../escape",
        ],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 2
    assert "name" in result.stderr
    assert not (tmp_path / "escape.json").exists()


def test_cli_rejects_zero_replicates(tmp_path: Path) -> None:
    reference, candidate = _cli_state_pair(tmp_path)

    result = subprocess.run(
        [
            sys.executable,
            "scripts/eval/paired_ablation.py",
            "--reference",
            str(reference),
            "--candidate",
            str(candidate),
            "--replicates",
            "0",
        ],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 2
    assert ">= 1" in result.stderr
