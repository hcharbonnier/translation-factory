"""Tests de la passerelle LLM : idempotence, journalisation, repli, budget, concurrence."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from factory.db.orm import LlmCall
from factory.llm.artifacts import ArtifactStore
from factory.llm.budget import Budget, BudgetExceeded
from factory.llm.gateway import LlmGateway, LlmResponseError, Usage
from factory.llm.roles import ModelsConfig, RoleConfig
from tests.helpers import build_stub_gateway, make_transport, never_called


class A(BaseModel):
    a: int


def _messages() -> list[dict[str, str]]:
    return [{"role": "user", "content": "x"}]


async def test_idempotency_reuses_payload(session: AsyncSession, tmp_path: Path) -> None:
    calls = 0

    def handler(model: str, body: dict) -> str:
        nonlocal calls
        calls += 1
        return '{"a": 1}'

    gateway = build_stub_gateway(session, make_transport(handler), tmp_path)
    r1, call1 = await gateway.complete(
        session=session, role="extractor", messages=_messages(), schema=A, idempotency_key="k1"
    )
    r2, _call2 = await gateway.complete(
        session=session, role="extractor", messages=_messages(), schema=A, idempotency_key="k1"
    )
    assert r1.a == 1 and r2.a == 1
    assert calls == 1, "le transport ne doit être appelé qu'une fois (idempotence)"
    assert call1.idempotency_key == "k1"
    assert call1.payload_ref, "le payload doit être archivé"


async def test_logs_call(session: AsyncSession, tmp_path: Path) -> None:
    gateway = build_stub_gateway(
        session, make_transport(lambda m, b: '{"a": 7}'), tmp_path, run_id="run1"
    )
    await gateway.complete(
        session=session,
        role="extractor",
        messages=_messages(),
        schema=A,
        idempotency_key="k1",
        prompt_version="v1",
    )
    await session.commit()
    calls = (await session.execute(select(LlmCall))).scalars().all()
    assert len(calls) == 1
    assert calls[0].role == "extractor"
    assert calls[0].model == "anthropic/claude-sonnet-4-5"
    assert calls[0].prompt_version == "v1"
    assert calls[0].run_id == "run1"
    assert calls[0].idempotency_key == "k1"
    assert calls[0].status == "ok"
    assert calls[0].input_tokens == 10
    assert calls[0].output_tokens == 5


async def test_fallback_on_primary_failure(session: AsyncSession, tmp_path: Path) -> None:
    attempts = {"primary": 0, "fallback": 0}

    def handler(model: str, body: dict) -> str:
        if model == "anthropic/claude-sonnet-4-5":
            attempts["primary"] += 1
            raise LlmResponseError("boom")
        attempts["fallback"] += 1
        return '{"a": 1}'

    gateway = build_stub_gateway(session, make_transport(handler), tmp_path)
    r, _ = await gateway.complete(
        session=session,
        role="extractor",
        messages=_messages(),
        schema=A,
        idempotency_key="k1",
        max_attempts=2,
    )
    assert r.a == 1
    assert attempts["primary"] == 2
    assert attempts["fallback"] == 1


async def test_all_models_fail_raises(session: AsyncSession, tmp_path: Path) -> None:
    def handler(model: str, body: dict) -> str:
        raise LlmResponseError("toujours en panne")

    gateway = build_stub_gateway(session, make_transport(handler), tmp_path)
    with pytest.raises(Exception, match="tous les modèles"):
        await gateway.complete(
            session=session, role="extractor", messages=_messages(), schema=A, idempotency_key="k1"
        )


async def test_failed_attempts_are_logged(session: AsyncSession, tmp_path: Path) -> None:
    """Chaque tentative échouée est journalisée `status="error"` (invariant 9) :
    retries et replis inclus ; les clés `ok` seules sont reprises comme cache."""
    state = {"calls": 0}

    def handler(model: str, body: dict) -> str:
        state["calls"] += 1
        if state["calls"] == 1:
            raise LlmResponseError("panne transitoire")
        return '{"a": 1}'

    gateway = build_stub_gateway(session, make_transport(handler), tmp_path)
    r, call = await gateway.complete(
        session=session,
        role="extractor",
        messages=_messages(),
        schema=A,
        idempotency_key="k1",
        max_attempts=2,
    )
    assert r.a == 1
    await session.commit()
    calls = (await session.execute(select(LlmCall).order_by(LlmCall.id))).scalars().all()
    assert [c.status for c in calls] == ["error", "ok"], "retry -> 2 lignes (1 error, 1 ok)"
    assert calls[0].payload_ref is None, "l'échec n'est jamais un cache"
    assert calls[0].idempotency_key == "k1" and call.idempotency_key == "k1"
    assert calls[0].role == "extractor" and calls[0].model == calls[1].model


async def test_error_rows_are_not_reused_as_cache(session: AsyncSession, tmp_path: Path) -> None:
    """Une ligne `error` partageant la clé n'empêche pas la reprise d'un succès,
    mais un échec seul est retenté (jamais servi depuis le cache)."""
    state = {"calls": 0}

    def handler(model: str, body: dict) -> str:
        state["calls"] += 1
        # 2 modèles (principal + repli) × 2 tentatives = 4 appels avant l'échec définitif.
        if state["calls"] <= 4:
            raise LlmResponseError("toujours en panne")
        return '{"a": 1}'

    gateway = build_stub_gateway(session, make_transport(handler), tmp_path)
    with pytest.raises(Exception, match="tous les modèles"):
        await gateway.complete(
            session=session, role="extractor", messages=_messages(), schema=A, idempotency_key="k1"
        )
    # Seconde soumission : l'échec journalisé n'est pas un cache, mais le succès l'est.
    r, _ = await gateway.complete(
        session=session, role="extractor", messages=_messages(), schema=A, idempotency_key="k1"
    )
    assert r.a == 1
    calls_after_success = state["calls"]
    r2, _ = await gateway.complete(
        session=session, role="extractor", messages=_messages(), schema=A, idempotency_key="k1"
    )
    assert r2.a == 1
    assert state["calls"] == calls_after_success, "le succès est repris du cache"


async def test_schema_mismatch_raises(session: AsyncSession, tmp_path: Path) -> None:
    gateway = build_stub_gateway(session, make_transport(lambda m, b: '{"b": 1}'), tmp_path)
    with pytest.raises(Exception, match="schéma non conforme"):
        await gateway.complete(
            session=session, role="extractor", messages=_messages(), schema=A, idempotency_key="k1"
        )


async def test_budget_exceeded(session: AsyncSession, tmp_path: Path) -> None:
    session.add(LlmCall(role="extractor", model="m", cost_usd=100.0, idempotency_key="other"))
    await session.commit()
    gateway = build_stub_gateway(session, never_called(), tmp_path, budget_usd=50.0)
    with pytest.raises(BudgetExceeded):
        await gateway.complete(
            session=session, role="extractor", messages=_messages(), schema=A, idempotency_key="k1"
        )


async def test_structured_output_uses_tools(session: AsyncSession, tmp_path: Path) -> None:
    bodies: list[dict] = []

    def handler(model: str, body: dict) -> str:
        bodies.append(body)
        return '{"a": 1}'

    gateway = build_stub_gateway(session, make_transport(handler), tmp_path)
    await gateway.complete(
        session=session, role="extractor", messages=_messages(), schema=A, idempotency_key="k1"
    )
    body = bodies[0]
    assert "response_format" not in body
    assert len(body["tools"]) == 1
    fn = body["tools"][0]["function"]
    assert fn["name"] == "extractor_output"
    assert body["tool_choice"] == {
        "type": "function",
        "function": {"name": "extractor_output"},
    }
    # schéma strict : properties requises, pas de properties superflues.
    params = fn["parameters"]
    assert params.get("additionalProperties") is False
    assert params.get("required") == ["a"]
    assert params.get("properties") == {"a": {"type": "integer"}}


async def test_structured_output_ignores_json_mode(session: AsyncSession, tmp_path: Path) -> None:
    """La sortie structurée (tools) est indépendante du mode JSON (json_mode)."""
    bodies: list[dict] = []

    def handler(model: str, body: dict) -> str:
        bodies.append(body)
        return '{"a": 1}'

    gateway = build_stub_gateway(session, make_transport(handler), tmp_path, json_mode=False)
    await gateway.complete(
        session=session, role="extractor", messages=_messages(), schema=A, idempotency_key="k1"
    )
    assert "response_format" not in bodies[0]
    assert "tools" in bodies[0]


async def test_reasoning_sent_per_role(session: AsyncSession, tmp_path: Path) -> None:
    """Gestion du raisonnement : les leviers par requête suivent la config du rôle."""
    bodies: list[dict] = []

    def handler(model: str, body: dict) -> str:
        bodies.append(body)
        return '{"a": 1}'

    models = ModelsConfig(
        version=1,
        roles={
            "extractor": RoleConfig(model="m/extractor", thinking=False),
            "translator": RoleConfig(model="m/translator", thinking=True, reasoning_effort="mid"),
            "council": RoleConfig(
                model="m/council", fallback="m/other", thinking=True, reasoning_effort="xhigh"
            ),
            "analyst": RoleConfig(model="m/analyst"),
        },
    )
    gateway = build_stub_gateway(session, make_transport(handler), tmp_path, models=models)
    for i, role in enumerate(("extractor", "translator", "council", "analyst")):
        await gateway.complete(
            session=session, role=role, messages=_messages(), schema=A, idempotency_key=f"k{i}"
        )
    off, on_medium, on_xhigh, unset = bodies[0], bodies[1], bodies[2], bodies[3]
    assert off.get("metadata") == {"enable_thinking": "false"}
    assert "reasoning_effort" not in off, "aucun effort non configuré dans la requête"
    assert on_medium.get("reasoning_effort") == "medium"
    assert on_medium.get("metadata") == {"enable_thinking": "true"}
    assert on_xhigh.get("reasoning_effort") == "xhigh"
    assert on_xhigh.get("metadata") == {"enable_thinking": "true"}
    assert "reasoning_effort" not in unset and "metadata" not in unset


async def test_reasoning_applies_to_fallback_model(session: AsyncSession, tmp_path: Path) -> None:
    """Le raisonnement est porté par le rôle : il s'applique aussi au repli."""

    def handler(model: str, body: dict) -> str:
        if model == "m/primary":
            raise LlmResponseError("boom")
        assert model == "m/fallback"
        assert body["metadata"]["enable_thinking"] == "false", "le repli garde les leviers du rôle"
        assert "reasoning_effort" not in body, "aucun effort non configuré dans la requête"
        return '{"a": 1}'

    models = ModelsConfig(
        version=1,
        roles={"translator": RoleConfig(model="m/primary", fallback="m/fallback", thinking=False)},
    )
    gateway = build_stub_gateway(session, make_transport(handler), tmp_path, models=models)
    r, _ = await gateway.complete(
        session=session, role="translator", messages=_messages(), schema=A, idempotency_key="k1"
    )
    assert r.a == 1


async def test_max_token_from_role_config(session: AsyncSession, tmp_path: Path) -> None:
    """`max_token` par rôle : présent dans la requête quand posé dans models.yaml,
    absent quand ni l'appel ni le rôle ne le définissent (comportement inchangé)."""
    bodies: list[dict] = []

    def handler(model: str, body: dict) -> str:
        bodies.append(body)
        return '{"a": 1}'

    models = ModelsConfig(
        version=1,
        roles={
            "translator": RoleConfig(model="m/t", max_token=1024),
            "judge": RoleConfig(model="m/j"),
        },
    )
    gateway = build_stub_gateway(session, make_transport(handler), tmp_path, models=models)
    await gateway.complete(
        session=session, role="translator", messages=_messages(), schema=A, idempotency_key="k1"
    )
    await gateway.complete(
        session=session, role="judge", messages=_messages(), schema=A, idempotency_key="k2"
    )
    assert bodies[0]["max_tokens"] == 1024
    assert "max_tokens" not in bodies[1], "sans max_token : aucun plafond dans la requête"


async def test_max_token_explicit_call_wins(session: AsyncSession, tmp_path: Path) -> None:
    """Une valeur explicite de l'appel est prioritaire sur le réglage du rôle."""
    bodies: list[dict] = []

    def handler(model: str, body: dict) -> str:
        bodies.append(body)
        return '{"a": 1}'

    models = ModelsConfig(
        version=1, roles={"translator": RoleConfig(model="m/t", max_token=1024)}
    )
    gateway = build_stub_gateway(session, make_transport(handler), tmp_path, models=models)
    await gateway.complete(
        session=session,
        role="translator",
        messages=_messages(),
        schema=A,
        idempotency_key="k1",
        max_tokens=256,
    )
    assert bodies[0]["max_tokens"] == 256


def _gateway_with(transport, tmp_path: Path, *, limiter):
    """Passerelle minimale sans session (chemin `_call_model`, journalisation exclue)."""
    return LlmGateway(
        models=ModelsConfig(version=1, roles={"extractor": RoleConfig(model="m/e")}),
        artifacts=ArtifactStore(tmp_path),
        budget=Budget(limit_usd=1000.0, run_id=None),
        base_url="http://stub",
        transport=transport,
        limiter=limiter,
    )


async def test_max_concurrency_bounds_inflight(tmp_path: Path) -> None:
    """FACTORY_LLM_MAX_CONCURRENCY : au plus N requêtes en vol, les autres
    patientent dans la file (sémaphore FIFO) avant d'être envoyées."""
    state = {"in_flight": 0, "peak": 0}

    async def transport(model: str, body: dict) -> tuple[str, Usage, int]:
        state["in_flight"] += 1
        state["peak"] = max(state["peak"], state["in_flight"])
        await asyncio.sleep(0.02)
        state["in_flight"] -= 1
        return '{"a": 1}', Usage(input_tokens=1, output_tokens=1), 1

    gateway = _gateway_with(transport, tmp_path, limiter=asyncio.Semaphore(2))
    results = await asyncio.gather(*[
        gateway._call_model(
            "m/e", _messages(), tool=None, temperature=0.0, max_tokens=None
        )
        for _ in range(6)
    ])
    assert len(results) == 6
    assert state["peak"] == 2, "au plus 2 requêtes en vol vers le backend"


async def test_unlimited_concurrency_by_default(tmp_path: Path) -> None:
    """Sans plafond (0 = illimité), aucune file : toutes les requêtes partent en vol."""
    state = {"in_flight": 0, "peak": 0}

    async def transport(model: str, body: dict) -> tuple[str, Usage, int]:
        state["in_flight"] += 1
        state["peak"] = max(state["peak"], state["in_flight"])
        await asyncio.sleep(0.02)
        state["in_flight"] -= 1
        return '{"a": 1}', Usage(input_tokens=1, output_tokens=1), 1

    gateway = _gateway_with(transport, tmp_path, limiter=None)
    await asyncio.gather(*[
        gateway._call_model(
            "m/e", _messages(), tool=None, temperature=0.0, max_tokens=None
        )
        for _ in range(6)
    ])
    assert state["peak"] == 6


async def test_shared_limiter_spans_gateways(tmp_path: Path) -> None:
    """Sémantique worker Temporal : le limiteur est partagé entre passerelles
    (construites par activité) — le plafond est global, pas par passerelle."""
    state = {"in_flight": 0, "peak": 0}

    async def transport(model: str, body: dict) -> tuple[str, Usage, int]:
        state["in_flight"] += 1
        state["peak"] = max(state["peak"], state["in_flight"])
        await asyncio.sleep(0.02)
        state["in_flight"] -= 1
        return '{"a": 1}', Usage(input_tokens=1, output_tokens=1), 1

    limiter = asyncio.Semaphore(1)
    gateway_a = _gateway_with(transport, tmp_path, limiter=limiter)
    gateway_b = _gateway_with(transport, tmp_path, limiter=limiter)
    await asyncio.gather(*[
        gateway_a._call_model(
            "m/e", _messages(), tool=None, temperature=0.0, max_tokens=None
        ),
        gateway_a._call_model(
            "m/e", _messages(), tool=None, temperature=0.0, max_tokens=None
        ),
        gateway_b._call_model(
            "m/e", _messages(), tool=None, temperature=0.0, max_tokens=None
        ),
        gateway_b._call_model(
            "m/e", _messages(), tool=None, temperature=0.0, max_tokens=None
        ),
    ])
    assert state["peak"] == 1, "le plafond est global aux deux passerelles"


async def test_reasoning_effort_override_per_call(session: AsyncSession, tmp_path: Path) -> None:
    """C2.2 : l'override `reasoning_effort` par appel s'applique à la config du rôle.

    Le gateway résout le rôle en interne et applique l'effort avant
    `reasoning_params` : `enable_thinking` est envoyé avec, même sans réglage
    dans models.yaml (dépenser le raisonnement là où il compte).
    """
    bodies: list[dict] = []

    def handler(model: str, body: dict) -> str:
        bodies.append(body)
        return '{"a": 1}'

    models = ModelsConfig(
        version=1,
        roles={"translator": RoleConfig(model="m/t")},
    )
    gateway = build_stub_gateway(session, make_transport(handler), tmp_path, models=models)
    await gateway.complete(
        session=session,
        role="translator",
        messages=_messages(),
        schema=A,
        idempotency_key="k1",
        reasoning_effort="high",
    )
    assert bodies[0]["reasoning_effort"] == "high"
    assert bodies[0]["metadata"] == {"enable_thinking": "true"}

    # Sans override : aucun levier de raisonnement (comportement inchangé).
    await gateway.complete(
        session=session, role="translator", messages=_messages(), schema=A, idempotency_key="k2"
    )
    assert "reasoning_effort" not in bodies[1] and "metadata" not in bodies[1]
