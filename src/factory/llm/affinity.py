"""Model affinity for LLM requests (O2 of the grouping report).

An ordinary semaphore serves requests in FIFO order: two concurrent requests
on different models leave alternately, and each alternation
costs time on the local backend (weight reload, or prefix cache
loss). The gate below serves **requests of the same model first**:
when a slot frees up, it first wakes the requests of the model that was just
served; failing that, those of the model that has been waiting the longest.

Affinity is **bounded**: at most `batch` consecutive requests of the same model
are served, then the gate moves to the oldest queue. Without this bound,
a continuous stream of requests from one model would starve the other (head-of-line
blocking): the judge would stay waiting during the whole translation phase.

The concurrency bound stays the same (`limit` in-flight requests) and the service
order **has no semantic effect**: each LLM call is independent and
carries its own idempotency key (invariant 6) - only the distribution between
models changes, never the result.

Usage: `async with gate.slot(model):` - the slot is taken and released as
with a semaphore, but affinity is decided by the requested model.
"""

from __future__ import annotations

import asyncio
from collections import deque
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

#: Maximum number of consecutive requests served for the same model before the
#: gate serves another queue. This is the other model's wait bound:
#: it is never pushed back by more than `batch` requests (bounded head-of-line
#: blocking). Large enough to keep the prefix cache stable (invariant
#: 3), small enough not to delay the QA.
DEFAULT_BATCH = 8


class ModelAffinityGate:
    """Concurrency bound with model affinity.

    - `limit` in-flight requests at most (same contract as a semaphore);
    - on each slot release, the queue of the **most recently served** model is
      served first (affinity), at most `batch` times in a row; then
      that of the model that has been waiting the longest (fairness);
    - requests of the same model never overlap: each is served
      in arrival order.
    """

    def __init__(self, limit: int, *, batch: int = DEFAULT_BATCH) -> None:
        if limit < 1:
            raise ValueError("limit doit être >= 1")
        if batch < 1:
            raise ValueError("batch doit être >= 1")
        self._limit = limit
        self._batch = batch
        self._active = 0
        # Queue per model: (arrival rank, future) - the rank is used to break ties
        # for "oldest queue".
        self._pending: dict[str, deque[tuple[int, asyncio.Future[None]]]] = {}
        self._seq = 0
        self._current: str | None = None
        self._in_row = 0
        self._cond: asyncio.Condition | None = None
        self._loop: asyncio.AbstractEventLoop | None = None

    @property
    def limit(self) -> int:
        """Cap of in-flight requests."""
        return self._limit

    @property
    def batch(self) -> int:
        """Maximum number of consecutive requests served for the same model."""
        return self._batch

    @property
    def in_flight(self) -> int:
        """Requests currently served."""
        return self._active

    def _condition(self) -> asyncio.Condition:
        """Condition bound to the current loop (created on first use)."""
        loop = asyncio.get_running_loop()
        if self._cond is None:
            self._cond = asyncio.Condition()
            self._loop = loop
        elif self._loop is not loop:
            # another loop (tests, worker): the bound is re-armed, the in-flight
            # requests of the previous loop disappeared with it.
            self._cond = asyncio.Condition()
            self._loop = loop
            self._active = 0
            self._pending.clear()
            self._current = None
            self._in_row = 0
        return self._cond

    def _next_model(self) -> str | None:
        """Model to serve next (bounded affinity, then age)."""
        if not self._pending:
            return None
        current = self._current
        if current is not None and self._in_row < self._batch and self._pending.get(current):
            return current
        # Fairness: the queue whose request has been waiting the longest. The
        # current model is set aside if another queue remains to serve (wait
        # bound); otherwise there is nothing else and it takes over again.
        others = [m for m in self._pending if m != current]
        candidates = others or list(self._pending)
        return min(candidates, key=lambda m: self._pending[m][0][0])

    def _grant(self) -> None:
        """Wake the serviceable requests (to call under the lock).

        The `self._active` counter is incremented here (critical section without
        `await` -> atomic) and decremented outside the lock in `slot`: a
        cancellation during lock acquisition therefore cannot leak a
        slot.
        """
        while self._active < self._limit:
            model = self._next_model()
            if model is None:
                return
            queue = self._pending[model]
            _seq, fut = queue.popleft()
            if not queue:
                del self._pending[model]
            if fut.cancelled():
                # Request cancelled during the wait: nothing to serve, the slot
                # was not counted.
                continue
            if model != self._current:
                self._current = model
                self._in_row = 0
            self._in_row += 1
            self._active += 1
            fut.set_result(None)

    @asynccontextmanager
    async def slot(self, model: str) -> AsyncIterator[None]:
        """Concurrency slot for a request on `model`."""
        loop = asyncio.get_running_loop()
        cond = self._condition()
        fut: asyncio.Future[None] = loop.create_future()
        async with cond:
            self._seq += 1
            self._pending.setdefault(model, deque()).append((self._seq, fut))
            self._grant()
        try:
            await fut
        except asyncio.CancelledError:
            # Cancellation during the wait: if the slot had already been
            # granted, it is returned; otherwise the cancelled request will be ignored
            # by `_grant` (cancelled future).
            if fut.done() and not fut.cancelled():
                self._active -= 1
            async with cond:
                self._grant()
            raise
        try:
            yield
        finally:
            self._active -= 1
            async with cond:
                self._grant()


#: Type of the concurrency limiter accepted by the gateway: semaphore
#: (FIFO, without affinity) or affinity gate (`slot(model)`).
Limiter = asyncio.Semaphore | ModelAffinityGate
