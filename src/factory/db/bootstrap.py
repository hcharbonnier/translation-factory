"""Resolution of the effective settings before sizing the pool (D-M23).

`make_engine` sizes its pool from `llm_phase_concurrency` and
`arc_concurrency`. These values live in `app_settings` (the database takes
precedence over `.env`, D-M23), but the database can only be read once an
engine is created. This module closes the loop: a bootstrap engine (default
pool, no startup log) prepares the schema idempotently (`app_settings` exists),
reads `effective_settings`, then is always released. The real engine of the
long-lived services (`web`, Temporal worker, CLI jobs) is then created from the
resolved settings, so the pool reflects the administrative configuration and
not `.env` alone.

The schema is prepared by `prepare_schema`: `create_all` in SQLite dev, Alembic
in PostgreSQL (idempotent). `_run_job` therefore also migrates the PostgreSQL
schema at startup, where the old path only called `ensure_schema` (no effect
outside SQLite) - the behavior now matches that of `web` and the worker.

The one-off CLI commands (rejudge, A/B, repair-eval, etc.) create neither a
`JobManager` nor a long-lived engine: they pass their environment `Settings` to
the pipelines, so their concurrency and their pool stay consistent and they are
outside this path.

Assumes a persistent database (SQLite file or PostgreSQL): an `:memory:` engine
would lose its schema between bootstrap and the real engine. The pool is sized
once at startup; a later increase of `llm_phase_concurrency` in the database
takes effect for concurrency but not for the pool size before a restart (excess
sessions wait up to `pool_timeout`).
"""

from __future__ import annotations

from typing import cast

from factory.config import Settings, get_settings
from factory.db.engine import make_engine, make_session_factory, session_scope
from factory.db.migrate import prepare_schema
from factory.llm.config_store import effective_settings


async def resolve_effective_settings(settings: Settings | None = None) -> Settings:
    """Return the effective settings (database before `.env`), schema prepared.

    A dedicated bootstrap engine prepares the schema (idempotent: `create_all`
    in SQLite dev, Alembic in PostgreSQL), reads `effective_settings`, then is
    always released - no connection stays open. No write outside schema
    preparation, no setting change. On a new database without an `app_settings`
    row, the values of `settings` (thus `.env`) are returned as is.
    """
    base = settings if settings is not None else get_settings()
    # Default pool: bootstrap only serves to prepare the schema and read
    # a few rows; the startup log is reserved for the real engine, which
    # alone reflects the effective sizing.
    bootstrap = make_engine(base, log_pool_config=False)
    try:
        await prepare_schema(bootstrap, base)
        sessions = make_session_factory(bootstrap)
        async with session_scope(sessions) as session:
            return cast(Settings, await effective_settings(session, base))
    finally:
        await bootstrap.dispose()
