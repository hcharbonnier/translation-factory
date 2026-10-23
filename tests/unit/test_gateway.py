"""Tests de la passerelle LLM : idempotence, journalisation, repli, budget, concurrence."""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from factory.db.orm import LlmCall
from factory.llm.artifacts import ArtifactStore
from factory.llm.budget import Budget, BudgetExceeded
from factory.llm.gateway import (
    CallPlan,
    LlmError,
    LlmGateway,
    LlmResponseError,
    LlmTruncatedError,
    Usage,
)
from factory.llm.roles import ModelsConfig, RoleConfig
from tests.helpers import build_stub_gateway, default_models, make_transport, never_called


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


async def test_retry_waits_between_attempts(session: AsyncSession, tmp_path: Path) -> None:
    """Les tentatives sont espacées (backoff) : une panne transitoire est absorbée.

    Sans temporisation, les `max_attempts` sont brûlés en une seconde et le
    chapitre échoue pour une panne de deux secondes (backend saturé, changement
    de poids). Le backoff est le même esprit que celui de l'activité Temporal
    (`RETRY_POLICY`), mais dans l'exécuteur local.
    """
    state = {"calls": 0}

    def handler(model: str, body: dict) -> str:
        state["calls"] += 1
        if state["calls"] == 1:
            raise LlmResponseError("panne transitoire")
        return '{"a": 1}'

    gateway = build_stub_gateway(
        session, make_transport(handler), tmp_path, retry_backoff=0.05
    )
    start = time.monotonic()
    r, _call = await gateway.complete(
        session=session,
        role="extractor",
        messages=_messages(),
        schema=A,
        idempotency_key="k1",
        max_attempts=2,
    )
    elapsed = time.monotonic() - start
    assert r.a == 1
    assert state["calls"] == 2
    assert elapsed >= 0.05, f"la tentative suivante doit être espacée ({elapsed:.3f}s)"


async def test_cancelled_call_is_journaled_and_never_retried(
    session: AsyncSession, tmp_path: Path
) -> None:
    """Arrêt opérateur : la requête en vol est abandonnée, journalisée, jamais relancée.

    - la tentative est journalisée `status="canceled"` (invariant 9 : un appel
      interrompu reste visible dans la provenance) ;
    - aucune relance, aucun repli, aucune requête suivante : l'annulation
      remonte jusqu'à l'étape, qui s'arrête.
    """
    started = asyncio.Event()
    attempts = {"n": 0}

    async def transport(model: str, body: dict[str, Any]) -> tuple[str, Usage, int]:
        attempts["n"] += 1
        started.set()
        await asyncio.Event().wait()  # requête en vol, jamais répondue
        raise AssertionError("injoignable")

    gateway = build_stub_gateway(session, transport, tmp_path)
    task = asyncio.create_task(
        gateway.complete(
            session=session,
            role="extractor",
            messages=_messages(),
            schema=A,
            idempotency_key="k1",
            max_attempts=3,
        )
    )
    await asyncio.wait_for(started.wait(), timeout=5)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert attempts["n"] == 1, "aucune relance après annulation"
    await session.commit()
    rows = (await session.execute(select(LlmCall).order_by(LlmCall.id))).scalars().all()
    assert [r.status for r in rows] == ["canceled"], rows
    assert rows[0].payload_ref is None, "une tentative annulée n'est jamais un cache"
    assert rows[0].idempotency_key == "k1"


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


async def test_reasoning_sent_in_both_vocabularies(session: AsyncSession, tmp_path: Path) -> None:
    """Les leviers de raisonnement partent dans les **deux** vocabulaires.

    `metadata.enable_thinking` est le vocabulaire de l'inférence locale
    (vLLM/SGLang/llama.cpp) ; `reasoning` est le vocabulaire unifié d'OpenRouter,
    seul à coupe la pensée sur ce backend (mesuré : 122 tokens de raisonnement
    quand `metadata.enable_thinking` seul est envoyé, 0 avec `reasoning`).
    """
    bodies: list[dict] = []

    def handler(model: str, body: dict) -> str:
        bodies.append(body)
        return '{"a": 1}'

    models = ModelsConfig(
        version=1,
        roles={
            "extractor": RoleConfig(model="m/extractor", thinking=False),
            "translator": RoleConfig(model="m/translator", thinking=True, reasoning_effort="mid"),
        },
    )
    gateway = build_stub_gateway(session, make_transport(handler), tmp_path, models=models)
    for i, role in enumerate(("extractor", "translator")):
        await gateway.complete(
            session=session, role=role, messages=_messages(), schema=A, idempotency_key=f"k{i}"
        )
    off, on_medium = bodies[0], bodies[1]
    # Vocabulaire OpenRouter : la bascule est portée par `reasoning.enabled`.
    assert off.get("reasoning") == {"enabled": False}
    assert on_medium.get("reasoning") == {"enabled": True, "effort": "medium"}
    # Vocabulaire de l'inférence locale : conservé tel quel.
    assert off.get("metadata") == {"enable_thinking": "false"}
    assert on_medium.get("metadata") == {"enable_thinking": "true"}
    # L'effort de premier niveau reste émis (compatibilité des backends qui le lisent).
    assert on_medium.get("reasoning_effort") == "medium"


async def test_reasoning_relaxed_when_backend_mandates_it(
    session: AsyncSession, tmp_path: Path
) -> None:
    """Un backend qui **exige** le raisonnement voit la requête relâchée, pas un échec.

    Certains endpoints refusent qu'on coupe la pensée (OpenRouter : « Reasoning is
    mandatory for this endpoint and cannot be disabled »). La requête est alors
    rejouée **avec** le raisonnement : le contenu est rendu, la trace revient dans
    l'usage. L'échec de l'appel serait, lui, fatal au rôle sur ce modèle.
    """
    bodies: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(request.content))
        if len(bodies) == 1:
            return httpx.Response(
                400,
                json={
                    "error": {
                        "message": "Reasoning is mandatory for this endpoint and cannot be disabled."
                    }
                },
            )
        return httpx.Response(200, json=_completion_body())

    models = ModelsConfig(
        version=1,
        roles={"judge": RoleConfig(model="m/judge", thinking=False)},
    )
    client = httpx.AsyncClient(base_url="http://stub", transport=httpx.MockTransport(handler))
    gateway = LlmGateway(
        models=models,
        artifacts=ArtifactStore(tmp_path),
        budget=Budget(limit_usd=1000.0, run_id=None),
        base_url="http://stub",
        client=client,
    )
    result, _call = await gateway.complete(
        session=session, role="judge", messages=_messages(), schema=A, idempotency_key="k1"
    )
    assert result.a == 1
    assert bodies[0]["reasoning"] == {"enabled": False}, "la première tentative coupe la pensée"
    assert "reasoning" not in bodies[1] or bodies[1]["reasoning"].get("enabled") is not False
    assert bodies[1]["metadata"]["enable_thinking"] == "true", "la pensée est rétablie"


async def test_reasoning_not_disabled_again_after_mandatory(
    session: AsyncSession, tmp_path: Path
) -> None:
    """Un modèle connu comme exigeant le raisonnement n'est plus sollicité pour couper.

    Le refus est structurel : le mémoriser évite de re-tester (et de payer) le
    refus à chaque appel.
    """
    bodies: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(request.content))
        if len(bodies) == 1:
            return httpx.Response(
                400,
                json={"error": {"message": "Reasoning is mandatory for this endpoint."}},
            )
        return httpx.Response(200, json=_completion_body())

    models = ModelsConfig(
        version=1,
        roles={"judge": RoleConfig(model="m/judge", thinking=False)},
    )
    client = httpx.AsyncClient(base_url="http://stub", transport=httpx.MockTransport(handler))
    gateway = LlmGateway(
        models=models,
        artifacts=ArtifactStore(tmp_path),
        budget=Budget(limit_usd=1000.0, run_id=None),
        base_url="http://stub",
        client=client,
    )
    for key in ("k1", "k2"):
        await gateway.complete(
            session=session, role="judge", messages=_messages(), schema=A, idempotency_key=key
        )
    assert len(bodies) == 3, "un refus, puis deux requêtes servies sans nouveau refus"
    assert bodies[1]["metadata"]["enable_thinking"] == "true"
    assert bodies[2]["metadata"]["enable_thinking"] == "true"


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


def _completion_body(content: str = '{"a": 1}', usage: dict | None = None) -> dict:
    return {
        "choices": [{"index": 0, "message": {"role": "assistant", "content": content}}],
        "usage": usage if usage is not None else {"prompt_tokens": 10, "completion_tokens": 5},
    }


def _http_gateway(
    tmp_path: Path,
    responder: Callable[[str], httpx.Response],
    *,
    models: ModelsConfig | None = None,
) -> LlmGateway:
    """Passerelle sur le chemin httpx réel (parsing du corps inclus), transport mocké."""

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        return responder(body["model"])

    client = httpx.AsyncClient(base_url="http://stub", transport=httpx.MockTransport(handler))
    return LlmGateway(
        models=models if models is not None else default_models(),
        artifacts=ArtifactStore(tmp_path),
        budget=Budget(limit_usd=1000.0, run_id=None),
        base_url="http://stub",
        client=client,
    )


async def test_non_json_200_body_is_logged_and_fallback_proceeds(
    session: AsyncSession, tmp_path: Path
) -> None:
    """Un 200 non JSON (`resp.json()` → JSONDecodeError) ne tue pas le run :
    tentative journalisée `status="error"`, puis le repli prend le relais."""

    def responder(model: str) -> httpx.Response:
        if model == "anthropic/claude-sonnet-4-5":
            return httpx.Response(200, text="<html>oops</html>")
        return httpx.Response(200, json=_completion_body())

    gateway = _http_gateway(tmp_path, responder)
    r, call = await gateway.complete(
        session=session,
        role="extractor",
        messages=_messages(),
        schema=A,
        idempotency_key="k1",
        max_attempts=1,
    )
    assert r.a == 1
    assert call.model == "openai/gpt-5", "le repli a répondu"
    await session.commit()
    rows = (await session.execute(select(LlmCall).order_by(LlmCall.id))).scalars().all()
    assert [row.status for row in rows] == ["error", "ok"]
    assert rows[0].model == "anthropic/claude-sonnet-4-5"
    assert rows[0].payload_ref is None, "l'échec n'est jamais un cache"


@pytest.mark.parametrize(
    "bad",
    [{}, {"choices": []}, {"choices": None}],
    ids=["missing", "empty", "null"],
)
async def test_empty_or_null_choices_is_logged_and_fallback_proceeds(
    session: AsyncSession, tmp_path: Path, bad: dict
) -> None:
    """`choices` absent / vide / null : normalisé en `LlmResponseError`,
    journalisé, retenté — puis le repli sert la réponse."""

    def responder(model: str) -> httpx.Response:
        if model == "anthropic/claude-sonnet-4-5":
            return httpx.Response(200, json=bad)
        return httpx.Response(200, json=_completion_body())

    gateway = _http_gateway(tmp_path, responder)
    r, call = await gateway.complete(
        session=session,
        role="extractor",
        messages=_messages(),
        schema=A,
        idempotency_key="k1",
        max_attempts=2,
    )
    assert r.a == 1 and call.model == "openai/gpt-5"
    await session.commit()
    rows = (await session.execute(select(LlmCall).order_by(LlmCall.id))).scalars().all()
    assert [row.status for row in rows] == ["error", "error", "ok"], (
        "2 tentatives principal (error) + repli (ok)"
    )


async def test_null_usage_tokens_degrade_to_zero_and_do_not_abort(
    session: AsyncSession, tmp_path: Path
) -> None:
    """Usage à `null` (parse_usage tolérant) : tokens à 0, jamais d'exception.

    Chemin succès (réponse valide, compteurs nulls) et chemin échec (corps
    illisible + compteurs nulls) : la ligne d'erreur est journalisée et le
    repli sert la réponse.
    """
    null_usage = {
        "prompt_tokens": None,
        "completion_tokens": None,
        "prompt_tokens_details": {"cached_tokens": None},
        "completion_tokens_details": {"reasoning_tokens": None},
    }
    calls = {"n": 0}

    def responder(model: str) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx.Response(200, json=_completion_body(usage=null_usage))
        if model == "anthropic/claude-sonnet-4-5":
            return httpx.Response(200, json={"choices": [], "usage": null_usage})
        return httpx.Response(200, json=_completion_body())

    gateway = _http_gateway(tmp_path, responder)
    _, call_ok = await gateway.complete(
        session=session, role="extractor", messages=_messages(), schema=A, idempotency_key="k1"
    )
    r, call_fallback = await gateway.complete(
        session=session,
        role="extractor",
        messages=_messages(),
        schema=A,
        idempotency_key="k2",
        max_attempts=1,
    )
    assert r.a == 1 and call_fallback.model == "openai/gpt-5", "le repli a répondu"
    assert (
        call_ok.input_tokens,
        call_ok.output_tokens,
        call_ok.cached_tokens,
        call_ok.reasoning_tokens,
    ) == (0, 0, 0, 0)
    await session.commit()
    rows = (await session.execute(select(LlmCall).order_by(LlmCall.id))).scalars().all()
    assert [row.status for row in rows] == ["ok", "error", "ok"]
    assert rows[1].input_tokens == 0 and rows[1].output_tokens == 0, (
        "l'usage null de l'échec est journalisé à 0"
    )


async def test_tool_call_null_function_is_logged_and_fallback_proceeds(
    session: AsyncSession, tmp_path: Path
) -> None:
    """Tool call avec `"function": null` : dégradé sûrement (contenu vide →
    `LlmResponseError`), journalisé, retenté — le repli sert la réponse."""

    def responder(model: str) -> httpx.Response:
        if model == "anthropic/claude-sonnet-4-5":
            return httpx.Response(
                200,
                json={
                    "choices": [
                        {
                            "index": 0,
                            "message": {
                                "role": "assistant",
                                "content": None,
                                "tool_calls": [
                                    {"id": "call_1", "type": "function", "function": None}
                                ],
                            },
                        }
                    ],
                    "usage": {"prompt_tokens": 10, "completion_tokens": 5},
                },
            )
        return httpx.Response(200, json=_completion_body())

    gateway = _http_gateway(tmp_path, responder)
    r, call = await gateway.complete(
        session=session,
        role="extractor",
        messages=_messages(),
        schema=A,
        idempotency_key="k1",
        max_attempts=1,
    )
    assert r.a == 1 and call.model == "openai/gpt-5"
    await session.commit()
    rows = (await session.execute(select(LlmCall).order_by(LlmCall.id))).scalars().all()
    assert [row.status for row in rows] == ["error", "ok"]


async def test_unexpected_transport_exception_is_logged_and_retried(
    session: AsyncSession, tmp_path: Path
) -> None:
    """Aucune exception (parsing, transport, backend) n'échappe sans être
    journalisée : retries + chaîne de replis préservés (invariant des appels échoués)."""
    attempts = {"primary": 0}

    def handler(model: str, body: dict) -> str:
        if model == "anthropic/claude-sonnet-4-5":
            attempts["primary"] += 1
            raise RuntimeError("panne inattendue du backend")
        return '{"a": 1}'

    gateway = build_stub_gateway(session, make_transport(handler), tmp_path)
    r, call = await gateway.complete(
        session=session,
        role="extractor",
        messages=_messages(),
        schema=A,
        idempotency_key="k1",
        max_attempts=1,
    )
    assert r.a == 1 and call.model == "openai/gpt-5"
    assert attempts["primary"] == 1
    await session.commit()
    rows = (await session.execute(select(LlmCall).order_by(LlmCall.id))).scalars().all()
    assert [row.status for row in rows] == ["error", "ok"]


async def test_reasoning_effort_override_rejected_when_thinking_off(
    session: AsyncSession, tmp_path: Path
) -> None:
    """L'override `reasoning_effort` refuse le combo `thinking: false` que
    `_load_role` rejette au chargement (kill-switch opérateur)."""
    models = ModelsConfig(version=1, roles={"extractor": RoleConfig(model="m/e", thinking=False)})
    gateway = build_stub_gateway(session, never_called(), tmp_path, models=models)
    with pytest.raises(ValueError, match="kill-switch"):
        await gateway.complete(
            session=session,
            role="extractor",
            messages=_messages(),
            schema=A,
            idempotency_key="k1",
            reasoning_effort="high",
        )
    await session.commit()
    rows = (await session.execute(select(LlmCall))).scalars().all()
    assert not rows, "aucun appel émis ni journalisé pour un combo refusé"


async def test_reasoning_effort_override_rejected_when_value_invalid(
    session: AsyncSession, tmp_path: Path
) -> None:
    """Une valeur d'effort hors échelle est refusée explicitement (refusée aussi
    au chargement de models.yaml), jamais envoyée au backend."""
    models = ModelsConfig(version=1, roles={"extractor": RoleConfig(model="m/e", thinking=True)})
    gateway = build_stub_gateway(session, never_called(), tmp_path, models=models)
    with pytest.raises(ValueError, match="invalide"):
        await gateway.complete(
            session=session,
            role="extractor",
            messages=_messages(),
            schema=A,
            idempotency_key="k1",
            reasoning_effort="extreme",
        )


async def test_shared_httpx_client_created_once_under_concurrency(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Création paresseuse : des appelants concurrents partagent un seul client
    (aucun pool fuyé — `__aexit__` ne ferme que le client courant)."""
    created: list[int] = []
    real_client = httpx.AsyncClient

    def factory(*args: Any, **kwargs: Any) -> httpx.AsyncClient:
        created.append(1)
        kwargs["transport"] = httpx.MockTransport(
            lambda req: httpx.Response(200, json=_completion_body())
        )
        return real_client(*args, **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", factory)
    gateway = LlmGateway(
        models=ModelsConfig(version=1, roles={"extractor": RoleConfig(model="m/e")}),
        artifacts=ArtifactStore(tmp_path),
        budget=Budget(limit_usd=1000.0, run_id=None),
        base_url="http://stub",
    )
    results = await asyncio.gather(
        *[
            gateway._send_request("m/e", {"model": "m/e", "messages": _messages()})
            for _ in range(6)
        ]
    )
    assert len(results) == 6
    assert len(created) == 1, "un seul client partagé malgré la concurrence"


async def test_aenter_creates_httpx_client_eagerly(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`__aenter__` crée le client d'avance (mode httpx) ; en mode transport stub,
    aucun client n'est construit."""
    created: list[int] = []
    real_client = httpx.AsyncClient

    def factory(*args: Any, **kwargs: Any) -> httpx.AsyncClient:
        created.append(1)
        kwargs["transport"] = httpx.MockTransport(
            lambda req: httpx.Response(200, json=_completion_body())
        )
        return real_client(*args, **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", factory)
    gateway = LlmGateway(
        models=ModelsConfig(version=1, roles={"extractor": RoleConfig(model="m/e")}),
        artifacts=ArtifactStore(tmp_path),
        budget=Budget(limit_usd=1000.0, run_id=None),
        base_url="http://stub",
    )
    async with gateway:
        assert gateway._client is not None, "le client est créé à l'entrée du contexte"
        assert len(created) == 1
    assert len(created) == 1, "le client n'est pas recréé"

    stub = build_stub_gateway(session=None, transport=never_called(), artifacts_dir=tmp_path)
    async with stub:
        assert stub._client is None, "mode transport stub : aucun client httpx"


async def test_bible_version_logged_on_success_and_error(
    session: AsyncSession, tmp_path: Path
) -> None:
    """Le `bible_version` transmis est journalisé sur chaque ligne (invariant 2/9),
    succès comme échec ; `None` hors bible."""
    state = {"calls": 0}

    def handler(model: str, body: dict) -> str:
        state["calls"] += 1
        if state["calls"] == 1:
            raise LlmResponseError("panne transitoire")
        return '{"a": 1}'

    gateway = build_stub_gateway(session, make_transport(handler), tmp_path)
    _, call = await gateway.complete(
        session=session,
        role="extractor",
        messages=_messages(),
        schema=A,
        idempotency_key="k1",
        bible_version=3,
        max_attempts=2,
    )
    _, call2 = await gateway.complete(
        session=session, role="extractor", messages=_messages(), schema=A, idempotency_key="k2"
    )
    await session.commit()
    rows = (await session.execute(select(LlmCall).order_by(LlmCall.id))).scalars().all()
    assert [row.status for row in rows] == ["error", "ok", "ok"]
    assert rows[0].bible_version == 3, "la ligne d'erreur porte la version de bible"
    assert call.bible_version == 3
    assert call2.bible_version is None, "hors bible : None par défaut"


async def test_max_attempts_default_from_gateway(session: AsyncSession, tmp_path: Path) -> None:
    """Profondeur de retry portée par la passerelle (`FACTORY_LLM_MAX_ATTEMPTS`)."""
    calls = {"n": 0}

    def handler(model: str, body: dict) -> str:
        calls["n"] += 1
        return '{"a": "pas un entier"}'  # schéma non conforme → tentative suivante

    gateway = LlmGateway(
        models=default_models(),
        artifacts=ArtifactStore(tmp_path),
        budget=Budget(100.0),
        base_url="http://stub",
        transport=make_transport(handler),
        json_mode=False,
        max_attempts=3,
    )
    assert gateway.max_attempts == 3
    with pytest.raises(LlmError):
        await gateway.complete(
            session=session,
            role="extractor",
            messages=_messages(),
            schema=A,
            idempotency_key="k-attempts",
        )
    # 3 tentatives par modèle × 2 modèles (principal + repli) : la chaîne de
    # replis n'est essayée qu'après épuisement des tentatives du modèle courant.
    assert calls["n"] == 6
    await session.commit()
    rows = (await session.execute(select(LlmCall))).scalars().all()
    assert len(rows) == 6 and all(r.status == "error" for r in rows)


async def test_max_attempts_per_call_override(session: AsyncSession, tmp_path: Path) -> None:
    """`complete(max_attempts=...)` surcharge la valeur par défaut de la passerelle."""
    calls = {"n": 0}

    def handler(model: str, body: dict) -> str:
        calls["n"] += 1
        return '{"a": "pas un entier"}'

    gateway = build_stub_gateway(session, make_transport(handler), tmp_path)
    assert gateway.max_attempts == 2, "défaut du constructeur"
    with pytest.raises(LlmError):
        await gateway.complete(
            session=session,
            role="extractor",
            messages=_messages(),
            schema=A,
            idempotency_key="k-override",
            max_attempts=1,
        )
    assert calls["n"] == 2, "1 tentative par modèle × 2 modèles"


async def test_all_models_failed_names_exception_type(
    session: AsyncSession, tmp_path: Path
) -> None:
    """Le message d'échec nomme toujours le type de l'exception (jamais « () »).

    Les exceptions à message vide (ex. `TimeoutError()`) rendaient
    `tous les modèles ont échoué ()` — aucun diagnostic possible.
    """

    def handler(model: str, body: dict) -> str:
        raise TimeoutError()

    gateway = build_stub_gateway(session, make_transport(handler), tmp_path)
    with pytest.raises(LlmError, match=r"TimeoutError") as excinfo:
        await gateway.complete(
            session=session,
            role="extractor",
            messages=_messages(),
            schema=A,
            idempotency_key="k-empty-err",
            max_attempts=1,
        )
    assert "tous les modèles ont échoué" in str(excinfo.value)
    # Invariant 9 : les tentatives échouées sont journalisées même si l'erreur se
    # propage (auparavant perdues au rollback de la phase).
    rows = (await session.execute(select(LlmCall))).scalars().all()
    assert rows and all(r.status == "error" for r in rows)


# --- troncature (sortie structurée incomplète) --------------------------------------


class _TruncatedBackend(httpx.AsyncClient):
    """Backend qui atteint le plafond `max_tokens` (`finish_reason: length`)."""

    def __init__(self, content: str = '{"a": 1') -> None:
        super().__init__(base_url="http://stub")
        self.content = content
        self.calls = 0

    async def post(self, url: str, **kwargs: Any) -> httpx.Response:  # type: ignore[override]
        self.calls += 1
        return httpx.Response(
            200,
            json={
                "choices": [
                    {"finish_reason": "length", "message": {"role": "assistant", "content": self.content}}
                ],
                "usage": {"prompt_tokens": 10, "completion_tokens": 16384},
            },
        )


async def test_truncation_is_not_replayed_identically(
    session: AsyncSession, tmp_path: Path
) -> None:
    """Une troncature est déterministe : la rejouer à l'identique est du temps perdu.

    Mesuré (pré-passe w009, 21/10) : 90 s par tentative, deux tentatives
    identiques, pré-passe en échec. La troncature remonte **typée**, pour que
    l'appelant la répare par un appel différent.
    """
    client = _TruncatedBackend()
    models = ModelsConfig(version=1, roles={"judge": RoleConfig(model="m/j")})
    gateway = LlmGateway(
        models=models,
        artifacts=ArtifactStore(tmp_path),
        budget=Budget(limit_usd=100.0, run_id=None),
        base_url="http://stub",
        client=client,
    )
    async with gateway:
        with pytest.raises(LlmTruncatedError):
            await gateway.complete(
                session=session,
                role="judge",
                messages=_messages(),
                schema=A,
                idempotency_key="k-trunc",
                max_attempts=2,
            )
    assert client.calls == 1, "la troncature n'est pas rejouée à l'identique"


async def test_truncation_keeps_its_evidence(session: AsyncSession, tmp_path: Path) -> None:
    """L'échec garde sa preuve : usage réel et sortie brute (invariant 9).

    Sans eux, un échec reste inexpliqué : 0 token journalisé, aucune trace de ce
    que le backend avait produit.
    """
    client = _TruncatedBackend(content='{"a": 1')
    models = ModelsConfig(version=1, roles={"judge": RoleConfig(model="m/j")})
    gateway = LlmGateway(
        models=models,
        artifacts=ArtifactStore(tmp_path),
        budget=Budget(limit_usd=100.0, run_id=None),
        base_url="http://stub",
        client=client,
    )
    async with gateway:
        with pytest.raises(LlmTruncatedError):
            await gateway.complete(
                session=session,
                role="judge",
                messages=_messages(),
                schema=A,
                idempotency_key="k-trunc",
                max_attempts=1,
            )
    await session.commit()
    rows = (await session.execute(select(LlmCall))).scalars().all()
    assert rows and rows[0].status == "error"
    assert rows[0].output_tokens == 16384, "l'usage réel de la tentative est journalisé"
    assert rows[0].payload_ref, "la sortie brute est archivée"
    assert rows[0].latency_ms >= 0, "la latence de la tentative est journalisée"
    payload = gateway.artifacts.load(rows[0].payload_ref)
    assert payload["raw"] == '{"a": 1'


async def test_truncation_falls_back_to_the_role_fallback(
    session: AsyncSession, tmp_path: Path
) -> None:
    """Le repli du rôle est tenté après une troncature (échec non rejouable)."""
    client = _TruncatedBackend()
    models = ModelsConfig(
        version=1,
        roles={"judge": RoleConfig(model="m/j", fallback="m/f")},
    )
    gateway = LlmGateway(
        models=models,
        artifacts=ArtifactStore(tmp_path),
        budget=Budget(limit_usd=100.0, run_id=None),
        base_url="http://stub",
        client=client,
    )
    async with gateway:
        with pytest.raises(LlmTruncatedError):
            await gateway.complete(
                session=session,
                role="judge",
                messages=_messages(),
                schema=A,
                idempotency_key="k-trunc",
                max_attempts=2,
            )
    assert client.calls == 2, "le repli du rôle est tenté (un autre modèle)"


async def test_complete_resilient_uses_the_replay_plan(
    session: AsyncSession, tmp_path: Path
) -> None:
    """Le repli nommé est enchaîné sur troncature, chacun avec sa propre clé."""
    state = {"calls": 0}
    keys: list[str] = []

    def handler(model: str, body: dict) -> str:
        state["calls"] += 1
        keys.append(body.get("marker", ""))
        if state["calls"] == 1:
            raise LlmTruncatedError("tronqué")
        return '{"a": 1}'

    gateway = build_stub_gateway(session, make_transport(handler), tmp_path)
    result, _call = await gateway.complete_resilient(
        session=session,
        plan=CallPlan(role="extractor", messages=_messages(), key="k1"),
        schema=A,
        replays=[CallPlan(role="extractor", messages=_messages(), key="k2")],
    )
    assert result.a == 1
    assert state["calls"] == 2


async def test_complete_resilient_repairs_an_unusable_response(
    session: AsyncSession, tmp_path: Path
) -> None:
    """Une réponse sans JSON exploitable est réparée comme une troncature.

    Mesuré (réduction de w009, 21/10) : l'`analyst` répond parfois en prose
    (« Oui, il s'agit de la même entité… ») au lieu du JSON — la réponse est
    servie mais inexploitable. Le remède est un **appel différent** (pensée
    coupée, demande resserrée), avec sa propre clé d'idempotence.
    """
    seen: list[str] = []

    def handler(model: str, body: dict) -> str:
        prompt = body["messages"][1]["content"]
        seen.append(prompt)
        if "nominal" in prompt:
            raise LlmResponseError("aucun JSON exploitable : aucun objet équilibré")
        return '{"a": 1}'

    gateway = build_stub_gateway(session, make_transport(handler), tmp_path)
    result, _call = await gateway.complete_resilient(
        session=session,
        plan=CallPlan(
            role="extractor",
            messages=[
                {"role": "system", "content": "s"},
                {"role": "user", "content": "nominal"},
            ],
            key="k-nominal",
        ),
        schema=A,
        replays=[
            CallPlan(
                role="extractor",
                messages=[
                    {"role": "system", "content": "s"},
                    {"role": "user", "content": "repli"},
                ],
                key="k-replay",
            )
        ],
    )
    assert result.a == 1, "le repli produit la réponse"
    assert seen[-1] == "repli", "la réponse inexploitable n'est pas rejouée à l'identique"


async def test_thinking_override_cuts_the_reasoning(
    session: AsyncSession, tmp_path: Path
) -> None:
    """Bascule de la pensée par appel : le remède d'une boucle de trace."""
    bodies: list[dict] = []

    def handler(model: str, body: dict) -> str:
        bodies.append(body)
        return '{"a": 1}'

    models = ModelsConfig(
        version=1,
        roles={"analyst": RoleConfig(model="m/a", thinking=True, reasoning_effort="mid")},
    )
    gateway = build_stub_gateway(session, make_transport(handler), tmp_path, models=models)
    await gateway.complete(
        session=session,
        role="analyst",
        messages=_messages(),
        schema=A,
        idempotency_key="k-thinking",
        thinking=False,
    )
    metadata = bodies[0].get("metadata", {})
    assert metadata.get("enable_thinking") == "false"
    assert "reasoning_effort" not in bodies[0], "pas d'effort sans trace"
