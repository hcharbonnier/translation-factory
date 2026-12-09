"""Bounded fan-out of independent LLM units (phase parallelism).

The independent units of a phase (review batches, judge passes,
variant validations, arc folding...) are emitted in parallel, at most
`limit` at a time. `limit <= 0` means **unlimited**: no semaphore is set,
all units start together. Each unit opens its own DB session
(`AsyncSession` is not shareable between coroutines); the global cap of
in-flight requests to the backend remains that of the gateway
(`FACTORY_LLM_MAX_CONCURRENCY`, FIFO queue), and the rate that of
`llm_rate_limit_per_second`. Memory and load to watch: "unlimited"
is only bounded by the real number of items in a phase.

Without `session_factory` (unit tests), the units run sequentially
on the shared session (`unit_limit` forces to 1, even if `requested` is 0):
only the scheduling changes; idempotency keys and contents are
identical (invariant 6). Results are always returned in the order of the
units - never in arrival order.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from contextlib import AbstractAsyncContextManager, asynccontextmanager, nullcontext
from typing import cast

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from factory.orchestration.errors import JobCanceled

#: Default phase parallelism (config: `Settings.llm_phase_concurrency`).
DEFAULT_PHASE_CONCURRENCY = 4


def unit_limit(
    session_factory: async_sessionmaker[AsyncSession] | None, requested: int
) -> int:
    """Fan-out bound: 1 without `session_factory`, otherwise `requested` as is.

    Without a factory, the shared session is not concurrent: 0 becomes 1
    (sequential), never a `Semaphore(0)` that would block. With a factory,
    0 passes through and `fan_out` interprets it as unlimited.
    """
    return requested if session_factory is not None else 1


def optional_semaphore(limit: int) -> AbstractAsyncContextManager[None]:
    """Optional phase semaphore: `limit <= 0` = unlimited (no bound).

    Replaces any `asyncio.Semaphore(concurrency)` fed by a phase
    concurrency: `Semaphore(0)` blocks indefinitely. Here, 0 and negative
    values yield a neutral context; the real load remains bounded by the
    gateway (`llm_max_concurrency`), the rate and the number of items.
    """
    if limit <= 0:
        return nullcontext()
    return asyncio.Semaphore(limit)


@asynccontextmanager
async def unit_session(
    session_factory: async_sessionmaker[AsyncSession] | None, shared: AsyncSession
) -> AsyncIterator[AsyncSession]:
    """DB session of a concurrent unit; the shared session when sequential."""
    if session_factory is None:
        yield shared
    else:
        async with session_factory() as session:
            yield session


async def fan_out[T, R](
    items: Sequence[T], worker: Callable[[T], Awaitable[R]], *, limit: int
) -> list[R]:
    """Run `worker` on each item (at most `limit` in parallel), in order.

    `limit <= 0` = unlimited: all units are launched at once, without a
    semaphore. All units are attempted: a failure does not interrupt its
    neighbours; their calls and commits are kept (invariants 6 and 9) -
    same doctrine as the pre-pass map (`map_work`). A cancellation
    (`CancelledError`, `JobCanceled`) is propagated in preference; otherwise the
    first error in the order of items is raised once all units
    have finished.
    """
    if not items:
        return []
    sem = optional_semaphore(limit)

    async def _one(item: T) -> R:
        async with sem:
            return await worker(item)

    results = await asyncio.gather(
        *(_one(item) for item in items), return_exceptions=True
    )
    for item in results:
        if isinstance(item, (asyncio.CancelledError, JobCanceled)):
            raise item
    for item in results:
        if isinstance(item, BaseException):
            raise item
    return cast("list[R]", results)
