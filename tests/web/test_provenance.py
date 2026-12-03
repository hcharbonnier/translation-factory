"""W6.3 : provenance consultable — journal d'appels LLM, brouillons, manifestes."""

from __future__ import annotations

from typing import Any

import httpx
import pytest_asyncio
from sqlalchemy.ext.asyncio import async_sessionmaker

from factory.config import get_settings
from factory.db.orm import LlmCall, Run
from factory.llm.artifacts import ArtifactStore
from factory.orchestration.manager import JobManager
from factory.web.app import create_app
from tests.web.conftest import login, make_user


class Harness:
    def __init__(self, app: Any, session_factory: Any) -> None:
        self.app = app
        self.session_factory = session_factory

    def client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app), base_url="http://testserver"
        )


@pytest_asyncio.fixture
async def harness(engine, tmp_path) -> Harness:
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    settings = get_settings().model_copy(update={"artifacts_dir": tmp_path})
    manager = JobManager(session_factory, settings=settings, poll_interval=0.05)
    app = create_app(session_factory, cookie_secure=False, orchestrator=manager)
    store = ArtifactStore(tmp_path)
    payload_ref = store.store({"parsed": {"draft": "brouillon"}, "raw": "sortie brute"})
    async with app.router.lifespan_context(app):
        async with session_factory() as session:
            for i in range(3):
                session.add(
                    LlmCall(
                        run_id="prepass-w1",
                        role="extractor" if i < 2 else "translator",
                        model="m-test",
                        prompt_version="v3",
                        bible_version=1,
                        input_tokens=10,
                        output_tokens=5,
                        latency_ms=12,
                        cost_usd=0.001,
                        idempotency_key=f"k-{i}",
                        status="ok",
                        payload_ref=payload_ref if i == 0 else None,
                        request_payload={"model": "m-test", "messages": []} if i == 0 else None,
                        response_payload='{"a": 1}' if i == 0 else None,
                    )
                )
            session.add(
                Run(
                    id="prepass-w1#1",
                    models={"translator": "m-test"},
                    prompts_version="v3",
                    bible_version=1,
                    config={"concurrency": 4},
                    git_commit="abc123",
                    status="done",
                )
            )
            await session.commit()
        yield Harness(app, session_factory)


async def test_llm_calls_detail_pagination_and_filters(harness: Harness) -> None:
    async with harness.client() as client:
        await login(client, "admin", "admin")
        page = (await client.get("/api/llm-calls/detail?limit=2")).json()
        assert page["total"] == 3
        assert len(page["items"]) == 2
        first = page["items"][0]
        assert first["role"] in ("extractor", "translator")
        assert first["cost_usd"] == 0.001
        assert first["prompt_version"] == "v3"
        assert first["bible_version"] == 1
        assert "request_payload" not in first, "les payloads de debug ne sont pas exposes"
        assert "response_payload" not in first
        assert "thinking" not in first
        for field in (
            "job_id",
            "chapter_id",
            "window_id",
            "pass_index",
            "judge_passes",
            "batch_index",
            "hard_window_reason",
        ):
            assert field not in first, "la provenance interne n'est pas exposee implicitement"

        offset = (await client.get("/api/llm-calls/detail?limit=2&offset=2")).json()
        assert len(offset["items"]) == 1

        filtered = (await client.get("/api/llm-calls/detail?role=translator")).json()
        assert filtered["total"] == 1
        assert filtered["items"][0]["role"] == "translator"

        by_run = (await client.get("/api/llm-calls/detail?run_id=prepass-w1")).json()
        assert by_run["total"] == 3

        by_status = (await client.get("/api/llm-calls/detail?status=error")).json()
        assert by_status["total"] == 0


async def test_llm_call_payload_round_trip(harness: Harness) -> None:
    async with harness.client() as client:
        await login(client, "admin", "admin")
        page = (await client.get("/api/llm-calls/detail")).json()
        with_payload = next(i for i in page["items"] if i["payload_ref"])
        payload = await client.get(f"/api/llm-calls/{with_payload['id']}/payload")
        assert payload.status_code == 200
        assert payload.json() == {"parsed": {"draft": "brouillon"}, "raw": "sortie brute"}

        without = next(i for i in page["items"] if not i["payload_ref"])
        missing = await client.get(f"/api/llm-calls/{without['id']}/payload")
        assert missing.status_code == 404

        unknown = await client.get("/api/llm-calls/9999/payload")
        assert unknown.status_code == 404


async def test_work_runs_manifest(harness: Harness) -> None:
    async with harness.client() as client:
        await login(client, "admin", "admin")
        runs = (await client.get("/api/works/w1/runs")).json()
        assert len(runs) == 1
        run = runs[0]
        assert run["id"] == "prepass-w1#1"
        assert run["prompts_version"] == "v3"
        assert run["bible_version"] == 1
        assert run["git_commit"] == "abc123"
        assert run["models"] == {"translator": "m-test"}

        other = (await client.get("/api/works/w2/runs")).json()
        assert other == []


async def test_provenance_requires_authentication(client: httpx.AsyncClient) -> None:
    assert (await client.get("/api/llm-calls/detail")).status_code == 401
    assert (await client.get("/api/works/w1/runs")).status_code == 401


async def test_provenance_readable_by_reader(make_client, app) -> None:
    await make_user(app, "lecteur", "motdepasse1", "reader")
    client = await make_client()
    await login(client, "lecteur", "motdepasse1")
    assert (await client.get("/api/llm-calls/detail")).status_code == 200
