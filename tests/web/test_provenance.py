"""W6.3 : provenance consultable — journal d'appels LLM, brouillons, manifestes."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest_asyncio
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker

from factory.config import get_settings
from factory.db.orm import LlmCall, Run
from factory.llm.artifacts import ArtifactStore
from factory.orchestration.manager import JobManager
from factory.web.app import create_app
from factory.web.payload_view import MAX_PAYLOAD_BYTES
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
                        request_bytes=64 if i == 0 else None,
                        response_bytes=9 if i == 0 else None,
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


async def _add_call(session_factory: Any, **overrides: Any) -> int:
    fields: dict[str, Any] = {
        "run_id": "prepass-w1",
        "role": "translator",
        "model": "m-debug",
        "prompt_version": "v3",
        "bible_version": 1,
        "input_tokens": 1,
        "output_tokens": 1,
        "latency_ms": 5,
        "cost_usd": 0.0,
        "idempotency_key": "k-debug",
        "status": "ok",
        "payload_ref": None,
    }
    fields.update(overrides)
    async with session_factory() as session:
        row = LlmCall(**fields)
        session.add(row)
        await session.flush()
        call_id = row.id
        await session.commit()
        return call_id


async def test_llm_calls_detail_exposes_has_debug_payload(harness: Harness) -> None:
    async with harness.client() as client:
        await login(client, "admin", "admin")
        page = (await client.get("/api/llm-calls/detail")).json()

    with_debug = next(item for item in page["items"] if item["payload_ref"])
    assert with_debug["has_debug_payload"] is True
    without_debug = next(item for item in page["items"] if not item["payload_ref"])
    assert without_debug["has_debug_payload"] is False
    # La liste ne renvoie toujours aucun corps complet.
    assert "request_payload" not in with_debug
    assert "response_payload" not in with_debug


async def test_llm_calls_detail_has_debug_payload_counts_response_only(
    harness: Harness,
) -> None:
    call_id = await _add_call(
        harness.session_factory,
        request_payload=None,
        response_payload="upstream timeout",
        response_bytes=16,
    )

    async with harness.client() as client:
        await login(client, "admin", "admin")
        page = (await client.get("/api/llm-calls/detail")).json()
        row = next(item for item in page["items"] if item["id"] == call_id)
        detail = (await client.get(f"/api/llm-calls/{call_id}/debug")).json()

    assert row["has_debug_payload"] is True
    assert detail["available"] is True
    assert detail["request_payload"] is None
    assert detail["response_payload"] == "upstream timeout"


async def test_llm_calls_detail_has_debug_payload_false_on_sql_null(
    harness: Harness,
) -> None:
    call_id = await _add_call(harness.session_factory)
    # The ORM writes JSON null, but a legacy or external row may hold SQL NULL.
    async with harness.session_factory() as session:
        await session.execute(
            text("UPDATE llm_calls SET request_payload = NULL WHERE id = :id"),
            {"id": call_id},
        )
        await session.commit()

    async with harness.client() as client:
        await login(client, "admin", "admin")
        page = (await client.get("/api/llm-calls/detail")).json()
        row = next(item for item in page["items"] if item["id"] == call_id)
        detail = (await client.get(f"/api/llm-calls/{call_id}/debug")).json()

    assert row["has_debug_payload"] is False
    assert detail["available"] is False
    assert detail["request_payload"] is None
    assert detail["response_payload"] is None


async def test_llm_call_debug_available_and_sanitized(harness: Harness) -> None:
    call_id = await _add_call(
        harness.session_factory,
        status="error",
        request_payload={
            "model": "m-debug",
            "messages": [{"role": "user", "content": "bonjour"}],
            "api_key": "should-never-leak",
            "headers": {"Authorization": "Bearer should-never-leak"},
        },
        response_payload="upstream timeout",
        request_bytes=123,
        response_bytes=16,
        thinking={"thinking": {"type": "enabled"}, "reasoning_effort": "high"},
    )

    async with harness.client() as client:
        await login(client, "admin", "admin")
        response = await client.get(f"/api/llm-calls/{call_id}/debug")

        assert response.status_code == 200, response.text
        assert "should-never-leak" not in response.text
        assert "Authorization" not in response.text
        detail = response.json()
        assert detail["available"] is True
        assert detail["reason"] is None
        assert detail["request_payload"]["messages"][0]["content"] == "bonjour"
        assert "api_key" not in detail["request_payload"]
        assert detail["request_bytes"] == 123
        assert detail["response_payload"] == "upstream timeout"
        assert detail["response_bytes"] == 16
        assert detail["thinking"] == {
            "thinking": {"type": "enabled"},
            "reasoning_effort": "high",
        }
        assert detail["truncated"] is False

        # The content-addressed artifact remains distinct and absent on failure.
        artifact = await client.get(f"/api/llm-calls/{call_id}/payload")
        assert artifact.status_code == 404


async def test_llm_call_debug_unavailable_without_capture(harness: Harness) -> None:
    async with harness.client() as client:
        await login(client, "admin", "admin")
        page = (await client.get("/api/llm-calls/detail")).json()
        without = next(item for item in page["items"] if not item["has_debug_payload"])

        response = await client.get(f"/api/llm-calls/{without['id']}/debug")

    assert response.status_code == 200, response.text
    detail = response.json()
    assert detail["available"] is False
    assert detail["request_payload"] is None
    assert detail["response_payload"] is None
    assert detail["thinking"] is None
    assert "debug" in (detail["reason"] or "").lower()


async def test_llm_call_debug_caps_oversized_request(harness: Harness) -> None:
    oversized = {
        "model": "m-big",
        "messages": [{"role": "user", "content": "x" * (MAX_PAYLOAD_BYTES + 512)}],
    }
    expected_bytes = len(
        json.dumps(oversized, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    )
    call_id = await _add_call(
        harness.session_factory,
        request_payload=oversized,
        request_bytes=expected_bytes,
    )

    async with harness.client() as client:
        await login(client, "admin", "admin")
        response = await client.get(f"/api/llm-calls/{call_id}/debug")

    assert response.status_code == 200, response.text
    detail = response.json()
    assert detail["available"] is True
    assert detail["truncated"] is True
    assert isinstance(detail["request_payload"], str)
    assert len(detail["request_payload"].encode("utf-8")) <= MAX_PAYLOAD_BYTES
    assert detail["request_bytes"] == expected_bytes


async def test_llm_call_debug_requires_auth_and_known_id(harness: Harness) -> None:
    async with harness.client() as client:
        assert (await client.get("/api/llm-calls/1/debug")).status_code == 401

        await login(client, "admin", "admin")
        missing = await client.get("/api/llm-calls/999999/debug")
        assert missing.status_code == 404


async def test_llm_call_payload_artifact_endpoint_unchanged(harness: Harness) -> None:
    async with harness.client() as client:
        await login(client, "admin", "admin")
        page = (await client.get("/api/llm-calls/detail")).json()
        with_payload = next(item for item in page["items"] if item["payload_ref"])
        payload = await client.get(f"/api/llm-calls/{with_payload['id']}/payload")

    assert payload.status_code == 200
    assert payload.json() == {"parsed": {"draft": "brouillon"}, "raw": "sortie brute"}
