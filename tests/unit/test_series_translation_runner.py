"""Helpers of the series translation runner (cap, prompt scan, DB copy)."""

from __future__ import annotations

import asyncio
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


def test_missing_artifact_row_ids_detects_lost_payloads() -> None:
    runner = _load_runner()
    rows = [(1, "a"), (2, "b"), (3, None), (4, "c")]
    assert runner._missing_artifact_row_ids(rows, lambda ref: ref != "b") == [2]
    assert runner._missing_artifact_row_ids(rows, lambda ref: True) == []


def test_context_hash_record_reports_match_and_mismatch() -> None:
    runner = _load_runner()
    matched = runner._context_hash_record("a", ["a", "b"])
    assert matched == {"recomputed": "a", "stored": ["a", "b"], "matches": True}
    assert runner._context_hash_record("a", ["b"])["matches"] is False
    assert runner._context_hash_record("", [""])["matches"] is False


async def test_global_cap_guard_stops_at_call_cap() -> None:
    runner = _load_runner()
    from factory.llm.budget import BudgetExceeded

    class _Result:
        def __init__(self, values: tuple[int, float, int, int, int]) -> None:
            self._values = values

        def one(self) -> tuple[int, float, int, int, int]:
            return self._values

    class _Session:
        def __init__(self, values: tuple[int, float, int, int, int]) -> None:
            self._values = values

        async def execute(self, statement: object) -> _Result:
            del statement
            return _Result(self._values)

    cap = runner.GlobalCap(10, 0.0, 0, 0, 0, 11, 100.0, None)
    calls, usd = await cap.guard(_Session((20, 0.0, 0, 0, 0)))
    assert calls == 10 and usd == 0.0
    with pytest.raises(BudgetExceeded):
        await cap.guard(_Session((21, 0.0, 0, 0, 0)))


async def test_demote_missing_artifact_calls_marks_only_missing(session, tmp_path) -> None:
    runner = _load_runner()
    from sqlalchemy import select

    from factory.db.orm import LlmCall
    from factory.llm.artifacts import ArtifactStore

    artifacts = tmp_path / "art"
    valid = ArtifactStore(artifacts).store({"ok": True})
    session.add_all(
        [
            LlmCall(
                role="extractor",
                model="m/e",
                status="ok",
                payload_ref=valid,
                idempotency_key="valid",
            ),
            LlmCall(
                role="extractor",
                model="m/e",
                status="ok",
                payload_ref="missing",
                idempotency_key="missing",
            ),
            LlmCall(
                role="extractor",
                model="m/e",
                status="error",
                payload_ref="missing",
                idempotency_key="error",
            ),
            LlmCall(
                role="extractor",
                model="m/e",
                status="ok",
                payload_ref=None,
                idempotency_key="null",
            ),
        ]
    )
    await session.flush()

    assert await runner._demote_missing_artifact_calls(session, artifacts) == 1
    rows = (await session.execute(select(LlmCall).order_by(LlmCall.id))).scalars().all()
    statuses = {row.idempotency_key: row.status for row in rows}
    assert statuses == {
        "valid": "ok",
        "missing": "error",
        "error": "error",
        "null": "ok",
    }
    assert await runner._demote_missing_artifact_calls(session, artifacts) == 0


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
    assert "prior_label_hits" in summary["roles"]["translator"]
    assert "prior_probe_hits" in summary["roles"]["translator"]


def test_prompt_observer_detects_clipped_prior_by_label() -> None:
    runner = _load_runner()
    observer = runner.PromptObserver(
        "w002",
        "FULLHEADNOTINPROMPT",
        {},
        prior_label=runner._prior_label("sequel"),
        prior_probes=runner._prior_probes("HEAD " + "x" * 200 + " TAIL"),
    )
    observer.observe(
        "translator",
        [
            {
                "role": "user",
                "content": (
                    "== FENETRE SOURCE ==\n"
                    "RESUME DE L'OEUVRE PRECEDENTE\n"
                    "CLIPPED MIDDLE EXCERPT"
                ),
            }
        ],
    )
    summary = observer.summary()
    assert summary["roles"]["translator"]["window_with_prior"] == 1
    assert summary["roles"]["translator"]["prior_label_hits"] == 1
    assert summary["window_calls_without_prior"] == 0


def test_filter_leak_heads_excludes_own_and_prior() -> None:
    runner = _load_runner()
    heads = {
        "summary:w001": "OWN SUMMARY",
        "source:w001": "OWN SOURCE",
        "prior:w002": "OWN SUMMARY",
        "summary:w002": "PRIOR SUMMARY",
        "source:w002": "PRIOR SOURCE",
    }
    filtered = runner._filter_leak_heads("w001", heads, "")
    assert "summary:w001" not in filtered
    assert "source:w001" not in filtered
    assert "prior:w002" not in filtered
    assert "summary:w002" in filtered
    assert "source:w002" in filtered
    filtered = runner._filter_leak_heads("w002", heads, "PRIOR SUMMARY")
    assert "summary:w002" not in filtered
    assert "source:w002" not in filtered
    assert "source:w001" in filtered


def test_prompt_observer_flags_narration_leak() -> None:
    runner = _load_runner()
    observer = runner.PromptObserver(
        "w003",
        "",
        {"source:w006": runner._prompt_head("DISTINCTIVE NARRATION TEXT", 300)},
    )
    observer.observe(
        "translator",
        [{"content": "== FENETRE SOURCE ==\nDISTINCTIVE NARRATION TEXT"}],
    )
    assert observer.summary()["roles"]["translator"]["leaks"] == {"source:w006": 1}


def test_prior_probes_include_middle() -> None:
    runner = _load_runner()
    probes = runner._prior_probes("HEAD " + "x" * 200 + " MIDDLE " + "y" * 200, 50)
    assert any("MIDDLE" in probe for probe in probes)


def test_prior_label_selects_series_kind() -> None:
    runner = _load_runner()
    assert runner._prior_label("sequel") == runner._fold_for_match(
        "RÉSUMÉ DE L'ŒUVRE PRÉCÉDENTE"
    )
    assert runner._prior_label("same_universe") == runner._fold_for_match(
        "RÉSUMÉ DE L'UNIVERS PARTAGÉ"
    )


def test_context_hash_record_match_and_mismatch() -> None:
    runner = _load_runner()
    matched = runner._context_hash_record("abc", ["abc", "def"])
    assert matched["matches"] is True
    assert matched["stored"] == ["abc", "def"]
    missed = runner._context_hash_record("zzz", ["abc", "def"])
    assert missed["matches"] is False


def test_failed_work_record_schema() -> None:
    runner = _load_runner()
    observer = runner.PromptObserver("w002", "", {})
    record = runner._failed_work_record("w002", "boom", observer)
    assert record["fatal"] is True
    assert record["error"] == "boom"
    assert record["series_context"]["work_id"] == "w002"


def test_evidence_paths_keep_timestamped_snapshot(tmp_path: Path) -> None:
    runner = _load_runner()
    latest, snapshot = runner._evidence_paths(tmp_path, "20261208T000000Z")
    assert latest == tmp_path / "evidence.json"
    assert snapshot == tmp_path / "evidence-20261208T000000Z.json"


def test_db_fingerprint_tracks_size(tmp_path: Path) -> None:
    runner = _load_runner()
    path = tmp_path / "factory.db"
    path.write_bytes(b"a" * 10)
    before = runner._db_fingerprint(path)
    path.write_bytes(b"a" * 20)
    after = runner._db_fingerprint(path)
    assert before["size"] == 10
    assert after["size"] == 20
    assert before != after


class _FakeResult:
    def __init__(self, row: tuple[object, ...]) -> None:
        self._row = row

    def one(self) -> tuple[object, ...]:
        return self._row


class _FakeSession:
    def __init__(self, row: tuple[object, ...]) -> None:
        self._row = row

    async def execute(self, _statement: object) -> _FakeResult:
        return _FakeResult(self._row)


def test_global_cap_raises_on_call_cap() -> None:
    runner = _load_runner()
    cap = runner.GlobalCap(0, 0.0, 0, 0, 0, 1, 15.0, None)
    with pytest.raises(Exception, match="call cap"):
        asyncio.run(cap.guard(_FakeSession((1, 0.0, 0, 0, 0))))


def test_global_cap_raises_on_estimated_usd() -> None:
    runner = _load_runner()
    cap = runner.GlobalCap(
        0,
        0.0,
        0,
        0,
        0,
        10,
        0.001,
        {"input": 0.15, "output": 0.6, "cache_read": 0.003},
    )
    with pytest.raises(Exception, match="USD cap"):
        asyncio.run(cap.guard(_FakeSession((0, 0.0, 100_000, 0, 0))))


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
