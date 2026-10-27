"""Tests du plafond de budget."""

from __future__ import annotations

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from factory.db.orm import LlmCall
from factory.llm.budget import Budget, BudgetExceeded
from factory.temporal.activities import audit as audit_activity
from factory.temporal.activities import translation as translation_activity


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


async def test_budget_aggregates_translation_and_seam_runs(session: AsyncSession) -> None:
    session.add_all(
        [
            LlmCall(
                role="translator", model="m", cost_usd=60.0,
                idempotency_key="translate", run_id="translate-w1",
            ),
            LlmCall(
                role="translator", model="m", cost_usd=50.0,
                idempotency_key="seam", run_id="seam-w1",
            ),
            LlmCall(
                role="extractor", model="m", cost_usd=100.0,
                idempotency_key="other", run_id="prepass-w1",
            ),
        ]
    )
    await session.commit()

    budget = Budget(limit_usd=100.0, run_id=("translate-w1", "seam-w1"))

    assert await budget.spent(session) == 110.0
    assert await budget.status(session) == "stop"


async def test_no_limit(session: AsyncSession) -> None:
    budget = Budget(limit_usd=0.0)
    await budget.check(session)
    assert await budget.ratio(session) == 0.0


def test_budget_exceeded_is_not_retried_by_temporal() -> None:
    assert BudgetExceeded.__name__ in translation_activity.RETRY_POLICY.non_retryable_error_types
    assert BudgetExceeded.__name__ in audit_activity.RETRY_POLICY.non_retryable_error_types
