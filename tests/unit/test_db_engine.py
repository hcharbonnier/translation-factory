"""Moteur SQLite dev/pilote : pragmas de concurrence (WAL, timeout de verrou),
rattrapage des colonnes de migration (`SQLITE_COLUMN_PATCHES`)."""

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
    """WAL + verrou patient : les écritures concurrentes attendent au lieu de
    lever `database is locked` (régression pilote J1 : `jobs.progress` écrit sur
    une connexion distincte pendant une transaction d'écriture ouverte)."""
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
    """Doctrine : toute colonne ajoutee par une migration recente figure dans
    `SQLITE_COLUMN_PATCHES` (sinon une base dev existante reste en retard).
    Regression corrigee : `0032` (politique de traduction) avait ete oubliee."""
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
    """D-J11 (01/11) : une base dev SQLite créée avant la migration `0011`
    conserve sa table `jobs` sans `progress` — `create_all` ne modifie jamais
    une table existante. `ensure_schema` doit rattraper **chaque** patch de
    `SQLITE_COLUMN_PATCHES` (ici le rejeu de `0011`, manquant au lancement de
    `translate` sur `pilot.db` : « no such column: jobs.progress »), et rester
    idempotent (rejeu sans erreur, colonnes inchangées)."""
    path = tmp_path / "legacy.db"
    engine = make_engine(url=f"sqlite+aiosqlite:///{path}")
    try:
        async with engine.begin() as conn:
            # Table `jobs` dans son état d'avant `0011` (sans `progress`), une
            # ligne pour vérifier que le rattrapage ne détruit pas les données.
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
    """Base neuve : `create_all` cree la table et ses index ; le rejeu des
    index doit alors etre un no-op (aucune erreur `index already exists`), y
    compris au second passage."""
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
    """`create_all` ne cree pas les index d'une table deja presente : une base
    dev anterieure a `0029` doit recevoir l'index composite via
    `SQLITE_INDEX_PATCHES`, sans duplication au second passage."""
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
    """Defauts (phase 4, arc 2 -> pointe 10) : le pool reste exactement le
    comportement historique 10 + 20, avec le timeout SQLite porte a 120 s."""
    engine = make_engine(_settings(f"sqlite+aiosqlite:///{tmp_path / 'default.db'}", phase=4, arc=2))
    try:
        assert engine.pool.size() == 10
        assert engine.pool._max_overflow == 20  # type: ignore[attr-defined]
        assert _capacity(engine) == 30
        assert _pool_timeout(engine) == 120.0
    finally:
        await engine.dispose()


async def test_pool_phase_50_arc_2_derives_sqlite_capacity(tmp_path) -> None:
    """Phase 50, arc 2 -> pointe 102. SQLite monte le pool jusqu'au plafond
    documente (pool_size 100 + overflow 20 = 120), sans le depasser."""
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
    """`arc = max(1, arc_concurrency)` : une valeur nulle (ou negative) ne
    produit pas une pointe nulle ; arc 0 vaut arc 1 -> pointe 5."""
    engine = make_engine(_settings(f"sqlite+aiosqlite:///{tmp_path / 'arc.db'}", phase=4, arc=0))
    try:
        assert engine.pool.size() == 5
        assert engine.pool._max_overflow == 20  # type: ignore[attr-defined]
        assert _capacity(engine) == 25
    finally:
        await engine.dispose()


async def test_pool_unlimited_phase_uses_full_cap_sqlite(tmp_path) -> None:
    """Phase 0 (aucune limite de phase) : le pool est une borne finie et
    utilise le plafond backend complet, 100 + 50 = 150 sur SQLite, avec un
    timeout de 120 s. Aucune promesse de connexions infinies."""
    engine = make_engine(_settings(f"sqlite+aiosqlite:///{tmp_path / 'unlimited.db'}", phase=0, arc=2))
    try:
        assert engine.pool.size() == 100
        assert engine.pool._max_overflow == 50  # type: ignore[attr-defined]
        assert _capacity(engine) == 150
        assert _pool_timeout(engine) == 120.0
    finally:
        await engine.dispose()


async def test_pool_unlimited_phase_uses_full_cap_postgres() -> None:
    """Phase 0 sur PostgreSQL : plafond backend complet 20 + 20 = 40, timeout
    60 s ; au-dela les unites patientent puis peuvent echouer."""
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
    """PostgreSQL partage `max_connections` : le pool reste modeste (20 + 20)
    meme a phase 50 ; au-dela, les sessions patientent sur le pool."""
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
    """URL explicite sans `Settings` (tests, outillage) : defauts surs 10 + 20
    et timeout 30, independants de l'environnement du processus."""
    engine = make_engine(url=f"sqlite+aiosqlite:///{tmp_path / 'explicit.db'}")
    try:
        assert engine.pool.size() == 10
        assert engine.pool._max_overflow == 20  # type: ignore[attr-defined]
        assert _capacity(engine) == 30
        assert _pool_timeout(engine) == 30.0
    finally:
        await engine.dispose()


async def test_pool_settings_none_uses_get_settings(tmp_path, monkeypatch) -> None:
    """`make_engine()` sans URL ni Settings resout `get_settings()` et derive le
    pool depuis les reglages effectifs."""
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
    """Le log de demarrage est emis une seule fois, sans URL ni secret."""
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
    """Phase 0 avec un petit plafond monkeypatche (2 + 1 = 3) : 8 sessions
    courtes passent toutes sans timeout et le nombre de sessions simultanees ne
    depasse jamais la capacite (le pool fournit l'attente, pas un semaphore)."""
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
    """Capacite 1 : un second checkout attend puis reussit apres la liberation
    du premier, dans le timeout du pool (pas de deadlock)."""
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
    """Capacite 1 avec un timeout court : le second checkout echoue avec le
    timeout QueuePool documente, pas un deadlock."""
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
    """Regression du rapport `QueuePool limit of size 10 overflow 20 reached`.

    L'ancien pool code en dur (10 + 20 = 30) leve un timeout au 31e checkout
    concurrent ; le pool derive de `llm_phase_concurrency=50, arc=2` sert 50
    sessions simultanees (capacite 120 pour une pointe de 102).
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
