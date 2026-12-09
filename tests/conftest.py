"""Shared fixtures: file-based SQLite database (async) for the tests.

A **file** (not memory) with one connection per session: the web/orchestration
tests perform concurrent writes (job task + HTTP request) - with `StaticPool`
all sessions shared the same connection, and an implicit rollback of one
session erased the uncommitted writes of the others. `timeout` absorbs
SQLite write contention.

Foreign key constraints are **enforced** (`PRAGMA foreign_keys=ON`):
SQLite ignores them by default, which masked the violations that PostgreSQL
rejects (e.g. deleting a work referenced by `jobs`).
"""

from __future__ import annotations

import os

import pytest_asyncio
from hypothesis import settings
from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from factory.db.orm import Base

settings.register_profile(
    "ci",
    derandomize=True,
    database=None,
    max_examples=200,
)
settings.register_profile("explore", max_examples=5000)
settings.load_profile(os.getenv("HYPOTHESIS_PROFILE", "ci"))


@pytest_asyncio.fixture
async def engine(tmp_path):
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{tmp_path / 'test.db'}",
        connect_args={"timeout": 30},
    )

    @event.listens_for(engine.sync_engine, "connect")
    def _enforce_foreign_keys(dbapi_connection, _record) -> None:  # type: ignore[no-untyped-def]
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield engine
    await engine.dispose()


@pytest_asyncio.fixture
async def session_factory(engine):
    """Session factory on the same engine as `session` (parallel LLM units)."""
    return async_sessionmaker(engine, expire_on_commit=False)


@pytest_asyncio.fixture
async def session(engine) -> AsyncSession:
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as session:
        yield session
