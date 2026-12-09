"""Rate limiting of LLM emissions (calls per second, per backend).

The concurrency cap (`affinity.py`) bounds **in-flight** requests; it does not
bound their **frequency**: N calls can leave at the same instant as soon as
N slots free up, which saturates a provider's rate window. The
gate below enforces a **strict minimum interval** between two emissions
of the same bucket (backend): no token bucket with an initial burst, each
emission opens the next one by exactly `1 / rate` second.

The scope is **process-local**: the registry is shared by all
gateways of the same process (Temporal worker, job manager), never
across processes. No distributed limiter (database, Redis) is built: the
rate is a protection of the current instance, not a global guarantee.

Retries are **application-level** (D-M25 revised): the SDK is emitted with
`num_retries=0` and the gateway replays transient failures. Each
attempt, including in the injected transport and the transport fallbacks,
passes through this gate just before its emission: no retry bypasses the
rate.

Clock and sleep are injectable: tests check the strict spacing
without actually waiting.
"""

from __future__ import annotations

import asyncio
import math
import time
from collections.abc import Awaitable, Callable

Clock = Callable[[], float]
Sleep = Callable[[float], Awaitable[None]]


class RateGate:
    """Strict minimum interval between two acquisitions (no burst).

    - `rate <= 0` (or not finite): unlimited, `acquire()` returns
      immediately;
    - otherwise `acquire()` waits for `next_at`, then pushes `next_at` to
      `max(next_at, now) + 1 / rate`;
    - a cancellation during the wait releases the lock and **does not consume**
      a slot (`next_at` only advances after the full wait).
    """

    def __init__(
        self,
        rate: float,
        *,
        clock: Clock = time.monotonic,
        sleep: Sleep = asyncio.sleep,
    ) -> None:
        self._rate = float(rate)
        self._clock = clock
        self._sleep = sleep
        self._next_at = 0.0
        self._lock = asyncio.Lock()

    @property
    def rate(self) -> float:
        """Current rate (calls per second; <= 0 = unlimited)."""
        return self._rate

    def set_rate(self, rate: float) -> None:
        """Change the rate; the next slot follows the new value.

        The write is atomic (a float): no in-progress wait reads
        an intermediate state. The already reserved slot stays honored, then
        the applied interval is that of the new rate. A zero (or not
        finite) rate disables the gate: an in-progress wait finishes without reserving
        a slot (never a division by zero).
        """
        self._rate = float(rate)

    def _enabled(self) -> bool:
        """Active rate: strictly positive and finite."""
        return self._rate > 0 and math.isfinite(self._rate)

    async def acquire(self) -> None:
        """Wait for the next allowed slot, then reserve it."""
        if not self._enabled():
            return
        async with self._lock:
            if not self._enabled():
                return
            now = self._clock()
            if now < self._next_at:
                await self._sleep(self._next_at - now)
                now = self._clock()
            # The rate may have changed during the wait (0, negative, NaN/inf):
            # do not reserve a slot and never divide by zero.
            if not self._enabled():
                return
            self._next_at = max(self._next_at, now) + 1.0 / self._rate


class RateLimitRegistry:
    """Process-local registry of gates, indexed by bucket (backend).

    The registry is **loop-aware**: a new event loop
    (tests, worker restart) resets the gates, like the condition of
    `ModelAffinityGate._condition`. The gates of a dead loop no longer have
    a wait to protect.

    `gate(bucket, rate)` returns the bucket's gate (or `None` when the rate is
    unlimited); `acquire(bucket, rate)` is the shortcut used by the
    gateway. The same registry injected into several gateways therefore shares
    the spacing: that is the expected scope of the global cap.

    A zero/not finite rate **disables** the bucket's gate without destroying it: an
    in-progress wait on that gate finishes without reserving (see `RateGate`),
    and re-enabling a rate reuses the same gate. Destroying the gate would leave
    an orphan waiter reserving a slot invisible to the new rate.
    """

    def __init__(self) -> None:
        self._gates: dict[str, RateGate] = {}
        self._loop: asyncio.AbstractEventLoop | None = None

    def _reset_if_new_loop(self) -> None:
        loop = asyncio.get_running_loop()
        if self._loop is not loop:
            self._gates.clear()
            self._loop = loop

    def gate(self, bucket: str, rate: float) -> RateGate | None:
        """Bucket gate for this rate, or `None` if the rate is unlimited."""
        self._reset_if_new_loop()
        if rate <= 0 or not math.isfinite(rate):
            # Disable the gate (without destroying it): waiters already engaged
            # will see the zero rate on waking and will not reserve. A re-enabled
            # rate reuses the same gate, hence the same spacing.
            gate = self._gates.get(bucket)
            if gate is not None:
                gate.set_rate(0.0)
            return None
        gate = self._gates.get(bucket)
        if gate is None:
            gate = RateGate(rate)
            self._gates[bucket] = gate
        else:
            gate.set_rate(rate)
        return gate

    async def acquire(self, bucket: str, rate: float) -> None:
        """Wait for the bucket's slot (no-op if the rate is unlimited)."""
        gate = self.gate(bucket, rate)
        if gate is not None:
            await gate.acquire()
