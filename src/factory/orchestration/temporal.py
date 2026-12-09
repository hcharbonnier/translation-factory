"""Temporal bridge (D-W3): start the BookWorkflow and pause/resume/stop signals.

Injectable interface: tests use a fake bridge, production uses the real bridge
(`temporalio`). The workflow_id remains `book-{work_id}` (parity with the M3 CLI).
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import asdict, dataclass, is_dataclass
from typing import Any, Protocol

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from factory.db import persist

#: Temporal probe bound: a web page must not wait for an absent server
#: more than a few seconds (same order as the LLM probe).
TEMPORAL_PROBE_TIMEOUT_S = 3.0


@dataclass(frozen=True)
class TemporalReachability:
    """Result of a Temporal reachability probe (read-only)."""

    ok: bool
    latency_ms: int | None = None
    detail: str | None = None


def _short_error(exc: BaseException) -> str:
    """Short message without secrets (public address only, never credentials)."""
    message = " ".join(str(exc).split())
    return f"{type(exc).__name__}: {message}"[:200] if message else type(exc).__name__


async def probe_temporal(
    address: str, *, timeout_s: float = TEMPORAL_PROBE_TIMEOUT_S
) -> TemporalReachability:
    """Real probe of a Temporal server: bounded health RPC, client not retained.

    `Client.connect` alone proves nothing (the gRPC connection is lazy):
    the probe opens a `lazy` client, emits the `WorkflowService` health RPC
    with a timeout, then releases its reference. `temporalio` 1.34 exposes no
    `close` on the client: dropping the last reference lets SDK-core release
    the connection. No command is sent: the probe starts, pauses and stops
    nothing.
    """
    from datetime import timedelta

    from temporalio.client import Client

    started = time.perf_counter()

    async def _connect_and_check() -> bool:
        client = await Client.connect(address, lazy=True)
        try:
            return await client.service_client.check_health(
                timeout=timedelta(seconds=timeout_s)
            )
        finally:
            # No `client.close()` in temporalio 1.34: releasing the
            # reference lets SDK-core close the connection.
            del client

    try:
        serving = await asyncio.wait_for(_connect_and_check(), timeout=timeout_s)
    except Exception as exc:  # noqa: BLE001 - the probe must report the failure
        latency_ms = int((time.perf_counter() - started) * 1000)
        return TemporalReachability(ok=False, latency_ms=latency_ms, detail=_short_error(exc))
    latency_ms = int((time.perf_counter() - started) * 1000)
    if not serving:
        return TemporalReachability(
            ok=False,
            latency_ms=latency_ms,
            detail="serveur joignable mais WorkflowService non disponible",
        )
    return TemporalReachability(ok=True, latency_ms=latency_ms)


class TemporalBridge(Protocol):
    async def start(self, workflow_id: str, work_id: str, params: dict[str, Any]) -> None: ...

    async def pause(self, workflow_id: str) -> None: ...

    async def resume(self, workflow_id: str) -> None: ...

    async def stop(self, workflow_id: str) -> None: ...

    async def result(self, workflow_id: str) -> dict[str, Any]: ...

    async def probe(self) -> TemporalReachability: ...


def _chapter_scope(params: dict[str, Any], work: Any) -> set[int] | None:
    """Requested chapter scope (BF-02) -- `None` = the whole work.

    Two forms, like local mode: `only_chapters` (explicit indices) or
    `chapters` (first N chapters, or a list of indices). No parameter accepted
    by the interface is silently ignored.
    """
    only = params.get("only_chapters")
    if only:
        return {int(i) for i in only}
    sample = params.get("chapters")
    if sample:
        if isinstance(sample, (list, tuple, set)):
            return {int(i) for i in sample}
        ordered = sorted(c.index for c in work.chapters)
        return set(ordered[: int(sample)])
    return None


def build_arcs(work: Any, params: dict[str, Any]) -> list[Any]:
    """Workflow arcs, filtered by the requested scope (BF-02).

    `only_chapters` / `chapters` restrict the chapters of each arc (same
    options as local mode); arcs with no remaining chapter are removed. A
    scope with no match is explicitly refused -- never a run over the whole
    work because a filter was forgotten.
    """
    from factory.temporal.book_workflow import ArcInfo

    scope = _chapter_scope(params, work)
    arcs = [
        ArcInfo(
            arc_id=f"{work.id}.a{arc.index:02d}",
            arc_index=arc.index,
            chapter_indices=[
                c.index
                for c in work.chapters
                if arc.chapter_start <= c.index <= arc.chapter_end
                and (scope is None or c.index in scope)
            ],
        )
        for arc in work.arcs
    ]
    arcs = [arc for arc in arcs if arc.chapter_indices]
    if not arcs:
        raise ValueError(
            f"aucun chapitre demandé dans {work.id} : rien à traduire "
            "(filtre `only_chapters`/`chapters` sans correspondance)"
        )
    return arcs


class RealTemporalBridge:
    """Real bridge: `Client.connect` on first use (lazy)."""

    def __init__(
        self,
        address: str,
        session_factory: async_sessionmaker[AsyncSession],
        *,
        arc_concurrency: int = 2,
    ) -> None:
        self._address = address
        self._session_factory = session_factory
        self._arc_concurrency = arc_concurrency
        self._client: Any = None

    async def _get_client(self) -> Any:
        if self._client is None:
            from temporalio.client import Client

            self._client = await Client.connect(self._address)
        return self._client

    async def probe(self) -> TemporalReachability:
        """Reachability probe (real health RPC, ephemeral client)."""
        return await probe_temporal(self._address)

    async def _handle(self, workflow_id: str) -> Any:
        client = await self._get_client()
        return client.get_workflow_handle(workflow_id)

    async def start(self, workflow_id: str, work_id: str, params: dict[str, Any]) -> None:
        from factory.temporal.app import TASK_QUEUE
        from factory.temporal.book_workflow import BookWorkflow

        client = await self._get_client()
        async with self._session_factory() as session:
            work = await persist.load_work(session, work_id)
        if work is None:
            raise ValueError(f"œuvre introuvable : {work_id}")
        # Chapter scope (BF-02): same options as local mode --
        # `only_chapters` (explicit indices) or `chapters` (sample) -- never
        # silently ignored by durable mode.
        arcs = build_arcs(work, params)
        await client.start_workflow(
            BookWorkflow.run,
            args=[
                work_id,
                arcs,
                self._arc_concurrency,
                bool(params.get("gate", False)),
                2,
                False,
                bool(params.get("force", False)),
            ],
            id=workflow_id,
            task_queue=TASK_QUEUE,
        )

    async def pause(self, workflow_id: str) -> None:
        from factory.temporal.book_workflow import BookWorkflow

        handle = await self._handle(workflow_id)
        await handle.signal(BookWorkflow.pause)

    async def resume(self, workflow_id: str) -> None:
        from factory.temporal.book_workflow import BookWorkflow

        handle = await self._handle(workflow_id)
        await handle.signal(BookWorkflow.resume)

    async def stop(self, workflow_id: str) -> None:
        """**Hard** stop: cancel the workflow.

        Cancellation interrupts running activities -- hence their LLM requests
        (aborted, no new one started) -- and propagates to child arcs.
        The `BookWorkflow.stop` signal remains available for a deferred stop
        (at the next gate), but it lets the current arc batch run.
        """
        handle = await self._handle(workflow_id)
        await handle.cancel()

    async def result(self, workflow_id: str) -> dict[str, Any]:
        handle = await self._handle(workflow_id)
        outcome = await handle.result()
        if is_dataclass(outcome) and not isinstance(outcome, type):
            return dict(asdict(outcome))
        return {"result": outcome}
