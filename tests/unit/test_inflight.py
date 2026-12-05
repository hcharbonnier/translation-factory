"""Registre process-local des requetes LLM en vol : equilibre et instantane."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from factory.llm import inflight
from factory.llm import secrets as sec
from factory.llm.client import LlmError
from factory.llm.rate_limit import RateLimitRegistry
from factory.llm.roles import ModelsConfig, RoleConfig
from tests.helpers import build_stub_gateway, make_transport, never_called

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
    assert call["status"] == "queued", "un appel demarre en file, pas en cours"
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


def test_set_phase_transitions_and_snapshot_status() -> None:
    token = inflight.begin("translator", "m/phase")
    assert inflight.snapshot()[0]["status"] == "queued"

    inflight.set_phase(token, "rate_limited")
    assert inflight.snapshot()[0]["status"] == "rate_limited"

    inflight.set_phase(token, "running")
    assert inflight.snapshot()[0]["status"] == "running"

    inflight.end(token)
    # `end` sans statut terminal explicite : la phase en vol retombe sur `ok`.
    entry = inflight.get(token)
    assert entry is not None
    assert entry["status"] == "ok"


def test_set_phase_is_defensive_and_never_overwrites_terminal() -> None:
    # Jeton inconnu et phase inconnue : aucune exception, aucun effet.
    inflight.set_phase("unknown-token", "running")
    token = inflight.begin("translator", "m/phase")
    inflight.set_phase(token, "not-a-phase")
    assert inflight.snapshot()[0]["status"] == "queued"

    # Un statut terminal pose par `set_call` n'est jamais ecrase par une phase.
    inflight.set_call(token, 7, "error")
    inflight.set_phase(token, "running")
    entry = inflight.get(token)
    assert entry is not None
    assert entry["status"] == "error"
    inflight.end(token)
    ended = inflight.get(token)
    assert ended is not None
    assert ended["status"] == "error"


def test_set_phase_after_end_does_not_resurrect_or_mutate() -> None:
    """`end` retire l'entree : une phase tardive ne la ranime pas."""
    token = inflight.begin("translator", "m/after-end")
    inflight.set_call(token, 1, "ok")
    inflight.end(token)

    inflight.set_phase(token, "running")
    assert inflight.snapshot() == []
    entry = inflight.get(token)
    assert entry is not None
    assert entry["status"] == "ok"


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

def test_snapshot_exposes_stable_id() -> None:
    token = inflight.begin("translator", "m/id", run_id="run-id")
    calls = inflight.snapshot()
    assert len(calls) == 1
    assert calls[0]["id"] == token
    inflight.end(token)


def test_set_request_captures_sanitized_snapshot_and_size() -> None:
    token = inflight.begin("translator", "m/one", run_id="run-1", debug_payloads=True)
    body = {
        "model": "m/one",
        "messages": [{"role": "user", "content": "bonjour"}],
        "api_key": "should-never-leak",
        "headers": {"Authorization": "Bearer should-never-leak"},
    }
    inflight.set_request(token, body)

    entry = inflight.get(token)
    assert entry is not None
    assert entry["request_payload"] == {
        "model": "m/one",
        "messages": [{"role": "user", "content": "bonjour"}],
        "headers": {},
    }
    assert "should-never-leak" not in str(entry["request_payload"])
    assert isinstance(entry["request_bytes"], int)
    assert entry["request_bytes"] > 0
    assert entry["debug_payloads"] is True
    inflight.end(token)


def test_set_request_ignored_when_debug_payloads_are_disabled() -> None:
    token = inflight.begin("translator", "m/one", debug_payloads=False)
    inflight.set_request(token, {"model": "m/one", "messages": []})

    entry = inflight.get(token)
    assert entry is not None
    assert entry["request_payload"] is None
    assert entry["request_bytes"] is None
    assert entry["debug_payloads"] is False
    inflight.end(token)


def test_completed_cache_keeps_detail_after_end() -> None:
    token = inflight.begin("translator", "m/one", run_id="run-1", debug_payloads=True)
    inflight.set_request(token, {"model": "m/one", "messages": []})
    inflight.set_call(token, 42, "ok")
    inflight.end(token)

    assert inflight.snapshot() == []
    entry = inflight.get(token)
    assert entry is not None
    assert entry["status"] == "ok"
    assert entry["llm_call_id"] == 42
    assert entry["request_payload"] == {"model": "m/one", "messages": []}
    assert entry["elapsed_ms"] >= 0


def test_completed_cache_is_bounded_to_twenty_entries() -> None:
    """Un clic ne peut pas faire croitre le cache des appels termines sans fin."""
    tokens = []
    for index in range(25):
        token = inflight.begin("translator", f"m/{index}")
        tokens.append(token)
        inflight.end(token)

    # Les plus anciens sont evinces ; les plus recents restent consultables.
    assert inflight.get(tokens[0]) is None
    assert inflight.get(tokens[4]) is None
    for token in tokens[5:]:
        assert inflight.get(token) is not None


class _ChatResponse:
    def __init__(self, data: dict[str, Any]) -> None:
        self._data = data

    def model_dump(self, mode: str = "json") -> dict[str, Any]:
        del mode
        return self._data


class _JsonSchemaBoom(Exception):
    """Refus structurel de `response_format` (declenche le repli tool_call)."""

    status_code = 400

    def __init__(self) -> None:
        super().__init__("response_format json_schema unsupported")


async def test_complete_phases_rate_limited_then_running(
    session: AsyncSession, tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Le HUD voit `rate_limited` pendant l'attente du creneau puis `running`.

    Registre de debit injecte dont `acquire` est remplace par un stub (aucune
    attente reelle) : on capture la phase du registre au moment ou la porte est
    franchie et au moment ou la requete part reellement (SDK simule).
    """
    registry = RateLimitRegistry()
    phases_at_acquire: list[list[str]] = []
    phases_at_send: list[list[str]] = []

    async def fake_acquire(bucket: str, rate: float) -> None:
        del bucket, rate
        phases_at_acquire.append([row["status"] for row in inflight.snapshot()])

    monkeypatch.setattr(registry, "acquire", fake_acquire)

    async def fake_acompletion(**kwargs: Any) -> _ChatResponse:
        del kwargs
        phases_at_send.append([row["status"] for row in inflight.snapshot()])
        return _ChatResponse(
            {
                "choices": [
                    {
                        "index": 0,
                        "finish_reason": "stop",
                        "message": {"role": "assistant", "content": '{"a": 1}'},
                    }
                ],
                "usage": {"prompt_tokens": 10, "completion_tokens": 5},
            }
        )

    monkeypatch.setattr("factory.llm.client.litellm.acompletion", fake_acompletion)
    models = ModelsConfig(version=1, roles={"extractor": RoleConfig(model="m/e")})
    gateway = build_stub_gateway(
        session,
        never_called(),
        tmp_path,
        models=models,
        rate_limiters=registry,
        rate_limit_per_second=1.0,
    )
    # Chemin reel du SDK (le stub n'est pas branche) : la porte de debit est
    # franchie, et le `token` doit traverser la branche `_limiter is None`.
    gateway._transport = None

    parsed, call = await _complete(gateway, session, "inflight-phases")
    assert parsed.a == 1
    assert call.status == "ok"
    assert phases_at_acquire == [["rate_limited"]], "l'attente du creneau est visible"
    assert phases_at_send == [["running"]], "l'emission reelle est visible"
    assert inflight.snapshot() == []


async def test_no_limiter_branch_captures_debug_payload(
    session: AsyncSession, tmp_path: Any
) -> None:
    """La branche `_limiter is None` transmet le jeton : le corps est capture."""
    captured: list[dict[str, Any]] = []

    def handler(_model: str, _body: dict[str, Any]) -> str:
        rows = inflight.snapshot()
        assert len(rows) == 1
        entry = inflight.get(rows[0]["id"])
        assert entry is not None
        captured.append(entry)
        return '{"a": 1}'

    gateway = build_stub_gateway(
        session,
        make_transport(handler),
        tmp_path,
        run_id="run-debug",
        debug_payloads=True,
    )
    assert gateway.limiter is None

    _parsed, call = await _complete(gateway, session, "inflight-debug-token")
    assert call.status == "ok"
    assert captured, "le transport a bien ete appele"
    entry = captured[0]
    assert entry["debug_payloads"] is True
    assert entry["request_payload"] is not None
    assert entry["request_payload"]["model"] == "anthropic/claude-sonnet-4-5"
    # Transport injecte (desormais gate, D-M25 revise) : la phase est `running`
    # au moment de l'emission ; ce test porte sur la capture du corps.
    assert entry["status"] == "running"
    assert inflight.snapshot() == []


async def test_complete_sdk_error_is_running_then_error(
    session: AsyncSession, tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Une erreur du SDK survient apres `running`, jamais pendant `rate_limited`."""
    registry = RateLimitRegistry()
    captured: list[dict[str, Any]] = []

    async def fake_acquire(bucket: str, rate: float) -> None:
        del bucket, rate

    monkeypatch.setattr(registry, "acquire", fake_acquire)

    async def fake_acompletion(**kwargs: Any) -> _ChatResponse:
        del kwargs
        captured.extend(inflight.snapshot())
        raise RuntimeError("backend down")

    monkeypatch.setattr("factory.llm.client.litellm.acompletion", fake_acompletion)
    models = ModelsConfig(version=1, roles={"extractor": RoleConfig(model="m/e")})
    gateway = build_stub_gateway(
        session,
        never_called(),
        tmp_path,
        models=models,
        rate_limiters=registry,
        rate_limit_per_second=1.0,
    )
    gateway._transport = None

    with pytest.raises(LlmError):
        await _complete(gateway, session, "inflight-sdk-error")

    assert captured and captured[0]["status"] == "running"
    assert inflight.snapshot() == []
    entry = inflight.get(captured[0]["id"])
    assert entry is not None
    assert entry["status"] == "error"


async def test_complete_cancel_is_running_then_canceled(
    session: AsyncSession, tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Une annulation pendant l'emission termine l'entree en `canceled`."""
    registry = RateLimitRegistry()
    captured: list[dict[str, Any]] = []

    async def fake_acquire(bucket: str, rate: float) -> None:
        del bucket, rate

    monkeypatch.setattr(registry, "acquire", fake_acquire)

    async def fake_acompletion(**kwargs: Any) -> _ChatResponse:
        del kwargs
        captured.extend(inflight.snapshot())
        raise asyncio.CancelledError

    monkeypatch.setattr("factory.llm.client.litellm.acompletion", fake_acompletion)
    models = ModelsConfig(version=1, roles={"extractor": RoleConfig(model="m/e")})
    gateway = build_stub_gateway(
        session,
        never_called(),
        tmp_path,
        models=models,
        rate_limiters=registry,
        rate_limit_per_second=1.0,
    )
    gateway._transport = None

    with pytest.raises(asyncio.CancelledError):
        await _complete(gateway, session, "inflight-sdk-cancel")

    assert captured and captured[0]["status"] == "running"
    assert inflight.snapshot() == []
    entry = inflight.get(captured[0]["id"])
    assert entry is not None
    assert entry["status"] == "canceled"


async def test_fallback_attempts_are_running_when_sent(
    session: AsyncSession, tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Chaque tentative reelle du repli `json_schema` -> `tool_call` part en `running`.

    Le repli re-emet une requete : chaque emission doit avoir franchi la porte de
    debit (`running`), jamais rester sur `rate_limited`.
    """
    registry = RateLimitRegistry()
    phases_at_acquire: list[list[str]] = []
    phases_at_send: list[list[str]] = []
    attempts = {"count": 0}

    async def fake_acquire(bucket: str, rate: float) -> None:
        del bucket, rate
        phases_at_acquire.append([row["status"] for row in inflight.snapshot()])

    monkeypatch.setattr(registry, "acquire", fake_acquire)

    async def fake_acompletion(**kwargs: Any) -> _ChatResponse:
        del kwargs
        attempts["count"] += 1
        phases_at_send.append([row["status"] for row in inflight.snapshot()])
        if attempts["count"] == 1:
            raise _JsonSchemaBoom
        return _ChatResponse(
            {
                "choices": [
                    {
                        "index": 0,
                        "finish_reason": "stop",
                        "message": {"role": "assistant", "content": '{"a": 1}'},
                    }
                ],
                "usage": {"prompt_tokens": 10, "completion_tokens": 5},
            }
        )

    monkeypatch.setattr("factory.llm.client.litellm.acompletion", fake_acompletion)
    models = ModelsConfig(
        version=1,
        roles={"extractor": RoleConfig(model="m/e", output_mode="auto")},
    )
    gateway = build_stub_gateway(
        session,
        never_called(),
        tmp_path,
        models=models,
        rate_limiters=registry,
        rate_limit_per_second=1.0,
    )
    gateway._transport = None

    parsed, call = await _complete(gateway, session, "inflight-fallback")
    assert parsed.a == 1
    assert attempts["count"] == 2
    assert phases_at_acquire == [["rate_limited"], ["rate_limited"]]
    assert phases_at_send == [["running"], ["running"]]
    assert inflight.snapshot() == []

