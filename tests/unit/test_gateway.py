"""Tests de la passerelle LLM : idempotence, journalisation, repli, budget."""

from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from factory.db.orm import LlmCall
from factory.llm.budget import BudgetExceeded
from factory.llm.gateway import LlmResponseError
from tests.helpers import build_stub_gateway, make_transport, never_called


class A(BaseModel):
    a: int


def _messages() -> list[dict[str, str]]:
    return [{"role": "user", "content": "x"}]


async def test_idempotency_reuses_payload(session: AsyncSession, tmp_path: Path) -> None:
    calls = 0

    def handler(model: str, body: dict) -> str:
        nonlocal calls
        calls += 1
        return '{"a": 1}'

    gateway = build_stub_gateway(session, make_transport(handler), tmp_path)
    r1, call1 = await gateway.complete(
        session=session, role="extractor", messages=_messages(), schema=A, idempotency_key="k1"
    )
    r2, _call2 = await gateway.complete(
        session=session, role="extractor", messages=_messages(), schema=A, idempotency_key="k1"
    )
    assert r1.a == 1 and r2.a == 1
    assert calls == 1, "le transport ne doit être appelé qu'une fois (idempotence)"
    assert call1.idempotency_key == "k1"
    assert call1.payload_ref, "le payload doit être archivé"


async def test_logs_call(session: AsyncSession, tmp_path: Path) -> None:
    gateway = build_stub_gateway(
        session, make_transport(lambda m, b: '{"a": 7}'), tmp_path, run_id="run1"
    )
    await gateway.complete(
        session=session,
        role="extractor",
        messages=_messages(),
        schema=A,
        idempotency_key="k1",
        prompt_version="v1",
    )
    await session.commit()
    calls = (await session.execute(select(LlmCall))).scalars().all()
    assert len(calls) == 1
    assert calls[0].role == "extractor"
    assert calls[0].model == "anthropic/claude-sonnet-4-5"
    assert calls[0].prompt_version == "v1"
    assert calls[0].run_id == "run1"
    assert calls[0].idempotency_key == "k1"
    assert calls[0].status == "ok"
    assert calls[0].input_tokens == 10
    assert calls[0].output_tokens == 5


async def test_fallback_on_primary_failure(session: AsyncSession, tmp_path: Path) -> None:
    attempts = {"primary": 0, "fallback": 0}

    def handler(model: str, body: dict) -> str:
        if model == "anthropic/claude-sonnet-4-5":
            attempts["primary"] += 1
            raise LlmResponseError("boom")
        attempts["fallback"] += 1
        return '{"a": 1}'

    gateway = build_stub_gateway(session, make_transport(handler), tmp_path)
    r, _ = await gateway.complete(
        session=session,
        role="extractor",
        messages=_messages(),
        schema=A,
        idempotency_key="k1",
        max_attempts=2,
    )
    assert r.a == 1
    assert attempts["primary"] == 2
    assert attempts["fallback"] == 1


async def test_all_models_fail_raises(session: AsyncSession, tmp_path: Path) -> None:
    def handler(model: str, body: dict) -> str:
        raise LlmResponseError("toujours en panne")

    gateway = build_stub_gateway(session, make_transport(handler), tmp_path)
    with pytest.raises(Exception, match="tous les modèles"):
        await gateway.complete(
            session=session, role="extractor", messages=_messages(), schema=A, idempotency_key="k1"
        )


async def test_schema_mismatch_raises(session: AsyncSession, tmp_path: Path) -> None:
    gateway = build_stub_gateway(session, make_transport(lambda m, b: '{"b": 1}'), tmp_path)
    with pytest.raises(Exception, match="schéma non conforme"):
        await gateway.complete(
            session=session, role="extractor", messages=_messages(), schema=A, idempotency_key="k1"
        )


async def test_budget_exceeded(session: AsyncSession, tmp_path: Path) -> None:
    session.add(LlmCall(role="extractor", model="m", cost_usd=100.0, idempotency_key="other"))
    await session.commit()
    gateway = build_stub_gateway(session, never_called(), tmp_path, budget_usd=50.0)
    with pytest.raises(BudgetExceeded):
        await gateway.complete(
            session=session, role="extractor", messages=_messages(), schema=A, idempotency_key="k1"
        )


async def test_structured_output_uses_tools(session: AsyncSession, tmp_path: Path) -> None:
    bodies: list[dict] = []

    def handler(model: str, body: dict) -> str:
        bodies.append(body)
        return '{"a": 1}'

    gateway = build_stub_gateway(session, make_transport(handler), tmp_path)
    await gateway.complete(
        session=session, role="extractor", messages=_messages(), schema=A, idempotency_key="k1"
    )
    body = bodies[0]
    assert "response_format" not in body
    assert len(body["tools"]) == 1
    fn = body["tools"][0]["function"]
    assert fn["name"] == "extractor_output"
    assert body["tool_choice"] == {
        "type": "function",
        "function": {"name": "extractor_output"},
    }
    # schéma strict : properties requises, pas de properties superflues.
    params = fn["parameters"]
    assert params.get("additionalProperties") is False
    assert params.get("required") == ["a"]
    assert params.get("properties") == {"a": {"type": "integer"}}


async def test_structured_output_ignores_json_mode(session: AsyncSession, tmp_path: Path) -> None:
    """La sortie structurée (tools) est indépendante du mode JSON (json_mode)."""
    bodies: list[dict] = []

    def handler(model: str, body: dict) -> str:
        bodies.append(body)
        return '{"a": 1}'

    gateway = build_stub_gateway(session, make_transport(handler), tmp_path, json_mode=False)
    await gateway.complete(
        session=session, role="extractor", messages=_messages(), schema=A, idempotency_key="k1"
    )
    assert "response_format" not in bodies[0]
    assert "tools" in bodies[0]
