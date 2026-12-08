"""CLI exposure of the in-run effective model switch metric."""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from pathlib import Path

from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from typer.testing import CliRunner

from factory.cli import app
from factory.config import get_settings
from factory.db.orm import Base, LlmCall

NOW = datetime(2026, 12, 8, 12, 0)


def _cli_settings(tmp_path: Path):
    return get_settings().model_copy(
        update={"db_url": f"sqlite+aiosqlite:///{tmp_path / 'cli.db'}"}
    )


def _seed(tmp_path: Path) -> None:
    engine = create_engine(f"sqlite:///{tmp_path / 'cli.db'}")
    try:
        Base.metadata.create_all(engine)
        with Session(engine) as session:
            session.add_all(
                [
                    LlmCall(
                        run_id="translate-w1",
                        role="translator",
                        model="a/m",
                        status="ok",
                        created_at=NOW,
                    ),
                    LlmCall(
                        run_id="translate-w1",
                        role="translator",
                        model="a/m",
                        status="ok",
                        created_at=NOW + timedelta(seconds=1),
                    ),
                    LlmCall(
                        run_id="translate-w1",
                        role="second_chance_translator",
                        model="b/m",
                        status="ok",
                        created_at=NOW + timedelta(seconds=2),
                    ),
                ]
            )
            session.commit()
    finally:
        engine.dispose()


def test_cli_model_switches_reports_events(tmp_path: Path, monkeypatch) -> None:
    _seed(tmp_path)
    monkeypatch.setattr("factory.cli.get_settings", lambda: _cli_settings(tmp_path))

    result = CliRunner().invoke(
        app, ["model-switches", "--run-id", "translate-w1"]
    )

    assert result.exit_code == 0, result.output
    assert "appels LLM : 3" in result.output
    assert "commutations effectives : 1" in result.output
    assert "second_chance_translator : a/m -> b/m" in result.output


def test_cli_model_switches_json_has_full_provenance(
    tmp_path: Path, monkeypatch
) -> None:
    _seed(tmp_path)
    monkeypatch.setattr("factory.cli.get_settings", lambda: _cli_settings(tmp_path))

    result = CliRunner().invoke(
        app, ["model-switches", "--run-id", "translate-w1", "--json"]
    )

    assert result.exit_code == 0, result.output
    body = json.loads(result.output)
    assert body["calls"] == 3
    assert body["effective_model_switches"] == 1
    event = body["model_switch_events"][0]
    assert event["role"] == "second_chance_translator"
    assert event["from_model"] == "a/m"
    assert event["to_model"] == "b/m"
    assert event["call_id"] is not None
    assert event["timestamp"] == (NOW + timedelta(seconds=2)).isoformat()


def test_cli_model_switches_requires_a_scope(tmp_path: Path, monkeypatch) -> None:
    _seed(tmp_path)
    monkeypatch.setattr("factory.cli.get_settings", lambda: _cli_settings(tmp_path))

    result = CliRunner().invoke(app, ["model-switches"])

    assert result.exit_code == 1
    assert "preciser --work-id, --run-id ou --job-id" in result.output
