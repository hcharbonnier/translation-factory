"""Fixtures partagées : base SQLite fichier (async) pour les tests.

Un **fichier** (et non la mémoire) avec une connexion par session : les tests
web/orchestration exécutent des écritures concurrentes (tâche de job + requête
HTTP) — avec `StaticPool` toutes les sessions partageaient la même connexion, et
un rollback implicite d'une session effaçait les écritures non commitées des
autres. `timeout` absorbe la contention d'écriture SQLite.

Les contraintes de clé étrangère sont **appliquées** (`PRAGMA foreign_keys=ON`) :
SQLite les ignore par défaut, ce qui masquait les violations que PostgreSQL
refuse (ex. suppression d'une œuvre référencée par `jobs`).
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
    """Fabrique de sessions du même engine que `session` (unités LLM parallèles)."""
    return async_sessionmaker(engine, expire_on_commit=False)


@pytest_asyncio.fixture
async def session(engine) -> AsyncSession:
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as session:
        yield session
