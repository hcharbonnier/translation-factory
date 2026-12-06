"""W2 : API de pilotage — œuvres, jobs, pause/reprise/relance, SSE, pipeline complet."""

from __future__ import annotations

import asyncio
import contextlib
import json
from typing import Any

import httpx
import pytest_asyncio
from sqlalchemy.ext.asyncio import async_sessionmaker

from factory.db.orm import Chapter, Job
from factory.db.orm import Work as WorkRow
from factory.orchestration.manager import JobManager
from factory.orchestration.stages import run_pipeline_stage
from factory.web.app import create_app
from tests.web.conftest import login, make_user


class PipelineHarness:
    def __init__(
        self, app: Any, manager: JobManager, events: dict[str, asyncio.Event], session_factory: Any
    ) -> None:
        self.app = app
        self.manager = manager
        self.events = events
        self.session_factory = session_factory

    def client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app), base_url="http://testserver"
        )


@pytest_asyncio.fixture
async def harness(engine) -> PipelineHarness:
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    events = {"held": asyncio.Event(), "release": asyncio.Event()}

    async def fake_stage(ctx: Any) -> dict[str, Any]:
        units = int(ctx.params.get("units", 3))
        for i in range(units):
            await ctx.checkpoint()
            if ctx.params.get("hold") and i == 0:
                events["held"].set()
                await events["release"].wait()
        return {"units": units}

    manager = JobManager(
        session_factory,
        runners={
            "pipeline": run_pipeline_stage,
            "ingest": fake_stage,
            "prepass": fake_stage,
            "translate": fake_stage,
            "audit": fake_stage,
            "export": fake_stage,
        },
        poll_interval=0.05,
    )
    app = create_app(session_factory, cookie_secure=False, orchestrator=manager)
    async with app.router.lifespan_context(app):
        async with session_factory() as session:
            session.add(
                WorkRow(id="w1", title="Test", source_language="zh-s", target_language="fr")
            )
            session.add(
                Chapter(id="w1.c0001", work_id="w1", index=1, status="ingested", char_count=10)
            )
            await session.commit()
        yield PipelineHarness(app, manager, events, session_factory)


async def test_works_endpoints_rights(harness: PipelineHarness) -> None:
    client = harness.client()
    async with client:
        assert (await client.get("/api/works")).status_code == 401
        await login(client, "admin", "admin")
        works = await client.get("/api/works")
        assert works.status_code == 200
        assert works.json()[0]["id"] == "w1"
        detail = await client.get("/api/works/w1")
        assert detail.status_code == 200
        body = detail.json()
        assert body["chapter_status"] == {"ingested": 1}
        assert body["stages"]["prepass"] == "none"
        assert (await client.get("/api/works/absente")).status_code == 404


async def test_job_lifecycle_over_api(harness: PipelineHarness) -> None:
    client = harness.client()
    async with client:
        headers = await login(client, "admin", "admin")
        created = await client.post(
            "/api/works/w1/jobs",
            headers=headers,
            json={"stage": "prepass", "params": {"units": 3, "hold": True}},
        )
        assert created.status_code == 201
        job = created.json()
        assert job["stage"] == "prepass"
        assert job["triggered_by"] == "admin"

        await asyncio.wait_for(harness.events["held"].wait(), timeout=15)
        paused = await client.post(f"/api/jobs/{job['id']}/pause", headers=headers)
        assert paused.status_code == 200
        assert paused.json()["status"] == "paused"

        resumed = await client.post(f"/api/jobs/{job['id']}/resume", headers=headers)
        assert resumed.status_code == 200
        harness.events["release"].set()
        await asyncio.wait_for(harness.manager.wait(job["id"]), timeout=15)

        jobs = (await client.get("/api/works/w1/jobs")).json()
        final = next(j for j in jobs if j["id"] == job["id"])
        assert final["status"] == "done"
        assert final["result"] == {"units": 3, "model_switches": 0}

        detail = (await client.get("/api/works/w1")).json()
        assert detail["stages"]["prepass"] == "done"

        entries = (await client.get("/api/audit-log")).json()
        actions = {e["action"] for e in entries}
        assert {"job.start", "job.pause", "job.resume"} <= actions


async def test_job_stop_rerun_and_state_errors(harness: PipelineHarness) -> None:
    client = harness.client()
    async with client:
        headers = await login(client, "admin", "admin")

        bad = await client.post(
            "/api/works/w1/jobs", headers=headers, json={"stage": "inconnue"}
        )
        assert bad.status_code == 400

        created = await client.post(
            "/api/works/w1/jobs",
            headers=headers,
            json={"stage": "prepass", "params": {"units": 2, "hold": True}},
        )
        job_id = created.json()["id"]
        await asyncio.wait_for(harness.events["held"].wait(), timeout=15)
        stopped = await client.post(f"/api/jobs/{job_id}/stop", headers=headers)
        assert stopped.status_code == 200
        harness.events["release"].set()
        await asyncio.wait_for(harness.manager.wait(job_id), timeout=15)

        pause_again = await client.post(f"/api/jobs/{job_id}/pause", headers=headers)
        assert pause_again.status_code == 409

        harness.events["held"].clear()
        rerun = await client.post(
            f"/api/jobs/{job_id}/rerun", headers=headers, json={"force": True}
        )
        assert rerun.status_code == 200
        new_job = rerun.json()
        assert new_job["id"] != job_id
        assert new_job["params"]["force"] is True
        harness.events["release"].set()
        await asyncio.wait_for(harness.manager.wait(new_job["id"]), timeout=15)
        assert (await client.get("/api/works/w1/jobs")).json()

        missing = await client.post("/api/jobs/9999/pause", headers=headers)
        assert missing.status_code == 404


async def test_full_pipeline_over_api(harness: PipelineHarness) -> None:
    """Un job coordinateur `pipeline` crée les étapes comme des jobs ordinaires."""
    client = harness.client()
    async with client:
        headers = await login(client, "admin", "admin")
        created = await client.post(
            "/api/works/w1/jobs",
            headers=headers,
            json={"stage": "pipeline", "params": {"prepass": {"units": 1}, "export": {"units": 1}}},
        )
        assert created.status_code == 201
        job = created.json()
        assert job["stage"] == "pipeline"
        await asyncio.wait_for(harness.manager.wait(job["id"]), timeout=15)

        jobs = (await client.get("/api/works/w1/jobs")).json()
        final = next(j for j in jobs if j["id"] == job["id"])
        assert final["status"] == "done"
        assert final["result"]["steps"] == 4
        assert final["result"]["completed"] == "prepass → translate → audit → export"
        assert final["result"]["skipped"] == "ingest"

        # Chaque étape est bien un job ordinaire, visible et terminé.
        children = [
            j for j in jobs if j["id"] != job["id"] and j["stage"] != "pipeline"
        ]
        assert [child["stage"] for child in children] == [
            "prepass",
            "translate",
            "audit",
            "export",
        ]
        assert all(child["status"] == "done" for child in children)
        assert next(child for child in children if child["stage"] == "prepass")["params"] == {
            "units": 1
        }

        detail = (await client.get("/api/works/w1")).json()
        assert detail["stages"]["pipeline"] == "done"
        assert detail["stages"]["prepass"] == "done"
        assert detail["stages"]["translate"] == "done"


async def test_sequence_stop_proxies_to_child_and_manual_stage_is_refused(
    harness: PipelineHarness,
) -> None:
    """Pendant une séquence : lancement manuel refusé, arrêt relayé à l'enfant."""
    client = harness.client()
    async with client:
        headers = await login(client, "admin", "admin")
        created = await client.post(
            "/api/works/w1/jobs",
            headers=headers,
            json={
                "stage": "pipeline",
                "params": {"prepass": {"units": 1, "hold": True}},
            },
        )
        assert created.status_code == 201
        coordinator_id = created.json()["id"]
        await asyncio.wait_for(harness.events["held"].wait(), timeout=15)

        jobs = (await client.get("/api/works/w1/jobs")).json()
        coordinator = next(j for j in jobs if j["id"] == coordinator_id)
        child = next(
            j
            for j in jobs
            if j["id"] != coordinator_id and j["stage"] == "prepass"
        )
        assert child["status"] == "running"
        # Le coordinateur expose l'étape/enfant courant dans sa progression.
        assert coordinator["progress"]["sequence"]["current_stage"] == "prepass"
        assert coordinator["progress"]["sequence"]["current_child"] == child["id"]

        refused = await client.post(
            "/api/works/w1/jobs", headers=headers, json={"stage": "translate", "params": {}}
        )
        assert refused.status_code == 409

        second = await client.post(
            "/api/works/w1/jobs", headers=headers, json={"stage": "pipeline", "params": {}}
        )
        assert second.status_code == 409

        stopped = await client.post(f"/api/jobs/{coordinator_id}/stop", headers=headers)
        assert stopped.status_code == 200
        harness.events["release"].set()
        await asyncio.wait_for(harness.manager.wait(coordinator_id), timeout=15)

        jobs = (await client.get("/api/works/w1/jobs")).json()
        assert next(j for j in jobs if j["id"] == coordinator_id)["status"] == "canceled"
        assert next(j for j in jobs if j["id"] == child["id"])["status"] == "canceled"
        # Aucune étape suivante n'a démarré.
        assert [j["stage"] for j in jobs if j["id"] not in (coordinator_id, child["id"])] == []



async def test_pipeline_refused_while_a_stage_is_running(harness: PipelineHarness) -> None:
    client = harness.client()
    async with client:
        headers = await login(client, "admin", "admin")
        created = await client.post(
            "/api/works/w1/jobs",
            headers=headers,
            json={"stage": "prepass", "params": {"units": 1, "hold": True}},
        )
        job_id = created.json()["id"]
        await asyncio.wait_for(harness.events["held"].wait(), timeout=15)

        refused = await client.post(
            "/api/works/w1/jobs", headers=headers, json={"stage": "pipeline", "params": {}}
        )
        assert refused.status_code == 409
        assert "pipeline" in refused.json()["detail"]

        stopped = await client.post(f"/api/jobs/{job_id}/stop", headers=headers)
        assert stopped.status_code == 200
        harness.events["release"].set()
        await asyncio.wait_for(harness.manager.wait(job_id), timeout=15)
        harness.events["held"].clear()

        allowed = await client.post(
            "/api/works/w1/jobs", headers=headers, json={"stage": "pipeline", "params": {}}
        )
        assert allowed.status_code == 201
        await asyncio.wait_for(harness.manager.wait(allowed.json()["id"]), timeout=15)


async def test_stop_active_stops_running_stage_and_launches_pipeline(
    harness: PipelineHarness,
) -> None:
    """« Arrêter et lancer » (`stop_active`) : le job en cours est arrêté, le pipeline part."""
    client = harness.client()
    async with client:
        headers = await login(client, "admin", "admin")
        created = await client.post(
            "/api/works/w1/jobs",
            headers=headers,
            json={"stage": "prepass", "params": {"units": 1, "hold": True}},
        )
        job_id = created.json()["id"]
        await asyncio.wait_for(harness.events["held"].wait(), timeout=15)

        refused = await client.post(
            "/api/works/w1/jobs", headers=headers, json={"stage": "pipeline", "params": {}}
        )
        assert refused.status_code == 409

        takeover = await client.post(
            "/api/works/w1/jobs",
            headers=headers,
            json={
                "stage": "pipeline",
                "params": {},
                "stop_active": True,
                "stop_job_ids": [job_id],
            },
        )
        assert takeover.status_code == 201
        new_id = takeover.json()["id"]
        await asyncio.wait_for(harness.manager.wait(job_id), timeout=15)
        await asyncio.wait_for(harness.manager.wait(new_id), timeout=15)

        jobs = (await client.get("/api/works/w1/jobs")).json()
        assert next(j for j in jobs if j["id"] == job_id)["status"] == "canceled"
        assert next(j for j in jobs if j["id"] == new_id)["status"] == "done"


async def test_job_conflicts_endpoint_reports_the_full_lock(
    harness: PipelineHarness,
) -> None:
    """La liste des conflits vient du serveur : tous les jobs, avec leur arrêtabilité."""
    client = harness.client()
    async with client:
        headers = await login(client, "admin", "admin")
        created = await client.post(
            "/api/works/w1/jobs",
            headers=headers,
            json={"stage": "prepass", "params": {"units": 1, "hold": True}},
        )
        job_id = created.json()["id"]
        await asyncio.wait_for(harness.events["held"].wait(), timeout=15)

        for stage in ("pipeline", "prepass", "export"):
            conflicts = (
                await client.get(f"/api/works/w1/jobs/conflicts?stage={stage}", headers=headers)
            ).json()
            assert [c["id"] for c in conflicts] == [job_id]
            assert conflicts[0]["stage"] == "prepass"
            assert conflicts[0]["hard_stoppable"] is True

        # G-1 : l'audit n'est plus une lecture seule (il écrit des traductions) —
        # il conflit comme les autres étapes de production (BF-05).
        audit_conflicts = (
            await client.get("/api/works/w1/jobs/conflicts?stage=audit", headers=headers)
        ).json()
        assert [c["id"] for c in audit_conflicts] == [job_id]
        assert audit_conflicts[0]["hard_stoppable"] is True

        bad = await client.get("/api/works/w1/jobs/conflicts?stage=inconnue", headers=headers)
        assert bad.status_code == 400

        stopped = await client.post(f"/api/jobs/{job_id}/stop", headers=headers)
        assert stopped.status_code == 200
        harness.events["release"].set()
        await asyncio.wait_for(harness.manager.wait(job_id), timeout=15)


async def test_stop_active_refuses_unconfirmed_conflicts_over_api(
    harness: PipelineHarness, monkeypatch
) -> None:
    """`stop_job_ids` lie l'arrêt aux jobs confirmés : refus avant tout arrêt sinon.

    Depuis G-1, `audit` et `translate` ne peuvent plus tourner ensemble : on
    rétablit localement cette paire pour placer deux jobs actifs et éprouver
    l'arrêt multi-conflits (le comportement testé est celui de `stop_active`).
    """
    from factory.orchestration.manager import STAGE_CONFLICTS

    monkeypatch.setitem(
        STAGE_CONFLICTS, "audit", frozenset({"ingest", "audit", "pipeline"})
    )
    monkeypatch.setitem(
        STAGE_CONFLICTS,
        "translate",
        frozenset({"ingest", "prepass", "rename", "translate", "export", "bench", "pipeline"}),
    )
    client = harness.client()
    async with client:
        headers = await login(client, "admin", "admin")
        first = (
            await client.post(
                "/api/works/w1/jobs",
                headers=headers,
                json={"stage": "audit", "params": {"units": 1, "hold": True}},
            )
        ).json()
        await asyncio.wait_for(harness.events["held"].wait(), timeout=15)
        harness.events["held"].clear()
        second = (
            await client.post(
                "/api/works/w1/jobs",
                headers=headers,
                json={"stage": "translate", "params": {"units": 1, "hold": True}},
            )
        ).json()
        await asyncio.wait_for(harness.events["held"].wait(), timeout=15)

        missing = await client.post(
            "/api/works/w1/jobs",
            headers=headers,
            json={"stage": "pipeline", "params": {}, "stop_active": True},
        )
        assert missing.status_code == 409
        assert "stop_job_ids" in missing.json()["detail"]

        partial = await client.post(
            "/api/works/w1/jobs",
            headers=headers,
            json={
                "stage": "pipeline",
                "params": {},
                "stop_active": True,
                "stop_job_ids": [first["id"]],
            },
        )
        assert partial.status_code == 409
        assert "non confirmé" in partial.json()["detail"]

        jobs = (await client.get("/api/works/w1/jobs")).json()
        assert next(j for j in jobs if j["id"] == first["id"])["status"] == "running"
        assert next(j for j in jobs if j["id"] == second["id"])["status"] == "running"

        takeover = await client.post(
            "/api/works/w1/jobs",
            headers=headers,
            json={
                "stage": "pipeline",
                "params": {},
                "stop_active": True,
                "stop_job_ids": [first["id"], second["id"]],
            },
        )
        assert takeover.status_code == 201
        new_id = takeover.json()["id"]
        await asyncio.wait_for(harness.manager.wait(first["id"]), timeout=15)
        await asyncio.wait_for(harness.manager.wait(second["id"]), timeout=15)
        await asyncio.wait_for(harness.manager.wait(new_id), timeout=15)

        jobs = (await client.get("/api/works/w1/jobs")).json()
        assert next(j for j in jobs if j["id"] == first["id"])["status"] == "canceled"
        assert next(j for j in jobs if j["id"] == second["id"])["status"] == "canceled"
        assert next(j for j in jobs if j["id"] == new_id)["status"] == "done"


async def test_reader_cannot_mutate_jobs(harness: PipelineHarness) -> None:
    await make_user(harness.app, "reader1", "readerpass1", "reader")
    client = harness.client()
    async with client:
        headers = await login(client, "reader1", "readerpass1")
        assert (await client.get("/api/works")).status_code == 200
        assert (
            await client.post(
                "/api/works/w1/jobs", headers=headers, json={"stage": "prepass"}
            )
        ).status_code == 403
        assert (await client.post("/api/jobs/1/pause", headers=headers)).status_code == 403


async def test_sse_replays_job_events(harness: PipelineHarness) -> None:
    client = harness.client()
    async with client:
        headers = await login(client, "admin", "admin")
        created = await client.post(
            "/api/works/w1/jobs", headers=headers, json={"stage": "export", "params": {"units": 1}}
        )
        job_id = created.json()["id"]
        await asyncio.wait_for(harness.manager.wait(job_id), timeout=15)
        cookie_header = "; ".join(f"{c.name}={c.value}" for c in client.cookies.jar)

        kinds = await asyncio.wait_for(
            collect_sse_kinds(harness.app, cookie_header, "w1", {"job.done"}), timeout=20
        )
        assert "job.created" in kinds
        assert "job.done" in kinds


async def collect_sse_kinds(
    app: Any, cookie_header: str, work_id: str, want: set[str]
) -> list[str]:
    """Itère le flux SSE via une boucle ASGI manuelle.

    `httpx.ASGITransport` bufferise tout le corps avant de le livrer : inutilisable
    pour un flux temps réel. Ici, chaque chunk est consommé dès son émission.
    """
    scope = {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.3"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": f"/api/works/{work_id}/events",
        "raw_path": f"/api/works/{work_id}/events".encode(),
        "query_string": b"",
        "root_path": "",
        "headers": [
            (b"host", b"testserver"),
            (b"cookie", cookie_header.encode()),
            (b"accept", b"text/event-stream"),
        ],
        "client": ("127.0.0.1", 12345),
        "server": ("testserver", 80),
    }
    sent: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
    body_sent = False
    blocker: asyncio.Future[None] = asyncio.get_running_loop().create_future()

    async def receive() -> dict[str, Any]:
        nonlocal body_sent
        if not body_sent:
            body_sent = True
            return {"type": "http.request", "body": b"", "more_body": False}
        await blocker
        return {"type": "http.disconnect"}

    async def send(message: dict[str, Any]) -> None:
        await sent.put(message)

    task = asyncio.create_task(app(scope, receive, send))
    kinds: list[str] = []
    try:
        while not want <= set(kinds):
            message = await asyncio.wait_for(sent.get(), timeout=20)
            if message["type"] != "http.response.body":
                continue
            for line in message.get("body", b"").decode().splitlines():
                if line.startswith("data:"):
                    kinds.append(json.loads(line[5:])["kind"])
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
    return kinds

async def test_stopping_job_blocks_archive_and_purge(harness: PipelineHarness) -> None:
    """BF-09 : `stopping` est un état actif — archive et purge refusées.

    Un job CLI/externe en cours d'arrêt peut encore écrire : la définition des
    statuts actifs est **unique** (verrous, affichage, archivage, purge) et
    inclut `stopping` jusqu'à un état terminal.
    """
    client = harness.client()
    async with client:
        headers = await login(client, "admin", "admin")
        async with harness.session_factory() as session:
            job = Job(
                work_id="w1",
                stage="audit",
                status="stopping",
                params={},
                triggered_by="cli",
            )
            session.add(job)
            await session.commit()

        detail = (await client.get("/api/works/w1")).json()
        assert detail["active_jobs"] == 1, "`stopping` compte comme job actif (affichage)"

        refused = await client.delete("/api/works/w1", headers=headers)
        assert refused.status_code == 409
        purge = await client.delete("/api/works/w1/purge", headers=headers)
        assert purge.status_code == 409

        # État terminal : l'archivage redevient possible.
        async with harness.session_factory() as session:
            row = await session.get(Job, job.id)
            row.status = "canceled"
            await session.commit()
        archived = await client.delete("/api/works/w1", headers=headers)
        assert archived.status_code == 200
