"""Engine asynchrone SQLAlchemy (psycopg en production, aiosqlite en tests)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine

from factory.config import Settings, get_settings
from factory.db.orm import Base


def make_engine(settings: Settings | None = None, url: str | None = None) -> AsyncEngine:
    resolved_url = url or (settings or get_settings()).db_url
    return create_async_engine(resolved_url, future=True)


def make_session_factory(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(engine, expire_on_commit=False)


async def ensure_schema(engine: AsyncEngine) -> None:
    """Crée le schéma s'il est absent (convenance dev SQLite).

    En production (PostgreSQL), le schéma est géré par Alembic (`alembic upgrade head`).
    """
    if engine.url.get_backend_name() == "sqlite":
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)


@asynccontextmanager
async def session_scope(
    session_factory: async_sessionmaker[AsyncSession],
) -> AsyncIterator[AsyncSession]:
    async with session_factory() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise
