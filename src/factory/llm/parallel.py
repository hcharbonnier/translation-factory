"""Fan-out borné des unités LLM indépendantes (parallélisme de phase).

Les unités indépendantes d'une phase (lots de relecture, passes du juge,
validations de variantes, pliages d'arcs…) sont émises en parallèle, au plus
`limit` à la fois. `limit <= 0` vaut **illimité** : aucun sémaphore n'est posé,
toutes les unités démarrent ensemble. Chaque unité ouvre sa propre session DB
(`AsyncSession` n'est pas partageable entre coroutines) ; le plafond global de
requêtes en vol vers le backend reste celui de la passerelle
(`FACTORY_LLM_MAX_CONCURRENCY`, file FIFO), et le débit celui de
`llm_rate_limit_per_second`. Mémoire et charge à surveiller : "illimité"
ne borne que par le nombre réel d'items d'une phase.

Sans `session_factory` (tests unitaires), les unités s'exécutent en séquentiel
sur la session partagée (`unit_limit` force à 1, même si `requested` vaut 0) :
seul l'ordonnancement change, les clés d'idempotence et les contenus sont
identiques (invariant 6). Les résultats sont toujours rendus dans l'ordre des
unités — jamais à l'arrivée.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from contextlib import AbstractAsyncContextManager, asynccontextmanager, nullcontext
from typing import cast

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from factory.orchestration.errors import JobCanceled

#: Parallélisme de phase par défaut (config : `Settings.llm_phase_concurrency`).
DEFAULT_PHASE_CONCURRENCY = 4


def unit_limit(
    session_factory: async_sessionmaker[AsyncSession] | None, requested: int
) -> int:
    """Borne de fan-out : 1 sans `session_factory`, sinon `requested` tel quel.

    Sans fabrique, la session partagée n'est pas concurrente : 0 devient 1
    (séquentiel), jamais un `Semaphore(0)` qui bloquerait. Avec une fabrique,
    0 traverse et `fan_out` l'interprète comme illimité.
    """
    return requested if session_factory is not None else 1


def optional_semaphore(limit: int) -> AbstractAsyncContextManager[None]:
    """Sémaphore de phase optionnel : `limit <= 0` = illimité (aucune borne).

    Remplace tout `asyncio.Semaphore(concurrency)` alimenté par une concurrence
    de phase : `Semaphore(0)` bloque indéfiniment. Ici, 0 et les valeurs
    négatives rendent un contexte neutre ; la charge réelle reste bornée par la
    passerelle (`llm_max_concurrency`), le débit et le nombre d'items.
    """
    if limit <= 0:
        return nullcontext()
    return asyncio.Semaphore(limit)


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

    `limit <= 0` = illimité : toutes les unités sont lancées d'un coup, sans
    sémaphore. Toutes les unités sont tentées : un échec n'interrompt pas ses
    voisines, leurs appels et leurs commits sont conservés (invariants 6 et 9) —
    même doctrine que le map de la pré-passe (`map_work`). Une annulation
    (`CancelledError`, `JobCanceled`) est propagée de préférence ; sinon la
    première erreur dans l'ordre des items est levée une fois toutes les unités
    terminées.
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
