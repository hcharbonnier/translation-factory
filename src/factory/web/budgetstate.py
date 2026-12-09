"""Budget and cost cap (W6.4, parity report section 4.6).

- **Auto** state (`llm/budget.py`): `ok` < 90 % <= `pause` < 100 % <= `stop`, computed
  on the total consumption of LLM calls (`llm_calls`) against the cap
  `FACTORY_BUDGET_USD`;
- **Operator** state: `pause` / `resume` / `stop` commands logged in
  `audit_log` (append-only, invariant 9) - the last command prevails, the state
  survives restarts without a table or mutable state.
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
    """Thresholds of `llm/budget.py`: `stop` >= 100 %, `pause` >= 90 %, otherwise `ok`."""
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
