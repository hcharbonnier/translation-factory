"""Les points d'entree longs resolvent les reglages effectifs avant le moteur.

Regression : `factory web` (et le worker Temporal) creaient le moteur depuis
`get_settings()` seul, donc le pool restait dimensionne sur `.env` (capacity=30)
alors que `app_settings` demandait une phase 50. Ces tests verifient que le
helper de bootstrap est appele et que le moteur, le gestionnaire, le pont et la
session web recoivent bien les reglages resolus.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from factory.config import Settings


def _settings(tmp_path: Path) -> Settings:
    return Settings(
        _env_file=None,
        db_url=f"sqlite+aiosqlite:///{tmp_path / 'startup.db'}",
        llm_phase_concurrency=4,
        arc_concurrency=2,
    )


def test_web_resolves_effective_settings_before_engine(tmp_path: Path, monkeypatch) -> None:
    """`cli.web` : engine, JobManager, bridge et session web suivent la base."""
    import uvicorn

    import factory.cli as cli_mod
    import factory.orchestration.manager as manager_mod
    import factory.orchestration.temporal as temporal_mod
    import factory.web.app as web_app_mod

    base = _settings(tmp_path)
    effective = base.model_copy(
        update={
            "llm_phase_concurrency": 50,
            "arc_concurrency": 3,
            "web_cookie_secure": True,
            "web_session_ttl_hours": 12,
        }
    )
    seen: dict[str, Any] = {}

    async def fake_resolve(settings: Settings | None = None) -> Settings:
        seen["base"] = settings
        return effective

    engine = object()

    def fake_make_engine(
        settings: Settings | None = None,
        url: str | None = None,
        *,
        log_pool_config: bool = True,
    ) -> object:
        seen["engine_settings"] = settings
        return engine

    def fake_sessions(engine_arg: object) -> object:
        seen["sessions_engine"] = engine_arg
        return object()

    class FakeBridge:
        def __init__(self, address: str, sessions: object, *, arc_concurrency: int) -> None:
            seen["bridge_address"] = address
            seen["arc_concurrency"] = arc_concurrency

    class FakeManager:
        def __init__(self, sessions: object, *, settings: Settings, temporal: object) -> None:
            seen["manager_settings"] = settings

    def fake_create_app(
        sessions: object,
        *,
        cookie_secure: bool,
        session_ttl_hours: int,
        static_dir: object,
        orchestrator: object,
    ) -> object:
        seen["cookie_secure"] = cookie_secure
        seen["session_ttl_hours"] = session_ttl_hours
        return object()

    monkeypatch.setattr(cli_mod, "get_settings", lambda: base)
    monkeypatch.setattr(cli_mod, "resolve_effective_settings", fake_resolve)
    monkeypatch.setattr(cli_mod, "make_engine", fake_make_engine)
    monkeypatch.setattr(cli_mod, "make_session_factory", fake_sessions)
    monkeypatch.setattr(cli_mod, "configure_logging", lambda level: seen.setdefault("level", level))
    monkeypatch.setattr(manager_mod, "JobManager", FakeManager)
    monkeypatch.setattr(temporal_mod, "RealTemporalBridge", FakeBridge)
    monkeypatch.setattr(web_app_mod, "create_app", fake_create_app)
    monkeypatch.setattr(uvicorn, "run", lambda *args, **kwargs: seen.setdefault("uvicorn", True))

    cli_mod.web(host="127.0.0.1", port=8000, static=False)

    assert seen["base"] is base
    assert seen["engine_settings"] is effective
    assert seen["sessions_engine"] is engine
    assert seen["manager_settings"] is effective
    assert seen["arc_concurrency"] == 3
    assert seen["cookie_secure"] is True
    assert seen["session_ttl_hours"] == 12
    assert seen["uvicorn"] is True


async def test_run_worker_sizes_engine_from_effective_settings(tmp_path: Path, monkeypatch) -> None:
    """`run_worker` : le moteur et le worker recoivent les reglages resolus."""
    from factory.temporal import app as temporal_app

    base = _settings(tmp_path)
    effective = base.model_copy(update={"llm_phase_concurrency": 50})
    seen: dict[str, Any] = {}

    async def fake_resolve(settings: Settings | None = None) -> Settings:
        seen["base"] = settings
        return effective

    class FakeEngine:
        disposed = False

        async def dispose(self) -> None:
            self.disposed = True

    engine = FakeEngine()

    def fake_make_engine(
        settings: Settings | None = None,
        url: str | None = None,
        *,
        log_pool_config: bool = True,
    ) -> FakeEngine:
        seen["engine_settings"] = settings
        return engine

    class FakeClient:
        @staticmethod
        async def connect(address: str) -> object:
            seen["temporal_address"] = address
            return object()

    class FakeWorker:
        async def run(self) -> None:
            seen["ran"] = True

    def fake_build_worker(
        client: object, settings: Settings, engine: FakeEngine | None = None
    ) -> FakeWorker:
        seen["worker_settings"] = settings
        seen["worker_engine"] = engine
        return FakeWorker()

    monkeypatch.setattr(temporal_app, "get_settings", lambda: base)
    monkeypatch.setattr(temporal_app, "resolve_effective_settings", fake_resolve)
    monkeypatch.setattr(temporal_app, "make_engine", fake_make_engine)
    monkeypatch.setattr(temporal_app, "Client", FakeClient)
    monkeypatch.setattr(temporal_app, "build_worker", fake_build_worker)

    await temporal_app.run_worker()

    assert seen["base"] is base
    assert seen["engine_settings"] is effective
    assert seen["worker_settings"] is effective
    assert seen["worker_engine"] is engine
    assert seen["temporal_address"] == effective.temporal_address
    assert seen["ran"] is True
    assert engine.disposed is True
