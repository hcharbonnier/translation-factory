"""Structured output transport tests: `output_mode` (invariant 4).

A model that cannot emit a *tool call* writes the call as text, loops
without stopping and saturates the backend context ("Context size has been
exceeded") - this is the crash mode of the `judge` role (report
`docs/rapport.md` §7). The output transport is
therefore a **per-role** setting: `tool_call`, `json_schema` (same strict schema,
no *tool call* required) or `auto` (automatic fallback).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from factory.llm.artifacts import ArtifactStore
from factory.llm.budget import Budget
from factory.llm.client import JsonSchemaUnsupported, LlmError, LlmGateway, Usage, _response_content
from factory.llm.roles import ModelsConfig, RoleConfig
from tests.helpers import build_stub_gateway, make_transport


class A(BaseModel):
    a: int


def _messages() -> list[dict[str, str]]:
    return [{"role": "user", "content": "x"}]


def _models(mode: str, **kwargs: Any) -> ModelsConfig:
    return ModelsConfig(
        version=1,
        roles={"extractor": RoleConfig(model="m/e", output_mode=mode, **kwargs)},
    )


def _gateway(tmp_path: Path, models: ModelsConfig, backend: _StubBackend) -> LlmGateway:
    return LlmGateway(
        models=models,
        artifacts=ArtifactStore(tmp_path),
        budget=Budget(limit_usd=1000.0, run_id=None),
        base_url="http://stub",
        transport=backend,
    )


class _StubBackend:
    """Backend stub (SDK boundary): logs the params and responds according to a script."""

    def __init__(self, *, refuse_json_schema: bool = False, message: dict[str, Any] | None = None):
        self.bodies: list[dict] = []
        self.refuse_json_schema = refuse_json_schema
        self.message = message or {"role": "assistant", "content": '{"a": 1}'}

    async def __call__(self, model: str, body: dict[str, Any]) -> tuple[str, Usage, int, float]:
        self.bodies.append(body)
        if self.refuse_json_schema and "response_format" in body:
            raise JsonSchemaUnsupported("response_format: json_schema is not supported")
        structured = "response_format" in body or "tools" in body
        content = _response_content(self.message, structured=structured)
        return content, Usage(input_tokens=10, output_tokens=5), 1, 0.0


# --- request construction ----------------------------------------------------


async def test_json_schema_mode_sends_response_format(
    session: AsyncSession, tmp_path: Path
) -> None:
    """`json_schema`: the strict schema goes into `response_format`, without `tools`."""
    bodies: list[dict] = []

    def handler(model: str, body: dict) -> str:
        bodies.append(body)
        return '{"a": 1}'

    gateway = build_stub_gateway(session, make_transport(handler), tmp_path, models=_models("json_schema"))
    parsed, _call = await gateway.complete(
        session=session, role="extractor", messages=_messages(), schema=A, idempotency_key="k1"
    )
    assert parsed.a == 1
    body = bodies[0]
    assert "tools" not in body
    assert "tool_choice" not in body
    response_format = body["response_format"]
    assert response_format["type"] == "json_schema"
    assert response_format["json_schema"]["strict"] is True
    schema = response_format["json_schema"]["schema"]
    # SAME strict schema as the function calling transport.
    assert schema.get("additionalProperties") is False
    assert schema.get("required") == ["a"]
    assert schema.get("properties") == {"a": {"type": "integer"}}


async def test_tool_call_mode_keeps_tools(session: AsyncSession, tmp_path: Path) -> None:
    """`tool_call` (default): unchanged historical behavior."""
    bodies: list[dict] = []

    def handler(model: str, body: dict) -> str:
        bodies.append(body)
        return '{"a": 1}'

    gateway = build_stub_gateway(session, make_transport(handler), tmp_path, models=_models("tool_call"))
    await gateway.complete(
        session=session, role="extractor", messages=_messages(), schema=A, idempotency_key="k1"
    )
    body = bodies[0]
    assert "response_format" not in body
    assert body["tools"][0]["function"]["name"] == "extractor_output"
    assert body["tool_choice"] == {
        "type": "function",
        "function": {"name": "extractor_output"},
    }


async def test_auto_mode_prefers_json_schema(session: AsyncSession, tmp_path: Path) -> None:
    """`auto`: `json_schema` first - the transport that depends on no tool call."""
    bodies: list[dict] = []

    def handler(model: str, body: dict) -> str:
        bodies.append(body)
        return '{"a": 1}'

    gateway = build_stub_gateway(session, make_transport(handler), tmp_path, models=_models("auto"))
    await gateway.complete(
        session=session, role="extractor", messages=_messages(), schema=A, idempotency_key="k1"
    )
    assert bodies[0]["response_format"]["type"] == "json_schema"
    assert "tools" not in bodies[0]


# --- automatic fallback ------------------------------------------------------


async def test_auto_falls_back_to_tool_call_on_unsupported_field(
    session: AsyncSession, tmp_path: Path
) -> None:
    """`auto`: a backend that refuses `response_format` is replayed in function calling."""
    client = _StubBackend(refuse_json_schema=True)
    gateway = _gateway(tmp_path, _models("auto"), client)
    async with gateway:
        parsed, _call = await gateway.complete(
            session=session, role="extractor", messages=_messages(), schema=A, idempotency_key="k1"
        )
    assert parsed.a == 1
    assert len(client.bodies) == 2, "un refus doit être rejoué sur l'autre transport"
    assert client.bodies[0]["response_format"]["type"] == "json_schema"
    assert "response_format" not in client.bodies[1]
    assert client.bodies[1]["tools"][0]["function"]["name"] == "extractor_output"


async def test_auto_fallback_is_remembered(session: AsyncSession, tmp_path: Path) -> None:
    """The refusal is remembered: subsequent calls no longer query the field."""
    client = _StubBackend(refuse_json_schema=True)
    gateway = _gateway(tmp_path, _models("auto"), client)
    async with gateway:
        for index in range(3):
            await gateway.complete(
                session=session,
                role="extractor",
                messages=_messages(),
                schema=A,
                idempotency_key=f"k{index}",
            )
    refusals = [b for b in client.bodies if "response_format" in b]
    assert len(refusals) == 1, "le transport ne doit être ré-interrogé qu'une fois"


async def test_json_schema_mode_does_not_fall_back(
    session: AsyncSession, tmp_path: Path
) -> None:
    """Strict `json_schema`: no fallback - the mode is an explicit choice."""
    client = _StubBackend(refuse_json_schema=True)
    gateway = _gateway(tmp_path, _models("json_schema"), client)
    async with gateway:
        with pytest.raises(LlmError):
            await gateway.complete(
                session=session, role="extractor", messages=_messages(), schema=A, idempotency_key="k1"
            )
    assert client.bodies, "la requête doit avoir été partie"
    assert all("response_format" in b for b in client.bodies), "aucun repli de transport"


# --- multi-candidate extraction ----------------------------------------------


async def test_structured_output_reads_reasoning_when_content_empty(
    session: AsyncSession, tmp_path: Path
) -> None:
    """Some models place the JSON in `reasoning` and leave `content` empty."""
    client = _StubBackend(message={"role": "assistant", "content": "", "reasoning": '{"a": 42}'})
    gateway = _gateway(tmp_path, _models("json_schema"), client)
    async with gateway:
        parsed, _call = await gateway.complete(
            session=session, role="extractor", messages=_messages(), schema=A, idempotency_key="k1"
        )
    assert parsed.a == 42


async def test_structured_output_prefers_exploitable_candidate(
    session: AsyncSession, tmp_path: Path
) -> None:
    """A `content` without a complete JSON object does not take precedence over a usable candidate."""
    client = _StubBackend(
        message={"role": "assistant", "content": '{"a": 1', "reasoning": '{"a": 7}'}
    )
    gateway = _gateway(tmp_path, _models("json_schema"), client)
    async with gateway:
        parsed, _call = await gateway.complete(
            session=session, role="extractor", messages=_messages(), schema=A, idempotency_key="k1"
        )
    assert parsed.a == 7


# --- schema ------------------------------------------------------------------


def test_json_schema_payload_is_strict() -> None:
    """The `response_format` payload carries a strict schema, identical to the tool's."""
    from factory.llm.structured import build_json_schema_response, build_tool

    response = build_json_schema_response(A, "extractor")
    tool = build_tool(A, "extractor")
    assert response["json_schema"]["schema"] == tool["function"]["parameters"]
    assert response["json_schema"]["name"] == "extractor_output"
    assert json.dumps(response)  # serializable
