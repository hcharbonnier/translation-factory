"""SQLite dev/pilot engine: concurrency pragmas (WAL, lock timeout),
migration column catch-up (`SQLITE_COLUMN_PATCHES`)."""

from __future__ import annotations

import asyncio
import logging
from contextlib import AsyncExitStack, suppress

import pytest
from sqlalchemy.exc import TimeoutError as SATimeoutError
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from factory.config import Settings
from factory.db import engine as db_engine
from factory.db.engine import (
    SQLITE_COLUMN_PATCHES,
    SQLITE_INDEX_PATCHES,
    _pool_dimensions,
    ensure_schema,
    make_engine,
)


def _capacity(engine: AsyncEngine) -> int:
    return engine.pool.size() + engine.pool._max_overflow  # type: ignore[attr-defined]


def _pool_timeout(engine: AsyncEngine) -> float:
    return engine.pool._timeout  # type: ignore[attr-defined]


async def test_sqlite_engine_enables_wal_and_busy_timeout(tmp_path) -> None:
    """WAL + patient lock: concurrent writes wait instead of
    raising `database is locked` (J1 pilot regression: `jobs.progress` written on
    a distinct connection during an open write transaction)."""
    engine = make_engine(url=f"sqlite+aiosqlite:///{tmp_path / 'pilot.db'}")
    try:
        async with engine.connect() as conn:
            journal = (await conn.exec_driver_sql("PRAGMA journal_mode")).scalar_one()
            busy = (await conn.exec_driver_sql("PRAGMA busy_timeout")).scalar_one()
        assert journal == "wal"
        assert busy == 30000
        await ensure_schema(engine)
    finally:
        await engine.dispose()


def test_sqlite_column_patches_cover_recent_migrations() -> None:
    """Doctrine: every column added by a recent migration appears in
    `SQLITE_COLUMN_PATCHES` (otherwise an existing dev database lags behind).
    Regression fixed: `0032` (translation policy) had been forgotten."""
    patched = {(table, column) for table, column, _ddl, _fixes in SQLITE_COLUMN_PATCHES}
    expected = {
        ("llm_calls", "request_payload"),
        ("llm_calls", "response_payload"),
        ("llm_calls", "request_bytes"),
        ("llm_calls", "response_bytes"),
        ("llm_calls", "thinking"),
        ("llm_calls", "job_id"),
        ("llm_calls", "chapter_id"),
        ("llm_calls", "window_id"),
        ("llm_calls", "pass_index"),
        ("llm_calls", "judge_passes"),
        ("llm_calls", "batch_index"),
        ("llm_calls", "hard_window_reason"),
        ("works", "translation_policy"),
        ("works", "translation_policy_origin"),
    }
    assert expected <= patched


async def test_sqlite_column_patches_upgrade_legacy_tables(tmp_path) -> None:
    """D-J11 (01/11): a SQLite dev database created before migration `0011`
    keeps its `jobs` table without `progress` - `create_all` never modifies
    an existing table. `ensure_schema` must catch up **each** patch of
    `SQLITE_COLUMN_PATCHES` (here the replay of `0011`, missing when launching
    `translate` on `pilot.db`: "no such column: jobs.progress"), and stay
    idempotent (replay without error, unchanged columns)."""
    path = tmp_path / "legacy.db"
    engine = make_engine(url=f"sqlite+aiosqlite:///{path}")
    try:
        async with engine.begin() as conn:
            # `jobs` table in its pre-`0011` state (without `progress`), one
            # row to verify that the catch-up does not destroy data.
            await conn.exec_driver_sql(
                "CREATE TABLE jobs (id VARCHAR(64) PRIMARY KEY, "
                "work_id VARCHAR(64), stage VARCHAR(32), status VARCHAR(32), "
                "result JSON, triggered_by VARCHAR(64), error TEXT, "
                "created_at DATETIME, started_at DATETIME, finished_at DATETIME)"
            )
            await conn.exec_driver_sql(
                "INSERT INTO jobs (id, work_id, stage, status) "
                "VALUES ('j1', 'w', 'translate', 'finished')"
            )
        await ensure_schema(engine)
        async with engine.connect() as conn:
            for _table, column, _ddl, _fixes in SQLITE_COLUMN_PATCHES:
                assert column in await _columns(conn, _table), (
                    f"colonne de rattrapage manquante après ensure_schema : {_table}.{column}"
                )
            rows = (await conn.exec_driver_sql("SELECT id, status FROM jobs")).fetchall()
            assert rows == [("j1", "finished")]
        await ensure_schema(engine)  # idempotent
    finally:
        await engine.dispose()


async def _columns(conn, table: str) -> set[str]:
    result = await conn.exec_driver_sql(f'PRAGMA table_info("{table}")')
    return {row["name"] for row in result.mappings()}


async def _indexes(conn, table: str) -> set[str]:
    result = await conn.exec_driver_sql(f'PRAGMA index_list("{table}")')
    return {row["name"] for row in result.mappings()}


async def test_sqlite_index_patches_on_fresh_database(tmp_path) -> None:
    """New database: `create_all` creates the table and its indexes; replaying the
    indexes must then be a no-op (no `index already exists` error), including
    on the second pass."""
    path = tmp_path / "fresh.db"
    engine = make_engine(url=f"sqlite+aiosqlite:///{path}")
    try:
        await ensure_schema(engine)
        async with engine.connect() as conn:
            indexes = await _indexes(conn, "audit_findings")
            for name, _ddl in SQLITE_INDEX_PATCHES:
                assert name in indexes
        await ensure_schema(engine)
        async with engine.connect() as conn:
            assert await _indexes(conn, "audit_findings") == indexes
    finally:
        await engine.dispose()


async def test_sqlite_index_patches_upgrade_legacy_tables(tmp_path) -> None:
    """`create_all` does not create the indexes of an already present table: a dev
    database older than `0029` must receive the composite index via
    `SQLITE_INDEX_PATCHES`, without duplication on the second pass."""
    path = tmp_path / "legacy-index.db"
    engine = make_engine(url=f"sqlite+aiosqlite:///{path}")
    try:
        async with engine.begin() as conn:
            await conn.exec_driver_sql(
                "CREATE TABLE audit_findings (id INTEGER PRIMARY KEY AUTOINCREMENT, "
                "work_id VARCHAR(32) NOT NULL, round INTEGER NOT NULL, "
                "kind VARCHAR(32) NOT NULL, severity VARCHAR(16) NOT NULL, "
                "entity_id VARCHAR(40), segment_id VARCHAR(56), details TEXT NOT NULL, "
                "status VARCHAR(16) NOT NULL, created_at DATETIME NOT NULL)"
            )
        await ensure_schema(engine)
        async with engine.connect() as conn:
            indexes = await _indexes(conn, "audit_findings")
            for name, _ddl in SQLITE_INDEX_PATCHES:
                assert name in indexes, f"index de rattrapage manquant : {name}"
        await ensure_schema(engine)
        async with engine.connect() as conn:
            assert await _indexes(conn, "audit_findings") == indexes
    finally:
        await engine.dispose()


def _settings(db_url: str, *, phase: int, arc: int) -> Settings:
    return Settings(
        _env_file=None,
        db_url=db_url,
        llm_phase_concurrency=phase,
        arc_concurrency=arc,
    )


def test_pool_dimensions_edge_cases() -> None:
    """Formula edges: peak below/at/above the pool cap, overflow floor, and a
    backend with a small cap."""
    assert _pool_dimensions(5, 100, 50) == (5, 20)
    assert _pool_dimensions(10, 100, 50) == (10, 20)
    assert _pool_dimensions(102, 100, 50) == (100, 20)
    assert _pool_dimensions(120, 100, 50) == (100, 20)
    assert _pool_dimensions(121, 100, 50) == (100, 21)
    assert _pool_dimensions(150, 100, 50) == (100, 50)
    assert _pool_dimensions(200, 100, 50) == (100, 50)
    assert _pool_dimensions(200, 20, 20) == (20, 20)


async def test_pool_default_phase_matches_historical_sqlite(tmp_path) -> None:
    """Defaults (phase 4, arc 2 -> peak 10): the pool stays exactly the
    historical behavior 10 + 20, with the SQLite timeout raised to 120 s."""
    engine = make_engine(_settings(f"sqlite+aiosqlite:///{tmp_path / 'default.db'}", phase=4, arc=2))
    try:
        assert engine.pool.size() == 10
        assert engine.pool._max_overflow == 20  # type: ignore[attr-defined]
        assert _capacity(engine) == 30
        assert _pool_timeout(engine) == 120.0
    finally:
        await engine.dispose()


async def test_pool_phase_50_arc_2_derives_sqlite_capacity(tmp_path) -> None:
    """Phase 50, arc 2 -> peak 102. SQLite raises the pool up to the documented
    ceiling (pool_size 100 + overflow 20 = 120), without exceeding it."""
    engine = make_engine(_settings(f"sqlite+aiosqlite:///{tmp_path / 'phase.db'}", phase=50, arc=2))
    try:
        assert engine.pool.size() == 100
        assert engine.pool._max_overflow == 20  # type: ignore[attr-defined]
        capacity = _capacity(engine)
        assert capacity >= 102
        assert capacity <= 150
        assert _pool_timeout(engine) == 120.0
    finally:
        await engine.dispose()


async def test_pool_arc_concurrency_zero_is_clamped_to_one(tmp_path) -> None:
    """`arc = max(1, arc_concurrency)`: a zero (or negative) value does not
    produce a zero peak; arc 0 equals arc 1 -> peak 5."""
    engine = make_engine(_settings(f"sqlite+aiosqlite:///{tmp_path / 'arc.db'}", phase=4, arc=0))
    try:
        assert engine.pool.size() == 5
        assert engine.pool._max_overflow == 20  # type: ignore[attr-defined]
        assert _capacity(engine) == 25
    finally:
        await engine.dispose()


async def test_pool_unlimited_phase_uses_full_cap_sqlite(tmp_path) -> None:
    """Phase 0 (no phase limit): the pool is a finite bound and
    uses the full backend ceiling, 100 + 50 = 150 on SQLite, with a
    120 s timeout. No promise of infinite connections."""
    engine = make_engine(_settings(f"sqlite+aiosqlite:///{tmp_path / 'unlimited.db'}", phase=0, arc=2))
    try:
        assert engine.pool.size() == 100
        assert engine.pool._max_overflow == 50  # type: ignore[attr-defined]
        assert _capacity(engine) == 150
        assert _pool_timeout(engine) == 120.0
    finally:
        await engine.dispose()


async def test_pool_unlimited_phase_uses_full_cap_postgres() -> None:
    """Phase 0 on PostgreSQL: full backend ceiling 20 + 20 = 40, timeout
    60 s; beyond that the units wait then may fail."""
    engine = make_engine(
        _settings("postgresql+psycopg://u:p@localhost:5432/factory", phase=0, arc=2)
    )
    try:
        assert engine.pool.size() == 20
        assert engine.pool._max_overflow == 20  # type: ignore[attr-defined]
        assert _capacity(engine) == 40
        assert _pool_timeout(engine) == 60.0
    finally:
        await engine.dispose()


async def test_pool_postgres_uses_modest_cap() -> None:
    """PostgreSQL shares `max_connections`: the pool stays modest (20 + 20)
    even at phase 50; beyond that, sessions wait on the pool."""
    engine = make_engine(
        _settings("postgresql+psycopg://u:p@localhost:5432/factory", phase=50, arc=2)
    )
    try:
        assert engine.pool.size() == 20
        assert engine.pool._max_overflow == 20  # type: ignore[attr-defined]
        assert _capacity(engine) == 40
        assert _pool_timeout(engine) == 60.0
    finally:
        await engine.dispose()


async def test_pool_explicit_url_without_settings_uses_safe_defaults(tmp_path) -> None:
    """Explicit URL without `Settings` (tests, tooling): safe defaults 10 + 20
    and timeout 30, independent of the process environment."""
    engine = make_engine(url=f"sqlite+aiosqlite:///{tmp_path / 'explicit.db'}")
    try:
        assert engine.pool.size() == 10
        assert engine.pool._max_overflow == 20  # type: ignore[attr-defined]
        assert _capacity(engine) == 30
        assert _pool_timeout(engine) == 30.0
    finally:
        await engine.dispose()


async def test_pool_settings_none_uses_get_settings(tmp_path, monkeypatch) -> None:
    """`make_engine()` without URL or Settings resolves `get_settings()` and derives the
    pool from the effective settings."""
    settings = _settings(f"sqlite+aiosqlite:///{tmp_path / 'env.db'}", phase=50, arc=2)
    monkeypatch.setattr(db_engine, "get_settings", lambda: settings)
    engine = make_engine()
    try:
        assert engine.pool.size() == 100
        assert engine.pool._max_overflow == 20  # type: ignore[attr-defined]
        assert _capacity(engine) == 120
    finally:
        await engine.dispose()


async def test_pool_config_logged_once_without_secret(monkeypatch, caplog) -> None:
    """The startup log is emitted once, without URL or secret."""
    monkeypatch.setattr(db_engine, "_logged_pool_configs", set())
    settings = _settings(
        "postgresql+psycopg://user:supersecret@db:5432/factory", phase=50, arc=2
    )
    with caplog.at_level(logging.INFO, logger="factory.db.engine"):
        engine_one = make_engine(settings)
        engine_two = make_engine(settings)
    try:
        messages = [
            record.getMessage()
            for record in caplog.records
            if record.name == "factory.db.engine"
        ]
        assert len(messages) == 1
        assert "backend=postgresql" in messages[0]
        assert "pool_size=20" in messages[0]
        assert "max_overflow=20" in messages[0]
        assert "capacity=40" in messages[0]
        assert "supersecret" not in messages[0]
        assert "postgresql+psycopg" not in messages[0]
    finally:
        await engine_one.dispose()
        await engine_two.dispose()


async def test_pool_phase_0_queues_within_small_capacity(tmp_path, monkeypatch) -> None:
    """Phase 0 with a small monkeypatched ceiling (2 + 1 = 3): 8 short
    sessions all pass without timeout and the number of simultaneous sessions never
    exceeds the capacity (the pool provides the wait, not a semaphore)."""
    monkeypatch.setattr(db_engine, "_SQLITE_POOL_SIZE_CAP", 2)
    monkeypatch.setattr(db_engine, "_SQLITE_MAX_OVERFLOW_CAP", 1)
    engine = make_engine(_settings(f"sqlite+aiosqlite:///{tmp_path / 'queue.db'}", phase=0, arc=2))
    active = 0
    peak = 0
    completed = 0

    async def unit() -> None:
        nonlocal active, peak, completed
        async with engine.connect() as conn:
            active += 1
            peak = max(peak, active)
            await asyncio.sleep(0.05)
            await conn.exec_driver_sql("SELECT 1")
            active -= 1
        completed += 1

    try:
        assert _capacity(engine) == 3
        async with asyncio.timeout(10):
            await asyncio.gather(*(unit() for _ in range(8)))
    finally:
        await engine.dispose()
    assert completed == 8
    assert peak <= 3
    assert peak >= 2


async def test_pool_capacity_one_second_checkout_waits(tmp_path, monkeypatch) -> None:
    """Capacity 1: a second checkout waits then succeeds after the release
    of the first, within the pool timeout (no deadlock)."""
    monkeypatch.setattr(db_engine, "_SQLITE_POOL_SIZE_CAP", 1)
    monkeypatch.setattr(db_engine, "_SQLITE_MAX_OVERFLOW_CAP", 0)
    engine = make_engine(_settings(f"sqlite+aiosqlite:///{tmp_path / 'wait.db'}", phase=0, arc=1))
    task: asyncio.Task[None] | None = None

    async def second() -> None:
        async with engine.connect() as conn:
            await conn.exec_driver_sql("SELECT 1")

    try:
        assert _capacity(engine) == 1
        async with AsyncExitStack() as stack:
            await stack.enter_async_context(engine.connect())
            task = asyncio.create_task(second())
            await asyncio.sleep(0.1)
            assert not task.done()
            await stack.aclose()
            async with asyncio.timeout(5):
                await task
        assert task.done()
    finally:
        if task is not None and not task.done():
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task
        await engine.dispose()


async def test_pool_capacity_one_timeout_is_bounded(tmp_path, monkeypatch) -> None:
    """Capacity 1 with a short timeout: the second checkout fails with the
    documented QueuePool timeout, not a deadlock."""
    monkeypatch.setattr(db_engine, "_SQLITE_POOL_SIZE_CAP", 1)
    monkeypatch.setattr(db_engine, "_SQLITE_MAX_OVERFLOW_CAP", 0)
    monkeypatch.setattr(db_engine, "_SQLITE_POOL_TIMEOUT", 0.2)
    engine = make_engine(_settings(f"sqlite+aiosqlite:///{tmp_path / 'timeout.db'}", phase=0, arc=1))
    try:
        assert _capacity(engine) == 1
        assert _pool_timeout(engine) == 0.2
        async with AsyncExitStack() as stack:
            await stack.enter_async_context(engine.connect())
            with pytest.raises(SATimeoutError, match="QueuePool limit"):
                async with engine.connect():
                    pass
    finally:
        await engine.dispose()


async def test_pool_phase_50_serves_50_concurrent_sessions(tmp_path) -> None:
    """Regression of the report `QueuePool limit of size 10 overflow 20 reached`.

    The old hardcoded pool (10 + 20 = 30) raises a timeout at the 31st concurrent
    checkout; the pool derived from `llm_phase_concurrency=50, arc=2` serves 50
    simultaneous sessions (capacity 120 for a peak of 102).
    """
    url = f"sqlite+aiosqlite:///{tmp_path / 'concurrency.db'}"

    old_engine = create_async_engine(url, pool_size=10, max_overflow=20, pool_timeout=0.2)
    try:
        async with AsyncExitStack() as held:
            for _ in range(30):
                await held.enter_async_context(old_engine.connect())
            with pytest.raises(SATimeoutError, match="QueuePool limit"):
                async with old_engine.connect():
                    pass
    finally:
        await old_engine.dispose()

    engine = make_engine(_settings(url, phase=50, arc=2))
    try:
        assert _capacity(engine) >= 102
        async with AsyncExitStack() as held:
            async with asyncio.timeout(10):
                for _ in range(50):
                    await held.enter_async_context(engine.connect())
    finally:
        await engine.dispose()
