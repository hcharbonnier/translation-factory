"""Limitation de debit des emissions LLM (appels par seconde, par backend).

Le plafond de concurrence (`affinity.py`) borne les requetes **en vol** ; il ne
borne pas leur **frequence** : N appels peuvent partir au meme instant des que
N places se liberent, ce qui sature la fenetre de debit d'un fournisseur. La
porte ci-dessous impose un **intervalle minimal strict** entre deux emissions
d'un meme seau (backend) : pas de seau a jetons avec rafale initiale, chaque
emission ouvre la suivante d'exactement `1 / rate` seconde.

La portee est **processus-local** : le registre est partage par toutes les
passerelles d'un meme processus (worker Temporal, gestionnaire de jobs), jamais
entre processus. Aucun limiteur distribue (base, Redis) n'est construit : le
debit est une protection de l'instance courante, pas une garantie globale.

Les retries sont **applicatifs** (D-M25 revise) : le SDK est emis avec
`num_retries=0` et la passerelle rejoue les pannes transitoires. Chaque
tentative, y compris dans le transport injecte et les replis de transport,
franchit cette porte juste avant son emission : aucun retry ne contourne le
debit.

Horloge et sommeil sont injectables : les tests verifient l'espacement strict
sans attendre reellement.
"""

from __future__ import annotations

import asyncio
import math
import time
from collections.abc import Awaitable, Callable

Clock = Callable[[], float]
Sleep = Callable[[float], Awaitable[None]]


class RateGate:
    """Intervalle minimal strict entre deux acquisitions (pas de rafale).

    - `rate <= 0` (ou non fini) : illimite, `acquire()` rend la main
      immediatement ;
    - sinon `acquire()` attend `next_at`, puis repousse `next_at` a
      `max(next_at, now) + 1 / rate` ;
    - une annulation pendant l'attente libere le verrou et **ne consomme pas**
      de creneau (`next_at` n'est avance qu'apres l'attente complete).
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
        """Debit courant (appels par seconde ; <= 0 = illimite)."""
        return self._rate

    def set_rate(self, rate: float) -> None:
        """Change le debit ; le prochain creneau suit la nouvelle valeur.

        L'ecriture est atomique (un flottant) : aucune attente en cours ne lit
        un etat intermediaire. Le creneau deja reserve reste honore, puis
        l'intervalle applique est celui du nouveau debit. Un debit nul (ou non
        fini) desactive la porte : une attente en cours se termine sans reserver
        de creneau (jamais de division par zero).
        """
        self._rate = float(rate)

    def _enabled(self) -> bool:
        """Debit actif : strictement positif et fini."""
        return self._rate > 0 and math.isfinite(self._rate)

    async def acquire(self) -> None:
        """Attend le prochain creneau autorise, puis le reserve."""
        if not self._enabled():
            return
        async with self._lock:
            if not self._enabled():
                return
            now = self._clock()
            if now < self._next_at:
                await self._sleep(self._next_at - now)
                now = self._clock()
            # Le debit a pu changer pendant l'attente (0, negatif, NaN/inf) :
            # ne pas reserver de creneau et ne jamais diviser par zero.
            if not self._enabled():
                return
            self._next_at = max(self._next_at, now) + 1.0 / self._rate


class RateLimitRegistry:
    """Registre processus-local des portes, indexe par seau (backend).

    Le registre est **conscient de la boucle** : une nouvelle boucle evenementielle
    (tests, redemarrage du worker) reinitialise les portes, comme la condition de
    `ModelAffinityGate._condition`. Les portes d'une boucle morte n'ont plus
    d'attente a proteger.

    `gate(bucket, rate)` renvoie la porte du seau (ou `None` quand le debit est
    illimite) ; `acquire(bucket, rate)` est le raccourci utilise par la
    passerelle. Un meme registre injecte dans plusieurs passerelles partage
    donc l'espacement : c'est la portee attendue du plafond global.

    Un debit nul/non fini **desactive** la porte du seau sans la detruire : une
    attente en cours sur cette porte se termine sans reserver (voir `RateGate`),
    et reactiver un debit reutilise la meme porte. Detruire la porte laisserait
    un waiter orphelin reserver un creneau invisible du nouveau debit.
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
        """Porte du seau pour ce debit, ou `None` si le debit est illimite."""
        self._reset_if_new_loop()
        if rate <= 0 or not math.isfinite(rate):
            # Desactiver la porte (sans la detruire) : les waiters deja engages
            # verront le debit nul a leur reveil et ne reserveront pas. Un debit
            # reactive reutilise la meme porte, donc le meme espacement.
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
        """Attend le creneau du seau (no-op si le debit est illimite)."""
        gate = self.gate(bucket, rate)
        if gate is not None:
            await gate.acquire()
