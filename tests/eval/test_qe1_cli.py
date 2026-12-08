"""Tests for the QE-1 command-line harness."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from eval.qe1 import cli
from eval.qe1.backends import BackendUnavailable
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


def test_cli_rejects_invalid_limit(sample_db: Path, tmp_path: Path) -> None:
    exit_code = main(
        [
            "--db",
            str(sample_db),
            "--backend",
            "heuristic",
            "--limit",
            "0",
            "--output-dir",
            str(tmp_path / "out"),
        ]
    )
    assert exit_code == 2


def test_cli_empty_sample(sample_db: Path, tmp_path: Path) -> None:
    connection = sqlite3.connect(sample_db)
    try:
        connection.execute("DELETE FROM qa_results")
        connection.commit()
    finally:
        connection.close()
    exit_code = main(
        [
            "--db",
            str(sample_db),
            "--backend",
            "heuristic",
            "--output-dir",
            str(tmp_path / "out"),
        ]
    )
    assert exit_code == 1


def test_cli_deterministic_rerun(sample_db: Path, tmp_path: Path) -> None:
    output_root = tmp_path / "artifacts"
    base = [
        "--db",
        str(sample_db),
        "--backend",
        "heuristic",
        "--limit",
        "4",
        "--seed",
        "9",
        "--output-dir",
        str(output_root),
    ]
    assert main([*base, "--run-id", "run-a"]) == 0
    assert main([*base, "--run-id", "run-b"]) == 0
    for name in ("sample.jsonl", "scores.jsonl", "metrics.json"):
        first = (output_root / "run-a" / name).read_text(encoding="utf-8")
        second = (output_root / "run-b" / name).read_text(encoding="utf-8")
        assert first == second


def test_cli_backend_unavailable(
    monkeypatch: pytest.MonkeyPatch, sample_db: Path, tmp_path: Path
) -> None:
    def unavailable(args: object) -> object:
        raise BackendUnavailable("backend unavailable for test")

    monkeypatch.setattr(cli, "_build_backend", unavailable)
    exit_code = main(
        [
            "--db",
            str(sample_db),
            "--backend",
            "heuristic",
            "--output-dir",
            str(tmp_path / "out"),
        ]
    )
    assert exit_code == 2


def test_cli_rejects_non_finite_score(
    monkeypatch: pytest.MonkeyPatch, sample_db: Path, tmp_path: Path
) -> None:
    class BadBackend:
        name = "bad"
        model_id = None
        license = "test"

        def score(self, pairs: list[tuple[str, str]]) -> list[float]:
            return [float("nan") for _ in pairs]

    monkeypatch.setattr(cli, "_build_backend", lambda args: BadBackend())
    exit_code = main(
        [
            "--db",
            str(sample_db),
            "--backend",
            "heuristic",
            "--output-dir",
            str(tmp_path / "out"),
        ]
    )
    assert exit_code == 1
