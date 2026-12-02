"""Registre process-local des requetes LLM en vol : equilibre et instantane."""

from __future__ import annotations

import asyncio

import pytest
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from factory.llm import inflight
from factory.llm import secrets as sec
from factory.llm.client import LlmError
from tests.helpers import build_stub_gateway, make_transport

MASTER = "master-secret-test-1234567890abcd"


class A(BaseModel):
    a: int


@pytest.fixture(autouse=True)
def _master_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sec, "_from_env", lambda: MASTER)


@pytest.fixture(autouse=True)
def _clean_registry():
    inflight.clear()
    yield
    inflight.clear()


def test_begin_end_balanced_and_snapshot_content() -> None:
    token = inflight.begin(
        "translator", "m/one", run_id="run-1", backend_id="b1", thinking=True
    )
    assert token
    calls = inflight.snapshot()
    assert len(calls) == 1
    call = calls[0]
    assert call["role"] == "translator"
    assert call["model"] == "m/one"
    assert call["run_id"] == "run-1"
    assert call["backend_id"] == "b1"
    assert call["thinking"] is True
    assert isinstance(call["elapsed_ms"], int)
    assert call["elapsed_ms"] >= 0
    assert "started_at" in call

    inflight.end(token)
    assert inflight.snapshot() == []


def test_end_is_idempotent_and_unknown_token_is_noop() -> None:
    token = inflight.begin("judge", "m/two")
    inflight.end(token)
    # Deuxieme retrait et jeton inconnu : jamais d'exception, jamais de negatif.
    inflight.end(token)
    inflight.end("unknown-token")
    assert inflight.snapshot() == []


def test_snapshot_newest_first() -> None:
    first = inflight.begin("extractor", "m/one")
    second = inflight.begin("analyst", "m/two")

    roles = [row["role"] for row in inflight.snapshot()]
    assert roles == ["analyst", "extractor"]

    inflight.end(first)
    inflight.end(second)


def test_balanced_on_success_error_and_cancel() -> None:
    async def attempt(mode: str) -> None:
        token = inflight.begin("translator", "m/x", run_id=mode)
        try:
            if mode == "error":
                raise RuntimeError("boom")
            if mode == "cancel":
                raise asyncio.CancelledError
        finally:
            inflight.end(token)

    async def run() -> None:
        await attempt("success")
        with pytest.raises(RuntimeError):
            await attempt("error")
        with pytest.raises(asyncio.CancelledError):
            await attempt("cancel")

    asyncio.run(run())
    assert inflight.snapshot() == []


async def _complete(gateway, session: AsyncSession, key: str):
    return await gateway.complete(
        session=session,
        role="extractor",
        messages=[{"role": "user", "content": "x"}],
        schema=A,
        idempotency_key=key,
    )


async def test_complete_releases_after_success_and_error(
    session: AsyncSession, tmp_path
) -> None:
    """Le hook de la passerelle libere la place sur succes comme sur erreur."""
    gateway = build_stub_gateway(
        session, make_transport(lambda _model, _body: '{"a": 1}'), tmp_path, run_id="run-ok"
    )
    _parsed, call = await _complete(gateway, session, "inflight-ok")
    assert call.status == "ok"
    assert inflight.snapshot() == []

    def boom(_model: str, _body: dict) -> str:
        raise RuntimeError("panne")

    failing = build_stub_gateway(session, make_transport(boom), tmp_path, run_id="run-err")
    with pytest.raises(LlmError):
        await _complete(failing, session, "inflight-error")
    assert inflight.snapshot() == []


async def test_complete_releases_after_cancel(session: AsyncSession, tmp_path) -> None:
    """Une annulation cooperative ne fuit jamais de place dans le registre."""

    def cancel(_model: str, _body: dict) -> str:
        raise asyncio.CancelledError

    gateway = build_stub_gateway(session, make_transport(cancel), tmp_path, run_id="run-cancel")
    with pytest.raises(asyncio.CancelledError):
        await _complete(gateway, session, "inflight-cancel")
    assert inflight.snapshot() == []
