"""Affinité de modèle pour les requêtes LLM (O2 du rapport de regroupement).

Un sémaphore ordinaire sert les requêtes en file FIFO : deux requêtes concurrentes
portant sur des modèles différents partent en alternance, et chaque alternance
coûte du temps côté backend local (rechargement de poids, ou perte du cache de
préfixe). La porte ci-dessous sert **les requêtes d'un même modèle d'abord** :
quand une place se libère, elle réveille d'abord les demandes du modèle qui vient
d'être servi ; à défaut, celles du modèle qui a le plus de demandes en attente.

La borne de concurrence reste la même (`limit` requêtes en vol) et l'ordre de
service **n'a aucun effet sémantique** : chaque appel LLM est indépendant et
porte sa propre clé d'idempotence (invariant 6) — seule la répartition entre
modèles change, jamais le résultat.

Usage : `async with gate.slot(model):` — la place est prise et relâchée comme
avec un sémaphore, mais l'affinité est décidée par le modèle demandé.
"""

from __future__ import annotations

import asyncio
from collections import deque
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager


class ModelAffinityGate:
    """Borne de concurrence avec affinité de modèle.

    - `limit` requêtes en vol au maximum (même contrat qu'un sémaphore) ;
    - à chaque libération de place, la file du modèle **dernièrement servi** est
      servie en priorité (affinité) ; à défaut, celle du modèle qui a le plus de
      demandes en attente (regroupement par lots) ;
    - les requêtes d'un même modèle ne se doublent jamais : chacune est servie
      dans l'ordre d'arrivée.
    """

    def __init__(self, limit: int) -> None:
        if limit < 1:
            raise ValueError("limit doit être >= 1")
        self._limit = limit
        self._active = 0
        self._pending: dict[str, deque[asyncio.Future[None]]] = {}
        self._last_model: str | None = None
        self._cond: asyncio.Condition | None = None

    @property
    def limit(self) -> int:
        """Plafond de requêtes en vol."""
        return self._limit

    @property
    def in_flight(self) -> int:
        """Requêtes actuellement servies."""
        return self._active

    def _condition(self) -> asyncio.Condition:
        """Condition liée à la boucle courante (créée à la première utilisation)."""
        loop = asyncio.get_running_loop()
        if self._cond is None:
            self._cond = asyncio.Condition()
            self._loop = loop
        elif self._loop is not loop:
            # another loop (tests, worker) : the bound is re-armed, the in-flight
            # requests of the previous loop are gone with it.
            self._cond = asyncio.Condition()
            self._loop = loop
            self._active = 0
            self._pending.clear()
        return self._cond

    def _next_model(self) -> str | None:
        """Modèle à servir ensuite (affinité d'abord, puis lot le plus long)."""
        if self._last_model is not None and self._pending.get(self._last_model):
            return self._last_model
        if not self._pending:
            return None
        return max(self._pending, key=lambda m: (len(self._pending[m]), m))

    def _grant(self, cond: asyncio.Condition) -> None:
        """Réveille les demandes servables (à appeler sous le verrou)."""
        while self._active < self._limit:
            model = self._next_model()
            if model is None:
                return
            queue = self._pending[model]
            fut = queue.popleft()
            if not queue:
                del self._pending[model]
            if fut.cancelled():
                # Demande annulée pendant l'attente : rien à servir, la place
                # n'a pas été comptée.
                continue
            self._active += 1
            self._last_model = model
            fut.set_result(None)

    @asynccontextmanager
    async def slot(self, model: str) -> AsyncIterator[None]:
        """Place de concurrence pour une requête portant sur `model`."""
        loop = asyncio.get_running_loop()
        cond = self._condition()
        fut: asyncio.Future[None] = loop.create_future()
        async with cond:
            self._pending.setdefault(model, deque()).append(fut)
            self._grant(cond)
        try:
            await fut
        except asyncio.CancelledError:
            # Annulation pendant l'attente : si la place avait déjà été
            # accordée, elle est rendue ; sinon la demande annulée sera ignorée
            # par `_grant` (futur annulé).
            async with cond:
                if fut.done() and not fut.cancelled():
                    self._active -= 1
                self._grant(cond)
            raise
        try:
            yield
        finally:
            async with cond:
                self._active -= 1
                self._grant(cond)
