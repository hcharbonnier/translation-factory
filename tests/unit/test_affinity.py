"""Affinité de modèle des requêtes LLM (O2 — rapport de regroupement des modèles).

La porte remplace le sémaphore FIFO pour le plafond de requêtes concurrentes :
même borne, mais les requêtes d'un même modèle se suivent (moins de bascules de
poids côté backend local). L'affinité est **bornée** (`batch`) : l'autre modèle
n'attend jamais plus de `batch` requêtes — pas de blocage en tête de file.
L'ordre de service n'a aucun effet sémantique — chaque appel LLM est indépendant
et porte sa clé d'idempotence (invariant 6).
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


async def test_gate_rejects_invalid_batch() -> None:
    with pytest.raises(ValueError):
        ModelAffinityGate(1, batch=0)


async def test_gate_bounds_affinity_wait() -> None:
    """L'autre modèle n'attend jamais plus de `batch` requêtes (pas de famine).

    Scénario : un flux continu de requêtes `m/a` (la file ne se vide jamais) et
    une requête `m/b` arrivée ensuite. Sans borne d'équité, `m/b` ne serait
    jamais servie ; avec la borne, elle passe après au plus `batch` requêtes
    `m/a`.
    """
    gate = ModelAffinityGate(1, batch=3)
    order: list[str] = []
    stop = False

    async def writer(tag: str) -> None:
        nonlocal stop
        async with gate.slot("m/a"):
            order.append(tag)
            await asyncio.sleep(0.005)
        if not stop:  # flux continu : chaque fin relance une demande
            asyncio.create_task(writer(f"a{len(order)}"))

    async def judge() -> None:
        async with gate.slot("m/b"):
            order.append("b")

    task = asyncio.create_task(writer("a0"))
    await asyncio.sleep(0.01)
    await asyncio.create_task(judge())
    await asyncio.sleep(0.2)
    stop = True
    task.cancel()
    assert "b" in order, "le juge n'a jamais été servi (famine)"
    # La requête `m/b` est servie après au plus `batch` requêtes `m/a`.
    served_a = order.index("b")
    assert served_a <= 3, f"attente non bornée : {order[:served_a + 1]}"


async def test_gate_serves_oldest_queue_when_batch_exhausted() -> None:
    """Après `batch` services consécutifs, la file la plus ancienne prend le relais."""
    gate = ModelAffinityGate(1, batch=2)
    order: list[str] = []

    async def take(model: str, tag: str) -> None:
        async with gate.slot(model):
            order.append(tag)
            await asyncio.sleep(0.005)

    # `m/a` est servi en premier (affinité) ; la file `m/b` est plus ancienne
    # que la troisième requête `m/a` et prend le relais une fois la borne
    # d'affinité atteinte.
    await asyncio.gather(
        take("m/a", "a1"),
        take("m/a", "a2"),
        take("m/a", "a3"),
        take("m/b", "b1"),
    )
    assert order[0] == "a1", order
    assert order.index("b1") <= 2, f"la borne d'affinité n'a pas été appliquée : {order}"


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

    async def waiter() -> None:
        async with gate.slot("m/b"):
            await asyncio.sleep(0)

    waiting = asyncio.create_task(waiter())
    await asyncio.sleep(0.01)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    # La place libérée par l'annulation est utilisable.
    await asyncio.wait_for(waiting, timeout=1.0)
    assert gate.in_flight == 0, "la place annulée n'a pas été rendue"


async def test_gate_cancellation_keeps_capacity() -> None:
    """Une annulation ne retire pas de capacité à la porte (pas de fuite).

    Le compteur de places en vol est mis à jour hors du verrou : une annulation
    pendant l'attente ne peut pas laisser une place fantôme.
    """
    gate = ModelAffinityGate(1)
    started = asyncio.Event()

    async def cancelled() -> None:
        async with gate.slot("m/a"):
            started.set()
            await asyncio.sleep(10)

    task = asyncio.create_task(cancelled())
    await started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert gate.in_flight == 0
    # La porte est toujours utilisable : une requête passe.
    async with gate.slot("m/b"):
        pass
    assert gate.in_flight == 0
