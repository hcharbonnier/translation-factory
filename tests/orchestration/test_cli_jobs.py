"""W2 : la CLI lance ses étapes **comme jobs** — même file que la webui (D-W3).

Régression : la CLI exécutait l'étape en direct (`run_*_stage`) sans créer de
job — le run était invisible dans la webui (ni progression, ni arrêt) et
échappait au verrou « étape déjà en cours » : un run CLI et un run webui
pouvaient tourner en parallèle sur la même œuvre.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

from sqlalchemy import create_engine
from typer.testing import CliRunner

from factory.cli import app
from factory.config import get_settings
from factory.db.orm import Base
from factory.orchestration.manager import CLI_TRIGGERED_BY


def _cli_settings(tmp_path: Path):
    """Réglages pointant sur une base SQLite jetable (la CLI bâtit son engine)."""
    return get_settings().model_copy(
        update={"db_url": f"sqlite+aiosqlite:///{tmp_path / 'cli.db'}"}
    )


def _create_schema(tmp_path: Path) -> None:
    engine = create_engine(f"sqlite:///{tmp_path / 'cli.db'}")
    try:
        Base.metadata.create_all(engine)
    finally:
        engine.dispose()


def _jobs(tmp_path: Path) -> list[tuple[str, str, str | None, str | None]]:
    conn = sqlite3.connect(tmp_path / "cli.db")
    try:
        return conn.execute(
            "select stage, status, triggered_by, error from jobs order by id"
        ).fetchall()
    finally:
        conn.close()


def test_cli_stage_creates_a_shared_job(tmp_path: Path, monkeypatch) -> None:
    """Un run CLI crée la ligne `jobs` : visible et pilotable depuis la webui."""
    monkeypatch.setattr("factory.cli.get_settings", lambda: _cli_settings(tmp_path))
    result = CliRunner().invoke(app, ["prepass", "w-inconnu"])
    assert result.exit_code == 1
    assert "job 1 failed" in result.output, "l'échec est rapporté par le job, sans traceback"
    assert _jobs(tmp_path) == [
        ("prepass", "failed", CLI_TRIGGERED_BY, "œuvre introuvable : w-inconnu")
    ]


def test_cli_refuses_a_run_already_in_progress(tmp_path: Path, monkeypatch) -> None:
    """Le verrou « étape déjà en cours » s'applique aussi aux runs CLI.

    Le job bloquant est nommé pour être arrêtable depuis la webui.
    """
    _create_schema(tmp_path)
    conn = sqlite3.connect(tmp_path / "cli.db")
    try:
        conn.execute(
            "insert into jobs (work_id, stage, status, triggered_by, created_at) "
            "values ('w1', 'prepass', 'running', 'admin', CURRENT_TIMESTAMP)"
        )
        conn.commit()
    finally:
        conn.close()
    monkeypatch.setattr("factory.cli.get_settings", lambda: _cli_settings(tmp_path))
    result = CliRunner().invoke(app, ["prepass", "w1"])
    assert result.exit_code == 1
    assert "déjà en cours" in result.output
    assert "job 1" in result.output, "le job bloquant est nommé (arrêtable en webui)"
    assert len(_jobs(tmp_path)) == 1, "aucun job supplémentaire n'est créé"


def test_cli_rename_entities_refuses_unknown_work(tmp_path: Path, monkeypatch) -> None:
    """`rename-entities` : l'aperçu précède tout job — œuvre inconnue refuse sans
    créer de ligne (N7 : aucune écriture sans périmètre confirmé)."""
    _create_schema(tmp_path)
    monkeypatch.setattr("factory.cli.get_settings", lambda: _cli_settings(tmp_path))
    result = CliRunner().invoke(app, ["rename-entities", "w-inconnu", "--yes"])
    assert result.exit_code == 1
    assert "œuvre introuvable : w-inconnu" in result.output
    assert _jobs(tmp_path) == [], "aucun job créé : l'aperçu refuse avant le job"


def test_cli_rename_entities_refuses_unknown_scope(tmp_path: Path, monkeypatch) -> None:
    """`--scope` inconnu (N6) : refus avant tout aperçu, sans créer de job."""
    _create_schema(tmp_path)
    monkeypatch.setattr("factory.cli.get_settings", lambda: _cli_settings(tmp_path))
    result = CliRunner().invoke(
        app, ["rename-entities", "w1", "--yes", "--scope", "bogus"]
    )
    assert result.exit_code == 1
    assert "périmètre inconnu : bogus" in result.output
    assert _jobs(tmp_path) == []
