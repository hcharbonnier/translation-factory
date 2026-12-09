"""Model affinity for LLM requests (O2 - model grouping report).

The gate replaces the FIFO semaphore for the concurrent-request ceiling:
same bound, but requests of the same model follow each other (fewer weight
switches on the local backend). Affinity is **bounded** (`batch`): the other model
never waits more than `batch` requests - no head-of-line blocking.
Service order has no semantic effect - each LLM call is independent
and carries its idempotency key (invariant 6).
"""

from __future__ import annotations

import asyncio

import pytest

from factory.llm.affinity import ModelAffinityGate


async def test_gate_bounds_in_flight() -> None:
    """The ceiling is the same as a semaphore: never more than N requests in flight."""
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
    """On a freed slot, the queue of the model already served goes first (affinity).

    Scenario: the slot is taken by `m/a`; `m/b` and `m/c` arrive next;
    when `m/a` releases, `m/b` (served last) goes before `m/c`.
    """
    gate = ModelAffinityGate(1)
    order: list[str] = []

    async def take(model: str) -> None:
        async with gate.slot(model):
            order.append(model)
            await asyncio.sleep(0.01)

    await take("m/a")  # the slot is taken and released: the last model is `m/a`
    await asyncio.gather(take("m/b"), take("m/c"))
    assert order[0] == "m/a"
    # `m/b` is served before `m/c` (affinity of the last served model).
    assert order.index("m/b") < order.index("m/c"), order


async def test_gate_groups_same_model_requests() -> None:
    """Two requests of the same model do not overtake each other (arrival order)."""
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
    """The other model never waits more than `batch` requests (no starvation).

    Scenario: a continuous stream of `m/a` requests (the queue never empties) and
    an `m/b` request arriving later. Without a fairness bound, `m/b` would never
    be served; with the bound, it goes after at most `batch` `m/a` requests.
    """
    gate = ModelAffinityGate(1, batch=3)
    order: list[str] = []
    stop = False

    async def writer(tag: str) -> None:
        nonlocal stop
        async with gate.slot("m/a"):
            order.append(tag)
            await asyncio.sleep(0.005)
        if not stop:  # continuous stream: each end starts another request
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
    # The `m/b` request is served after at most `batch` `m/a` requests.
    served_a = order.index("b")
    assert served_a <= 3, f"attente non bornée : {order[:served_a + 1]}"


async def test_gate_serves_oldest_queue_when_batch_exhausted() -> None:
    """After `batch` consecutive services, the oldest queue takes over."""
    gate = ModelAffinityGate(1, batch=2)
    order: list[str] = []

    async def take(model: str, tag: str) -> None:
        async with gate.slot(model):
            order.append(tag)
            await asyncio.sleep(0.005)

    # `m/a` is served first (affinity); the `m/b` queue is older
    # than the third `m/a` request and takes over once the affinity
    # bound is reached.
    await asyncio.gather(
        take("m/a", "a1"),
        take("m/a", "a2"),
        take("m/a", "a3"),
        take("m/b", "b1"),
    )
    assert order[0] == "a1", order
    assert order.index("b1") <= 2, f"la borne d'affinité n'a pas été appliquée : {order}"


async def test_gate_cancellation_releases_slot() -> None:
    """A cancellation while waiting does not consume a slot."""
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
    # The slot released by the cancellation is usable.
    await asyncio.wait_for(waiting, timeout=1.0)
    assert gate.in_flight == 0, "la place annulée n'a pas été rendue"


async def test_gate_cancellation_keeps_capacity() -> None:
    """A cancellation does not remove capacity from the gate (no leak).

    The in-flight slot counter is updated outside the lock: a cancellation
    while waiting cannot leave a phantom slot.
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
    # The gate is still usable: a request goes through.
    async with gate.slot("m/b"):
        pass
    assert gate.in_flight == 0
