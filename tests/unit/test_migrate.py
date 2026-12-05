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


def test_ensure_schema_completes_missing_columns_dev_sqlite(tmp_path: Path) -> None:
    """Dev SQLite : `create_all` ne modifie pas les tables existantes — la colonne
    de la migration `0018` (`llm_models.active`) doit être rejouée avec son
    correctif de données (les saisies manuelles sont des choix d'admin)."""
    import asyncio

    from sqlalchemy.ext.asyncio import create_async_engine

    from factory.db.engine import ensure_schema

    db = tmp_path / "dev.db"
    setup = create_engine(f"sqlite:///{db}", future=True)
    try:
        with setup.begin() as conn:
            conn.execute(
                text(
                    "CREATE TABLE llm_models ("
                    " id INTEGER PRIMARY KEY AUTOINCREMENT,"
                    " backend_id VARCHAR(64) NOT NULL,"
                    " model_name VARCHAR(256) NOT NULL,"
                    " source VARCHAR(16) NOT NULL,"
                    " context_window INTEGER,"
                    " supports_structured_output BOOLEAN,"
                    " reasoning_options JSON,"
                    " thinking BOOLEAN,"
                    " reasoning_effort VARCHAR(16),"
                    " reasoning_budget INTEGER,"
                    " raw JSON,"
                    " fetched_at DATETIME)"
                )
            )
            conn.execute(
                text(
                    "INSERT INTO llm_models (backend_id, model_name, source) "
                    "VALUES ('b', 'm/manual', 'manual')"
                )
            )
            conn.execute(
                text(
                    "INSERT INTO llm_models (backend_id, model_name, source) "
                    "VALUES ('b', 'm/auto', 'provider')"
                )
            )
    finally:
        setup.dispose()

    async def run() -> None:
        engine = create_async_engine(f"sqlite+aiosqlite:///{db}")
        try:
            await ensure_schema(engine)
        finally:
            await engine.dispose()

    def read_state() -> tuple[set[str], dict[str, int]]:
        check = create_engine(f"sqlite:///{db}", future=True)
        try:
            with check.connect() as conn:
                columns = {
                    row[1] for row in conn.exec_driver_sql("PRAGMA table_info(llm_models)")
                }
                states = {
                    row[0]: row[1]
                    for row in conn.exec_driver_sql("SELECT model_name, active FROM llm_models")
                }
            return columns, states
        finally:
            check.dispose()

    asyncio.run(run())
    columns, states = read_state()
    assert "active" in columns
    assert states == {"m/manual": 1, "m/auto": 0}, "la migration 0018 est rejouée telle quelle"
    # Idempotence : rejouer le complément ne casse rien.
    asyncio.run(run())
    assert read_state() == (columns, states)


def test_ensure_schema_replays_0023_0029_on_legacy_sqlite(tmp_path: Path) -> None:
    """Une base dev SQLite anterieure a la chaine `0023`-`0029` doit atteindre le
    schema d'une base neuve via `ensure_schema` seul : la colonne `temperature`
    de `0027` (absente des correctifs historiques) et l'index composite `0029`
    (qu'un `create_all` sur une table existante ne cree jamais)."""
    import asyncio

    from sqlalchemy.ext.asyncio import create_async_engine

    from factory.db.engine import ensure_schema

    db = tmp_path / "legacy-chain.db"
    setup = create_engine(f"sqlite:///{db}", future=True)
    try:
        with setup.begin() as conn:
            # `llm_roles` avant `0027` (sans `temperature`).
            conn.execute(
                text(
                    "CREATE TABLE llm_roles ("
                    " role VARCHAR(32) PRIMARY KEY,"
                    " backend_id VARCHAR(64) NOT NULL,"
                    " model VARCHAR(256) NOT NULL,"
                    " max_token INTEGER,"
                    " effort_ladder JSON,"
                    " output_mode VARCHAR(16) NOT NULL DEFAULT 'tool_call',"
                    " updated_at DATETIME NOT NULL,"
                    " updated_by INTEGER)"
                )
            )
            # `audit_findings` avant `0029` (colonnes de `0028`, sans l'index
            # composite que la migration ajoute).
            conn.execute(
                text(
                    "CREATE TABLE audit_findings ("
                    " id INTEGER PRIMARY KEY AUTOINCREMENT,"
                    " work_id VARCHAR(32) NOT NULL,"
                    " round INTEGER NOT NULL,"
                    " kind VARCHAR(32) NOT NULL,"
                    " severity VARCHAR(16) NOT NULL,"
                    " entity_id VARCHAR(40),"
                    " segment_id VARCHAR(56),"
                    " details TEXT NOT NULL,"
                    " status VARCHAR(16) NOT NULL,"
                    " created_at DATETIME NOT NULL)"
                )
            )
            conn.execute(
                text(
                    "INSERT INTO audit_findings "
                    "(work_id, round, kind, severity, details, status, created_at) "
                    "VALUES ('w1', 1, 'style', 'warning', 'd', 'reported', '2026-12-01')"
                )
            )
    finally:
        setup.dispose()

    async def run() -> None:
        engine = create_async_engine(f"sqlite+aiosqlite:///{db}")
        try:
            await ensure_schema(engine)
        finally:
            await engine.dispose()

    def read_state() -> tuple[set[str], set[str], int]:
        check = create_engine(f"sqlite:///{db}", future=True)
        try:
            with check.connect() as conn:
                temp_columns = {
                    row[1] for row in conn.exec_driver_sql("PRAGMA table_info(llm_roles)")
                }
                indexes = {
                    row[1] for row in conn.exec_driver_sql("PRAGMA index_list(audit_findings)")
                }
                rows = conn.exec_driver_sql("SELECT COUNT(*) FROM audit_findings").scalar_one()
            return temp_columns, indexes, rows
        finally:
            check.dispose()

    asyncio.run(run())
    columns, indexes, rows = read_state()
    assert "temperature" in columns, "la colonne de la migration 0027 est rejouee"
    assert "ix_audit_findings_work_round" in indexes, (
        "l'index de la migration 0029 est rejoue sur une base existante"
    )
    assert rows == 1, "le rattrapage ne detruit pas les donnees"
    # Idempotence : un second passage ne duplique ni colonne ni index.
    asyncio.run(run())
    assert read_state() == (columns, indexes, rows)


def test_ensure_schema_backfills_role_reasoning_from_model_sqlite(tmp_path: Path) -> None:
    """0030 : le mode de raisonnement passe du modele au role.

    Une base dev SQLite anterieure recoit les trois colonnes et un backfill
    unique depuis le modele affecte ; une affectation orpheline reste `NULL`
    (jamais une valeur inventee). Rejouer `ensure_schema` ne change plus rien.
    """
    import asyncio

    from sqlalchemy.ext.asyncio import create_async_engine

    from factory.db.engine import ensure_schema

    db = tmp_path / "legacy-reasoning.db"
    setup = create_engine(f"sqlite:///{db}", future=True)
    try:
        with setup.begin() as conn:
            conn.execute(
                text(
                    "CREATE TABLE llm_models ("
                    " id INTEGER PRIMARY KEY AUTOINCREMENT,"
                    " backend_id VARCHAR(64) NOT NULL,"
                    " model_name VARCHAR(256) NOT NULL,"
                    " source VARCHAR(16) NOT NULL,"
                    " thinking BOOLEAN,"
                    " reasoning_effort VARCHAR(16),"
                    " reasoning_budget INTEGER)"
                )
            )
            conn.execute(
                text(
                    "INSERT INTO llm_models "
                    "(backend_id, model_name, source, thinking, reasoning_effort, reasoning_budget) "
                    "VALUES ('b', 'm/think', 'provider', 1, 'high', NULL)"
                )
            )
            conn.execute(
                text(
                    "CREATE TABLE llm_roles ("
                    " role VARCHAR(32) PRIMARY KEY,"
                    " backend_id VARCHAR(64) NOT NULL,"
                    " model VARCHAR(256) NOT NULL,"
                    " max_token INTEGER,"
                    " temperature FLOAT,"
                    " effort_ladder JSON,"
                    " output_mode VARCHAR(16) NOT NULL DEFAULT 'tool_call',"
                    " updated_at DATETIME NOT NULL,"
                    " updated_by INTEGER)"
                )
            )
            conn.execute(
                text(
                    "INSERT INTO llm_roles (role, backend_id, model, updated_at) "
                    "VALUES ('judge', 'b', 'm/think', '2026-12-01')"
                )
            )
            conn.execute(
                text(
                    "INSERT INTO llm_roles (role, backend_id, model, updated_at) "
                    "VALUES ('translator', 'b', 'm/missing', '2026-12-01')"
                )
            )
    finally:
        setup.dispose()

    async def run() -> None:
        engine = create_async_engine(f"sqlite+aiosqlite:///{db}")
        try:
            await ensure_schema(engine)
        finally:
            await engine.dispose()

    def read_state() -> tuple[set[str], tuple[object, ...], tuple[object, ...]]:
        check = create_engine(f"sqlite:///{db}", future=True)
        try:
            with check.connect() as conn:
                columns = {
                    row[1] for row in conn.exec_driver_sql("PRAGMA table_info(llm_roles)")
                }
                filled = conn.exec_driver_sql(
                    "SELECT thinking, reasoning_effort, reasoning_budget "
                    "FROM llm_roles WHERE role = 'judge'"
                ).fetchone()
                orphan = conn.exec_driver_sql(
                    "SELECT thinking, reasoning_effort, reasoning_budget "
                    "FROM llm_roles WHERE role = 'translator'"
                ).fetchone()
            return columns, tuple(filled), tuple(orphan)
        finally:
            check.dispose()

    asyncio.run(run())
    columns, filled, orphan = read_state()
    assert {"thinking", "reasoning_effort", "reasoning_budget"} <= columns
    assert filled == (1, "high", None), "backfill unique depuis le modele affecte"
    assert orphan == (None, None, None), "affectation orpheline : jamais inventee"
    asyncio.run(run())
    assert read_state() == (columns, filled, orphan), "rejeu idempotent"


def test_migration_0030_upgrades_and_downgrades_sqlite(tmp_path: Path) -> None:
    """La migration Alembic `0030` elle-meme, isolee sur SQLite.

    Une base stampée `0029` ne porte pas les colonnes ; `upgrade` les ajoute et
    backfille depuis le modele affecte ; `downgrade` les retire. C'est le chemin
    reel d'Alembic (pas seulement le rejeu `ensure_schema` du dev).
    """
    from alembic import command

    from factory.db.migrate import alembic_config

    db = tmp_path / "alembic-0030.db"
    setup = create_engine(f"sqlite:///{db}", future=True)
    try:
        with setup.begin() as conn:
            conn.execute(
                text(
                    "CREATE TABLE llm_models ("
                    " id INTEGER PRIMARY KEY AUTOINCREMENT,"
                    " backend_id VARCHAR(64) NOT NULL,"
                    " model_name VARCHAR(256) NOT NULL,"
                    " source VARCHAR(16) NOT NULL,"
                    " thinking BOOLEAN,"
                    " reasoning_effort VARCHAR(16),"
                    " reasoning_budget INTEGER)"
                )
            )
            conn.execute(
                text(
                    "INSERT INTO llm_models "
                    "(backend_id, model_name, source, thinking, reasoning_effort, reasoning_budget) "
                    "VALUES ('b', 'm/think', 'provider', 1, 'high', 2048)"
                )
            )
            conn.execute(
                text(
                    "CREATE TABLE llm_roles ("
                    " role VARCHAR(32) PRIMARY KEY,"
                    " backend_id VARCHAR(64) NOT NULL,"
                    " model VARCHAR(256) NOT NULL)"
                )
            )
            conn.execute(
                text(
                    "INSERT INTO llm_roles (role, backend_id, model) "
                    "VALUES ('judge', 'b', 'm/think')"
                )
            )
            conn.execute(
                text(
                    "INSERT INTO llm_roles (role, backend_id, model) "
                    "VALUES ('translator', 'b', 'm/orphan')"
                )
            )
            conn.execute(
                text(
                    "CREATE TABLE alembic_version ("
                    " version_num VARCHAR(32) NOT NULL PRIMARY KEY)"
                )
            )
            conn.execute(text("INSERT INTO alembic_version VALUES ('0029')"))
    finally:
        setup.dispose()

    settings = Settings(db_url=f"sqlite+aiosqlite:///{db}")
    cfg = alembic_config(settings)
    command.upgrade(cfg, "0030")

    def columns_and_rows() -> tuple[set[str], tuple[object, ...], tuple[object, ...]]:
        check = create_engine(f"sqlite:///{db}", future=True)
        try:
            with check.connect() as conn:
                columns = {
                    row[1] for row in conn.exec_driver_sql("PRAGMA table_info(llm_roles)")
                }
                filled = conn.exec_driver_sql(
                    "SELECT thinking, reasoning_effort, reasoning_budget "
                    "FROM llm_roles WHERE role = 'judge'"
                ).fetchone()
                orphan = conn.exec_driver_sql(
                    "SELECT thinking, reasoning_effort, reasoning_budget "
                    "FROM llm_roles WHERE role = 'translator'"
                ).fetchone()
                version = conn.exec_driver_sql(
                    "SELECT version_num FROM alembic_version"
                ).scalar_one()
            assert version == "0030"
            return columns, tuple(filled), tuple(orphan)
        finally:
            check.dispose()

    columns, filled, orphan = columns_and_rows()
    assert {"thinking", "reasoning_effort", "reasoning_budget"} <= columns
    assert filled == (1, "high", 2048)
    assert orphan == (None, None, None)

    command.downgrade(cfg, "0029")
    check = create_engine(f"sqlite:///{db}", future=True)
    try:
        with check.connect() as conn:
            columns_after = {
                row[1] for row in conn.exec_driver_sql("PRAGMA table_info(llm_roles)")
            }
            version = conn.exec_driver_sql(
                "SELECT version_num FROM alembic_version"
            ).scalar_one()
    finally:
        check.dispose()
    assert not ({"thinking", "reasoning_effort", "reasoning_budget"} & columns_after)
    assert version == "0029"


def test_migration_0031_upgrades_and_downgrades_sqlite(tmp_path: Path) -> None:
    """Debug des payloads LLM (0031) : colonnes nullables, upgrade/downgrade SQLite."""
    from alembic import command

    from factory.db.migrate import alembic_config

    db = tmp_path / "alembic-0031.db"
    setup = create_engine(f"sqlite:///{db}", future=True)
    try:
        with setup.begin() as conn:
            conn.execute(
                text(
                    "CREATE TABLE llm_calls ("
                    " id INTEGER PRIMARY KEY AUTOINCREMENT,"
                    " role VARCHAR(32) NOT NULL,"
                    " model VARCHAR(256) NOT NULL,"
                    " status VARCHAR(16) NOT NULL)"
                )
            )
            conn.execute(
                text(
                    "INSERT INTO llm_calls (role, model, status) "
                    "VALUES ('extractor', 'm/e', 'ok')"
                )
            )
            conn.execute(
                text(
                    "CREATE TABLE alembic_version ("
                    " version_num VARCHAR(32) NOT NULL PRIMARY KEY)"
                )
            )
            conn.execute(text("INSERT INTO alembic_version VALUES ('0030')"))
    finally:
        setup.dispose()

    settings = Settings(db_url=f"sqlite+aiosqlite:///{db}")
    cfg = alembic_config(settings)
    command.upgrade(cfg, "0031")

    debug_columns = {
        "request_payload",
        "response_payload",
        "request_bytes",
        "response_bytes",
        "thinking",
    }

    def read_state() -> tuple[set[str], tuple[object, ...], str]:
        check = create_engine(f"sqlite:///{db}", future=True)
        try:
            with check.connect() as conn:
                columns = {
                    row[1] for row in conn.exec_driver_sql("PRAGMA table_info(llm_calls)")
                }
                row = conn.exec_driver_sql(
                    "SELECT request_payload, response_payload, request_bytes, "
                    "response_bytes, thinking FROM llm_calls WHERE role = 'extractor'"
                ).fetchone()
                version = conn.exec_driver_sql(
                    "SELECT version_num FROM alembic_version"
                ).scalar_one()
            return columns, tuple(row), version
        finally:
            check.dispose()

    columns, row, version = read_state()
    assert debug_columns <= columns
    assert row == (None, None, None, None, None), "aucun backfill"
    assert version == "0031"

    command.downgrade(cfg, "0030")
    check = create_engine(f"sqlite:///{db}", future=True)
    try:
        with check.connect() as conn:
            columns_after = {
                row[1] for row in conn.exec_driver_sql("PRAGMA table_info(llm_calls)")
            }
            version_after = conn.exec_driver_sql(
                "SELECT version_num FROM alembic_version"
            ).scalar_one()
    finally:
        check.dispose()
    assert not (debug_columns & columns_after)
    assert version_after == "0030"


def test_migration_0032_upgrades_and_downgrades_sqlite(tmp_path: Path) -> None:
    """La migration `0032` elle-meme, isolee sur SQLite (additive, reversible).

    Une base stampée `0031` ne porte pas les colonnes de politique ; `upgrade`
    les ajoute nullables, les oeuvres existantes restent donc `auto` ; un
    `downgrade` les retire.
    """
    from alembic import command

    from factory.db.migrate import alembic_config

    db = tmp_path / "alembic-0032.db"
    setup = create_engine(f"sqlite:///{db}", future=True)
    try:
        with setup.begin() as conn:
            conn.execute(
                text("CREATE TABLE works (id VARCHAR(32) PRIMARY KEY, title VARCHAR(512))")
            )
            conn.execute(text("INSERT INTO works (id, title) VALUES ('w1', 'Existing')"))
            conn.execute(
                text(
                    "CREATE TABLE alembic_version ("
                    " version_num VARCHAR(32) NOT NULL PRIMARY KEY)"
                )
            )
            conn.execute(text("INSERT INTO alembic_version VALUES ('0031')"))
    finally:
        setup.dispose()

    settings = Settings(db_url=f"sqlite+aiosqlite:///{db}")
    cfg = alembic_config(settings)
    command.upgrade(cfg, "0032")

    def policy_state() -> tuple[set[str], tuple[object, ...]]:
        check = create_engine(f"sqlite:///{db}", future=True)
        try:
            with check.connect() as conn:
                columns = {
                    row[1] for row in conn.exec_driver_sql("PRAGMA table_info(works)")
                }
                row = conn.exec_driver_sql(
                    "SELECT translation_policy, translation_policy_origin "
                    "FROM works WHERE id = 'w1'"
                ).fetchone()
                version = conn.exec_driver_sql(
                    "SELECT version_num FROM alembic_version"
                ).scalar_one()
            assert version == "0032"
            return columns, tuple(row)
        finally:
            check.dispose()

    columns, existing = policy_state()
    assert {"translation_policy", "translation_policy_origin"} <= columns
    assert existing == (None, None), "oeuvre existante : NULL = auto, rien d'invente"

    command.downgrade(cfg, "0031")
    check = create_engine(f"sqlite:///{db}", future=True)
    try:
        with check.connect() as conn:
            columns_after = {
                row[1] for row in conn.exec_driver_sql("PRAGMA table_info(works)")
            }
            version = conn.exec_driver_sql(
                "SELECT version_num FROM alembic_version"
            ).scalar_one()
    finally:
        check.dispose()
    assert not ({"translation_policy", "translation_policy_origin"} & columns_after)
    assert version == "0031"


def test_migration_0033_upgrades_and_downgrades_sqlite(tmp_path: Path) -> None:
    """Provenance des appels (0033) : colonnes nullables, upgrade/downgrade SQLite.

    Une base stampee `0032` ne porte pas la provenance ; `upgrade` l'ajoute sans
    backfill (les lignes existantes restent `NULL`) ; `downgrade` la retire.
    """
    from alembic import command

    from factory.db.migrate import alembic_config

    db = tmp_path / "alembic-0033.db"
    setup = create_engine(f"sqlite:///{db}", future=True)
    try:
        with setup.begin() as conn:
            conn.execute(
                text(
                    "CREATE TABLE llm_calls ("
                    " id INTEGER PRIMARY KEY AUTOINCREMENT,"
                    " role VARCHAR(32) NOT NULL,"
                    " model VARCHAR(256) NOT NULL,"
                    " status VARCHAR(16) NOT NULL)"
                )
            )
            conn.execute(
                text(
                    "INSERT INTO llm_calls (role, model, status) "
                    "VALUES ('judge', 'm/j', 'ok')"
                )
            )
            conn.execute(
                text(
                    "CREATE TABLE alembic_version ("
                    " version_num VARCHAR(32) NOT NULL PRIMARY KEY)"
                )
            )
            conn.execute(text("INSERT INTO alembic_version VALUES ('0032')"))
    finally:
        setup.dispose()

    settings = Settings(db_url=f"sqlite+aiosqlite:///{db}")
    cfg = alembic_config(settings)
    command.upgrade(cfg, "0033")

    def provenance_state() -> tuple[set[str], tuple[object, ...], str]:
        check = create_engine(f"sqlite:///{db}", future=True)
        try:
            with check.connect() as conn:
                columns = {
                    row[1]
                    for row in conn.exec_driver_sql("PRAGMA table_info(llm_calls)")
                }
                row = conn.exec_driver_sql(
                    "SELECT job_id, chapter_id, window_id, pass_index, "
                    "judge_passes, batch_index, hard_window_reason "
                    "FROM llm_calls WHERE role = 'judge'"
                ).fetchone()
                version = conn.exec_driver_sql(
                    "SELECT version_num FROM alembic_version"
                ).scalar_one()
            return columns, tuple(row), version
        finally:
            check.dispose()

    columns, existing, version = provenance_state()
    expected = {
        "job_id",
        "chapter_id",
        "window_id",
        "pass_index",
        "judge_passes",
        "batch_index",
        "hard_window_reason",
    }
    assert expected <= columns
    assert existing == (None,) * 7, "ligne existante : provenance inconnue, rien d'invente"
    assert version == "0033"

    command.downgrade(cfg, "0032")
    check = create_engine(f"sqlite:///{db}", future=True)
    try:
        with check.connect() as conn:
            columns_after = {
                row[1] for row in conn.exec_driver_sql("PRAGMA table_info(llm_calls)")
            }
            version = conn.exec_driver_sql(
                "SELECT version_num FROM alembic_version"
            ).scalar_one()
    finally:
        check.dispose()
    assert not (expected & columns_after)
    assert version == "0032"


def test_migration_0034_adds_backend_rate_limit_sqlite(tmp_path: Path) -> None:
    """Debit par backend (0034) : colonne nullable, upgrade/downgrade SQLite.

    Une base stampee `0033` herite du reglage global : `upgrade` ajoute la
    colonne `NULL` sans backfill ; `downgrade` la retire.
    """
    from alembic import command

    from factory.db.migrate import alembic_config

    db = tmp_path / "alembic-0034.db"
    setup = create_engine(f"sqlite:///{db}", future=True)
    try:
        with setup.begin() as conn:
            conn.execute(
                text(
                    "CREATE TABLE llm_backends ("
                    " id VARCHAR(64) PRIMARY KEY,"
                    " name VARCHAR(120) NOT NULL,"
                    " provider VARCHAR(64) NOT NULL,"
                    " base_url VARCHAR(512) NOT NULL,"
                    " protocol VARCHAR(32) NOT NULL,"
                    " timeout_s FLOAT NOT NULL,"
                    " max_concurrency INTEGER NOT NULL,"
                    " enabled BOOLEAN NOT NULL)"
                )
            )
            conn.execute(
                text(
                    "INSERT INTO llm_backends "
                    "(id, name, provider, base_url, protocol, timeout_s, max_concurrency, enabled) "
                    "VALUES ('bk_0123456789ab', 'or', 'openrouter', 'https://x', "
                    "'openai_chat', 600.0, 0, 1)"
                )
            )
            conn.execute(
                text(
                    "CREATE TABLE alembic_version ("
                    " version_num VARCHAR(32) NOT NULL PRIMARY KEY)"
                )
            )
            conn.execute(text("INSERT INTO alembic_version VALUES ('0033')"))
    finally:
        setup.dispose()

    settings = Settings(db_url=f"sqlite+aiosqlite:///{db}")
    cfg = alembic_config(settings)
    command.upgrade(cfg, "0034")

    def state() -> tuple[set[str], object, str]:
        check = create_engine(f"sqlite:///{db}", future=True)
        try:
            with check.connect() as conn:
                columns = {
                    row[1]
                    for row in conn.exec_driver_sql("PRAGMA table_info(llm_backends)")
                }
                value = conn.exec_driver_sql(
                    "SELECT rate_limit_per_second FROM llm_backends "
                    "WHERE id = 'bk_0123456789ab'"
                ).scalar_one()
                version = conn.exec_driver_sql(
                    "SELECT version_num FROM alembic_version"
                ).scalar_one()
            return columns, value, version
        finally:
            check.dispose()

    columns, value, version = state()
    assert "rate_limit_per_second" in columns
    assert value is None, "les backends existants heritent du reglage global"
    assert version == "0034"

    command.downgrade(cfg, "0033")
    check = create_engine(f"sqlite:///{db}", future=True)
    try:
        with check.connect() as conn:
            columns_after = {
                row[1] for row in conn.exec_driver_sql("PRAGMA table_info(llm_backends)")
            }
            version = conn.exec_driver_sql(
                "SELECT version_num FROM alembic_version"
            ).scalar_one()
    finally:
        check.dispose()
    assert "rate_limit_per_second" not in columns_after
    assert version == "0033"


def test_ensure_schema_replays_0033_on_legacy_sqlite(tmp_path: Path) -> None:
    """Base dev anterieure a `0033` : le chemin dev (`ensure_schema`) ajoute les
    colonnes de provenance, sans backfill ni perte de donnees, et reste idempotent."""
    import asyncio

    from sqlalchemy.ext.asyncio import create_async_engine

    from factory.db.engine import ensure_schema

    db = tmp_path / "legacy-0033.db"
    setup = create_engine(f"sqlite:///{db}", future=True)
    try:
        with setup.begin() as conn:
            conn.execute(
                text(
                    "CREATE TABLE llm_calls ("
                    " id INTEGER PRIMARY KEY AUTOINCREMENT,"
                    " role VARCHAR(32) NOT NULL,"
                    " model VARCHAR(256) NOT NULL,"
                    " status VARCHAR(16) NOT NULL)"
                )
            )
            conn.execute(
                text(
                    "INSERT INTO llm_calls (role, model, status) "
                    "VALUES ('judge', 'm/j', 'ok')"
                )
            )
    finally:
        setup.dispose()

    async def run() -> None:
        engine = create_async_engine(f"sqlite+aiosqlite:///{db}")
        try:
            await ensure_schema(engine)
        finally:
            await engine.dispose()

    def read_state() -> tuple[set[str], tuple[object, ...]]:
        check = create_engine(f"sqlite:///{db}", future=True)
        try:
            with check.connect() as conn:
                columns = {
                    row[1]
                    for row in conn.exec_driver_sql("PRAGMA table_info(llm_calls)")
                }
                row = conn.exec_driver_sql(
                    "SELECT job_id, chapter_id, window_id, pass_index, "
                    "judge_passes, batch_index, hard_window_reason "
                    "FROM llm_calls WHERE role = 'judge'"
                ).fetchone()
            return columns, tuple(row)
        finally:
            check.dispose()

    asyncio.run(run())
    columns, existing = read_state()
    assert {
        "job_id",
        "chapter_id",
        "window_id",
        "pass_index",
        "judge_passes",
        "batch_index",
        "hard_window_reason",
    } <= columns
    assert existing == (None,) * 7, "aucun backfill"
    asyncio.run(run())
    assert read_state() == (columns, existing), "rejeu idempotent"


def test_ensure_schema_replays_0034_on_legacy_sqlite(tmp_path: Path) -> None:
    """Base dev anterieure a `0034` : le chemin dev (`ensure_schema`) ajoute
    `llm_backends.rate_limit_per_second`, sans backfill (les backends existants
    heritent du reglage global via `NULL`), sans perte de donnees, et reste
    idempotent."""
    import asyncio

    from sqlalchemy.ext.asyncio import create_async_engine

    from factory.db.engine import ensure_schema

    db = tmp_path / "legacy-0034.db"
    setup = create_engine(f"sqlite:///{db}", future=True)
    try:
        with setup.begin() as conn:
            conn.execute(
                text(
                    "CREATE TABLE llm_backends ("
                    " id VARCHAR(64) PRIMARY KEY,"
                    " name VARCHAR(120) NOT NULL,"
                    " provider VARCHAR(64) NOT NULL,"
                    " base_url VARCHAR(512) NOT NULL,"
                    " protocol VARCHAR(32) NOT NULL,"
                    " timeout_s FLOAT NOT NULL,"
                    " max_concurrency INTEGER NOT NULL,"
                    " enabled BOOLEAN NOT NULL)"
                )
            )
            conn.execute(
                text(
                    "INSERT INTO llm_backends "
                    "(id, name, provider, base_url, protocol, timeout_s, max_concurrency, enabled) "
                    "VALUES ('bk_0123456789ab', 'or', 'openrouter', 'https://x', "
                    "'openai_chat', 600.0, 0, 1)"
                )
            )
    finally:
        setup.dispose()

    async def run() -> None:
        engine = create_async_engine(f"sqlite+aiosqlite:///{db}")
        try:
            await ensure_schema(engine)
        finally:
            await engine.dispose()

    def read_state() -> tuple[dict[str, tuple[object, ...]], tuple[object, ...]]:
        check = create_engine(f"sqlite:///{db}", future=True)
        try:
            with check.connect() as conn:
                columns = {
                    row[1]: (row[2], row[3], row[4])
                    for row in conn.exec_driver_sql("PRAGMA table_info(llm_backends)")
                }
                row = conn.exec_driver_sql(
                    "SELECT name, base_url, rate_limit_per_second "
                    "FROM llm_backends WHERE id = 'bk_0123456789ab'"
                ).fetchone()
            return columns, tuple(row)
        finally:
            check.dispose()

    asyncio.run(run())
    columns, existing = read_state()
    # Parite avec la migration `0034` : `sa.Float()`, nullable, sans defaut.
    assert columns["rate_limit_per_second"] == ("FLOAT", 0, None), (
        "la colonne de la migration 0034 est rejouee avec le meme type"
    )
    assert existing == ("or", "https://x", None), (
        "donnees preservees, debit existant NULL = herite du reglage global"
    )
    # Idempotence : rejouer le complement ne casse rien.
    asyncio.run(run())
    assert read_state() == (columns, existing), "rejeu idempotent"


def test_ensure_schema_replays_0031_0032_on_legacy_sqlite(tmp_path: Path) -> None:
    """Base dev anterieure a `0031`/`0032` : le chemin dev (`ensure_schema`,
    sans Alembic) doit ajouter les colonnes de debug LLM et la politique de
    traduction, sans backfill ni perte de donnees, et rester idempotent."""
    import asyncio

    from sqlalchemy.ext.asyncio import create_async_engine

    from factory.db.engine import ensure_schema

    db = tmp_path / "legacy-0032.db"
    setup = create_engine(f"sqlite:///{db}", future=True)
    try:
        with setup.begin() as conn:
            conn.execute(
                text("CREATE TABLE works (id VARCHAR(32) PRIMARY KEY, title VARCHAR(512))")
            )
            conn.execute(text("INSERT INTO works (id, title) VALUES ('w1', 'Existing')"))
            conn.execute(
                text(
                    "CREATE TABLE llm_calls ("
                    " id INTEGER PRIMARY KEY AUTOINCREMENT,"
                    " role VARCHAR(32) NOT NULL,"
                    " model VARCHAR(256) NOT NULL,"
                    " status VARCHAR(16) NOT NULL)"
                )
            )
            conn.execute(
                text(
                    "INSERT INTO llm_calls (role, model, status) "
                    "VALUES ('extractor', 'm/e', 'ok')"
                )
            )
    finally:
        setup.dispose()

    async def run() -> None:
        engine = create_async_engine(f"sqlite+aiosqlite:///{db}")
        try:
            await ensure_schema(engine)
        finally:
            await engine.dispose()

    def read_state() -> dict[str, object]:
        check = create_engine(f"sqlite:///{db}", future=True)
        try:
            with check.connect() as conn:
                works = {
                    row[1]: (row[2], row[3], row[4])
                    for row in conn.exec_driver_sql("PRAGMA table_info(works)")
                }
                calls = {
                    row[1] for row in conn.exec_driver_sql("PRAGMA table_info(llm_calls)")
                }
                policy = conn.exec_driver_sql(
                    "SELECT translation_policy, translation_policy_origin "
                    "FROM works WHERE id = 'w1'"
                ).fetchone()
                debug = conn.exec_driver_sql(
                    "SELECT request_payload, response_payload, request_bytes, "
                    "response_bytes, thinking FROM llm_calls WHERE role = 'extractor'"
                ).fetchone()
            return {
                "works": works,
                "calls": calls,
                "policy": tuple(policy),
                "debug": tuple(debug),
            }
        finally:
            check.dispose()

    asyncio.run(run())
    state = read_state()
    works = state["works"]
    assert works["translation_policy"] == ("JSON", 0, None)
    assert works["translation_policy_origin"] == ("VARCHAR(64)", 0, None)
    assert state["policy"] == (None, None), "oeuvre existante : NULL = auto, rien d'invente"
    assert {
        "request_payload",
        "response_payload",
        "request_bytes",
        "response_bytes",
        "thinking",
    } <= state["calls"]
    assert state["debug"] == (None, None, None, None, None), "aucun backfill"
    asyncio.run(run())
    assert read_state() == state, "rejeu idempotent"


def test_ensure_schema_fresh_sqlite_has_policy_columns(tmp_path: Path) -> None:
    """Base dev neuve : `create_all` cree `works` avec les colonnes de `0032`
    et `0035` ; le rejeu des correctifs reste un no-op (aucune erreur de
    duplication)."""
    import asyncio

    from sqlalchemy.ext.asyncio import create_async_engine

    from factory.db.engine import ensure_schema

    db = tmp_path / "fresh-0032.db"

    async def run() -> None:
        engine = create_async_engine(f"sqlite+aiosqlite:///{db}")
        try:
            await ensure_schema(engine)
            await ensure_schema(engine)
        finally:
            await engine.dispose()

    asyncio.run(run())
    check = create_engine(f"sqlite:///{db}", future=True)
    try:
        with check.connect() as conn:
            works = {
                row[1]: (row[2], row[3], row[4])
                for row in conn.exec_driver_sql("PRAGMA table_info(works)")
            }
    finally:
        check.dispose()
    # Parite avec la base mise a niveau : memes types, nullabilite et defaut.
    assert works["translation_policy"] == ("JSON", 0, None)
    assert works["translation_policy_origin"] == ("VARCHAR(64)", 0, None)
    assert works["translation_policy_confirmed_at"] == ("DATETIME", 0, None)


def test_alembic_has_a_single_head_with_0035() -> None:
    """Une seule tete Alembic ; `0035` est dans sa lignee (pas de fork 0036).

    Le test reste valable apres l'ajout d'une migration ulterieure : il verifie
    l'absence de tete divergente et la presence de `0035` dans l'ascendance.
    Aujourd'hui la tete unique est `0035` (verifie par `alembic heads`).
    """
    from alembic.script import ScriptDirectory

    settings = Settings(db_url="sqlite+aiosqlite:///:memory:")
    cfg = alembic_config(settings)
    script = ScriptDirectory.from_config(cfg)
    heads = script.get_heads()
    assert len(heads) == 1, f"tetes Alembic divergentes : {heads}"
    lineage = {revision.revision for revision in script.iterate_revisions(heads[0], "base")}
    assert "0035" in lineage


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
                calls = {c["name"] for c in inspect(conn).get_columns("llm_calls")}
                version = conn.execute(text("SELECT version_num FROM alembic_version")).scalar_one()
        finally:
            engine.dispose()
        assert "archived_at" in works
        assert "translation_policy_confirmed_at" in works
        assert "supersedes_id" in facts
        assert {
            "request_payload",
            "response_payload",
            "request_bytes",
            "response_bytes",
            "thinking",
        } <= calls
        assert version is not None
    finally:
        admin = create_engine(dsn, isolation_level="AUTOCOMMIT", future=True)
        try:
            with admin.connect() as conn:
                conn.execute(text(f'DROP DATABASE IF EXISTS "{name}"'))
        finally:
            admin.dispose()


def test_migration_0035_adds_policy_confirmation_sqlite(tmp_path: Path) -> None:
    """Confirmation de politique (0035) : colonne nullable, upgrade/downgrade.

    Une base stampee `0034` ne porte pas la confirmation ; `upgrade` l'ajoute
    sans backfill (les oeuvres existantes restent non confirmees) ; `downgrade`
    la retire.
    """
    from alembic import command

    from factory.db.migrate import alembic_config

    db = tmp_path / "alembic-0035.db"
    setup = create_engine(f"sqlite:///{db}", future=True)
    try:
        with setup.begin() as conn:
            conn.execute(
                text("CREATE TABLE works (id VARCHAR(32) PRIMARY KEY, title VARCHAR(512))")
            )
            conn.execute(text("INSERT INTO works (id, title) VALUES ('w1', 'Existing')"))
            conn.execute(
                text(
                    "CREATE TABLE alembic_version ("
                    " version_num VARCHAR(32) NOT NULL PRIMARY KEY)"
                )
            )
            conn.execute(text("INSERT INTO alembic_version VALUES ('0034')"))
    finally:
        setup.dispose()

    settings = Settings(db_url=f"sqlite+aiosqlite:///{db}")
    cfg = alembic_config(settings)
    command.upgrade(cfg, "0035")

    def state() -> tuple[dict[str, tuple[object, object, object]], object, str]:
        check = create_engine(f"sqlite:///{db}", future=True)
        try:
            with check.connect() as conn:
                columns = {
                    row[1]: (row[2], row[3], row[4])
                    for row in conn.exec_driver_sql("PRAGMA table_info(works)")
                }
                value = conn.exec_driver_sql(
                    "SELECT translation_policy_confirmed_at FROM works WHERE id = 'w1'"
                ).scalar_one()
                version = conn.exec_driver_sql(
                    "SELECT version_num FROM alembic_version"
                ).scalar_one()
            return columns, value, version
        finally:
            check.dispose()

    columns, value, version = state()
    assert columns["translation_policy_confirmed_at"] == ("DATETIME", 0, None)
    assert value is None, "aucun backfill : une oeuvre existante reste non confirmee"
    assert version == "0035"

    command.downgrade(cfg, "0034")
    check = create_engine(f"sqlite:///{db}", future=True)
    try:
        with check.connect() as conn:
            columns_after = {
                row[1] for row in conn.exec_driver_sql("PRAGMA table_info(works)")
            }
            version = conn.exec_driver_sql(
                "SELECT version_num FROM alembic_version"
            ).scalar_one()
    finally:
        check.dispose()
    assert "translation_policy_confirmed_at" not in columns_after
    assert version == "0034"


def test_ensure_schema_replays_0035_on_legacy_sqlite(tmp_path: Path) -> None:
    """Base dev anterieure a `0035` : `ensure_schema` ajoute la confirmation
    de politique, sans backfill ni perte de donnees, et reste idempotent."""
    import asyncio

    from sqlalchemy.ext.asyncio import create_async_engine

    from factory.db.engine import ensure_schema

    db = tmp_path / "legacy-0035.db"
    setup = create_engine(f"sqlite:///{db}", future=True)
    try:
        with setup.begin() as conn:
            conn.execute(
                text("CREATE TABLE works (id VARCHAR(32) PRIMARY KEY, title VARCHAR(512))")
            )
            conn.execute(text("INSERT INTO works (id, title) VALUES ('w1', 'Existing')"))
    finally:
        setup.dispose()

    async def run() -> None:
        engine = create_async_engine(f"sqlite+aiosqlite:///{db}")
        try:
            await ensure_schema(engine)
        finally:
            await engine.dispose()

    def read_state() -> tuple[dict[str, tuple[object, object, object]], tuple[object, ...]]:
        check = create_engine(f"sqlite:///{db}", future=True)
        try:
            with check.connect() as conn:
                columns = {
                    row[1]: (row[2], row[3], row[4])
                    for row in conn.exec_driver_sql("PRAGMA table_info(works)")
                }
                row = conn.exec_driver_sql(
                    "SELECT title, translation_policy_confirmed_at "
                    "FROM works WHERE id = 'w1'"
                ).fetchone()
            return columns, tuple(row)
        finally:
            check.dispose()

    asyncio.run(run())
    columns, existing = read_state()
    assert columns["translation_policy_confirmed_at"] == ("DATETIME", 0, None)
    assert existing == ("Existing", None), "donnees preservees, aucun backfill"
    asyncio.run(run())
    assert read_state() == (columns, existing), "rejeu idempotent"
