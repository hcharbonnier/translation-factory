"""Alembic migrations - programmatic execution (PostgreSQL production).

`ensure_schema` (create_all) remains the SQLite dev convenience; in PostgreSQL the
schema is **versioned by Alembic**. This module makes the upgrade runnable from the
CLI (`translate-factory migrate`) and at the startup of the long-lived services (`web`,
`worker`): it is what was missing during the 0010 update (column
`works.archived_at` absent -> 500 on every query).

Idempotent: `alembic upgrade head` does nothing when the schema is up to date. A
PostgreSQL advisory lock bounds execution to a single simultaneous migration (web +
worker started together).
"""

from __future__ import annotations

import asyncio
import time
from logging import getLogger
from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, text
from sqlalchemy.ext.asyncio import AsyncEngine
from sqlalchemy.pool import NullPool

from factory.config import Settings

log = getLogger(__name__)

# Arbitrary advisory lock identifier (unique to the project).
ADVISORY_LOCK_KEY = 727_601


def alembic_config(settings: Settings) -> Config:
    # `factory/db/migrations` is an Alembic directory (not necessarily a Python
    # package): it is located relative to this module.
    cfg = Config()
    cfg.set_main_option("script_location", str(Path(__file__).resolve().parent / "migrations"))
    cfg.set_main_option("sqlalchemy.url", settings.db_url)
    return cfg


def _upgrade(settings: Settings) -> None:
    cfg = alembic_config(settings)
    backend = settings.db_url.split("+", 1)[0]
    if backend.startswith("postgresql"):
        # **Per-session** advisory lock (NullPool: one connection = one
        # session): only one upgrade at a time, even if web and worker
        # start together.
        #
        # The lock connection runs in **autocommit** and only waits in
        # `pg_try_advisory_lock` + sleep: it must never stay in an
        # open transaction - neither while waiting for the lock, nor during the upgrade.
        # An idle-in-transaction session retains its `backend_xmin`, and the
        # `CREATE INDEX CONCURRENTLY` (0016/0017) wait for the end of any
        # transaction older than the build: blocked on the upgrade
        # itself, they waited indefinitely without consuming CPU.
        lock_engine = create_engine(
            settings.db_url, poolclass=NullPool, future=True, isolation_level="AUTOCOMMIT"
        )
        try:
            with lock_engine.connect() as conn:
                waiting = False
                while not conn.execute(
                    text("SELECT pg_try_advisory_lock(:key)"), {"key": ADVISORY_LOCK_KEY}
                ).scalar():
                    if not waiting:
                        waiting = True
                        log.info("migrations déjà en cours ailleurs — attente du verrou advisory…")
                    time.sleep(0.5)
                try:
                    command.upgrade(cfg, "head")
                finally:
                    conn.execute(
                        text("SELECT pg_advisory_unlock(:key)"), {"key": ADVISORY_LOCK_KEY}
                    )
        finally:
            lock_engine.dispose()
    else:
        command.upgrade(cfg, "head")


def upgrade_schema_sync(settings: Settings) -> None:
    """Apply the pending migrations (synchronous)."""
    _upgrade(settings)


async def upgrade_schema(settings: Settings) -> None:
    """Apply the pending migrations outside the loop (idempotent)."""
    await asyncio.to_thread(_upgrade, settings)


async def prepare_schema(engine: AsyncEngine, settings: Settings) -> None:
    """Schema ready: `create_all` in SQLite dev, Alembic everywhere else.

    This is the entry point used by the long-lived services (`web`, `worker`): a
    PostgreSQL database lagging behind the code is updated at startup, no longer
    a source of 500 (`works.archived_at` absent after migration 0010).
    """
    if engine.url.get_backend_name() == "sqlite":
        from factory.db.engine import ensure_schema

        await ensure_schema(engine)
    else:
        await upgrade_schema(settings)


__all__ = [
    "alembic_config",
    "prepare_schema",
    "upgrade_schema",
    "upgrade_schema_sync",
]
