"""Fixtures partagées : base SQLite fichier (async) pour les tests.

Un **fichier** (et non la mémoire) avec une connexion par session : les tests
web/orchestration exécutent des écritures concurrentes (tâche de job + requête
HTTP) — avec `StaticPool` toutes les sessions partageaient la même connexion, et
un rollback implicite d'une session effaçait les écritures non commitées des
autres. `timeout` absorbe la contention d'écriture SQLite.
"""

from __future__ import annotations

import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from factory.db.orm import Base


@pytest_asyncio.fixture
async def engine(tmp_path):
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{tmp_path / 'test.db'}",
        connect_args={"timeout": 30},
    )
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield engine
    await engine.dispose()


@pytest_asyncio.fixture
async def session(engine) -> AsyncSession:
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as session:
        yield session
