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
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import Select, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from factory.db.orm import LlmCall

logger = logging.getLogger(__name__)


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

    def _scope(self, stmt: Select[Any]) -> Select[Any]:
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
        roles = ", ".join(f"{role} ({model})" for role, model in self.unpriced_roles)
        logger.warning(
            "budget_usd configured but some roles use models absent from the "
            "SDK cost map (cost counted as 0), so the USD cap may never trip: %s",
            roles,
        )

    async def check(self, session: AsyncSession) -> None:
        """Lève `BudgetExceeded` si un plafond est atteint (avant tout appel LLM)."""
        self._warn_unpriced_once()
        if self.limit_usd > 0:
            spent = await self.spent(session)
            if spent >= self.limit_usd:
                raise BudgetExceeded(
                    f"budget dépassé : {spent:.4f} >= {self.limit_usd:.4f} USD"
                )
        if self.limit_tokens is not None and self.limit_tokens > 0:
            tokens = await self.spent_tokens(session)
            if tokens >= self.limit_tokens:
                raise BudgetExceeded(
                    f"plafond de tokens atteint : {tokens} >= {self.limit_tokens} "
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
