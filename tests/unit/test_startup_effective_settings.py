"""Les points d'entree longs resolvent les reglages effectifs avant le moteur.

Regression : `factory web` (et le worker Temporal) creaient le moteur depuis
`get_settings()` seul, donc le pool restait dimensionne sur `.env` (capacity=30)
alors que `app_settings` demandait une phase 50. Ces tests verifient que le
helper de bootstrap est appele avant `make_engine`, qu'une seule instance de
moteur est creee, et que les reglages resolus (pas ceux d'environnement)
atteignent le moteur, le gestionnaire, le pont et la session web.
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
        log_level="INFO",
    )


def test_web_resolves_effective_settings_before_engine(tmp_path: Path, monkeypatch) -> None:
    """`cli.web` : resolve -> engine, puis settings effectifs partout."""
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
            "log_level": "DEBUG",
        }
    )
    seen: dict[str, Any] = {}
    events: list[str] = []

    async def fake_resolve(settings: Settings | None = None) -> Settings:
        events.append("resolve")
        seen["base"] = settings
        return effective

    engine = object()

    def fake_make_engine(
        settings: Settings | None = None,
        url: str | None = None,
        *,
        log_pool_config: bool = True,
    ) -> object:
        events.append("make_engine")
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
    monkeypatch.setattr(
        cli_mod, "configure_logging", lambda level: seen.setdefault("levels", []).append(level)
    )
    monkeypatch.setattr(manager_mod, "JobManager", FakeManager)
    monkeypatch.setattr(temporal_mod, "RealTemporalBridge", FakeBridge)
    monkeypatch.setattr(web_app_mod, "create_app", fake_create_app)
    monkeypatch.setattr(uvicorn, "run", lambda *args, **kwargs: seen.setdefault("uvicorn", True))

    cli_mod.web(host="127.0.0.1", port=8000, static=False)

    assert events == ["resolve", "make_engine"]
    assert seen["base"] is base
    assert seen["engine_settings"] is effective
    assert seen["sessions_engine"] is engine
    assert seen["manager_settings"] is effective
    assert seen["arc_concurrency"] == 3
    assert seen["cookie_secure"] is True
    assert seen["session_ttl_hours"] == 12
    # Logging configure tot depuis `.env`, puis reapplique le niveau effectif.
    assert seen["levels"] == ["INFO", "DEBUG"]
    assert seen["uvicorn"] is True


async def test_run_worker_sizes_engine_from_effective_settings(tmp_path: Path, monkeypatch) -> None:
    """`run_worker` : resolve -> un seul moteur, reutilise par le worker."""
    from factory.temporal import app as temporal_app

    base = _settings(tmp_path)
    effective = base.model_copy(update={"llm_phase_concurrency": 50, "log_level": "DEBUG"})
    seen: dict[str, Any] = {}
    events: list[str] = []

    async def fake_resolve(settings: Settings | None = None) -> Settings:
        events.append("resolve")
        seen["base"] = settings
        return effective

    class FakeEngine:
        def __init__(self) -> None:
            self.dispose_calls = 0

        async def dispose(self) -> None:
            self.dispose_calls += 1

    engine = FakeEngine()

    def fake_make_engine(
        settings: Settings | None = None,
        url: str | None = None,
        *,
        log_pool_config: bool = True,
    ) -> FakeEngine:
        events.append("make_engine")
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
    monkeypatch.setattr(
        temporal_app, "configure_logging", lambda level: seen.setdefault("levels", []).append(level)
    )

    await temporal_app.run_worker()

    assert events == ["resolve", "make_engine"], "un seul moteur, cree apres resolution"
    assert seen["base"] is base
    assert seen["engine_settings"] is effective
    assert seen["worker_settings"] is effective
    assert seen["worker_engine"] is engine
    assert seen["temporal_address"] == effective.temporal_address
    assert seen["ran"] is True
    assert engine.dispose_calls == 1
    assert seen["levels"] == ["INFO", "DEBUG"]


async def test_run_job_uses_effective_settings_for_engine_and_manager(
    tmp_path: Path, monkeypatch
) -> None:
    """`_run_job` : moteur, JobManager et pont recoivent les reglages resolus."""
    import factory.cli as cli_mod

    base = _settings(tmp_path)
    effective = base.model_copy(
        update={"llm_phase_concurrency": 50, "arc_concurrency": 3}
    )
    seen: dict[str, Any] = {}
    events: list[str] = []

    async def fake_resolve(settings: Settings | None = None) -> Settings:
        events.append("resolve")
        seen["base"] = settings
        return effective

    class FakeEngine:
        def __init__(self) -> None:
            self.dispose_calls = 0

        async def dispose(self) -> None:
            self.dispose_calls += 1

    engine = FakeEngine()

    def fake_make_engine(
        settings: Settings | None = None,
        url: str | None = None,
        *,
        log_pool_config: bool = True,
    ) -> FakeEngine:
        events.append("make_engine")
        seen["engine_settings"] = settings
        return engine

    def fake_sessions(engine_arg: object) -> object:
        seen["sessions_engine"] = engine_arg
        return object()

    class FakeBridge:
        def __init__(self, address: str, sessions: object, *, arc_concurrency: int) -> None:
            seen["arc_concurrency"] = arc_concurrency

    class FakeJob:
        id = 1
        status = "done"
        result: dict[str, Any] = {}

    class FakeManager:
        def __init__(self, sessions: object, *, settings: Settings, temporal: object) -> None:
            seen["manager_settings"] = settings

        async def start(
            self, work_id: str, stage: str, *, params: dict[str, Any], triggered_by: str
        ) -> FakeJob:
            seen["started"] = (work_id, stage, triggered_by)
            return FakeJob()

        async def wait(self, job_id: int) -> None:
            seen["waited"] = job_id

        async def get(self, job_id: int) -> FakeJob:
            return FakeJob()

    monkeypatch.setattr(cli_mod, "get_settings", lambda: base)
    monkeypatch.setattr(cli_mod, "resolve_effective_settings", fake_resolve)
    monkeypatch.setattr(cli_mod, "make_engine", fake_make_engine)
    monkeypatch.setattr(cli_mod, "make_session_factory", fake_sessions)
    monkeypatch.setattr(cli_mod, "JobManager", FakeManager)
    monkeypatch.setattr(cli_mod, "RealTemporalBridge", FakeBridge)

    await cli_mod._run_job("w1", "translate", {}, lambda result: "ok")

    assert events == ["resolve", "make_engine"]
    assert seen["base"] is base
    assert seen["engine_settings"] is effective
    assert seen["sessions_engine"] is engine
    assert seen["manager_settings"] is effective
    assert seen["arc_concurrency"] == 3
    assert seen["waited"] == 1
    assert engine.dispose_calls == 1
