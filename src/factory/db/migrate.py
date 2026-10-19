"""Migrations Alembic — exécution programmatique (production PostgreSQL).

`ensure_schema` (create_all) reste la convenance du dev SQLite ; en PostgreSQL le
schéma est **versionné par Alembic**. Ce module rend l'upgrade exécutable depuis la
CLI (`translate-factory migrate`) et au démarrage des services longs (`web`,
`worker`) : c'est lui qui a manqué lors de la mise à jour 0010 (colonne
`works.archived_at` absente → 500 sur chaque requête).

Idempotent : `alembic upgrade head` ne fait rien quand le schéma est à jour. Un
verrou advisory PostgreSQL borne l'exécution à une migration simultanée (web +
worker démarrés ensemble).
"""

from __future__ import annotations

import asyncio
from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, text
from sqlalchemy.ext.asyncio import AsyncEngine
from sqlalchemy.pool import NullPool

from factory.config import Settings

# Identifiant arbitraire du verrou advisory (unique au projet).
ADVISORY_LOCK_KEY = 727_601


def alembic_config(settings: Settings) -> Config:
    # `factory/db/migrations` est un répertoire Alembic (pas forcément un paquet
    # Python) : on le localise relativement à ce module.
    cfg = Config()
    cfg.set_main_option("script_location", str(Path(__file__).resolve().parent / "migrations"))
    cfg.set_main_option("sqlalchemy.url", settings.db_url)
    return cfg


def _upgrade(settings: Settings) -> None:
    cfg = alembic_config(settings)
    backend = settings.db_url.split("+", 1)[0]
    if backend.startswith("postgresql"):
        # Verrou advisory par session (NullPool : une connexion = une session) :
        # seul un upgrade à la fois, même si web et worker démarrent ensemble.
        lock_engine = create_engine(settings.db_url, poolclass=NullPool, future=True)
        try:
            with lock_engine.connect() as conn:
                conn.execute(text("SELECT pg_advisory_lock(:key)"), {"key": ADVISORY_LOCK_KEY})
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
    """Applique les migrations en attente (synchrone)."""
    _upgrade(settings)


async def upgrade_schema(settings: Settings) -> None:
    """Applique les migrations en attente hors du loop (idempotent)."""
    await asyncio.to_thread(_upgrade, settings)


async def prepare_schema(engine: AsyncEngine, settings: Settings) -> None:
    """Schéma prêt : `create_all` en dev SQLite, Alembic partout ailleurs.

    C'est l'entrée utilisée par les services longs (`web`, `worker`) : une base
    PostgreSQL en retard sur le code est mise à jour au démarrage, plus jamais
    source de 500 (`works.archived_at` absente après la migration 0010).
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
