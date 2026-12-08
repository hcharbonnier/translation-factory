"""Helpers of the series translation runner (cap, prompt scan, DB copy)."""

from __future__ import annotations

import importlib.util
import sqlite3
import sys
from pathlib import Path
from types import ModuleType

import pytest


def _load_runner() -> ModuleType:
    path = Path(__file__).resolve().parents[2] / "scripts" / "series_translation_run.py"
    spec = importlib.util.spec_from_file_location("series_translation_run", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_sqlite_path_and_label_never_leak_credentials() -> None:
    runner = _load_runner()
    path = runner._sqlite_path("sqlite+aiosqlite:///C:/tmp/factory.db")
    assert path is not None and path.as_posix() == "C:/tmp/factory.db"
    label = runner._safe_db_label("postgresql://user:secret@host/db")
    assert label == "<non-sqlite>"
    assert "secret" not in label


def test_normalize_and_head_ignore_whitespace() -> None:
    runner = _load_runner()
    assert runner._normalize_for_match(" a b\n c ") == "abc"
    assert runner._prompt_head(" a b\n c ", 3) == "abc"


def test_translation_window_marker() -> None:
    runner = _load_runner()
    assert runner._is_translation_window("== FENETRE SOURCE (a traduire) ==")
    assert runner._is_translation_window("== FENÊTRE SOURCE ==")
    assert not runner._is_translation_window("Traduis le titre de l'oeuvre")


def test_cap_reason_reports_call_and_usd_caps() -> None:
    runner = _load_runner()
    assert runner._cap_reason(0, 0.0, 300, 15.0) is None
    assert runner._cap_reason(300, 0.0, 300, 15.0) is not None
    assert "call cap" in str(runner._cap_reason(300, 0.0, 300, 15.0))
    assert "USD cap" in str(runner._cap_reason(1, 15.0, 300, 15.0))


def test_credit_error_detection() -> None:
    runner = _load_runner()
    assert runner._is_credit_error(RuntimeError("402 Payment Required"))
    assert runner._is_credit_error(RuntimeError("insufficient credit balance"))
    assert not runner._is_credit_error(RuntimeError("schema invalid"))


def test_stage_params_selects_chapters_and_delta() -> None:
    runner = _load_runner()
    args = runner.argparse.Namespace(chapters=3, only_chapters="", no_delta=False)
    assert runner._stage_params(args) == {"chapters": 3}
    args = runner.argparse.Namespace(chapters=3, only_chapters="1,3", no_delta=True)
    assert runner._stage_params(args) == {
        "only_chapters": [1, 3],
        "delta_sweep": False,
    }


def test_model_pricing_reads_models_dev_card() -> None:
    runner = _load_runner()
    raw = (
        '{"listing": {"pricing": {"prompt": "0.1"}}, '
        '"models_dev": {"cost": {"input": 0.15, "output": 0.6, "cache_read": 0.003}}}'
    )
    pricing = runner._model_pricing(raw)
    assert pricing == {"input": 0.15, "output": 0.6, "cache_read": 0.003}
    assert runner._model_pricing("not json") is None


def test_prompt_observer_flags_prior_and_leaks() -> None:
    runner = _load_runner()
    prior = runner._prompt_head("PRIOR WORK SUMMARY TEXT")
    observer = runner.PromptObserver(
        "w002",
        prior,
        {
            "summary:w001": runner._prompt_head("OLD SUMMARY TEXT"),
            "source:w001": runner._prompt_head("OLD SOURCE TEXT"),
        },
    )
    observer.observe(
        "translator",
        [{"role": "user", "content": "== FENETRE SOURCE ==\nPRIOR WORK SUMMARY TEXT"}],
    )
    observer.observe(
        "translator",
        [{"role": "user", "content": "== FENETRE SOURCE ==\nOLD SUMMARY TEXT"}],
    )
    summary = observer.summary()
    assert summary["roles"]["translator"]["window_calls"] == 2
    assert summary["roles"]["translator"]["window_with_prior"] == 1
    assert summary["roles"]["translator"]["leaks"] == {"summary:w001": 1}
    assert summary["window_calls_without_prior"] == 1
    assert summary["leak_hits"] == 1


def test_copy_sqlite_is_consistent_and_source_is_untouched(tmp_path: Path) -> None:
    runner = _load_runner()
    source = tmp_path / "source.db"
    dest = tmp_path / "dest.db"
    connection = sqlite3.connect(source)
    try:
        connection.execute("pragma journal_mode=wal")
        connection.execute("create table t (id integer primary key, value text)")
        connection.execute("insert into t (value) values ('one')")
        connection.commit()
        runner._copy_sqlite(source, dest)
        connection.execute("insert into t (value) values ('two')")
        connection.commit()
    finally:
        connection.close()
    copied = sqlite3.connect(dest)
    try:
        rows = copied.execute("select value from t order by id").fetchall()
    finally:
        copied.close()
    assert rows == [("one",)]
    original = sqlite3.connect(source)
    try:
        count = original.execute("select count(*) from t").fetchone()[0]
    finally:
        original.close()
    assert count == 2


def test_copy_sqlite_replaces_existing_destination(tmp_path: Path) -> None:
    runner = _load_runner()
    source = tmp_path / "source.db"
    dest = tmp_path / "dest.db"
    connection = sqlite3.connect(source)
    try:
        connection.execute("create table t (id integer primary key)")
        connection.execute("insert into t default values")
        connection.commit()
    finally:
        connection.close()
    dest.write_bytes(b"stale")
    runner._copy_sqlite(source, dest)
    copied = sqlite3.connect(dest)
    try:
        count = copied.execute("select count(*) from t").fetchone()[0]
    finally:
        copied.close()
    assert count == 1


def test_configured_db_paths_include_main_repo_for_relative_url() -> None:
    runner = _load_runner()
    paths = runner._configured_db_paths("sqlite+aiosqlite:///./factory.db")
    assert paths
    assert any(path.parent == runner.MAIN_REPO_ROOT for path in paths)
    assert all(path.name == "factory.db" for path in paths)


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__]))
