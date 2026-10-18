"""W5 : conf LLM dans la webui — consultation et test tracé (aucun hébergement)."""

from __future__ import annotations

from typing import Any

import httpx
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from factory.db.orm import AuditLog, LlmCall
from factory.orchestration.manager import JobManager
from factory.web.app import create_app
from tests.helpers import build_stub_gateway, make_transport
from tests.web.conftest import login, make_user


class LlmHarness:
    def __init__(self, app: Any) -> None:
        self.app = app

    def client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app), base_url="http://testserver"
        )


def make_harness(engine: Any, tmp_path: Any, transport: Any) -> Any:
    async def build() -> LlmHarness:
        session_factory = async_sessionmaker(engine, expire_on_commit=False)

        def gateway_factory(run_id: str) -> Any:
            return build_stub_gateway(None, transport, tmp_path, run_id=run_id)

        manager = JobManager(session_factory, gateway_factory=gateway_factory)
        app = create_app(session_factory, cookie_secure=False, orchestrator=manager)
        return LlmHarness(app)

    return build()


@pytest_asyncio.fixture
async def harness(engine, tmp_path) -> LlmHarness:
    transport = make_transport(lambda model, body: "ok")
    built = await make_harness(engine, tmp_path, transport)
    async with built.app.router.lifespan_context(built.app):
        yield built


@pytest_asyncio.fixture
async def broken_harness(engine, tmp_path) -> LlmHarness:
    def boom(model: str, body: dict[str, Any]) -> str:
        del model, body
        raise RuntimeError("endpoint injoignable")

    built = await make_harness(engine, tmp_path, make_transport(boom))
    async with built.app.router.lifespan_context(built.app):
        yield built


async def test_config_visible_without_secret(harness: LlmHarness) -> None:
    client = harness.client()
    async with client:
        headers = await login(client, "admin", "admin")
        del headers
        response = await client.get("/api/llm/config")
        assert response.status_code == 200
        body = response.json()
        assert body["base_url"]
        assert body["prompts_version"]
        roles = {r["role"]: r for r in body["roles"]}
        assert {"extractor", "analyst", "translator", "judge", "council"} <= set(roles)
        assert roles["judge"]["model"]
        assert roles["translator"]["spec"]
        # Jamais la clé API dans la réponse.
        assert "api_key" not in response.text
        assert "changeme" not in response.text


async def test_config_requires_editor(harness: LlmHarness) -> None:
    await make_user(harness.app, "reader1", "readerpass1", "reader")
    client = harness.client()
    async with client:
        assert (await client.get("/api/llm/config")).status_code == 401
        headers = await login(client, "reader1", "readerpass1")
        assert (await client.get("/api/llm/config")).status_code == 403
        assert (
            await client.post("/api/llm/test", headers=headers, json={"role": "translator"})
        ).status_code == 403


async def test_test_role_ok_and_traced(harness: LlmHarness) -> None:
    client = harness.client()
    async with client:
        headers = await login(client, "admin", "admin")
        response = await client.post(
            "/api/llm/test", headers=headers, json={"role": "translator"}
        )
        assert response.status_code == 200
        body = response.json()
        assert body["ok"] is True
        assert body["model"]
        assert body["response"] == "ok"
        assert body["latency_ms"] is not None

        async with harness.app.state.session_factory() as session:
            calls = (await session.execute(select(LlmCall))).scalars().all()
            actions = {a.action for a in (await session.execute(select(AuditLog))).scalars().all()}
        assert len(calls) == 1
        assert calls[0].role == "translator"
        assert calls[0].idempotency_key.startswith("llm-test:")
        assert "llm.test" in actions


async def test_test_role_unknown(harness: LlmHarness) -> None:
    client = harness.client()
    async with client:
        headers = await login(client, "admin", "admin")
        response = await client.post(
            "/api/llm/test", headers=headers, json={"role": "inconnu"}
        )
        assert response.status_code == 400


async def test_test_role_failure_reported(broken_harness: LlmHarness) -> None:
    client = broken_harness.client()
    async with client:
        headers = await login(client, "admin", "admin")
        response = await client.post(
            "/api/llm/test", headers=headers, json={"role": "translator"}
        )
        assert response.status_code == 200
        body = response.json()
        assert body["ok"] is False
        assert "injoignable" in body["error"]

        async with broken_harness.app.state.session_factory() as session:
            actions = {a.action for a in (await session.execute(select(AuditLog))).scalars().all()}
        assert "llm.test_failed" in actions
