"""Moteur SQLite dev/pilote : pragmas de concurrence (WAL, timeout de verrou),
rattrapage des colonnes de migration (`SQLITE_COLUMN_PATCHES`)."""

from __future__ import annotations

from factory.db.engine import (
    SQLITE_COLUMN_PATCHES,
    SQLITE_INDEX_PATCHES,
    ensure_schema,
    make_engine,
)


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
