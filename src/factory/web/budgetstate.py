"""Budget et plafond de coût (W6.4, rapport de parité §4.6).

- État **auto** (`llm/budget.py`) : `ok` < 90 % ≤ `pause` < 100 % ≤ `stop`, calculé
  sur la consommation totale des appels LLM (`llm_calls`) face au plafond
  `FACTORY_BUDGET_USD` ;
- État **opérateur** : commandes `pause` / `resume` / `stop` journalisées dans
  `audit_log` (append-only, invariant 9) — la dernière commande fait foi, l'état
  survit aux redémarrages sans table ni mutable state.
"""

from __future__ import annotations

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from factory.config import Settings
from factory.db.orm import LlmCall
from factory.orchestration.guards import BUDGET_ACTIONS, LLM_STAGES, operator_state
from factory.web.schemas import BudgetOut

__all__ = [
    "BUDGET_ACTIONS",
    "LLM_STAGES",
    "auto_status",
    "budget_out",
    "operator_state",
    "spent_usd",
]


async def spent_usd(session: AsyncSession) -> float:
    value = (await session.execute(select(func.coalesce(func.sum(LlmCall.cost_usd), 0.0)))).scalar_one()
    return float(value)


def auto_status(limit_usd: float, spent: float) -> str:
    """Seuils de `llm/budget.py` : `stop` ≥ 100 %, `pause` ≥ 90 %, sinon `ok`."""
    if limit_usd <= 0:
        return "ok"
    ratio = spent / limit_usd
    if ratio >= 1.0:
        return "stop"
    if ratio >= 0.9:
        return "pause"
    return "ok"


async def budget_out(session: AsyncSession, settings: Settings) -> BudgetOut:
    limit = float(settings.budget_usd)
    spent = await spent_usd(session)
    state, updated_at = await operator_state(session)
    return BudgetOut(
        limit_usd=limit,
        spent_usd=spent,
        ratio=(spent / limit) if limit > 0 else 0.0,
        auto_status=auto_status(limit, spent),
        operator_state=state,
        updated_at=updated_at,
    )
