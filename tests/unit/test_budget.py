"""Tests du plafond de budget."""

from __future__ import annotations

import logging

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from factory.db.orm import LlmCall
from factory.llm import budget as budget_module
from factory.llm.budget import Budget, BudgetExceeded, reset_unpriced_warning_state
from factory.llm.client import unpriced_role_models
from factory.llm.roles import ModelsConfig, RoleConfig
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


# --- Plafond de tokens (optionnel, desactive par defaut) -------------------


async def test_token_cap_disabled_by_default(session: AsyncSession) -> None:
    session.add(
        LlmCall(
            role="translator", model="local", input_tokens=10_000,
            output_tokens=10_000, idempotency_key="big",
        )
    )
    await session.commit()
    budget = Budget(limit_usd=0.0)
    assert budget.limit_tokens is None
    await budget.check(session)
    assert await budget.spent_tokens(session) == 20_000
    assert await budget.ratio_tokens(session) == 0.0


async def test_token_cap_under_limit(session: AsyncSession) -> None:
    session.add(
        LlmCall(
            role="translator", model="local", input_tokens=30,
            output_tokens=20, idempotency_key="small",
        )
    )
    await session.commit()
    await Budget(limit_usd=0.0, limit_tokens=100).check(session)


async def test_token_cap_reached_stops(session: AsyncSession) -> None:
    session.add(
        LlmCall(
            role="translator", model="local", input_tokens=60,
            output_tokens=50, idempotency_key="over",
        )
    )
    await session.commit()
    with pytest.raises(BudgetExceeded, match="budget_token_cap") as excinfo:
        await Budget(limit_usd=0.0, limit_tokens=100).check(session)
    assert "110" in str(excinfo.value)
    assert "100" in str(excinfo.value)


async def test_token_cap_scoped_to_run(session: AsyncSession) -> None:
    session.add(
        LlmCall(
            role="translator", model="local", input_tokens=500,
            output_tokens=500, idempotency_key="other", run_id="other",
        )
    )
    await session.commit()
    await Budget(limit_usd=0.0, limit_tokens=100, run_id="mine").check(session)


async def test_token_cap_drives_status(session: AsyncSession) -> None:
    session.add(
        LlmCall(
            role="translator", model="local", input_tokens=95,
            output_tokens=0, idempotency_key="pause",
        )
    )
    await session.commit()
    assert await Budget(limit_usd=0.0, limit_tokens=100).status(session) == "pause"


# --- Avertissement des modeles sans cout connu -----------------------------


def test_unpriced_role_models_flags_unknown_and_ignores_priced() -> None:
    priced = ModelsConfig(version=1, roles={"translator": RoleConfig(model="gpt-4o")})
    assert unpriced_role_models(priced) == ()

    unpriced = ModelsConfig(
        version=1,
        roles={
            "translator": RoleConfig(model="local/unknown-model-xyz"),
            "judge": RoleConfig(model="gpt-4o"),
        },
    )
    assert unpriced_role_models(unpriced) == (
        ("translator", "local/unknown-model-xyz"),
    )


async def test_unpriced_warning_fires_once_per_run(
    session: AsyncSession, caplog: pytest.LogCaptureFixture
) -> None:
    budget = Budget(
        limit_usd=100.0,
        unpriced_roles=(("translator", "local/model"), ("judge", "local/judge")),
    )
    with caplog.at_level(logging.WARNING, logger="factory.llm.budget"):
        await budget.check(session)
        await budget.check(session)
        await budget.check(session)
    records = [record for record in caplog.records if record.name == "factory.llm.budget"]
    assert len(records) == 1
    assert "translator" in records[0].getMessage()
    assert "judge" in records[0].getMessage()
    assert "local/model" in records[0].getMessage()


async def test_unpriced_warning_once_across_gateways_for_same_run(
    session: AsyncSession, caplog: pytest.LogCaptureFixture
) -> None:
    reset_unpriced_warning_state()
    roles = (("translator", "local/model"),)
    with caplog.at_level(logging.WARNING, logger="factory.llm.budget"):
        await Budget(limit_usd=100.0, run_id="run-once", unpriced_roles=roles).check(session)
        await Budget(limit_usd=100.0, run_id="run-once", unpriced_roles=roles).check(session)
        await Budget(limit_usd=100.0, run_id="run-other", unpriced_roles=roles).check(session)
    records = [record for record in caplog.records if record.name == "factory.llm.budget"]
    assert len(records) == 2


async def test_unknown_cost_warns_once_per_run_without_aborting(
    session: AsyncSession, caplog: pytest.LogCaptureFixture
) -> None:
    """Un coût inconnu n'arrête jamais le run ; il est signalé une fois par modèle."""
    budget = Budget(limit_usd=100.0, run_id="run-unknown")
    with caplog.at_level(logging.WARNING, logger="factory.llm.budget"):
        budget.warn_unknown_cost("openrouter/unknown")
        budget.warn_unknown_cost("openrouter/unknown")
        await budget.check(session)
    records = [record for record in caplog.records if record.name == "factory.llm.budget"]
    assert len(records) == 1
    assert "openrouter/unknown" in records[0].getMessage()


async def test_unknown_cost_warning_silent_without_usd_cap(
    session: AsyncSession, caplog: pytest.LogCaptureFixture
) -> None:
    budget = Budget(limit_usd=0.0, run_id="run-free")
    with caplog.at_level(logging.WARNING, logger="factory.llm.budget"):
        budget.warn_unknown_cost("openrouter/unknown")
    assert [record for record in caplog.records if record.name == "factory.llm.budget"] == []


async def test_unpriced_warning_silent_without_usd_cap(
    session: AsyncSession, caplog: pytest.LogCaptureFixture
) -> None:
    budget = Budget(limit_usd=0.0, unpriced_roles=(("translator", "local/model"),))
    with caplog.at_level(logging.WARNING, logger="factory.llm.budget"):
        await budget.check(session)
    assert [record for record in caplog.records if record.name == "factory.llm.budget"] == []


async def test_priced_models_do_not_warn(
    session: AsyncSession, caplog: pytest.LogCaptureFixture
) -> None:
    budget = Budget(limit_usd=100.0, unpriced_roles=unpriced_role_models(
        ModelsConfig(version=1, roles={"translator": RoleConfig(model="gpt-4o")})
    ))
    with caplog.at_level(logging.WARNING, logger="factory.llm.budget"):
        await budget.check(session)
    assert [record for record in caplog.records if record.name == "factory.llm.budget"] == []


# --- Borne memoire de la deduplication des avertissements -------------------


async def test_unpriced_warning_state_evicts_oldest_beyond_bound(
    session: AsyncSession, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    reset_unpriced_warning_state()
    monkeypatch.setattr(budget_module, "_UNPRICED_WARNING_LIMIT", 3)
    roles = (("translator", "local/model"),)
    with caplog.at_level(logging.WARNING, logger="factory.llm.budget"):
        for i in range(4):
            await Budget(limit_usd=100.0, run_id=f"run-{i}", unpriced_roles=roles).check(session)
    assert list(budget_module._WARNED_UNPRICED_RUNS) == ["run-1", "run-2", "run-3"]


async def test_unpriced_warning_state_does_not_evict_at_bound(
    session: AsyncSession, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    reset_unpriced_warning_state()
    monkeypatch.setattr(budget_module, "_UNPRICED_WARNING_LIMIT", 3)
    roles = (("translator", "local/model"),)
    with caplog.at_level(logging.WARNING, logger="factory.llm.budget"):
        for i in range(3):
            await Budget(limit_usd=100.0, run_id=f"run-{i}", unpriced_roles=roles).check(session)
    assert list(budget_module._WARNED_UNPRICED_RUNS) == ["run-0", "run-1", "run-2"]


async def test_unpriced_warning_state_keeps_window_dedup(
    session: AsyncSession, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    reset_unpriced_warning_state()
    monkeypatch.setattr(budget_module, "_UNPRICED_WARNING_LIMIT", 3)
    roles = (("translator", "local/model"),)
    with caplog.at_level(logging.WARNING, logger="factory.llm.budget"):
        await Budget(limit_usd=100.0, run_id="run-a", unpriced_roles=roles).check(session)
        await Budget(limit_usd=100.0, run_id="run-b", unpriced_roles=roles).check(session)
        await Budget(limit_usd=100.0, run_id="run-c", unpriced_roles=roles).check(session)
        await Budget(limit_usd=100.0, run_id="run-d", unpriced_roles=roles).check(session)
        await Budget(limit_usd=100.0, run_id="run-b", unpriced_roles=roles).check(session)
    records = [record for record in caplog.records if record.name == "factory.llm.budget"]
    assert len(records) == 4


async def test_reset_unpriced_warning_state_clears_bound(
    session: AsyncSession, caplog: pytest.LogCaptureFixture
) -> None:
    reset_unpriced_warning_state()
    roles = (("translator", "local/model"),)
    await Budget(limit_usd=100.0, run_id="run-reset", unpriced_roles=roles).check(session)
    assert len(budget_module._WARNED_UNPRICED_RUNS) == 1
    reset_unpriced_warning_state()
    assert len(budget_module._WARNED_UNPRICED_RUNS) == 0
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="factory.llm.budget"):
        await Budget(limit_usd=100.0, run_id="run-reset", unpriced_roles=roles).check(session)
    records = [record for record in caplog.records if record.name == "factory.llm.budget"]
    assert len(records) == 1
