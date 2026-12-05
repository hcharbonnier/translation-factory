"""Tests du fan-out borné (`factory.llm.parallel`) : ordre, borne, erreurs."""

from __future__ import annotations

import asyncio

import pytest

from factory.llm.parallel import fan_out, unit_limit, unit_session
from factory.orchestration.errors import JobCanceled


async def test_fan_out_limit_zero_starts_all_workers_concurrently() -> None:
    """`limit <= 0` = illimité : les N unités démarrent avant qu'aucune ne finisse."""
    n = 4
    started = 0
    all_started = asyncio.Event()

    async def worker(i: int) -> int:
        nonlocal started
        started += 1
        if started == n:
            all_started.set()
        await asyncio.wait_for(all_started.wait(), timeout=2.0)
        return i

    assert await fan_out(list(range(n)), worker, limit=0) == list(range(n))
    assert started == n, "toutes les unités ont démarré sans attendre un sémaphore"


async def test_fan_out_limit_zero_preserves_order() -> None:
    async def worker(i: int) -> int:
        await asyncio.sleep((4 - i) * 0.01)  # le dernier item finit le premier
        return i

    assert await fan_out([0, 1, 2, 3], worker, limit=0) == [0, 1, 2, 3]


async def test_fan_out_negative_limit_is_unlimited() -> None:
    """Une valeur négative est traitée comme illimitée, jamais comme 0 bloquant."""
    assert await fan_out([0, 1, 2], _identity, limit=-1) == [0, 1, 2]


async def _identity(i: int) -> int:
    return i


async def test_fan_out_preserves_input_order_despite_completion_order() -> None:
    """Les résultats sont dans l'ordre des items, jamais l'ordre d'arrivée."""

    async def worker(i: int) -> int:
        await asyncio.sleep((4 - i) * 0.01)  # le dernier item finit le premier
        return i

    assert await fan_out([0, 1, 2, 3], worker, limit=4) == [0, 1, 2, 3]


async def test_fan_out_bounds_concurrency() -> None:
    live = {"now": 0, "peak": 0}

    async def worker(i: int) -> int:
        live["now"] += 1
        live["peak"] = max(live["peak"], live["now"])
        await asyncio.sleep(0.01)
        live["now"] -= 1
        return i

    await fan_out(list(range(10)), worker, limit=3)
    assert live["peak"] <= 3, "jamais plus de `limit` unités en vol"
    assert live["peak"] > 1, "le fan-out est réellement parallèle"


async def test_fan_out_attempts_all_units_and_raises_first_error_in_order() -> None:
    """Un échec n'interrompt pas ses voisines ; la 1re erreur (ordre des items) est levée."""
    ran: list[int] = []

    async def worker(i: int) -> int:
        ran.append(i)
        if i in (1, 2):
            raise ValueError(f"échec {i}")
        return i

    with pytest.raises(ValueError, match="échec 1"):
        await fan_out([0, 1, 2, 3], worker, limit=4)
    assert sorted(ran) == [0, 1, 2, 3], "toutes les unités sont tentées"


async def test_fan_out_prefers_cancellation_over_failures() -> None:
    async def worker(i: int) -> int:
        if i == 0:
            raise ValueError("échec ordinaire")
        raise JobCanceled()

    with pytest.raises(JobCanceled):
        await fan_out([0, 1], worker, limit=2)


async def test_fan_out_empty_items() -> None:
    async def worker(i: int) -> int:
        raise AssertionError("jamais appelé")

    assert await fan_out([], worker, limit=4) == []


async def test_unit_limit_serial_without_factory(session_factory) -> None:
    """Sans `session_factory` : séquentiel sur la session partagée (non concurrente)."""
    assert unit_limit(None, 10) == 1
    assert unit_limit(session_factory, 10) == 10

    shared = object()

    async def main():
        async with unit_session(None, shared) as a, unit_session(session_factory, shared) as b:
            return a, b

    first, second = await main()
    assert first is shared, "sans fabrique : la session partagée est réutilisée"
    assert second is not shared, "avec fabrique : une session dédiée par unité"


def test_unit_limit_zero_serial_without_factory_unlimited_with_factory(
    session_factory,
) -> None:
    """0 = illimité seulement avec une fabrique ; sinon la session partagée impose 1."""
    assert unit_limit(None, 0) == 1
    assert unit_limit(session_factory, 0) == 0


def test_translation_pipeline_passes_raw_phase_concurrency() -> None:
    """Garde de non-régression : `retranslate_segments` ne clampe plus 0 à 1."""
    import inspect

    from factory.translation import pipeline

    source = inspect.getsource(pipeline.retranslate_segments)
    assert "limit=settings.llm_phase_concurrency" in source
    assert "max(1, settings.llm_phase_concurrency)" not in source
