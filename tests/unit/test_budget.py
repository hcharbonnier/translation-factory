"""Tests du plafond de budget."""

from __future__ import annotations

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from factory.db.orm import LlmCall
from factory.llm.budget import Budget, BudgetExceeded


async def test_budget_under_limit(session: AsyncSession) -> None:
    await Budget(limit_usd=100.0).check(session)


async def test_budget_exceeded(session: AsyncSession) -> None:
    session.add(LlmCall(role="extractor", model="m", cost_usd=150.0, idempotency_key="k"))
    await session.commit()
    with pytest.raises(BudgetExceeded):
        await Budget(limit_usd=100.0).check(session)


async def test_budget_scoped_to_run(session: AsyncSession) -> None:
    session.add(
        LlmCall(role="extractor", model="m", cost_usd=150.0, idempotency_key="k", run_id="other")
    )
    await session.commit()
    await Budget(limit_usd=100.0, run_id="mine").check(session)


async def test_no_limit(session: AsyncSession) -> None:
    budget = Budget(limit_usd=0.0)
    await budget.check(session)
    assert await budget.ratio(session) == 0.0
