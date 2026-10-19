"""Migrations Alembic (W6) — exécution programmatique, idempotence, câblage.

Le scénario de production visé : une base PostgreSQL au niveau de code inférieur
(ex. `0009`) est mise à niveau vers `head` — c'est le défaut qui avait laissé
`works.archived_at` absente et fait échouer l'import d'œuvre en 500. La chaîne
complète (0001→0010) n'est exécutable que sur PostgreSQL (0004 utilise
`ALTER COLUMN ... TYPE`) : le test d'intégration est conditionné par
`FACTORY_TEST_PG_URL` (DSN du serveur de test, base jetable créée puis supprimée).
"""

from __future__ import annotations

import os
import uuid
from pathlib import Path
from unittest.mock import patch

import pytest
from sqlalchemy import create_engine, inspect, text

from factory.config import Settings
from factory.db.migrate import alembic_config, upgrade_schema_sync


def test_alembic_config_points_at_migrations_dir() -> None:
    settings = Settings(db_url="postgresql+psycopg://factory:factory@localhost/factory")
    cfg = alembic_config(settings)
    script_location = cfg.get_main_option("script_location")
    assert script_location is not None
    assert Path(script_location).is_dir()
    assert (Path(script_location) / "env.py").is_file()
    assert cfg.get_main_option("sqlalchemy.url") == settings.db_url


def test_upgrade_delegates_to_alembic_head(tmp_path: Path) -> None:
    settings = Settings(db_url=f"sqlite+aiosqlite:///{tmp_path / 'noop.db'}")
    with patch("factory.db.migrate.command.upgrade") as upgrade:
        upgrade_schema_sync(settings)
    upgrade.assert_called_once()
    assert upgrade.call_args.args[1] == "head"


def _psycopg_url(url: str) -> str:
    return url.replace("postgresql://", "postgresql+psycopg://")


def test_upgrade_schema_on_postgresql() -> None:
    dsn = os.environ.get("FACTORY_TEST_PG_URL")
    if not dsn:
        pytest.skip("FACTORY_TEST_PG_URL absent (chaîne complète : PostgreSQL uniquement)")
    dsn = _psycopg_url(dsn)
    name = f"factory_migrate_{uuid.uuid4().hex[:10]}"
    admin = create_engine(dsn, isolation_level="AUTOCOMMIT", future=True)
    try:
        with admin.connect() as conn:
            conn.execute(text(f'CREATE DATABASE "{name}"'))
    finally:
        admin.dispose()

    db_url = dsn.rsplit("/", 1)[0] + f"/{name}"
    settings = Settings(db_url=db_url)
    try:
        upgrade_schema_sync(settings)
        # Idempotence : un second upgrade ne change rien.
        upgrade_schema_sync(settings)

        engine = create_engine(settings.db_url, future=True)
        try:
            with engine.connect() as conn:
                works = {c["name"] for c in inspect(conn).get_columns("works")}
                facts = {c["name"] for c in inspect(conn).get_columns("character_facts")}
                version = conn.execute(text("SELECT version_num FROM alembic_version")).scalar_one()
        finally:
            engine.dispose()
        assert "archived_at" in works
        assert "supersedes_id" in facts
        assert version is not None
    finally:
        admin = create_engine(dsn, isolation_level="AUTOCOMMIT", future=True)
        try:
            with admin.connect() as conn:
                conn.execute(text(f'DROP DATABASE IF EXISTS "{name}"'))
        finally:
            admin.dispose()
