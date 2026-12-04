"""Pont Temporal (D-W3) : démarrage du BookWorkflow et signaux pause/reprise/arrêt.

Interface injectable : les tests utilisent un pont factice, la production le pont
réel (`temporalio`). Le workflow_id reste `book-{work_id}` (parité avec la CLI M3).
"""

from __future__ import annotations

import asyncio
import contextlib
import time
from dataclasses import asdict, dataclass, is_dataclass
from typing import Any, Protocol

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from factory.db import persist

#: Borne de la sonde Temporal : une page Web ne doit pas attendre un serveur
#: absent plus de quelques secondes (même ordre que la sonde LLM).
TEMPORAL_PROBE_TIMEOUT_S = 3.0


@dataclass(frozen=True)
class TemporalReachability:
    """Résultat d'une sonde de joignabilité Temporal (lecture seule)."""

    ok: bool
    latency_ms: int | None = None
    detail: str | None = None


def _short_error(exc: BaseException) -> str:
    """Message court et sans secret (adresse publique seulement, jamais de creds)."""
    message = " ".join(str(exc).split())
    return f"{type(exc).__name__}: {message}"[:200] if message else type(exc).__name__


async def probe_temporal(
    address: str, *, timeout_s: float = TEMPORAL_PROBE_TIMEOUT_S
) -> TemporalReachability:
    """Sonde réelle d'un serveur Temporal : connexion puis RPC système, client fermé.

    `Client.connect` seul ne prouve rien (la connexion gRPC est paresseuse) :
    la sonde émet un RPC léger (`GetSystemInfo`) et le borne par `asyncio.wait_for`.
    Aucune commande n'est envoyée : la sonde ne démarre, ne met en pause et
    n'arrête rien.
    """
    from temporalio.api.workflowservice.v1 import GetSystemInfoRequest
    from temporalio.client import Client

    started = time.perf_counter()
    client: Any = None

    async def _connect_and_call() -> None:
        nonlocal client
        client = await Client.connect(address)
        await client.workflow_service.get_system_info(GetSystemInfoRequest())

    try:
        await asyncio.wait_for(_connect_and_call(), timeout=timeout_s)
    except Exception as exc:  # noqa: BLE001 - la sonde doit rapporter l'échec
        latency_ms = int((time.perf_counter() - started) * 1000)
        return TemporalReachability(ok=False, latency_ms=latency_ms, detail=_short_error(exc))
    finally:
        if client is not None:
            with contextlib.suppress(Exception):
                await client.close()
    latency_ms = int((time.perf_counter() - started) * 1000)
    return TemporalReachability(ok=True, latency_ms=latency_ms)


class TemporalBridge(Protocol):
    async def start(self, workflow_id: str, work_id: str, params: dict[str, Any]) -> None: ...

    async def pause(self, workflow_id: str) -> None: ...

    async def resume(self, workflow_id: str) -> None: ...

    async def stop(self, workflow_id: str) -> None: ...

    async def result(self, workflow_id: str) -> dict[str, Any]: ...

    async def probe(self) -> TemporalReachability: ...


def _chapter_scope(params: dict[str, Any], work: Any) -> set[int] | None:
    """Périmètre de chapitres demandé (BF-02) — `None` = toute l'œuvre.

    Deux formes, comme le mode local : `only_chapters` (index explicites) ou
    `chapters` (N premiers chapitres, ou liste d'index). Aucun paramètre accepté
    par l'interface n'est ignoré silencieusement.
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
    """Arcs du workflow, filtrés par le périmètre demandé (BF-02).

    `only_chapters` / `chapters` restreignent les chapitres de chaque arc (mêmes
    options que le mode local) ; les arcs sans chapitre restant sont retirés. Un
    périmètre sans aucune correspondance est refusé explicitement — jamais un run
    sur toute l'œuvre par oubli de filtre.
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
    """Pont réel : `Client.connect` à la première utilisation (lazy)."""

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

    @property
    def address(self) -> str:
        """Adresse configurée (jamais un secret), pour l'affichage et le diagnostic."""
        return self._address

    async def probe(self) -> TemporalReachability:
        """Sonde de joignabilité (connexion réelle + RPC système, client éphémère)."""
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
        # Périmètre de chapitres (BF-02) : mêmes options que le mode local —
        # `only_chapters` (index explicites) ou `chapters` (échantillon) — jamais
        # silencieusement ignorées par le mode durable.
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
        """Arrêt **dur** : annulation du workflow.

        L'annulation interrompt les activités en cours — donc leurs requêtes LLM
        (abortées, aucune nouvelle lancée) — et se propage aux arcs enfants.
        Le signal `BookWorkflow.stop` reste disponible pour un arrêt différé
        (au prochain gate), mais il laisse tourner le lot d'arcs en cours.
        """
        handle = await self._handle(workflow_id)
        await handle.cancel()

    async def result(self, workflow_id: str) -> dict[str, Any]:
        handle = await self._handle(workflow_id)
        outcome = await handle.result()
        if is_dataclass(outcome) and not isinstance(outcome, type):
            return dict(asdict(outcome))
        return {"result": outcome}
