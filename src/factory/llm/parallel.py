"""Fan-out borné des unités LLM indépendantes (parallélisme de phase).

Les unités indépendantes d'une phase (lots de relecture, passes du juge,
validations de variantes, pliages d'arcs…) sont émises en parallèle, au plus
`limit` à la fois. Chaque unité ouvre sa propre session DB (`AsyncSession`
n'est pas partageable entre coroutines) ; le plafond global de requêtes en vol
vers le backend reste celui de la passerelle (`FACTORY_LLM_MAX_CONCURRENCY`,
file FIFO).

Sans `session_factory` (tests unitaires), les unités s'exécutent en séquentiel
sur la session partagée (`limit` forcé à 1) : seul l'ordonnancement change,
les clés d'idempotence et les contenus sont identiques (invariant 6). Les
résultats sont toujours rendus dans l'ordre des unités — jamais à l'arrivée.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from contextlib import asynccontextmanager
from typing import cast

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from factory.orchestration.errors import JobCanceled

#: Parallélisme de phase par défaut (config : `Settings.llm_phase_concurrency`).
DEFAULT_PHASE_CONCURRENCY = 4


def unit_limit(
    session_factory: async_sessionmaker[AsyncSession] | None, requested: int
) -> int:
    """Borné à 1 sans `session_factory` : la session partagée n'est pas concurrente."""
    return requested if session_factory is not None else 1


@asynccontextmanager
async def unit_session(
    session_factory: async_sessionmaker[AsyncSession] | None, shared: AsyncSession
) -> AsyncIterator[AsyncSession]:
    """Session DB d'une unité concurrente ; la session partagée en séquentiel."""
    if session_factory is None:
        yield shared
    else:
        async with session_factory() as session:
            yield session


async def fan_out[T, R](
    items: Sequence[T], worker: Callable[[T], Awaitable[R]], *, limit: int
) -> list[R]:
    """Exécute `worker` sur chaque item (au plus `limit` en parallèle), dans l'ordre.

    Toutes les unités sont tentées : un échec n'interrompt pas ses voisines,
    leurs appels et leurs commits sont conservés (invariants 6 et 9) — même
    doctrine que le map de la pré-passe (`map_work`). Une annulation
    (`CancelledError`, `JobCanceled`) est propagée de préférence ; sinon la
    première erreur dans l'ordre des items est levée une fois toutes les unités
    terminées.
    """
    if not items:
        return []
    sem = asyncio.Semaphore(max(1, limit))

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
