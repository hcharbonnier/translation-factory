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
from tests.helpers import build_stub_gateway, default_models, make_transport, never_called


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


async def test_gate_reenabled_from_zero_starts_fresh() -> None:
    """0 -> >0 : aucune attente heritee de la periode illimitee."""
    clock = FakeClock()
    gate = RateGate(0.0, clock=clock.clock, sleep=clock.sleep)
    await gate.acquire()
    assert clock.now == pytest.approx(0.0)
    gate.set_rate(1.0)
    await gate.acquire()  # premier creneau du debit reactive
    assert clock.now == pytest.approx(0.0)
    await gate.acquire()
    assert clock.now == pytest.approx(1.0)


async def test_gate_concurrent_callers_are_spaced() -> None:
    """Trois appelants concurrents obtiennent trois creneaux distincts."""
    clock = FakeClock()

    async def sleep(delay: float) -> None:
        clock.now += delay
        await asyncio.sleep(0)  # laisse les autres taches se disputer le verrou

    gate = RateGate(2.0, clock=clock.clock, sleep=sleep)
    stamps: list[float] = []

    async def call() -> None:
        await gate.acquire()
        stamps.append(clock.now)

    await asyncio.gather(*(call() for _ in range(3)))
    assert sorted(stamps) == [0.0, 0.5, 1.0]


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


async def test_gate_first_call_and_after_long_idle() -> None:
    """Premier appel et appel apres une longue inactivite : aucun faux retard."""
    clock = FakeClock()
    gate = RateGate(1.0, clock=clock.clock, sleep=clock.sleep)
    await gate.acquire()
    assert clock.now == pytest.approx(0.0)
    clock.now = 1000.0
    await gate.acquire()
    assert clock.now == pytest.approx(1000.0), "le creneau perime n'impose aucune attente"


async def test_gate_next_at_never_goes_backwards() -> None:
    """Une horloge qui recule ne reduit jamais `next_at`."""
    clock = FakeClock()
    gate = RateGate(1.0, clock=clock.clock, sleep=clock.sleep)
    clock.now = 10.0
    await gate.acquire()  # next_at = 11
    clock.now = 0.0
    await gate.acquire()  # attend jusqu'a 11, puis next_at = 12
    assert clock.now == pytest.approx(11.0)
    await gate.acquire()  # attend encore 1 s
    assert clock.now == pytest.approx(12.0)


async def test_gate_rate_zero_during_wait_does_not_divide_by_zero() -> None:
    """Debit ramene a 0 pendant le sommeil : pas de reservation, pas de division."""
    clock = FakeClock()
    started = asyncio.Event()
    release = asyncio.Event()

    async def sleep(delay: float) -> None:
        started.set()
        await release.wait()
        clock.now += delay

    gate = RateGate(1.0, clock=clock.clock, sleep=sleep)
    await gate.acquire()  # next_at = 1
    task = asyncio.create_task(gate.acquire())
    await started.wait()
    gate.set_rate(0.0)
    release.set()
    await task  # ne doit pas lever ZeroDivisionError
    await gate.acquire()  # illimite : rend la main immediatement
    assert gate.rate == 0.0


async def test_gate_non_finite_rate_is_unlimited() -> None:
    """NaN/infini sont traites comme illimite (jamais de sommeil, jamais NaN)."""
    calls: list[float] = []

    async def forbidden_sleep(delay: float) -> None:
        calls.append(delay)

    for value in (float("nan"), float("inf")):
        gate = RateGate(value, clock=time.monotonic, sleep=forbidden_sleep)
        await gate.acquire()
        await gate.acquire()
    assert calls == []


async def test_registry_zero_during_wait_keeps_gate_identity() -> None:
    """Passer a 0 desactive la porte sans la detruire ; reactiver la reutilise."""
    clock = FakeClock()
    registry = RateLimitRegistry()
    gate = registry.gate("b", 1.0)
    assert gate is not None
    started = asyncio.Event()
    release = asyncio.Event()

    async def sleep(delay: float) -> None:
        started.set()
        await release.wait()
        clock.now += delay

    gate._clock = clock.clock  # type: ignore[attr-defined]
    gate._sleep = sleep  # type: ignore[attr-defined]
    await gate.acquire()  # next_at = 1
    task = asyncio.create_task(registry.acquire("b", 1.0))
    await started.wait()
    assert registry.gate("b", 0.0) is None  # desactive, sans detruire
    release.set()
    await task  # aucun creneau reserve
    again = registry.gate("b", 1.0)
    assert again is gate, "reactiver reutilise la meme porte"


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


class _JsonSchemaBoom(Exception):
    """Refus structurel de `response_format` (declenche le repli tool_call)."""

    status_code = 400

    def __init__(self) -> None:
        super().__init__("response_format json_schema unsupported")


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


async def test_gateway_fallback_reemission_is_gated(
    session: AsyncSession, tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Le repli `json_schema` -> `tool_call` est une **nouvelle emission**, gatee."""
    backend_id = "bk_0123456789ab"
    registry = RateLimitRegistry()
    calls = {"n": 0}

    async def fake_acompletion(**kwargs: Any) -> _FakeResponse:
        del kwargs
        calls["n"] += 1
        if calls["n"] == 1:
            raise _JsonSchemaBoom()
        return _FakeResponse(_chat())

    monkeypatch.setattr("factory.llm.client.litellm.acompletion", fake_acompletion)
    session.add(
        LlmBackend(
            id=backend_id,
            name="or",
            provider="openrouter",
            base_url="https://openrouter.ai/api/v1",
            protocol="openai_chat",
            rate_limit_per_second=0.5,
        )
    )
    await session.flush()
    models = ModelsConfig(
        version=1,
        roles={
            "extractor": RoleConfig(
                model="m/e", backend_id=backend_id, output_mode="auto"
            )
        },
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
    seen = _recorder(monkeypatch, registry)
    await gateway.complete(
        session=session, role="extractor", messages=_messages(), schema=_Schema, idempotency_key="k5"
    )
    assert calls["n"] == 2, "le repli a bien re-emis"
    assert seen == [(backend_id, 0.5), (backend_id, 0.5)], "chaque emission passe la porte"


async def test_gateway_strict_spacing_with_fake_clock(
    session: AsyncSession, tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Deux emissions reelles d'un meme backend sont reellement espacees."""
    backend_id = "bk_0123456789ab"
    clock = FakeClock()
    registry = RateLimitRegistry()

    async def fake_acompletion(**kwargs: Any) -> _FakeResponse:
        del kwargs
        return _FakeResponse(_chat())

    monkeypatch.setattr("factory.llm.client.litellm.acompletion", fake_acompletion)
    session.add(
        LlmBackend(
            id=backend_id,
            name="or",
            provider="openrouter",
            base_url="https://openrouter.ai/api/v1",
            protocol="openai_chat",
            rate_limit_per_second=2.0,
        )
    )
    await session.flush()
    models = ModelsConfig(
        version=1,
        roles={"extractor": RoleConfig(model="m/e", backend_id=backend_id)},
    )
    gateway = build_stub_gateway(
        session,
        never_called(),
        tmp_path,
        models=models,
        rate_limiters=registry,
        rate_limit_per_second=0.0,
    )
    gateway._transport = None
    gate = registry.gate(backend_id, 2.0)
    assert gate is not None
    gate._clock = clock.clock  # type: ignore[attr-defined]
    gate._sleep = clock.sleep  # type: ignore[attr-defined]

    await gateway.complete(
        session=session, role="extractor", messages=_messages(), schema=_Schema, idempotency_key="s1"
    )
    assert clock.now == pytest.approx(0.0)
    await gateway.complete(
        session=session, role="extractor", messages=_messages(), schema=_Schema, idempotency_key="s2"
    )
    assert clock.now == pytest.approx(0.5), "la deuxieme emission attend 1/rate"


async def test_gateway_injected_transport_is_gated(
    session: AsyncSession, tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Un transport injecte (tests, mode stub) franchit la porte de debit.

    Depuis la revision D-M25, le transport injecte n'est plus un chemin hors
    porte : chaque emission (et chaque retry) est soumise au debit.
    """
    registry = RateLimitRegistry()
    seen = _recorder(monkeypatch, registry)
    models = ModelsConfig(version=1, roles={"extractor": RoleConfig(model="m/e")})
    gateway = build_stub_gateway(
        session,
        make_transport(lambda model, body: '{"a": 1}'),
        tmp_path,
        models=models,
        rate_limiters=registry,
        rate_limit_per_second=1.0,
    )
    await gateway.complete(
        session=session, role="extractor", messages=_messages(), schema=_Schema, idempotency_key="k6"
    )
    assert seen == [("default:http://stub", 1.0)]


async def test_temporal_worker_shares_rate_limit_registry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`build_worker` cree un seul registre, partage par ses passerelles."""
    from factory.config import Settings
    from factory.temporal import app as temporal_app

    class _FakeWorker:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            del args, kwargs

    class _Scope:
        async def __aenter__(self) -> object:
            return object()

        async def __aexit__(self, *exc: Any) -> bool:
            del exc
            return False

    async def fake_models(session: Any) -> ModelsConfig:
        del session
        return default_models()

    async def fake_settings(session: Any, settings: Settings) -> Settings:
        del session
        return settings

    captured: dict[str, Any] = {}
    gateways: list[dict[str, Any]] = []

    def fake_build_gateway(
        settings: Settings,
        models: ModelsConfig,
        sessions: Any,
        **kwargs: Any,
    ) -> object:
        del settings, models, sessions
        gateways.append(kwargs)
        return object()

    monkeypatch.setattr(temporal_app, "Worker", _FakeWorker)
    monkeypatch.setattr(temporal_app, "make_engine", lambda settings: object())
    monkeypatch.setattr(temporal_app, "make_session_factory", lambda engine: object())
    monkeypatch.setattr(temporal_app, "session_scope", lambda sessions: _Scope())
    monkeypatch.setattr(temporal_app, "effective_models", fake_models)
    monkeypatch.setattr(temporal_app, "effective_settings", fake_settings)
    monkeypatch.setattr(temporal_app, "build_gateway", fake_build_gateway)
    monkeypatch.setattr(
        temporal_app.deps_mod,
        "init_deps",
        lambda deps: captured.update(deps=deps),
    )

    temporal_app.build_worker(object(), Settings(_env_file=None))
    deps = captured["deps"]
    await deps.gateway_factory("r1")
    await deps.gateway_factory("r2")
    assert len(gateways) == 2
    assert gateways[0]["rate_limiters"] is gateways[1]["rate_limiters"]
