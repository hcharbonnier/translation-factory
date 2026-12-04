"""W6.4/W6.5 : budget, archivage d'œuvre, santé système, sessions personnelles."""

from __future__ import annotations

import asyncio
from typing import Any

import httpx
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from factory.db.orm import AuditLog, LlmCall
from factory.db.orm import Work as WorkRow
from factory.orchestration.manager import JobManager
from factory.web.app import create_app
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


async def test_system_health(harness: Harness) -> None:
    async with harness.client() as client:
        await login(client, "admin", "admin")
        health = (await client.get("/api/system/health")).json()
        assert health["status"] == "ok"
        names = {s["name"]: s for s in health["services"]}
        assert names["db"]["ok"] is True
        assert names["temporal"]["ok"] is True
        assert names["llm"]["ok"] is True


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
