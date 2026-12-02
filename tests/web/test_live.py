"""HUD temps reel : forme et bornes de `GET /api/live`.

Le registre LLM est mocke (aucun appel reseau) ; les jobs viennent de vraies
lignes SQLite. On verifie les totaux, l'ordre (plus recents d'abord), les
jointures d'oeuvre et le plafond des listes sans plafonner les compteurs.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import httpx
import pytest_asyncio
from sqlalchemy.ext.asyncio import async_sessionmaker

from factory.db.orm import Job, Work
from factory.llm import inflight
from factory.orchestration.manager import JobManager
from factory.web.app import create_app
from tests.web.conftest import login


class Harness:
    def __init__(self, app: Any, session_factory: Any) -> None:
        self.app = app
        self.session_factory = session_factory

    def client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app), base_url="http://testserver"
        )


@pytest_asyncio.fixture
async def harness(engine) -> Harness:
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    manager = JobManager(session_factory, poll_interval=0.05)
    app = create_app(session_factory, cookie_secure=False, orchestrator=manager)
    inflight.clear()
    async with app.router.lifespan_context(app):
        async with session_factory() as session:
            session.add(Work(id="w1", title="Alpha", source_language="zh-s", target_language="fr"))
            session.add(Work(id="w2", title="Beta", source_language="zh-s", target_language="fr"))
            await session.commit()
        async with session_factory() as session:
            session.add(
                Job(
                    work_id="w1",
                    stage="translate",
                    status="running",
                    triggered_by="tester",
                    params={},
                    progress={"phase": "map", "current": 1, "total": 2},
                )
            )
            session.add(
                Job(
                    work_id="w2",
                    stage="prepass",
                    status="paused",
                    triggered_by="tester",
                    params={},
                )
            )
            session.add(
                Job(
                    work_id="w1",
                    stage="export",
                    status="done",
                    triggered_by="tester",
                    params={},
                )
            )
            await session.commit()
        yield Harness(app, session_factory)
    inflight.clear()


def _call(index: int) -> dict[str, Any]:
    return {
        "role": "translator",
        "model": f"m/{index}",
        "run_id": f"run-{index}",
        "backend_id": "backend-1",
        "started_at": datetime(2026, 1, 1, 12, 0, 0, tzinfo=UTC).isoformat(),
        "elapsed_ms": index * 10,
        "thinking": bool(index % 2),
    }


async def test_live_shape_counts_and_join(
    harness: Harness, monkeypatch
) -> None:
    monkeypatch.setattr(inflight, "snapshot", lambda: [_call(index) for index in range(3)])

    async with harness.client() as client:
        headers = await login(client, "admin", "admin")
        response = await client.get("/api/live", headers=headers)

    assert response.status_code == 200, response.text
    body = response.json()

    assert body["llm"]["count"] == 3
    assert len(body["llm"]["calls"]) == 3
    assert body["llm"]["calls"][0]["role"] == "translator"
    assert body["llm"]["calls"][0]["model"] == "m/0"

    assert body["jobs"]["count"] == 2, "les jobs termines ne comptent pas"
    jobs = body["jobs"]["jobs"]
    assert [job["work_id"] for job in jobs] == ["w2", "w1"], "plus recents d'abord"
    assert {job["work_title"] for job in jobs} == {"Alpha", "Beta"}
    assert jobs[1]["stage"] == "translate"
    assert jobs[1]["status"] == "running"
    assert jobs[1]["progress"] == {"phase": "map", "current": 1, "total": 2}


async def test_live_caps_lists_but_not_counts(
    harness: Harness, monkeypatch
) -> None:
    monkeypatch.setattr(
        inflight, "snapshot", lambda: [_call(index) for index in range(60)]
    )
    async with harness.session_factory() as session:
        for index in range(55):
            session.add(
                Job(
                    work_id="w1",
                    stage="translate",
                    status="running",
                    triggered_by="tester",
                    params={"index": index},
                )
            )
        await session.commit()

    async with harness.client() as client:
        headers = await login(client, "admin", "admin")
        body = (await client.get("/api/live", headers=headers)).json()

    assert body["llm"]["count"] == 60
    assert len(body["llm"]["calls"]) == 50
    assert body["jobs"]["count"] == 57
    assert len(body["jobs"]["jobs"]) == 50


async def test_live_requires_authentication(harness: Harness) -> None:
    async with harness.client() as client:
        response = await client.get("/api/live")

    assert response.status_code == 401
