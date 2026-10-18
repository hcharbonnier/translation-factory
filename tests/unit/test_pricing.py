"""Tests de tarification : `pricing` (models.yaml), `estimate_cost`, paliers de budget."""

from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from factory.db.orm import LlmCall
from factory.llm.budget import Budget, BudgetExceeded
from factory.llm.gateway import Usage, estimate_cost, log_llm_call
from factory.llm.roles import ModelPrice, ModelsConfig, RoleConfig, RoleConfigError, load_models
from tests.helpers import build_stub_gateway, make_transport


class A(BaseModel):
    a: int


def test_estimate_cost_from_price() -> None:
    price = ModelPrice(input_per_mtok=0.15, output_per_mtok=0.60)
    usage = Usage(input_tokens=1_000_000, output_tokens=500_000)
    assert estimate_cost("m/x", usage, price=price) == pytest.approx(0.15 + 0.30)


def test_estimate_cost_batch_discount() -> None:
    """La remise du Batch API (×0.5) s'applique au coût calculé."""
    price = ModelPrice(input_per_mtok=1.0, output_per_mtok=1.0)
    usage = Usage(input_tokens=1_000_000, output_tokens=1_000_000)
    assert estimate_cost("m/x", usage, batch=True, price=price) == pytest.approx(1.0)


def test_estimate_cost_unknown_model_warns_and_zero() -> None:
    """Modèle non tarifé : coût 0.0 + avertissement (dev/test)."""
    usage = Usage(input_tokens=10, output_tokens=10)
    with pytest.warns(UserWarning, match="aucun tarif"):
        assert estimate_cost("m/inconnu", usage) == 0.0


def test_pricing_loaded_from_models_yaml(tmp_path: Path) -> None:
    p = tmp_path / "models.yaml"
    p.write_text(
        "version: 4\n"
        "roles:\n"
        "  translator:\n"
        "    model: m/t\n"
        "pricing:\n"
        "  m/t: {input_per_mtok: 0.10, output_per_mtok: 0.30}\n"
        "  m/j: {input_per_mtok: 0.02, output_per_mtok: 0.04}\n",
        encoding="utf-8",
    )
    cfg = load_models(p)
    assert cfg.price("m/t") == ModelPrice(input_per_mtok=0.10, output_per_mtok=0.30)
    assert cfg.price("m/j") == ModelPrice(input_per_mtok=0.02, output_per_mtok=0.04)
    assert cfg.price("m/absent") is None, "modèle non tarifé : lookup None"


def test_pricing_absent_is_valid(tmp_path: Path) -> None:
    """Sans section `pricing` : aucun tarif, comportement inchangé (coût 0.0)."""
    p = tmp_path / "models.yaml"
    p.write_text("roles:\n  translator:\n    model: m/t\n", encoding="utf-8")
    cfg = load_models(p)
    assert cfg.prices == {}


@pytest.mark.parametrize("bad", ["-1", "cher", "true"])
def test_pricing_invalid_rate_rejected(tmp_path: Path, bad: str) -> None:
    p = tmp_path / "models.yaml"
    p.write_text(
        "roles:\n  translator:\n    model: m/t\n"
        f"pricing:\n  m/t: {{input_per_mtok: {bad}, output_per_mtok: 0.1}}\n",
        encoding="utf-8",
    )
    with pytest.raises(RoleConfigError, match="tarif"):
        load_models(p)


async def test_logged_cost_is_real(session: AsyncSession, tmp_path: Path) -> None:
    """Le coût journalisé dans `llm_calls` vient du tarif du modèle (critère C1.3)."""
    models = ModelsConfig(
        version=1,
        roles={"extractor": RoleConfig(model="m/e")},
        prices={"m/e": ModelPrice(input_per_mtok=1.0, output_per_mtok=2.0)},
    )
    gateway = build_stub_gateway(
        session, make_transport(lambda m, b: '{"a": 1}'), tmp_path, models=models
    )
    _, call = await gateway.complete(
        session=session,
        role="extractor",
        messages=[{"role": "user", "content": "x"}],
        schema=A,
        idempotency_key="k1",
    )
    # stub : 10 tokens d'entrée, 5 de sortie → (10×1.0 + 5×2.0) / 1e6
    assert call.cost_usd == pytest.approx(20.0 / 1_000_000.0)


async def test_budget_status_thresholds(session: AsyncSession) -> None:
    """Paliers du budget : `pause` à 90 %, `stop` à 100 % (coûts réels)."""
    budget = Budget(limit_usd=100.0)
    assert await budget.status(session) == "ok"
    session.add(LlmCall(role="translator", model="m", cost_usd=95.0, idempotency_key="k1"))
    await session.commit()
    assert await budget.status(session) == "pause"
    session.add(LlmCall(role="translator", model="m", cost_usd=10.0, idempotency_key="k2"))
    await session.commit()
    assert await budget.status(session) == "stop"


async def test_budget_exceeded_blocks_calls(session: AsyncSession) -> None:
    """`check` lève `BudgetExceeded` dès que le plafond est atteint."""
    session.add(LlmCall(role="extractor", model="m", cost_usd=150.0, idempotency_key="other"))
    await session.commit()
    with pytest.raises(BudgetExceeded):
        await Budget(limit_usd=100.0).check(session)


async def test_log_llm_call_persists_bible_version_and_cost(session: AsyncSession) -> None:
    """`log_llm_call` persiste `bible_version` avec le coût (invariant 2/9) :
    colonne renseignée sur la ligne `llm_calls`, None par défaut hors bible."""
    call = await log_llm_call(
        session=session,
        run_id="run1",
        role="translator",
        model="m/t",
        prompt_version="v3",
        usage=Usage(input_tokens=1_000_000, output_tokens=500_000),
        cost=0.45,
        idempotency_key="k1",
        payload_ref=None,
        latency_ms=12,
        status="ok",
        bible_version=4,
    )
    await session.commit()
    rows = (await session.execute(select(LlmCall))).scalars().all()
    assert len(rows) == 1
    assert rows[0].bible_version == 4
    assert rows[0].cost_usd == pytest.approx(0.45)
    assert call.bible_version == 4
