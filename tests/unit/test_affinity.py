"""Affinité de modèle des requêtes LLM (O2 — rapport de regroupement des modèles).

La porte remplace le sémaphore FIFO pour le plafond de requêtes concurrentes :
même borne, mais les requêtes d'un même modèle se suivent (moins de bascules de
poids côté backend local). L'ordre de service n'a aucun effet sémantique — chaque
appel LLM est indépendant et porte sa clé d'idempotence (invariant 6).
"""

from __future__ import annotations

import asyncio

import pytest

from factory.llm.affinity import ModelAffinityGate


async def test_gate_bounds_in_flight() -> None:
    """Le plafond est le même qu'un sémaphore : jamais plus de N requêtes en vol."""
    gate = ModelAffinityGate(2)
    state = {"in_flight": 0, "peak": 0}

    async def worker() -> None:
        async with gate.slot("m/a"):
            state["in_flight"] += 1
            state["peak"] = max(state["peak"], state["in_flight"])
            await asyncio.sleep(0.02)
            state["in_flight"] -= 1

    await asyncio.gather(*[worker() for _ in range(6)])
    assert state["peak"] <= 2, "plafond dépassé"
    assert state["peak"] == 2, "plafond atteint (parallélisme réel)"


async def test_gate_serves_same_model_first() -> None:
    """À place libérée, la file du modèle déjà servi part d'abord (affinité).

    Scénario : la place est prise par `m/a` ; `m/b` et `m/c` arrivent ensuite ;
    quand `m/a` libère, `m/b` (déjà servi en dernier) passe avant `m/c`.
    """
    gate = ModelAffinityGate(1)
    order: list[str] = []

    async def take(model: str) -> None:
        async with gate.slot(model):
            order.append(model)
            await asyncio.sleep(0.01)

    await take("m/a")  # la place est prise et rendue : le dernier modèle est `m/a`
    await asyncio.gather(take("m/b"), take("m/c"))
    assert order[0] == "m/a"
    # `m/b` est servi avant `m/c` (affinité du dernier modèle servi).
    assert order.index("m/b") < order.index("m/c"), order


async def test_gate_groups_same_model_requests() -> None:
    """Deux requêtes du même modèle ne se doublent pas (ordre d'arrivée)."""
    gate = ModelAffinityGate(1)
    order: list[str] = []

    async def take(tag: str) -> None:
        async with gate.slot("m/a"):
            order.append(tag)
            await asyncio.sleep(0.01)

    await asyncio.gather(take("1"), take("2"), take("3"))
    assert order == ["1", "2", "3"], "ordre d'arrivée préservé pour un même modèle"


async def test_gate_rejects_invalid_limit() -> None:
    with pytest.raises(ValueError):
        ModelAffinityGate(0)


async def test_gate_cancellation_releases_slot() -> None:
    """Une annulation pendant l'attente ne consomme pas de place."""
    gate = ModelAffinityGate(1)
    started = asyncio.Event()

    async def cancelled() -> None:
        async with gate.slot("m/a"):
            started.set()
            await asyncio.sleep(10)

    task = asyncio.create_task(cancelled())
    await started.wait()
    waiter = asyncio.create_task(gate.slot("m/b").__aenter__())
    await asyncio.sleep(0.01)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    # La place libérée par l'annulation est utilisable.
    await asyncio.wait_for(waiter, timeout=1.0)
    assert gate.in_flight == 1
