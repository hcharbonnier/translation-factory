"""Plafond de budget par run.

En M1, le budget est consulté avant chaque appel LLM et lève `BudgetExceeded`
quand le plafond est atteint. Les signaux Temporal `pause` (90 %) / `stop` (100 %)
seront branchés en M3 ; la logique de seuil est déjà isolée ici.

Deux plafonds indépendants, tous deux consultes avant chaque appel :

- `limit_usd` (historique) : cout USD des appels du run ;
- `limit_tokens` (optionnel) : total des tokens entree + sortie du run. Il
  couvre les modeles absents de la carte de cout du SDK (`model_cost`), comptes
  a 0 $ pour lesquels le plafond USD ne peut jamais se declencher.
"""

from __future__ import annotations

import logging
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from factory.db.orm import LlmCall

logger = logging.getLogger(__name__)

#: Runs deja avertis (un gateway est construit par activite pour un meme run) :
#: la deduplication est portee par l'identifiant de run, pas par l'instance.
#: La structure est bornee (FIFO) pour qu'un worker de longue duree, qui traite
#: de nombreux runs, ne grossisse pas sans limite. Semantique de la borne : les
#: `_UNPRICED_WARNING_LIMIT` runs les plus recents sont memorises ; l'eviction ne
#: touche que le plus ancien. Un run evince (donc hors de la fenetre) peut a
#: nouveau emettre l'avertissement s'il est revu apres eviction : c'est assume et
#: borne, seuls les runs de la fenetre gardent la garantie "au plus une fois".
#: Concurrence : les activites Temporal d'un meme processus executent la
#: mutation en code synchrone sans `await` intermediaire, donc la section est
#: atomique sous le GIL ; aucun verrou n'est necessaire pour cet usage.
_UNPRICED_WARNING_LIMIT = 1024
_WARNED_UNPRICED_RUNS: OrderedDict[object, None] = OrderedDict()

#: Modeles dont le cout s'est revele inconnu a l'appel (ni rapporte par le
#: provider, ni trouve dans la carte du SDK), par run. Meme semantique de borne
#: et de deduplication que `_WARNED_UNPRICED_RUNS`, mais par (run, modele) :
#: un modele peut etre cartographie et echouer au calcul (identifiant force,
#: usage absent), ce que l'inventaire statique ne voit pas.
_WARNED_UNKNOWN_COST_RUNS: OrderedDict[object, set[str]] = OrderedDict()


def reset_unpriced_warning_state() -> None:
    """Reinitialise la deduplication des avertissements (tests)."""
    _WARNED_UNPRICED_RUNS.clear()
    _WARNED_UNKNOWN_COST_RUNS.clear()


class BudgetExceeded(RuntimeError):
    """Plafond de budget atteint : arrêt des appels LLM."""


@dataclass
class Budget:
    limit_usd: float
    #: Un run logique peut couvrir plusieurs identifiants techniques (traduction
    #: et coutures Temporal). Le tuple préserve l'ordre et évite tout état mutable.
    run_id: str | tuple[str, ...] | None = None
    #: Plafond optionnel en tokens (entree + sortie) ; `None` ou <= 0 = desactive.
    limit_tokens: int | None = None
    #: Roles dont le modele est absent de la carte de cout du SDK (ou a cout nul),
    #: sous forme `(role, modele)`. Sert uniquement a l'avertissement unique.
    unpriced_roles: tuple[tuple[str, str], ...] = ()
    _warned_unpriced: bool = field(default=False, init=False, repr=False, compare=False)
    #: Cle stable propre a l'instance quand aucun `run_id` n'est fourni (evite
    #: les collisions d'`id()` apres recyclage memoire).
    _instance_key: object = field(default_factory=object, init=False, repr=False, compare=False)

    async def spent(self, session: AsyncSession) -> float:
        stmt = select(func.coalesce(func.sum(LlmCall.cost_usd), 0.0))
        stmt = self._scope(stmt)
        return float((await session.execute(stmt)).scalar_one())

    async def spent_tokens(self, session: AsyncSession) -> int:
        """Total des tokens entree + sortie journalises pour le run."""
        stmt = select(
            func.coalesce(func.sum(LlmCall.input_tokens + LlmCall.output_tokens), 0)
        )
        stmt = self._scope(stmt)
        return int((await session.execute(stmt)).scalar_one())

    async def _totals(self, session: AsyncSession) -> tuple[float, int]:
        """Cout USD et tokens entree + sortie du run en une seule agregation."""
        stmt = select(
            func.coalesce(func.sum(LlmCall.cost_usd), 0.0),
            func.coalesce(func.sum(LlmCall.input_tokens + LlmCall.output_tokens), 0),
        )
        stmt = self._scope(stmt)
        row = (await session.execute(stmt)).one()
        return float(row[0]), int(row[1])

    def _scope(self, stmt: Any) -> Any:
        if isinstance(self.run_id, tuple):
            return stmt.where(LlmCall.run_id.in_(self.run_id))
        if self.run_id is not None:
            return stmt.where(LlmCall.run_id == self.run_id)
        return stmt

    def _warn_unpriced_once(self) -> None:
        """Signale une fois par run les roles comptes a 0 $ (n'arrete jamais)."""
        if self._warned_unpriced or self.limit_usd <= 0 or not self.unpriced_roles:
            return
        self._warned_unpriced = True
        key: object = self.run_id if self.run_id is not None else self._instance_key
        if key in _WARNED_UNPRICED_RUNS:
            _WARNED_UNPRICED_RUNS.move_to_end(key)
            return
        _WARNED_UNPRICED_RUNS[key] = None
        while len(_WARNED_UNPRICED_RUNS) > _UNPRICED_WARNING_LIMIT:
            _WARNED_UNPRICED_RUNS.popitem(last=False)
        roles = ", ".join(f"{role} ({model})" for role, model in self.unpriced_roles)
        logger.warning(
            "budget_usd configured but some roles use models absent from the "
            "SDK cost map (cost counted as 0), so the USD cap may never trip: %s",
            roles,
        )

    def warn_unknown_cost(self, model: str) -> None:
        """Signale une fois par run un cout d'appel inconnu (n'arrete jamais).

        Appele par la passerelle quand ni le provider ni la carte du SDK ne
        donnent de montant. L'appel est journalise a 0 USD ; ce message est la
        seule trace que le plafond USD sous-compte. La deduplication est bornee
        (meme fenetre FIFO que les modeles hors carte) et par (run, modele).
        """
        if self.limit_usd <= 0:
            return
        key: object = self.run_id if self.run_id is not None else self._instance_key
        seen = _WARNED_UNKNOWN_COST_RUNS.get(key)
        if seen is None:
            seen = set()
            _WARNED_UNKNOWN_COST_RUNS[key] = seen
            while len(_WARNED_UNKNOWN_COST_RUNS) > _UNPRICED_WARNING_LIMIT:
                _WARNED_UNKNOWN_COST_RUNS.popitem(last=False)
        else:
            _WARNED_UNKNOWN_COST_RUNS.move_to_end(key)
            if model in seen:
                return
        seen.add(model)
        logger.warning(
            "LLM cost unknown for model %s (not reported by the provider and absent "
            "from the SDK cost map): call stored as 0 USD, the USD cap may undercount",
            model,
        )

    async def check(self, session: AsyncSession) -> None:
        """Lève `BudgetExceeded` si un plafond est atteint (avant tout appel LLM)."""
        self._warn_unpriced_once()
        usd_active = self.limit_usd > 0
        token_cap = self.limit_tokens
        tokens_active = token_cap is not None and token_cap > 0
        if not usd_active and not tokens_active:
            return
        spent, tokens = await self._totals(session)
        if usd_active and spent >= self.limit_usd:
            raise BudgetExceeded(
                f"budget dépassé : {spent:.4f} >= {self.limit_usd:.4f} USD"
            )
        if tokens_active and token_cap is not None and tokens >= token_cap:
            raise BudgetExceeded(
                f"plafond de tokens atteint : {tokens} >= {token_cap} "
                "tokens (budget_token_cap)"
            )

    async def ratio(self, session: AsyncSession) -> float:
        """Fraction du budget USD consommée (0.0 si pas de plafond)."""
        if self.limit_usd <= 0:
            return 0.0
        return await self.spent(session) / self.limit_usd

    async def ratio_tokens(self, session: AsyncSession) -> float:
        """Fraction du plafond de tokens consommée (0.0 si pas de plafond)."""
        if self.limit_tokens is None or self.limit_tokens <= 0:
            return 0.0
        return await self.spent_tokens(session) / self.limit_tokens

    async def status(self, session: AsyncSession) -> str:
        """État du budget : `ok` (< 90 %), `pause` (90–100 %), `stop` (>= 100 %).

        Les signaux Temporal `pause` / `stop` seront branchés en M3 ; la logique de
        seuil est isolée ici pour être testable sans orchestrateur. Le ratio
        retenu est le plus haut des deux plafonds configures (USD, tokens).
        """
        r = max(await self.ratio(session), await self.ratio_tokens(session))
        if r >= 1.0:
            return "stop"
        if r >= 0.9:
            return "pause"
        return "ok"
