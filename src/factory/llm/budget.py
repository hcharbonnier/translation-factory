"""Plafond de budget par run.

En M1, le budget est consulté avant chaque appel LLM et lève `BudgetExceeded`
quand le plafond est atteint. Les signaux Temporal `pause` (90 %) / `stop` (100 %)
seront branchés en M3 ; la logique de seuil est déjà isolée ici.
"""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from factory.db.orm import LlmCall


class BudgetExceeded(RuntimeError):
    """Plafond de budget atteint : arrêt des appels LLM."""


@dataclass
class Budget:
    limit_usd: float
    #: Un run logique peut couvrir plusieurs identifiants techniques (traduction
    #: et coutures Temporal). Le tuple préserve l'ordre et évite tout état mutable.
    run_id: str | tuple[str, ...] | None = None

    async def spent(self, session: AsyncSession) -> float:
        stmt = select(func.coalesce(func.sum(LlmCall.cost_usd), 0.0))
        if isinstance(self.run_id, tuple):
            stmt = stmt.where(LlmCall.run_id.in_(self.run_id))
        elif self.run_id is not None:
            stmt = stmt.where(LlmCall.run_id == self.run_id)
        return float((await session.execute(stmt)).scalar_one())

    async def check(self, session: AsyncSession) -> None:
        """Lève `BudgetExceeded` si le plafond est atteint (avant tout appel LLM)."""
        if self.limit_usd <= 0:
            return
        if await self.spent(session) >= self.limit_usd:
            raise BudgetExceeded(
                f"budget dépassé : {await self.spent(session):.4f} >= {self.limit_usd:.4f} USD"
            )

    async def ratio(self, session: AsyncSession) -> float:
        """Fraction du budget consommée (0.0 si pas de plafond)."""
        if self.limit_usd <= 0:
            return 0.0
        return await self.spent(session) / self.limit_usd

    async def status(self, session: AsyncSession) -> str:
        """État du budget : `ok` (< 90 %), `pause` (90–100 %), `stop` (>= 100 %).

        Les signaux Temporal `pause` / `stop` seront branchés en M3 ; la logique de
        seuil est isolée ici pour être testable sans orchestrateur.
        """
        r = await self.ratio(session)
        if r >= 1.0:
            return "stop"
        if r >= 0.9:
            return "pause"
        return "ok"
