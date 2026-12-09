"""Helpers of the series corpus runner (isolation, ids, fingerprints)."""

from __future__ import annotations

import importlib.util
from pathlib import Path
from types import ModuleType


def _load_runner() -> ModuleType:
    path = Path(__file__).resolve().parents[2] / "scripts" / "series_corpus_ingest.py"
    spec = importlib.util.spec_from_file_location("series_corpus_ingest_runner", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_volume_work_id_is_stable_and_zero_padded() -> None:
    runner = _load_runner()
    assert runner._volume_work_id(1) == "w001"
    assert runner._volume_work_id(7) == "w007"


def test_sqlite_path_is_extracted_from_aiosqlite_url() -> None:
    runner = _load_runner()
    path = runner._sqlite_path("sqlite+aiosqlite:///C:/tmp/factory.db")
    assert path is not None
    assert path.as_posix() == "C:/tmp/factory.db"


def test_non_sqlite_url_is_redacted() -> None:
    runner = _load_runner()
    label = runner._safe_db_label("postgresql://user:secret@host/db")
    assert label == "<non-sqlite>"
    assert "secret" not in label


def test_sqlite_url_is_not_redacted() -> None:
    runner = _load_runner()
    label = runner._safe_db_label("sqlite+aiosqlite:///C:/tmp/factory.db")
    assert label.startswith("sqlite:")
    assert "factory.db" in label


def test_db_fingerprint_reports_existing_file(tmp_path: Path) -> None:
    runner = _load_runner()
    path = tmp_path / "factory.db"
    path.write_bytes(b"x" * 16)
    fingerprint = runner._db_fingerprint(path)
    assert fingerprint["exists"] is True
    assert fingerprint["size"] == 16
    assert fingerprint["mtime_ns"] > 0


def test_db_fingerprint_reports_missing_file(tmp_path: Path) -> None:
    runner = _load_runner()
    fingerprint = runner._db_fingerprint(tmp_path / "missing.db")
    assert fingerprint["exists"] is False


def test_configured_db_paths_include_main_repo_for_relative_url() -> None:
    runner = _load_runner()
    paths = runner._configured_db_paths("sqlite+aiosqlite:///./factory.db")
    assert paths
    assert any(path.parent == runner.MAIN_REPO_ROOT for path in paths)
    assert all(path.name == "factory.db" for path in paths)
