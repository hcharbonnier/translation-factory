"""W6 : indicateur de progression des jobs — `jobs.progress` exposé par l'API."""

from __future__ import annotations

from typing import Any

import httpx
import pytest_asyncio
from sqlalchemy.ext.asyncio import async_sessionmaker

from factory.db.orm import Work as WorkRow
from factory.orchestration.manager import JobManager
from factory.web.app import create_app
from tests.web.conftest import login


class Harness:
    def __init__(self, app: Any, manager: JobManager) -> None:
        self.app = app
        self.manager = manager

    def client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app), base_url="http://testserver"
        )


@pytest_asyncio.fixture
async def harness(engine) -> Harness:
    session_factory = async_sessionmaker(engine, expire_on_commit=False)

    async def fake_stage(ctx: Any) -> dict[str, Any]:
        await ctx.progress(
            {
                "phase": "map",
                "current": 1,
                "total": 2,
                "message": "chapitre 1",
                "overall": {"current": 1, "total": 2, "unit": "chapters", "label": "prepass"},
                "task": {"current": 1, "total": 2, "unit": "chapters", "label": "map"},
            }
        )
        await ctx.checkpoint()
        await ctx.progress(
            {
                "phase": "map",
                "current": 2,
                "total": 2,
                "overall": {"current": 2, "total": 2, "unit": "chapters", "label": "prepass"},
                "task": {"current": 2, "total": 2, "unit": "chapters", "label": "map"},
            }
        )
        return {"ok": True}

    manager = JobManager(session_factory, runners={"prepass": fake_stage}, poll_interval=0.05)
    app = create_app(session_factory, cookie_secure=False, orchestrator=manager)
    async with app.router.lifespan_context(app):
        async with session_factory() as session:
            session.add(
                WorkRow(id="w1", title="Test", source_language="zh-s", target_language="fr")
            )
            await session.commit()
        yield Harness(app, manager)


async def test_job_progress_visible_in_api(harness: Harness) -> None:
    async with harness.client() as client:
        headers = await login(client, "admin", "admin")
        created = await client.post(
            "/api/works/w1/jobs", headers=headers, json={"stage": "prepass", "params": {}}
        )
        assert created.status_code == 201, created.text
        job_id = created.json()["id"]
        await harness.manager.wait(job_id)

        detail = (await client.get("/api/works/w1")).json()
        job = next(j for j in detail["jobs"] if j["id"] == job_id)
        assert job["status"] == "done"
        assert job["progress"] == {
            "phase": "map",
            "current": 2,
            "total": 2,
            "overall": {"current": 2, "total": 2, "unit": "chapters", "label": "prepass"},
            "task": {"current": 2, "total": 2, "unit": "chapters", "label": "map"},
        }
