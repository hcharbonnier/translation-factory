"""Moteur SQLite dev/pilote : pragmas de concurrence (WAL, timeout de verrou)."""

from __future__ import annotations

from factory.db.engine import ensure_schema, make_engine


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
