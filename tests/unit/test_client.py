"""Retries applicatifs de la passerelle LLM (D-M25 revise).

Le SDK est emis avec `num_retries=0` ; la passerelle porte l'unique couche de
retry. Chaque tentative franchit la porte de debit juste avant son emission,
les pannes transitoires seules sont rejouees, et l'epuisement remonte en
`LlmTransportError` (jamais en `LlmResponseError`, donc aucun replay de
reparation). Horloge et sommeil sont injectes : aucun test n'attend.
"""

from __future__ import annotations

import asyncio
import types
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime
from typing import Any

import pytest
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from factory.llm import inflight
from factory.llm.budget import BudgetExceeded
from factory.llm.client import (
    CallPlan,
    JsonSchemaUnsupported,
    LlmResponseError,
    LlmTransportError,
    ReasoningMandatory,
    Usage,
    _is_retryable_transport_error,
)
from factory.llm.rate_limit import RateLimitRegistry
from factory.llm.roles import ModelsConfig, RoleConfig
from tests.helpers import build_stub_gateway


class A(BaseModel):
    a: int


class FakeClock:
    def __init__(self, now: float = 0.0) -> None:
        self.now = now
        self.delays: list[float] = []

    def clock(self) -> float:
        return self.now

    async def sleep(self, delay: float) -> None:
        self.delays.append(delay)
        self.now += delay


class TransientError(Exception):
    """Exception SDK simulee, avec code HTTP et en-tetes optionnels."""

    def __init__(
        self,
        status_code: int = 429,
        message: str = "rate limited",
        *,
        retry_after: str | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        if retry_after is not None:
            self.response = types.SimpleNamespace(headers={"Retry-After": retry_after})


class AuthenticationError(Exception):
    pass


def _messages() -> list[dict[str, str]]:
    return [{"role": "user", "content": "x"}]


def _sequence_transport(
    outcomes: list[Any],
) -> tuple[Any, list[tuple[str, dict[str, Any]]]]:
    calls: list[tuple[str, dict[str, Any]]] = []

    async def transport(model: str, body: dict[str, Any]) -> tuple[str, Usage, int, float]:
        calls.append((model, body))
        outcome = outcomes[len(calls) - 1]
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome, Usage(input_tokens=1, output_tokens=1), 1, 0.0

    return transport, calls


def _gateway(
    session: AsyncSession,
    tmp_path: Any,
    transport: Any,
    *,
    models: ModelsConfig | None = None,
    max_attempts: int = 3,
    base: float = 1.0,
    cap: float = 30.0,
    rate: float = 0.0,
    registry: RateLimitRegistry | None = None,
    clock: FakeClock | None = None,
    limiter: Any = None,
) -> Any:
    return build_stub_gateway(
        session,
        transport,
        tmp_path,
        models=models,
        max_attempts=max_attempts,
        retry_base_delay_s=base,
        retry_max_delay_s=cap,
        rate_limiters=registry,
        rate_limit_per_second=rate,
        sleep=None if clock is None else clock.sleep,
        clock=None if clock is None else clock.clock,
        limiter=limiter,
    )


@pytest.fixture(autouse=True)
def _clean_inflight():
    inflight.clear()
    yield
    inflight.clear()


@pytest.mark.parametrize("status", [408, 409, 425, 429, 500, 502, 503, 504, 529])
def test_retryable_statuses(status: int) -> None:
    assert _is_retryable_transport_error(TransientError(status))


@pytest.mark.parametrize("status", [400, 401, 403, 404, 422])
def test_non_retryable_statuses_ignore_timeout_text(status: int) -> None:
    """Un code HTTP tranche : 400/401/403/404/422 ne sont jamais rejoues."""
    assert not _is_retryable_transport_error(TransientError(status, "timeout while reading"))


def test_connection_and_timeout_are_retryable() -> None:
    assert _is_retryable_transport_error(RuntimeError("APIConnectionError: boom"))
    assert _is_retryable_transport_error(TimeoutError("timed out"))


def test_structural_and_budget_errors_are_not_retryable() -> None:
    assert not _is_retryable_transport_error(ReasoningMandatory("reasoning is mandatory"))
    assert not _is_retryable_transport_error(JsonSchemaUnsupported("response_format"))
    assert not _is_retryable_transport_error(BudgetExceeded("budget"))
    assert not _is_retryable_transport_error(LlmResponseError("SDK : 429 rate limited"))


async def _complete(gateway: Any, session: AsyncSession, key: str = "k"):
    return await gateway.complete(
        session=session, role="extractor", messages=_messages(), schema=A, idempotency_key=key
    )


async def test_429_then_success_is_gated_each_attempt(
    session: AsyncSession, tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Chaque tentative franchit la porte ; le backoff et l'espacement s'appliquent."""
    clock = FakeClock()
    registry = RateLimitRegistry()
    gate = registry.gate("default:http://stub", 0.5)
    assert gate is not None
    gate._clock = clock.clock  # type: ignore[attr-defined]
    gate._sleep = clock.sleep  # type: ignore[attr-defined]
    acquisitions: list[tuple[str, float, float]] = []
    original = registry.acquire

    async def acquire(bucket: str, rate: float) -> None:
        await original(bucket, rate)
        acquisitions.append((bucket, rate, clock.now))

    monkeypatch.setattr(registry, "acquire", acquire)
    monkeypatch.setattr("factory.llm.client.random.uniform", lambda _a, _b: 0.0)
    transport, calls = _sequence_transport([TransientError(429), '{"a": 1}'])
    gateway = _gateway(
        session,
        tmp_path,
        transport,
        base=0.5,
        rate=0.5,
        registry=registry,
        clock=clock,
    )

    parsed, _call = await _complete(gateway, session)
    assert parsed.a == 1
    assert len(calls) == 2, "429 transitoire rejoue une fois"
    assert [item[0] for item in acquisitions] == ["default:http://stub"] * 2
    # t=0 (1re emission) ; backoff 0,5 s ; la porte impose 2 s d'espacement.
    assert acquisitions[0][2] == pytest.approx(0.0)
    assert acquisitions[1][2] == pytest.approx(2.0)
    assert clock.delays == [pytest.approx(0.5), pytest.approx(1.5)]


async def test_backoff_releases_concurrency_slot(
    session: AsyncSession, tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Le slot de concurrence est libere avant le backoff (pas de famine)."""
    limiter = asyncio.Semaphore(1)
    locked_during_backoff: list[bool] = []
    phases_during_backoff: list[list[str]] = []

    class SlotClock(FakeClock):
        async def sleep(self, delay: float) -> None:
            locked_during_backoff.append(limiter.locked())
            phases_during_backoff.append([row["status"] for row in inflight.snapshot()])
            await super().sleep(delay)

    clock = SlotClock()
    monkeypatch.setattr("factory.llm.client.random.uniform", lambda _a, _b: 0.0)
    transport, calls = _sequence_transport([TransientError(429), '{"a": 1}'])
    gateway = _gateway(session, tmp_path, transport, clock=clock, limiter=limiter)

    parsed, _call = await _complete(gateway, session)
    assert parsed.a == 1
    assert len(calls) == 2
    assert locked_during_backoff == [False], "le slot doit etre libre pendant le backoff"
    assert phases_during_backoff == [["rate_limited"]]


async def test_retry_after_seconds_is_honored(
    session: AsyncSession, tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = FakeClock()
    monkeypatch.setattr("factory.llm.client.random.uniform", lambda _a, _b: 0.0)
    transport, calls = _sequence_transport(
        [TransientError(429, retry_after="7"), '{"a": 1}']
    )
    gateway = _gateway(session, tmp_path, transport, clock=clock)

    await _complete(gateway, session)
    assert len(calls) == 2
    assert clock.delays == [pytest.approx(7.0)], "Retry-After prime sur le backoff"


async def test_retry_after_http_date_is_honored(
    session: AsyncSession, tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = datetime(2026, 12, 5, 12, 0, 0, tzinfo=UTC)
    clock = FakeClock(now.timestamp())
    monkeypatch.setattr("factory.llm.client.random.uniform", lambda _a, _b: 0.0)
    when = format_datetime(now + timedelta(seconds=5), usegmt=True)
    transport, _calls = _sequence_transport(
        [TransientError(429, retry_after=when), '{"a": 1}']
    )
    gateway = _gateway(session, tmp_path, transport, clock=clock)

    await _complete(gateway, session)
    assert clock.delays == [pytest.approx(5.0, abs=1.0)]


async def test_backoff_is_capped(
    session: AsyncSession, tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = FakeClock()
    monkeypatch.setattr("factory.llm.client.random.uniform", lambda _a, _b: 0.0)
    transport, calls = _sequence_transport(
        [TransientError(429), TransientError(429), '{"a": 1}']
    )
    gateway = _gateway(session, tmp_path, transport, base=10.0, cap=3.0, clock=clock)

    await _complete(gateway, session)
    assert len(calls) == 3
    assert clock.delays == [pytest.approx(3.0), pytest.approx(3.0)]


async def test_retry_after_is_capped(
    session: AsyncSession, tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = FakeClock()
    monkeypatch.setattr("factory.llm.client.random.uniform", lambda _a, _b: 0.0)
    transport, _calls = _sequence_transport(
        [TransientError(429, retry_after="99"), '{"a": 1}']
    )
    gateway = _gateway(session, tmp_path, transport, cap=3.0, clock=clock)

    await _complete(gateway, session)
    assert clock.delays == [pytest.approx(3.0)], "Retry-After plafonne par le max"


async def test_backoff_jitter_is_bounded(
    session: AsyncSession, tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = FakeClock()
    monkeypatch.setattr("factory.llm.client.random.uniform", lambda _a, _b: 0.1)
    transport, _calls = _sequence_transport([TransientError(429), '{"a": 1}'])
    gateway = _gateway(session, tmp_path, transport, base=1.0, cap=30.0, clock=clock)

    await _complete(gateway, session)
    assert clock.delays == [pytest.approx(1.1)], "jitter borne a 10 % du backoff"


async def test_non_retryable_400_is_not_retried(
    session: AsyncSession, tmp_path: Any
) -> None:
    clock = FakeClock()
    transport, calls = _sequence_transport([TransientError(400, "bad request")])
    gateway = _gateway(session, tmp_path, transport, clock=clock)

    with pytest.raises(LlmResponseError, match="SDK :"):
        await _complete(gateway, session)
    assert len(calls) == 1
    assert clock.delays == []


async def test_exhausted_429_raises_transport_error_with_attempts(
    session: AsyncSession, tmp_path: Any
) -> None:
    clock = FakeClock()
    transport, calls = _sequence_transport(
        [TransientError(429), TransientError(429), TransientError(429)]
    )
    gateway = _gateway(session, tmp_path, transport, max_attempts=3, clock=clock)

    with pytest.raises(LlmTransportError) as excinfo:
        await _complete(gateway, session)
    assert not isinstance(excinfo.value, LlmResponseError)
    message = str(excinfo.value)
    assert "SDK :" in message
    assert "(tentatives: 3)" in message
    assert len(calls) == 3
    assert len(clock.delays) == 2


async def test_exhausted_transport_error_message_is_bounded(
    session: AsyncSession, tmp_path: Any
) -> None:
    clock = FakeClock()
    transport, _calls = _sequence_transport(
        [TransientError(429, "x" * 2000)] * 3
    )
    gateway = _gateway(session, tmp_path, transport, max_attempts=3, clock=clock)

    with pytest.raises(LlmTransportError) as excinfo:
        await _complete(gateway, session)
    message = str(excinfo.value)
    assert "(tentatives: 3)" in message
    assert message.isascii()
    assert len(message) <= 550


async def test_reasoning_mandatory_is_not_retried(
    session: AsyncSession, tmp_path: Any
) -> None:
    clock = FakeClock()
    transport, calls = _sequence_transport(
        [ReasoningMandatory("Reasoning is mandatory for this endpoint")]
    )
    gateway = _gateway(session, tmp_path, transport, clock=clock)

    with pytest.raises(ReasoningMandatory):
        await _complete(gateway, session)
    assert len(calls) == 1
    assert clock.delays == []


async def test_json_schema_unsupported_is_not_retried(
    session: AsyncSession, tmp_path: Any
) -> None:
    clock = FakeClock()
    transport, calls = _sequence_transport(
        [JsonSchemaUnsupported("response_format json_schema unsupported")]
    )
    gateway = _gateway(session, tmp_path, transport, clock=clock)

    with pytest.raises(JsonSchemaUnsupported):
        await _complete(gateway, session)
    assert len(calls) == 1
    assert clock.delays == []


async def test_auth_failure_is_not_retried(
    session: AsyncSession, tmp_path: Any
) -> None:
    clock = FakeClock()
    transport, calls = _sequence_transport(
        [AuthenticationError("Missing Authentication header")]
    )
    gateway = _gateway(session, tmp_path, transport, clock=clock)

    with pytest.raises(LlmResponseError):
        await _complete(gateway, session)
    assert len(calls) == 1
    assert clock.delays == []


async def test_transport_fallback_emissions_are_gated_and_retried(
    session: AsyncSession, tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Le repli json_schema -> tool_call est une emission gatee, retryable."""
    clock = FakeClock()
    registry = RateLimitRegistry()
    acquisitions: list[tuple[str, float]] = []
    original = registry.acquire

    async def acquire(bucket: str, rate: float) -> None:
        acquisitions.append((bucket, rate))
        await original(bucket, rate)

    monkeypatch.setattr(registry, "acquire", acquire)
    monkeypatch.setattr("factory.llm.client.random.uniform", lambda _a, _b: 0.0)
    transport, calls = _sequence_transport(
        [
            TransientError(400, "response_format json_schema unsupported"),
            TransientError(429),
            '{"a": 1}',
        ]
    )
    models = ModelsConfig(
        version=1,
        roles={"extractor": RoleConfig(model="m/e", output_mode="auto")},
    )
    gateway = _gateway(
        session,
        tmp_path,
        transport,
        models=models,
        max_attempts=2,
        rate=1.0,
        registry=registry,
        clock=clock,
    )

    parsed, _call = await _complete(gateway, session)
    assert parsed.a == 1
    assert len(calls) == 3, "emission initiale + repli + retry du repli"
    assert acquisitions == [
        ("default:http://stub", 1.0),
        ("default:http://stub", 1.0),
        ("default:http://stub", 1.0),
    ]
    assert len(clock.delays) == 1, "seul le 429 du repli declenche un backoff"


async def test_cancellation_stops_retries(
    session: AsyncSession, tmp_path: Any
) -> None:
    clock = FakeClock()
    transport, calls = _sequence_transport([asyncio.CancelledError()])
    gateway = _gateway(session, tmp_path, transport, clock=clock)

    with pytest.raises(asyncio.CancelledError):
        await _complete(gateway, session)
    assert len(calls) == 1
    assert clock.delays == []


async def test_backoff_sets_rate_limited_then_running(
    session: AsyncSession, tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Pendant le backoff le HUD est `rate_limited`, l'emission est `running`."""
    phases_at_sleep: list[list[str]] = []
    phases_at_send: list[list[str]] = []

    class PhaseClock(FakeClock):
        async def sleep(self, delay: float) -> None:
            phases_at_sleep.append([row["status"] for row in inflight.snapshot()])
            await super().sleep(delay)

    clock = PhaseClock()
    monkeypatch.setattr("factory.llm.client.random.uniform", lambda _a, _b: 0.0)

    async def transport(model: str, body: dict[str, Any]) -> tuple[str, Usage, int, float]:
        del model, body
        phases_at_send.append([row["status"] for row in inflight.snapshot()])
        if len(phases_at_send) == 1:
            raise TransientError(429)
        return '{"a": 1}', Usage(), 1, 0.0

    gateway = _gateway(session, tmp_path, transport, clock=clock)
    await _complete(gateway, session)

    assert phases_at_sleep == [["rate_limited"]]
    assert phases_at_send == [["running"], ["running"]]
    assert inflight.snapshot() == []


async def test_complete_resilient_does_not_replay_on_transport_exhaustion(
    session: AsyncSession, tmp_path: Any
) -> None:
    clock = FakeClock()
    transport, calls = _sequence_transport(
        [TransientError(429), TransientError(429), TransientError(429), TransientError(429)]
    )
    gateway = _gateway(session, tmp_path, transport, max_attempts=2, clock=clock)
    plan = CallPlan(role="extractor", messages=_messages(), key="plan-a")
    replay = CallPlan(role="extractor", messages=_messages(), key="plan-b")

    with pytest.raises(LlmTransportError):
        await gateway.complete_resilient(
            session=session, plan=plan, schema=A, replays=(replay,)
        )
    assert len(calls) == 2, "aucun replay de reparation sur une panne transitoire"
