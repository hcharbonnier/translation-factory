"""Tests for the QE-1 command-line harness."""

from __future__ import annotations

import json
from pathlib import Path

from eval.qe1.cli import main


def test_cli_writes_artifacts(sample_db: Path, tmp_path: Path) -> None:
    output_root = tmp_path / "artifacts"
    exit_code = main(
        [
            "--db",
            str(sample_db),
            "--backend",
            "heuristic",
            "--limit",
            "3",
            "--seed",
            "5",
            "--output-dir",
            str(output_root),
            "--run-id",
            "test-run",
        ]
    )
    assert exit_code == 0
    run_dir = output_root / "test-run"
    for name in ("sample.jsonl", "scores.jsonl", "manifest.json", "metrics.json", "report.md"):
        assert (run_dir / name).exists()
    metrics = json.loads((run_dir / "metrics.json").read_text(encoding="utf-8"))
    assert metrics["sample_size"] == 3
    assert metrics["routing"] == "none"
    report = (run_dir / "report.md").read_text(encoding="utf-8")
    assert report.startswith("# QE-1 feasibility run")


def test_cli_missing_database(tmp_path: Path) -> None:
    exit_code = main(
        [
            "--db",
            str(tmp_path / "missing.db"),
            "--backend",
            "heuristic",
            "--output-dir",
            str(tmp_path / "out"),
        ]
    )
    assert exit_code == 2
