"""W5 : parcours end-to-end léger — login → pause → retouche bible → reprise."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import httpx
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from factory.db import persist
from factory.db.orm import Alias as AliasRow
from factory.db.orm import AuditLog, Translation
from factory.db.orm import Entity as EntityRow
from factory.db.orm import TermDecision as TermDecisionRow
from factory.models.ir import Arc, Chapter, Segment, SegmentType, Work, source_hash
from factory.orchestration.manager import JobManager
from factory.web.app import create_app
from tests.helpers import build_stub_gateway, make_transport
from tests.web.conftest import login, seed_llm_config


class E2EHarness:
    def __init__(
        self,
        app: Any,
        session_factory: Any,
        manager: JobManager,
        events: dict[str, asyncio.Event],
    ) -> None:
        self.app = app
        self.session_factory = session_factory
        self.manager = manager
        self.events = events

    def client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app), base_url="http://testserver"
        )


@pytest_asyncio.fixture
async def harness(engine, tmp_path) -> E2EHarness:
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    events = {"held": asyncio.Event(), "release": asyncio.Event()}

    async def fake_stage(ctx: Any) -> dict[str, Any]:
        for i in range(3):
            await ctx.checkpoint()
            if i == 0:
                events["held"].set()
                await events["release"].wait()
        return {"units": 3}

    transport = make_transport(lambda model, body: json.dumps({"translations": []}))

    async def gateway_factory(run_id: str) -> Any:
        return build_stub_gateway(None, transport, tmp_path, run_id=run_id)

    manager = JobManager(
        session_factory,
        gateway_factory=gateway_factory,
        runners={"prepass": fake_stage},
        poll_interval=0.05,
    )
    app = create_app(session_factory, cookie_secure=False, orchestrator=manager)

    async with app.router.lifespan_context(app):
        await seed_llm_config(session_factory)
        async with session_factory() as session:
            work = Work(
                id="w1",
                title="E2E",
                chapters=[
                    Chapter(
                        index=1,
                        segments=[
                            Segment(
                                id="w1.c0001.p00001",
                                chapter_index=1,
                                index=0,
                                source_text="林黛玉醒来。",
                                source_hash=source_hash("林黛玉醒来。"),
                                char_count=6,
                                type=SegmentType.NARRATION,
                            )
                        ],
                    )
                ],
                arcs=[Arc(index=0, chapter_start=1, chapter_end=1)],
            )
            await persist.save_work(session, work)
            session.add(
                EntityRow(
                    id="e1", work_id="w1", type="character", canonical_form="林黛玉", first_chapter=1
                )
            )
            session.add(AliasRow(entity_id="e1", alias_form="林黛玉", frequency=5))
            session.add(
                TermDecisionRow(
                    entity_id="e1", target_form="Lin Daiyu", version=1, auteur="nomenclature"
                )
            )
            session.add(
                Translation(
                    segment_id="w1.c0001.p00001",
                    attempt=1,
                    texte="traduction",
                    context_hash="hash-obsolette",
                    idempotency_key="tr-0",
                    model="m",
                    prompt_version="v3",
                    bible_version=1,
                    status="accepted",
                )
            )
            await session.commit()
        yield E2EHarness(app, session_factory, manager, events)


async def test_login_pause_bible_edit_resume(harness: E2EHarness) -> None:
    """Parcours W5 : login → pause d'une étape → retouche de bible → reprise."""
    client = harness.client()
    async with client:
        # 1. Connexion (seed admin/admin, avertisissement de mot de passe).
        headers = await login(client, "admin", "admin")
        me = (await client.get("/api/auth/me")).json()
        assert me["must_change_password"] is True

        # 2. Lancement d'une étape et pause coopérative.
        created = await client.post(
            "/api/works/w1/jobs",
            headers=headers,
            json={"stage": "prepass", "params": {"units": 3}},
        )
        assert created.status_code == 201
        job_id = created.json()["id"]
        await asyncio.wait_for(harness.events["held"].wait(), timeout=15)
        paused = await client.post(f"/api/jobs/{job_id}/pause", headers=headers)
        assert paused.status_code == 200
        assert paused.json()["status"] == "paused"

        # 3. Retouche de la bible pendant la pause : nouvelle version `human`
        #    + invalidation des segments dépendants (invariants 2/6).
        edit = await client.patch(
            "/api/works/w1/bible/entities/e1",
            headers=headers,
            json={
                "expected_version": 1,
                "target_form": "Lin Daiyu (Daiyu)",
                "invalidate": True,
                "reason": "relecture",
            },
        )
        assert edit.status_code == 200
        assert edit.json()["decision"]["version"] == 2
        assert edit.json()["decision"]["auteur"] == "human"
        assert edit.json()["impact"]["stale_chapters"] == [1]

        # 4. Reprise : l'étape reprend là où elle s'est arrêtée, sans doublon.
        resumed = await client.post(f"/api/jobs/{job_id}/resume", headers=headers)
        assert resumed.status_code == 200
        harness.events["release"].set()
        await asyncio.wait_for(harness.manager.wait(job_id), timeout=15)
        jobs = (await client.get("/api/works/w1/jobs")).json()
        assert next(j for j in jobs if j["id"] == job_id)["status"] == "done"

        async with harness.session_factory() as session:
            translations = (await session.execute(select(Translation))).scalars().all()
            actions = {a.action for a in (await session.execute(select(AuditLog))).scalars().all()}
        assert {t.status for t in translations} == {"stale"}
        # Traçabilité complète du parcours (invariant 9).
        assert {
            "auth.login",
            "job.start",
            "job.pause",
            "bible.decision_edit",
            "job.resume",
        } <= actions
