"""Engine asynchrone SQLAlchemy (psycopg en production, aiosqlite en tests)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine

from factory.config import Settings, get_settings
from factory.db.orm import Base


def make_engine(settings: Settings | None = None, url: str | None = None) -> AsyncEngine:
    resolved_url = url or (settings or get_settings()).db_url
    # Pool dimensionné pour les fan-out parallèles (sessions par unité LLM) :
    # pointe ≈ `arc_concurrency × (1 + llm_phase_concurrency)` côté traduction
    # (chapitre + passes du juge), ≈ `llm_phase_concurrency + arcs_actifs` côté
    # résumés. Avec les défauts (2 × 5 = 10) ; une valeur de phase élevée doit
    # rester sous ce plafond, sinon attendre une connexion du pool (30 s).
    return create_async_engine(resolved_url, future=True, pool_size=10, max_overflow=20)


def make_session_factory(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(engine, expire_on_commit=False)


#: Colonnes ajoutées par les migrations Alembic, rejouées en dev SQLite
#: (`create_all` ne modifie pas les tables déjà présentes : une base dev en
#: retard casserait chaque requête, cf. incident `works.archived_at`).
#: Une migration qui ajoute une colonne doit être rejouée ici —
#: (table, colonne, DDL, correctifs de données) ; idempotent.
SQLITE_COLUMN_PATCHES: tuple[tuple[str, str, str, tuple[str, ...]], ...] = (
    (
        "llm_models",
        "active",
        "ALTER TABLE llm_models ADD COLUMN active BOOLEAN NOT NULL DEFAULT 0",
        # MÃªme contrat que la migration `0018` : seules les saisies manuelles
        # Ã©taient des choix explicites de l'admin.
        ("UPDATE llm_models SET active = 1 WHERE source = 'manual'",),
    ),
    (
        "works",
        "job_lock_seq",
        "ALTER TABLE works ADD COLUMN job_lock_seq INTEGER NOT NULL DEFAULT 0",
        (),
    ),
    (
        "runs",
        "coverage",
        "ALTER TABLE runs ADD COLUMN coverage JSON",
        (),
    ),
    (
        "term_decisions",
        "confidence",
        "ALTER TABLE term_decisions ADD COLUMN confidence REAL",
        (),
    ),
    (
        "qa_results",
        "score_version",
        "ALTER TABLE qa_results ADD COLUMN score_version VARCHAR(32)",
        (),
    ),
)


async def ensure_schema(engine: AsyncEngine) -> None:
    """Crée le schéma s'il est absent (convenance dev SQLite).

    En production (PostgreSQL), le schéma est géré par Alembic (`alembic upgrade head`).
    """
    if engine.url.get_backend_name() != "sqlite":
        return
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        for table, column, ddl, fixes in SQLITE_COLUMN_PATCHES:
            result = await conn.exec_driver_sql(f'PRAGMA table_info("{table}")')
            existing = {row["name"] for row in result.mappings()}
            if column in existing:
                continue
            await conn.exec_driver_sql(ddl)
            for fix in fixes:
                await conn.exec_driver_sql(fix)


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
