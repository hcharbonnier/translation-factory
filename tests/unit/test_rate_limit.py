"""Limiteur de debit LLM (appels/s, par backend) et son branchement passerelle.

Deux niveaux :
- la porte `RateGate` / le registre `RateLimitRegistry` (espacement strict,
  illimite a 0, changement de debit, annulation, reinitialisation par boucle,
  seaux independants) ;
- le chemin reel de la passerelle (`_send_request`, SDK simule) : surcharge du
  backend prioritaire, heritage du global, 0 illimite, seau de la connexion par
  defaut. Aucun reseau, aucune attente d'une seconde.
"""

from __future__ import annotations

import asyncio
import time
from typing import Any

import pytest
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from factory.db.orm import LlmBackend
from factory.llm.client import LlmGateway
from factory.llm.rate_limit import RateGate, RateLimitRegistry
from factory.llm.roles import ModelsConfig, RoleConfig
from tests.helpers import build_stub_gateway, never_called


class _Schema(BaseModel):
    a: int


# --------------------------------------------------------------------- porte


class FakeClock:
    def __init__(self) -> None:
        self.now = 0.0

    def clock(self) -> float:
        return self.now

    async def sleep(self, delay: float) -> None:
        self.now += delay


async def test_gate_spaces_calls_strictly() -> None:
    """rate = 2/s : les acquisitions sont espacees de 0,5 s (pas de rafale)."""
    clock = FakeClock()
    gate = RateGate(2.0, clock=clock.clock, sleep=clock.sleep)
    stamps: list[float] = []
    for _ in range(3):
        await gate.acquire()
        stamps.append(clock.now)
    assert stamps == [0.0, 0.5, 1.0]


async def test_gate_unlimited_at_zero() -> None:
    """rate <= 0 : aucune attente, le sommeil n'est jamais appele."""
    calls: list[float] = []

    async def forbidden_sleep(delay: float) -> None:
        calls.append(delay)

    gate = RateGate(0.0, clock=time.monotonic, sleep=forbidden_sleep)
    for _ in range(5):
        await gate.acquire()
    assert calls == []


async def test_gate_set_rate_changes_interval() -> None:
    """Le debit suivant s'applique des l'acquisition suivante."""
    clock = FakeClock()
    gate = RateGate(1.0, clock=clock.clock, sleep=clock.sleep)
    await gate.acquire()  # t = 0, next_at = 1
    gate.set_rate(2.0)
    await gate.acquire()  # attend 1, puis next_at = 1.5
    assert clock.now == pytest.approx(1.0)
    await gate.acquire()  # attend 0,5
    assert clock.now == pytest.approx(1.5)


async def test_gate_cancellation_does_not_consume_slot() -> None:
    """Une annulation pendant l'attente n'avance pas `next_at`."""
    clock = FakeClock()
    blocking = asyncio.Event()
    started = asyncio.Event()
    auto = {"on": False}

    async def sleep(delay: float) -> None:
        if auto["on"]:
            clock.now += delay
            return
        started.set()
        await blocking.wait()
        clock.now += delay

    gate = RateGate(1.0, clock=clock.clock, sleep=sleep)
    await gate.acquire()  # t = 0, next_at = 1
    task = asyncio.create_task(gate.acquire())
    await started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    # Le creneau annule ne doit pas avoir ete consomme : la prochaine
    # acquisition attend jusqu'a t = 1 (et non t = 2).
    auto["on"] = True
    await gate.acquire()
    assert clock.now == pytest.approx(1.0)


def test_registry_resets_on_new_loop() -> None:
    """Une nouvelle boucle efface les portes de la precedente."""
    registry = RateLimitRegistry()

    async def take() -> RateGate | None:
        return registry.gate("b", 1.0)

    first = asyncio.run(take())
    second = asyncio.run(take())
    assert first is not None and second is not None
    assert first is not second


async def test_registry_buckets_are_independent() -> None:
    """Deux seaux ont des portes distinctes : l'un n'attend pas l'autre."""
    clock = FakeClock()
    registry = RateLimitRegistry()
    gate_a = registry.gate("a", 1.0)
    gate_b = registry.gate("b", 1.0)
    assert gate_a is not None and gate_b is not None
    assert gate_a is not gate_b
    # Reduit l'attente a un pas fictif pour le test : les portes gardent leur
    # propre horloge, on remplace celle du registre par le faux temps.
    gate_a._clock = clock.clock  # type: ignore[attr-defined]
    gate_a._sleep = clock.sleep  # type: ignore[attr-defined]
    gate_b._clock = clock.clock  # type: ignore[attr-defined]
    gate_b._sleep = clock.sleep  # type: ignore[attr-defined]
    await registry.acquire("a", 1.0)
    await registry.acquire("a", 1.0)  # attend 1 s dans le seau a
    assert clock.now == pytest.approx(1.0)
    await registry.acquire("b", 1.0)  # seau b intact : pas d'attente
    assert clock.now == pytest.approx(1.0)


async def test_registry_unlimited_returns_none() -> None:
    registry = RateLimitRegistry()
    assert registry.gate("b", 0.0) is None
    await registry.acquire("b", 0.0)  # no-op


# ------------------------------------------------------------- passerelle SDK


class _FakeResponse:
    def __init__(self, data: dict[str, Any]) -> None:
        self._data = data

    def model_dump(self, mode: str = "json") -> dict[str, Any]:
        del mode
        return self._data


def _chat() -> dict[str, Any]:
    return {
        "choices": [
            {
                "index": 0,
                "finish_reason": "stop",
                "message": {"role": "assistant", "content": '{"a": 1}'},
            }
        ],
        "usage": {"prompt_tokens": 10, "completion_tokens": 5},
    }


def _messages() -> list[dict[str, str]]:
    return [{"role": "user", "content": "x"}]


def _recorder(monkeypatch: pytest.MonkeyPatch, registry: RateLimitRegistry) -> list[tuple[str, float]]:
    seen: list[tuple[str, float]] = []

    async def acquire(bucket: str, rate: float) -> None:
        seen.append((bucket, rate))

    monkeypatch.setattr(registry, "acquire", acquire)
    return seen


async def _gateway_with_backend(
    session: AsyncSession,
    tmp_path: Any,
    *,
    rate_limit_per_second: float | None,
    global_rate: float,
    registry: RateLimitRegistry,
    monkeypatch: pytest.MonkeyPatch,
    with_backend: bool = True,
) -> tuple[LlmGateway, list[tuple[str, float]]]:
    backend_id = "bk_0123456789ab"

    async def fake_acompletion(**kwargs: Any) -> _FakeResponse:
        del kwargs
        return _FakeResponse(_chat())

    monkeypatch.setattr("factory.llm.client.litellm.acompletion", fake_acompletion)
    if with_backend:
        session.add(
            LlmBackend(
                id=backend_id,
                name="or",
                provider="openrouter",
                base_url="https://openrouter.ai/api/v1",
                protocol="openai_chat",
                rate_limit_per_second=rate_limit_per_second,
            )
        )
        await session.flush()
        models = ModelsConfig(
            version=1,
            roles={"extractor": RoleConfig(model="m/e", backend_id=backend_id)},
        )
    else:
        models = ModelsConfig(
            version=1, roles={"extractor": RoleConfig(model="m/e")}
        )
    gateway = build_stub_gateway(
        session,
        never_called(),
        tmp_path,
        models=models,
        rate_limiters=registry,
        rate_limit_per_second=global_rate,
    )
    # Chemin reel : le stub n'est pas branche, c'est `litellm.acompletion` qui l'est.
    gateway._transport = None
    seen = _recorder(monkeypatch, registry)
    return gateway, seen


async def test_gateway_backend_override_wins(
    session: AsyncSession, tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    registry = RateLimitRegistry()
    gateway, seen = await _gateway_with_backend(
        session,
        tmp_path,
        rate_limit_per_second=0.5,
        global_rate=5.0,
        registry=registry,
        monkeypatch=monkeypatch,
    )
    await gateway.complete(
        session=session, role="extractor", messages=_messages(), schema=_Schema, idempotency_key="k1"
    )
    assert seen == [("bk_0123456789ab", 0.5)]


async def test_gateway_null_inherits_global(
    session: AsyncSession, tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    registry = RateLimitRegistry()
    gateway, seen = await _gateway_with_backend(
        session,
        tmp_path,
        rate_limit_per_second=None,
        global_rate=2.0,
        registry=registry,
        monkeypatch=monkeypatch,
    )
    await gateway.complete(
        session=session, role="extractor", messages=_messages(), schema=_Schema, idempotency_key="k2"
    )
    assert seen == [("bk_0123456789ab", 2.0)]


async def test_gateway_backend_zero_is_unlimited(
    session: AsyncSession, tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    registry = RateLimitRegistry()
    gateway, seen = await _gateway_with_backend(
        session,
        tmp_path,
        rate_limit_per_second=0.0,
        global_rate=2.0,
        registry=registry,
        monkeypatch=monkeypatch,
    )
    await gateway.complete(
        session=session, role="extractor", messages=_messages(), schema=_Schema, idempotency_key="k3"
    )
    # La porte recoit bien 0 : le registre la traduit en aucune attente.
    assert seen == [("bk_0123456789ab", 0.0)]


async def test_gateway_default_connection_bucket(
    session: AsyncSession, tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    registry = RateLimitRegistry()
    gateway, seen = await _gateway_with_backend(
        session,
        tmp_path,
        rate_limit_per_second=None,
        global_rate=3.0,
        registry=registry,
        monkeypatch=monkeypatch,
        with_backend=False,
    )
    await gateway.complete(
        session=session, role="extractor", messages=_messages(), schema=_Schema, idempotency_key="k4"
    )
    assert seen == [("default:http://stub", 3.0)]
