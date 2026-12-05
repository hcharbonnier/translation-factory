"""W6.4/W6.5 : budget, archivage d'œuvre, santé système, sessions personnelles."""

from __future__ import annotations

import asyncio
import types
from typing import Any

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from factory.db.orm import AuditLog, LlmCall
from factory.db.orm import Work as WorkRow
from factory.llm import config_store as cs
from factory.llm import secrets as sec
from factory.llm.catalog import BackendHealth, probe_backend
from factory.orchestration.manager import JobManager
from factory.orchestration.temporal import TemporalReachability
from factory.web.app import create_app
from factory.web.routers import system as system_router
from tests.web.conftest import login, make_user


class Harness:
    def __init__(self, app: Any, manager: JobManager, session_factory: Any) -> None:
        self.app = app
        self.manager = manager
        self.session_factory = session_factory
        self.held = asyncio.Event()
        self.release = asyncio.Event()

    def client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app), base_url="http://testserver"
        )


@pytest_asyncio.fixture
async def harness(engine) -> Harness:
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    holder = Harness(None, None, session_factory)  # type: ignore[arg-type]

    async def fake_stage(ctx: Any) -> dict[str, Any]:
        await ctx.checkpoint()
        if ctx.params.get("hold"):
            holder.held.set()
            await holder.release.wait()
        return {"ok": True}

    manager = JobManager(
        session_factory,
        runners={"prepass": fake_stage, "export": fake_stage, "bench": fake_stage},
        poll_interval=0.05,
    )
    app = create_app(session_factory, cookie_secure=False, orchestrator=manager)
    holder.app = app
    holder.manager = manager
    async with app.router.lifespan_context(app):
        async with session_factory() as session:
            session.add(
                WorkRow(id="w1", title="Test", source_language="zh-s", target_language="fr")
            )
            await session.commit()
        yield holder


async def _wait_job(harness: Harness, job_id: int) -> None:
    await harness.manager.wait(job_id)


async def test_budget_state_and_operator_commands(harness: Harness) -> None:
    async with harness.client() as client:
        headers = await login(client, "admin", "admin")
        budget = (await client.get("/api/budget")).json()
        assert budget["operator_state"] == "running"
        assert budget["auto_status"] == "ok"
        assert budget["spent_usd"] == 0.0
        assert budget["limit_usd"] > 0

        paused = await client.post("/api/budget/pause", headers=headers)
        assert paused.status_code == 200
        assert paused.json()["operator_state"] == "paused"

        stopped = await client.post("/api/budget/stop", headers=headers)
        assert stopped.json()["operator_state"] == "stopped"

        resumed = await client.post("/api/budget/resume", headers=headers)
        assert resumed.json()["operator_state"] == "running"

        bad = await client.post("/api/budget/unknown", headers=headers)
        assert bad.status_code == 400


async def test_budget_reset_requires_editor_and_csrf(harness: Harness) -> None:
    async with harness.client() as client:
        unauth = await client.post("/api/budget/reset")
        assert unauth.status_code == 401

        await make_user(harness.app, "reader1", "readerpass1", "reader")
        reader_headers = await login(client, "reader1", "readerpass1")
        forbidden = await client.post("/api/budget/reset", headers=reader_headers, json={})
        assert forbidden.status_code == 403

        await login(client, "admin", "admin")
        no_csrf = await client.post("/api/budget/reset", json={})
        assert no_csrf.status_code == 403


async def test_budget_reset_clears_llm_calls(harness: Harness) -> None:
    async with harness.session_factory() as session:
        session.add(
            LlmCall(role="translator", model="m/translator", cost_usd=1.25, status="ok")
        )
        session.add(LlmCall(role="judge", model="m/judge", cost_usd=0.75, status="ok"))
        await session.commit()

    async with harness.client() as client:
        headers = await login(client, "admin", "admin")
        before = (await client.get("/api/budget")).json()
        assert before["spent_usd"] == 2.0

        reset = await client.post("/api/budget/reset", headers=headers)
        assert reset.status_code == 200, reset.text
        body = reset.json()
        assert body["spent_usd"] == 0.0
        assert body["limit_usd"] == before["limit_usd"]
        assert body["operator_state"] == before["operator_state"]

    async with harness.session_factory() as session:
        assert (await session.execute(select(LlmCall))).scalars().all() == []
        assert (await session.execute(select(WorkRow))).scalars().all() != []
        audit_rows = (
            await session.execute(select(AuditLog).where(AuditLog.action == "budget.reset"))
        ).scalars().all()
    assert len(audit_rows) == 1
    assert audit_rows[0].entity_type == "budget"
    assert audit_rows[0].entity_id is None
    assert audit_rows[0].detail == {"deleted": 2}


async def test_llm_jobs_refused_while_budget_paused(harness: Harness) -> None:
    async with harness.client() as client:
        headers = await login(client, "admin", "admin")
        await client.post("/api/budget/pause", headers=headers)

        refused = await client.post(
            "/api/works/w1/jobs", headers=headers, json={"stage": "prepass", "params": {}}
        )
        assert refused.status_code == 409
        assert "budget" in refused.json()["detail"]

        # Le pipeline complet enchaîne des étapes LLM : même refus.
        refused_pipeline = await client.post(
            "/api/works/w1/jobs", headers=headers, json={"stage": "pipeline", "params": {}}
        )
        assert refused_pipeline.status_code == 409
        assert "budget" in refused_pipeline.json()["detail"]

        # Les étapes sans LLM restent pilotables.
        export = await client.post(
            "/api/works/w1/jobs", headers=headers, json={"stage": "export", "params": {}}
        )
        assert export.status_code == 201
        await _wait_job(harness, export.json()["id"])

        await client.post("/api/budget/resume", headers=headers)
        allowed = await client.post(
            "/api/works/w1/jobs", headers=headers, json={"stage": "prepass", "params": {}}
        )
        assert allowed.status_code == 201
        await _wait_job(harness, allowed.json()["id"])


async def test_archive_work_lifecycle(harness: Harness) -> None:
    async with harness.client() as client:
        headers = await login(client, "admin", "admin")
        created = await client.post(
            "/api/works/w1/jobs", headers=headers, json={"stage": "export", "params": {}}
        )
        await _wait_job(harness, created.json()["id"])

        archived = await client.delete("/api/works/w1", headers=headers)
        assert archived.status_code == 200, archived.text
        body = archived.json()
        assert body["archived"] is True
        assert body["consequences"]

        work = (await client.get("/api/works/w1")).json()
        assert work["archived_at"] is not None

        refused = await client.post(
            "/api/works/w1/jobs", headers=headers, json={"stage": "export", "params": {}}
        )
        assert refused.status_code == 409
        assert "archivée" in refused.json()["detail"]


async def test_archive_refused_with_active_job(harness: Harness) -> None:
    async with harness.client() as client:
        headers = await login(client, "admin", "admin")
        created = await client.post(
            "/api/works/w1/jobs",
            headers=headers,
            json={"stage": "prepass", "params": {"hold": True}},
        )
        job_id = created.json()["id"]
        await asyncio.wait_for(harness.held.wait(), timeout=10)

        refused = await client.delete("/api/works/w1", headers=headers)
        assert refused.status_code == 409
        assert "job" in refused.json()["detail"]

        harness.release.set()
        await _wait_job(harness, job_id)


class _ProbeBridge:
    """Pont Temporal factice : seule la sonde de joignabilité répond."""

    def __init__(self, result: TemporalReachability) -> None:
        self._result = result

    async def probe(self) -> TemporalReachability:
        return self._result


async def _seed_backend(
    harness: Harness, name: str, base_url: str = "https://backend.invalid/v1", *, api_key: str | None = None
) -> str:
    async with harness.session_factory() as session:
        backend = await cs.create_backend(
            session,
            name=name,
            provider="openai",
            base_url=base_url,
            api_key=api_key,
        )
        await session.commit()
        return backend.id


async def _health(harness: Harness) -> dict[str, Any]:
    async with harness.client() as client:
        await login(client, "admin", "admin")
        response = await client.get("/api/system/health")
        assert response.status_code == 200
        return response.json()


def _service(health: dict[str, Any], name: str) -> dict[str, Any]:
    return next(service for service in health["services"] if service["name"] == name)


async def test_system_health_not_configured(harness: Harness) -> None:
    health = await _health(harness)
    # Ni pont Temporal ni backend LLM dans ce harnais : deux états
    # `not_configured`, donc un ensemble dégradé, jamais un faux « ok ».
    assert health["status"] == "degraded"
    db = _service(health, "db")
    assert db["ok"] is True
    assert db["status"] == "ok"
    temporal = _service(health, "temporal")
    assert temporal["ok"] is False
    assert temporal["status"] == "not_configured"
    assert "local" in temporal["detail"]
    llm = _service(health, "llm")
    assert llm["ok"] is False
    assert llm["status"] == "not_configured"
    assert "aucun backend" in llm["detail"]
    assert llm["backends"] == []


async def test_system_health_temporal_unreachable_is_down(harness: Harness) -> None:
    harness.manager._temporal = _ProbeBridge(  # type: ignore[assignment]
        TemporalReachability(ok=False, latency_ms=3000, detail="RpcError: connexion refusée")
    )
    temporal = _service(await _health(harness), "temporal")
    assert temporal["ok"] is False
    assert temporal["status"] == "down"
    assert "RpcError" in temporal["detail"]


async def test_system_health_temporal_reachable_is_ok(harness: Harness) -> None:
    harness.manager._temporal = _ProbeBridge(  # type: ignore[assignment]
        TemporalReachability(ok=True, latency_ms=5)
    )
    temporal = _service(await _health(harness), "temporal")
    assert temporal["ok"] is True
    assert temporal["status"] == "ok"
    assert "5 ms" in temporal["detail"]


async def test_system_health_llm_one_backend_down(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    up_id = await _seed_backend(harness, "up")
    down_id = await _seed_backend(harness, "down")
    results = {
        up_id: BackendHealth(backend_id=up_id, name="up", ok=True, status_code=200, latency_ms=4),
        down_id: BackendHealth(
            backend_id=down_id,
            name="down",
            ok=False,
            latency_ms=3000,
            detail="ConnectError: connexion impossible",
        ),
    }

    async def fake_probe(
        backend: Any, *, timeout_s: float = 3.0, transport: Any = None
    ) -> BackendHealth:
        del timeout_s, transport
        return results[backend.id]

    monkeypatch.setattr(system_router, "probe_backend", fake_probe)
    health = await _health(harness)
    llm = _service(health, "llm")
    assert llm["ok"] is False
    assert llm["status"] == "down"
    assert "1/2" in llm["detail"]
    assert len(llm["backends"]) == 2
    by_name = {entry["name"]: entry for entry in llm["backends"]}
    assert by_name["up"]["ok"] is True
    assert by_name["down"]["ok"] is False
    assert "ConnectError" in by_name["down"]["detail"]
    assert health["status"] == "degraded"


async def test_system_health_llm_all_reachable_including_401(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = await _seed_backend(harness, "first")
    second = await _seed_backend(harness, "second")
    results = {
        first: BackendHealth(backend_id=first, name="first", ok=True, status_code=401, latency_ms=3),
        second: BackendHealth(backend_id=second, name="second", ok=True, status_code=200, latency_ms=9),
    }

    async def fake_probe(
        backend: Any, *, timeout_s: float = 3.0, transport: Any = None
    ) -> BackendHealth:
        del timeout_s, transport
        return results[backend.id]

    monkeypatch.setattr(system_router, "probe_backend", fake_probe)
    harness.manager._temporal = _ProbeBridge(  # type: ignore[assignment]
        TemporalReachability(ok=True, latency_ms=5)
    )
    health = await _health(harness)
    llm = _service(health, "llm")
    # Une réponse HTTP 401 prouve la joignabilité : elle ne rend pas le backend
    # « hors service » (seul un échec de transport le fait).
    assert llm["ok"] is True
    assert llm["status"] == "ok"
    assert "2/2" in llm["detail"]
    assert {entry["status_code"] for entry in llm["backends"]} == {401, 200}
    assert health["status"] == "ok"


async def test_system_health_llm_probes_backends_concurrently(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _seed_backend(harness, "first")
    await _seed_backend(harness, "second")
    first_started = asyncio.Event()
    second_started = asyncio.Event()

    async def fake_probe(
        backend: Any, *, timeout_s: float = 3.0, transport: Any = None
    ) -> BackendHealth:
        del timeout_s, transport
        if backend.name == "first":
            first_started.set()
            await asyncio.wait_for(second_started.wait(), timeout=1.0)
        else:
            second_started.set()
            await asyncio.wait_for(first_started.wait(), timeout=1.0)
        return BackendHealth(
            backend_id=backend.id, name=backend.name, ok=True, status_code=200
        )

    monkeypatch.setattr(system_router, "probe_backend", fake_probe)
    # Chaque sonde attend l'autre : une exécution séquentielle expirerait ici.
    llm = _service(await _health(harness), "llm")
    assert llm["ok"] is True


async def test_system_health_response_never_leaks_secrets(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    master = "master-secret-test-1234567890abcd"
    monkeypatch.setattr(sec, "_from_env", lambda: master)
    await _seed_backend(
        harness,
        "secret",
        base_url="https://user:pass@backend.invalid/v1",
        api_key="sk-super-secret-key",
    )

    async def fake_probe(
        backend: Any, *, timeout_s: float = 3.0, transport: Any = None
    ) -> BackendHealth:
        del timeout_s, transport
        return BackendHealth(
            backend_id=backend.id,
            name=backend.name,
            ok=True,
            status_code=401,
            latency_ms=2,
        )

    monkeypatch.setattr(system_router, "probe_backend", fake_probe)
    async with harness.client() as client:
        await login(client, "admin", "admin")
        response = await client.get("/api/system/health")
        assert response.status_code == 200
    for secret in ("sk-super-secret-key", "user:pass", "Authorization", "Bearer"):
        assert secret not in response.text


async def test_probe_backend_http_response_or_transport_failure() -> None:
    backend = types.SimpleNamespace(
        id="bk_test", name="test", base_url="https://backend.invalid/v1"
    )
    unauthorized = await probe_backend(
        backend, transport=httpx.MockTransport(lambda _request: httpx.Response(401))
    )
    assert unauthorized.ok is True
    assert unauthorized.status_code == 401

    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connexion impossible", request=request)

    down = await probe_backend(backend, transport=httpx.MockTransport(refuse))
    assert down.ok is False
    assert down.status_code is None
    assert "ConnectError" in (down.detail or "")

    # Une URL avec identifiants ne fuit jamais dans l'erreur courte.
    secret = types.SimpleNamespace(
        id="bk_secret", name="secret", base_url="https://user:pass@backend.invalid/v1"
    )
    secret_down = await probe_backend(secret, transport=httpx.MockTransport(refuse))
    assert secret_down.ok is False
    assert "user:pass" not in (secret_down.detail or "")
    assert "://" not in (secret_down.detail or "")

    # Une adresse invalide est un échec de transport, pas une exception API.
    bad = types.SimpleNamespace(id="bk_bad", name="bad", base_url="http://[::1")
    bad_result = await probe_backend(
        bad, transport=httpx.MockTransport(lambda _request: httpx.Response(200))
    )
    assert bad_result.ok is False
    assert "://" not in (bad_result.detail or "")


async def test_personal_sessions_list_and_revoke(make_client, app) -> None:
    await make_user(app, "alice", "motdepasse1", "editor")
    alice = await make_client()
    await login(alice, "alice", "motdepasse1")
    # Deuxième login : la session courante est la dernière ouverte (cookies), le
    # jeton CSRF doit être celui-là.
    headers = await login(alice, "alice", "motdepasse1")

    sessions = (await alice.get("/api/auth/sessions")).json()
    assert len(sessions) == 2
    assert sum(1 for s in sessions if s["current"]) == 1

    current = next(s for s in sessions if s["current"])
    other = next(s for s in sessions if not s["current"])

    revoked = await alice.delete(f"/api/auth/sessions/{other['id']}", headers=headers)
    assert revoked.status_code == 200
    assert len((await alice.get("/api/auth/sessions")).json()) == 1

    # Une session étrangère n'est jamais révocable depuis son compte.
    bob = await make_client()
    bob_headers = await login(bob, "admin", "admin")
    foreign = await bob.delete(f"/api/auth/sessions/{current['id']}", headers=bob_headers)
    assert foreign.status_code == 404

    self_revoke = await alice.delete(f"/api/auth/sessions/{current['id']}", headers=headers)
    assert self_revoke.status_code == 200
    assert (await alice.get("/api/auth/sessions")).status_code == 401
