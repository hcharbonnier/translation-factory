"""Affinité de modèle pour les requêtes LLM (O2 du rapport de regroupement).

Un sémaphore ordinaire sert les requêtes en file FIFO : deux requêtes concurrentes
portant sur des modèles différents partent en alternance, et chaque alternance
coûte du temps côté backend local (rechargement de poids, ou perte du cache de
préfixe). La porte ci-dessous sert **les requêtes d'un même modèle d'abord** :
quand une place se libère, elle réveille d'abord les demandes du modèle qui vient
d'être servi ; à défaut, celles du modèle qui attend depuis le plus longtemps.

L'affinité est **bornée** : au plus `batch` requêtes consécutives du même modèle
sont servies, puis la porte passe à la file la plus ancienne. Sans cette borne,
un flux continu de requêtes d'un modèle affamerait l'autre (blocage en tête de
file) : le juge resterait en attente pendant toute la phase de traduction.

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

#: Nombre maximal de requêtes consécutives servies pour un même modèle avant que
#: la porte ne serve une autre file. C'est la borne d'attente de l'autre modèle :
#: il n'est jamais repoussé de plus de `batch` requêtes (blocage en tête de file
#: borné). Assez grand pour sizeable garder le cache de préfixe stable (invariant
#: 3), assez petit pour ne pas retarder la QA.
DEFAULT_BATCH = 8


class ModelAffinityGate:
    """Borne de concurrence avec affinité de modèle.

    - `limit` requêtes en vol au maximum (même contrat qu'un sémaphore) ;
    - à chaque libération de place, la file du modèle **dernièrement servi** est
      servie en priorité (affinité), au plus `batch` fois de suite ; ensuite
      celle du modèle qui attend depuis le plus longtemps (équité) ;
    - les requêtes d'un même modèle ne se doublent jamais : chacune est servie
      dans l'ordre d'arrivée.
    """

    def __init__(self, limit: int, *, batch: int = DEFAULT_BATCH) -> None:
        if limit < 1:
            raise ValueError("limit doit être >= 1")
        if batch < 1:
            raise ValueError("batch doit être >= 1")
        self._limit = limit
        self._batch = batch
        self._active = 0
        # File par modèle : (rang d'arrivée, futur) — le rang sert au départage
        # « file la plus ancienne ».
        self._pending: dict[str, deque[tuple[int, asyncio.Future[None]]]] = {}
        self._seq = 0
        self._current: str | None = None
        self._in_row = 0
        self._cond: asyncio.Condition | None = None
        self._loop: asyncio.AbstractEventLoop | None = None

    @property
    def limit(self) -> int:
        """Plafond de requêtes en vol."""
        return self._limit

    @property
    def batch(self) -> int:
        """Nombre maximal de requêtes consécutives servies pour un même modèle."""
        return self._batch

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
            # autre boucle (tests, worker) : la borne est ré-armée, les requêtes
            # en vol de la boucle précédente ont disparu avec elle.
            self._cond = asyncio.Condition()
            self._loop = loop
            self._active = 0
            self._pending.clear()
            self._current = None
            self._in_row = 0
        return self._cond

    def _next_model(self) -> str | None:
        """Modèle à servir ensuite (affinité bornée, puis ancienneté)."""
        if not self._pending:
            return None
        current = self._current
        if current is not None and self._in_row < self._batch and self._pending.get(current):
            return current
        # Équité : la file dont la demande attend depuis le plus longtemps. Le
        # modèle courant est écarté s'il reste une autre file à servir (borne
        # d'attente) ; sinon il n'y a rien d'autre et il reprend la main.
        others = [m for m in self._pending if m != current]
        candidates = others or list(self._pending)
        return min(candidates, key=lambda m: self._pending[m][0][0])

    def _grant(self) -> None:
        """Réveille les demandes servables (à appeler sous le verrou).

        Le compteur `self._active` est incrémenté ici (section critique sans
        `await` → atomique) et décrémenté hors du verrou dans `slot` : une
        annulation pendant l'acquisition du verrou ne peut donc pas fuir de
        place.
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
                # Demande annulée pendant l'attente : rien à servir, la place
                # n'a pas été comptée.
                continue
            if model != self._current:
                self._current = model
                self._in_row = 0
            self._in_row += 1
            self._active += 1
            fut.set_result(None)

    @asynccontextmanager
    async def slot(self, model: str) -> AsyncIterator[None]:
        """Place de concurrence pour une requête portant sur `model`."""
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
            # Annulation pendant l'attente : si la place avait déjà été
            # accordée, elle est rendue ; sinon la demande annulée sera ignorée
            # par `_grant` (futur annulé).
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


#: Type du limiteur de concurrence accepté par la passerelle : sémaphore
#: (FIFO, sans affinité) ou porte d'affinité (`slot(model)`).
Limiter = asyncio.Semaphore | ModelAffinityGate
