"""W2: the CLI runs its stages **as jobs** - same queue as the webui (D-W3).

Regression: the CLI executed the stage directly (`run_*_stage`) without creating
a job - the run was invisible in the webui (no progress, no stop) and
escaped the "stage already in progress" lock: a CLI run and a webui run
could run in parallel on the same work.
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
    """Settings pointing to a disposable SQLite database (the CLI builds its engine)."""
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
    """A CLI run creates the `jobs` row: visible and controllable from the webui."""
    monkeypatch.setattr("factory.cli.get_settings", lambda: _cli_settings(tmp_path))
    result = CliRunner().invoke(app, ["prepass", "w-inconnu"])
    assert result.exit_code == 1
    assert "job 1 failed" in result.output, "l'échec est rapporté par le job, sans traceback"
    assert _jobs(tmp_path) == [
        ("prepass", "failed", CLI_TRIGGERED_BY, "œuvre introuvable : w-inconnu")
    ]


def test_cli_refuses_a_run_already_in_progress(tmp_path: Path, monkeypatch) -> None:
    """The "stage already in progress" lock also applies to CLI runs.

    The blocking job is named so it can be stopped from the webui.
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
    """`rename-entities`: the preview precedes any job - an unknown work refuses
    without creating a row (N7: no write without a confirmed scope)."""
    _create_schema(tmp_path)
    monkeypatch.setattr("factory.cli.get_settings", lambda: _cli_settings(tmp_path))
    result = CliRunner().invoke(app, ["rename-entities", "w-inconnu", "--yes"])
    assert result.exit_code == 1
    assert "œuvre introuvable : w-inconnu" in result.output
    assert _jobs(tmp_path) == [], "aucun job créé : l'aperçu refuse avant le job"


def test_cli_rename_entities_refuses_unknown_scope(tmp_path: Path, monkeypatch) -> None:
    """Unknown `--scope` (N6): refusal before any preview, without creating a job."""
    _create_schema(tmp_path)
    monkeypatch.setattr("factory.cli.get_settings", lambda: _cli_settings(tmp_path))
    result = CliRunner().invoke(
        app, ["rename-entities", "w1", "--yes", "--scope", "bogus"]
    )
    assert result.exit_code == 1
    assert "périmètre inconnu : bogus" in result.output
    assert _jobs(tmp_path) == []
