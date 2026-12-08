"""Enveloppe du SDK LiteLLM (M5) : params d'appel, thinking natif, journalisation.

Frontière SDK (plan §5.5, garde-fous) : chaque appel porte son provider, son
`api_base`, sa clé et ses en-têtes ; le SDK est emis avec `num_retries=0` (les
retries sont applicatifs, D-M25 revise) ; le coût vient de
`litellm.completion_cost` (0 hors carte, D-M22) ; les tentatives échouées sont
journalisées par les callbacks (§5.2) ou, en chemin stub, par le client lui-même
(invariant 9).
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
import logging
from pathlib import Path
from typing import Any

import litellm
import pytest
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from factory.db.orm import LlmBackend, LlmCall
from factory.llm import secrets as sec
from factory.llm.budget import Budget, BudgetExceeded
from factory.llm.client import (
    AttemptJournal,
    CallContext,
    DebugCapture,
    JsonSchemaUnsupported,
    LlmGateway,
    LlmResponseError,
    LlmTruncatedError,
    ReasoningMandatory,
    Usage,
    _request_temperature,
    _sdk_failure_callback,
    _wire_model,
    debug_fields,
    parse_completion,
    sdk_cost,
    thinking_params,
)
from factory.llm.roles import ModelsConfig, RoleConfig
from tests.helpers import build_stub_gateway, make_transport, never_called

MASTER = "master-secret-test-1234567890abcd"


class A(BaseModel):
    a: int


class _FakeResponse:
    """Réponse SDK factice : `model_dump(mode="json")` expose le corps chat."""

    def __init__(self, data: dict[str, Any]) -> None:
        self._data = data

    def model_dump(self, mode: str = "json") -> dict[str, Any]:
        del mode
        return self._data


def _chat(content: str = '{"a": 1}') -> dict[str, Any]:
    return {
        "choices": [
            {"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": content}}
        ],
        "usage": {"prompt_tokens": 10, "completion_tokens": 5},
    }


def _messages() -> list[dict[str, str]]:
    return [{"role": "user", "content": "x"}]


@pytest.fixture(autouse=True)
def _master_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sec, "_from_env", lambda: MASTER)


# --- params d'appel (frontière SDK) ------------------------------------------


async def test_sdk_params_carry_provider_base_key_and_headers(
    session: AsyncSession, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """D-M5 : chaque appel porte son provider, son `api_base`, sa clé, ses en-têtes."""
    seen: list[dict[str, Any]] = []

    async def fake_acompletion(**kwargs: Any) -> _FakeResponse:
        seen.append(kwargs)
        return _FakeResponse(_chat())

    monkeypatch.setattr("factory.llm.client.litellm.acompletion", fake_acompletion)
    row = LlmBackend(
        id="bk_0123456789ab",
        name="or",
        provider="openrouter",
        base_url="https://openrouter.ai/api/v1",
        protocol="openai_chat",
        **_sealed_key("sk-live-abcdefgh1234"),
    )
    session.add(row)
    await session.flush()
    models = ModelsConfig(
        version=1,
        roles={"extractor": RoleConfig(model="m/e", backend_id="bk_0123456789ab")},
    )
    gateway = build_stub_gateway(session, never_called(), str(tmp_path), models=models)
    # Chemin réel : le stub n'est pas branché, c'est `litellm.acompletion` qui l'est.
    gateway._transport = None
    await gateway.complete(
        session=session, role="extractor", messages=_messages(), schema=A, idempotency_key="k1"
    )
    assert len(seen) == 1
    params = seen[0]
    assert params["model"] == "openai/m/e", "routage OpenAI-compatible forcé (`_wire_model`)"
    assert params["api_base"] == "https://openrouter.ai/api/v1"
    assert params["api_key"] == "sk-live-abcdefgh1234"
    assert MASTER not in str(params), (
        "la clé maîtresse (FACTORY_SECRET_KEY) ne sert qu'au chiffrement : "
        "les appels portent la clé API du backend, jamais la clé maîtresse"
    )
    assert params["num_retries"] == 0, "retries SDK desactives : la passerelle porte l'unique couche"
    assert params["temperature"] == 0.0
    assert params["tools"], "output_mode tool_call par défaut"
    assert "response_format" not in params


def _sealed_key(api_key: str) -> dict[str, Any]:
    token, cipher = sec.encrypt(api_key)
    return {"api_key_enc": token, "key_hint": sec.hint(api_key), "key_cipher_id": cipher}


async def test_role_temperature_applies_when_call_omits_it(
    session: AsyncSession, tmp_path: Path
) -> None:
    """F-9/T11 : la température du rôle s'applique ; un override d'appel prime."""
    seen: list[dict[str, Any]] = []

    def handler(model: str, body: dict[str, Any]) -> str:
        del model
        seen.append(body)
        return '{"a": 1}'

    models = ModelsConfig(
        version=1,
        roles={
            "translator": RoleConfig(model="m/t", temperature=0.2),
            "judge": RoleConfig(model="m/j"),
        },
    )
    gateway = build_stub_gateway(
        session, make_transport(handler), str(tmp_path), models=models
    )
    await gateway.complete(
        session=session, role="translator", messages=_messages(), schema=A, idempotency_key="k1"
    )
    await gateway.complete(
        session=session, role="judge", messages=_messages(), schema=A, idempotency_key="k2"
    )
    await gateway.complete(
        session=session,
        role="translator",
        messages=_messages(),
        schema=A,
        idempotency_key="k3",
        temperature=1.0,
    )

    assert seen[0]["temperature"] == 0.2, "température du rôle traducteur"
    assert seen[1]["temperature"] == 0.0, "rôle sans réglage : comportement historique"
    assert seen[2]["temperature"] == 1.0, "override d'appel prioritaire"


async def test_sdk_model_keeps_unknown_provider_ids_verbatim(
    session: AsyncSession, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Un id hors provider SDK part via la voie OpenAI-compatible, **tel quel**.

    Sans le préfixe `openai/`, le SDK déduit le provider du nom et lève
    « LLM Provider NOT provided » avant d'appeler (`xiaomi/mimo-v2.6-flash`) ;
    le préfixe est retiré par le SDK : l'id reste intact côté endpoint.
    """
    seen: list[dict[str, Any]] = []

    async def fake_acompletion(**kwargs: Any) -> _FakeResponse:
        seen.append(kwargs)
        return _FakeResponse(_chat())

    monkeypatch.setattr("factory.llm.client.litellm.acompletion", fake_acompletion)
    models = ModelsConfig(
        version=1,
        roles={"extractor": RoleConfig(model="xiaomi/mimo-v2.6-flash")},
    )
    gateway = build_stub_gateway(session, never_called(), str(tmp_path), models=models)
    gateway._transport = None
    await gateway.complete(
        session=session, role="extractor", messages=_messages(), schema=A, idempotency_key="k1"
    )
    assert seen[0]["model"] == "openai/xiaomi/mimo-v2.6-flash"


def _add_backend(session: AsyncSession, backend_id: str, base_url: str) -> None:
    session.add(
        LlmBackend(
            id=backend_id,
            name=backend_id,
            provider="openrouter" if "openrouter.ai" in base_url else "custom",
            base_url=base_url,
            protocol="openai_chat",
            **_sealed_key("sk-live-abcdefgh1234"),
        )
    )


async def _capture_params_with_backend(
    session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    base_url: str,
    data_collection: str | None = None,
    zdr: bool = True,
) -> dict[str, Any]:
    seen: list[dict[str, Any]] = []

    async def fake_acompletion(**kwargs: Any) -> _FakeResponse:
        seen.append(kwargs)
        return _FakeResponse(_chat())

    monkeypatch.setattr("factory.llm.client.litellm.acompletion", fake_acompletion)
    _add_backend(session, "bk_dc01234567", base_url)
    await session.flush()
    models = ModelsConfig(
        version=1,
        roles={"extractor": RoleConfig(model="m/e", backend_id="bk_dc01234567")},
    )
    gateway = build_stub_gateway(
        session,
        never_called(),
        str(tmp_path),
        models=models,
        data_collection=data_collection,  # type: ignore[arg-type]
        zdr=zdr,
    )
    gateway._transport = None
    await gateway.complete(
        session=session, role="extractor", messages=_messages(), schema=A, idempotency_key="k1"
    )
    return seen[0]


async def test_openrouter_defaults_send_deny_and_zdr(
    session: AsyncSession, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Defauts operateur : `deny` + ZDR partent dans un seul bloc `provider`."""
    params = await _capture_params_with_backend(
        session,
        monkeypatch,
        tmp_path,
        base_url="https://openrouter.ai/api/v1",
        data_collection="deny",
        zdr=True,
    )
    assert params["extra_body"]["provider"] == {"data_collection": "deny", "zdr": True}


async def test_both_settings_disabled_send_no_provider_block(
    session: AsyncSession, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Les deux reglages desactives laissent la requete inchangee."""
    params = await _capture_params_with_backend(
        session,
        monkeypatch,
        tmp_path,
        base_url="https://openrouter.ai/api/v1",
        data_collection=None,
        zdr=False,
    )
    assert "extra_body" not in params


async def test_zdr_alone_sends_provider_block(
    session: AsyncSession, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """ZDR seul (collecte non reglee) envoie uniquement `provider.zdr`."""
    params = await _capture_params_with_backend(
        session,
        monkeypatch,
        tmp_path,
        base_url="https://openrouter.ai/api/v1",
        data_collection=None,
        zdr=True,
    )
    assert params["extra_body"]["provider"] == {"zdr": True}


async def test_data_collection_deny_sends_provider_block_for_openrouter(
    session: AsyncSession, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    params = await _capture_params_with_backend(
        session,
        monkeypatch,
        tmp_path,
        base_url="https://openrouter.ai/api/v1",
        data_collection="deny",
        zdr=False,
    )
    assert params["extra_body"]["provider"] == {"data_collection": "deny"}


async def test_data_collection_never_sent_to_non_openrouter(
    session: AsyncSession, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    params = await _capture_params_with_backend(
        session,
        monkeypatch,
        tmp_path,
        base_url="https://llm.example.com/v1",
        data_collection="allow",
        zdr=True,
    )
    assert "provider" not in params.get("extra_body", {})


async def test_data_collection_never_sent_to_a_lookalike_host(
    session: AsyncSession, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """`openrouter.ai.evil.example` n'est pas OpenRouter (test d'hote exact)."""
    params = await _capture_params_with_backend(
        session,
        monkeypatch,
        tmp_path,
        base_url="https://openrouter.ai.evil.example/v1",
        data_collection="deny",
        zdr=True,
    )
    assert "provider" not in params.get("extra_body", {})


def test_wire_model_resolves_in_the_pinned_sdk() -> None:
    """Contrat avec le SDK épinglé : le préfixe route vers la voie
    OpenAI-compatible et l'identifiant sort tel quel (segment initial compris)."""
    from litellm import get_llm_provider

    model, provider, _, _ = get_llm_provider(
        _wire_model("xiaomi/mimo-v2.6-flash"), api_base="http://localhost:8000/v1"
    )
    assert provider == "openai"
    assert model == "xiaomi/mimo-v2.6-flash"
    model, provider, _, _ = get_llm_provider(_wire_model("openai/gpt-4o"))
    assert (model, provider) == ("openai/gpt-4o", "openai")


def test_responses_mcp_handler_imports_with_the_pinned_dependency() -> None:
    """Le chemin Responses importe son gestionnaire MCP des l'import (mcp pin)."""
    from litellm.responses.mcp.litellm_proxy_mcp_handler import LiteLLM_Proxy_MCP_Handler

    assert LiteLLM_Proxy_MCP_Handler is not None


async def test_connection_for_fails_loud_on_unreadable_key(
    session: AsyncSession, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Clé maîtresse absente/rotée : `SecretError` explicite, jamais `api_key=""`."""
    row = LlmBackend(
        id="bk_0345678901ab",
        name="or3",
        provider="openrouter",
        base_url="https://openrouter.ai/api/v1",
        protocol="openai_chat",
        **_sealed_key("sk-live-abcdefgh1234"),
    )
    session.add(row)
    await session.flush()
    monkeypatch.setattr(sec, "_from_env", lambda: "another-master-secret-0987654321")
    models = ModelsConfig(
        version=1,
        roles={"extractor": RoleConfig(model="m/e", backend_id="bk_0345678901ab")},
    )
    gateway = build_stub_gateway(session, never_called(), str(tmp_path), models=models)
    with pytest.raises(sec.SecretError, match="backend"):
        await gateway.connection_for(session, models.get("extractor"))


def test_backend_protocol_decides_responses_routing() -> None:
    """Le `protocol` stocké prime sur l'heuristique provider/base_url."""
    from factory.llm.client import BackendConn, _uses_responses_api

    assert _uses_responses_api(
        BackendConn(protocol="openai_responses", base_url="https://api.example.com/v1")
    )
    assert not _uses_responses_api(
        BackendConn(protocol="openai_chat", base_url="https://api.example.com/v1/responses")
    )
    # Chemin historique sans protocole déclaré : heuristique provider/base_url.
    assert _uses_responses_api(BackendConn(provider="openai_responses", base_url="https://x/v1"))
    assert _uses_responses_api(BackendConn(base_url="https://x/v1/responses"))
    assert not _uses_responses_api(BackendConn(base_url="https://x/v1"))


async def test_sdk_num_retries_is_always_zero(
    session: AsyncSession, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    seen: list[dict[str, Any]] = []

    async def fake_acompletion(**kwargs: Any) -> _FakeResponse:
        seen.append(kwargs)
        return _FakeResponse(_chat())

    monkeypatch.setattr("factory.llm.client.litellm.acompletion", fake_acompletion)
    gateway = build_stub_gateway(session, never_called(), str(tmp_path))
    gateway._transport = None
    await gateway.complete(
        session=session,
        role="extractor",
        messages=_messages(),
        schema=A,
        idempotency_key="k1",
        max_attempts=3,
    )
    assert seen[0]["num_retries"] == 0, "le SDK ne rejoue jamais (D-M25 revise)"


# --- leviers de thinking natifs (D-M21, annexe 1c) ---------------------------


def test_thinking_params_are_native_sdk_levers() -> None:
    assert thinking_params(RoleConfig(model="m")) == {}
    assert thinking_params(RoleConfig(model="m", thinking=True)) == {}
    assert thinking_params(RoleConfig(model="m", thinking=False)) == {
        "thinking": {"type": "disabled"}
    }
    assert thinking_params(RoleConfig(model="m", thinking=True, reasoning_effort="high")) == {
        "reasoning_effort": "high"
    }
    assert thinking_params(RoleConfig(model="m", reasoning_budget=8192)) == {
        "thinking": {"type": "enabled", "budget_tokens": 8192}
    }


async def test_thinking_levers_reach_the_sdk(
    session: AsyncSession, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    seen: list[dict[str, Any]] = []

    async def fake_acompletion(**kwargs: Any) -> _FakeResponse:
        seen.append(kwargs)
        return _FakeResponse(_chat())

    monkeypatch.setattr("factory.llm.client.litellm.acompletion", fake_acompletion)
    models = ModelsConfig(
        version=1,
        roles={"extractor": RoleConfig(model="m/e", thinking=False)},
    )
    gateway = build_stub_gateway(session, never_called(), str(tmp_path), models=models)
    gateway._transport = None
    await gateway.complete(
        session=session, role="extractor", messages=_messages(), schema=A, idempotency_key="k1"
    )
    # Le levier part **tel quel** dans le corps (`extra_body`) : le provider
    # openai refuse `thinking` comme paramètre SDK (UnsupportedParamsError).
    assert seen[0]["extra_body"]["thinking"] == {"type": "disabled"}
    assert "thinking" not in seen[0], "levier porté par extra_body, pas comme paramètre"
    assert seen[0]["_skip_mcp_handler"] is True, "pont MCP du SDK désactivé (dépendance absente)"
    assert "reasoning" not in seen[0] and "enable_thinking" not in str(seen[0]), (
        "plus de dialecte maison (D-M21) — sauf mapping transport OpenRouter (test dédié)"
    )


async def test_openrouter_kill_switch_maps_to_native_reasoning_lever(
    session: AsyncSession, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Kill-switch OpenRouter (sonde 01/11/2026) : `thinking: disabled` y est
    ignoré (la pensée tourne, raisonnement facturé) — le transport mappe le
    kill-switch SDK vers le levier natif `reasoning: {"enabled": false}`
    (0 token de raisonnement, mesuré). Mapping **par provider** : aucun autre
    backend ne reçoit le champ `reasoning` (D-M21)."""
    seen: list[dict[str, Any]] = []

    async def fake_acompletion(**kwargs: Any) -> _FakeResponse:
        seen.append(kwargs)
        return _FakeResponse(_chat())

    monkeypatch.setattr("factory.llm.client.litellm.acompletion", fake_acompletion)
    models = ModelsConfig(
        version=1,
        roles={"extractor": RoleConfig(model="m/e", thinking=False)},
    )
    gateway = build_stub_gateway(session, never_called(), str(tmp_path), models=models)
    gateway._transport = None
    gateway._default_conn = dataclasses.replace(
        gateway._default_conn, base_url="https://openrouter.ai/api/v1"
    )
    await gateway.complete(
        session=session, role="extractor", messages=_messages(), schema=A, idempotency_key="k-or"
    )
    assert seen[0]["extra_body"]["thinking"] == {"type": "disabled"}, (
        "le kill-switch SDK part toujours tel quel"
    )
    assert seen[0]["extra_body"]["reasoning"] == {"enabled": False}, (
        "levier natif OpenRouter : seule façon mesurée de couper la pensée"
    )


def test_auth_report_names_the_credentials_sent() -> None:
    """Un refus d'auth dit **ce qui part** : empreinte seule, jamais la clé (D-M11)."""
    from factory.llm.client import BackendConn, _auth_report

    report = _auth_report(BackendConn(name="xiaomi", api_key="sk-live-abcdefgh1234"))
    assert "empreinte" in report
    assert "sk-live" not in report, "la clé ne fuit jamais dans un message"
    assert "xiaomi" in report
    assert "aucune clé API" in _auth_report(BackendConn(name="sans-cle"))
    override = _auth_report(
        BackendConn(name="x", api_key="sk-1", extra_headers={"Authorization": ""})
    )
    assert "remplace la clé API" in override, (
        "un en-tête Authorization personnalisé écrase la clé : le signaler"
    )


async def test_auth_failure_surfaces_the_credentials_report(
    session: AsyncSession, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Un 401 côté endpoint devient un message qui dit ce qui a été envoyé."""

    async def fail(**kwargs: Any) -> _FakeResponse:
        del kwargs
        raise litellm.AuthenticationError(
            message="Missing Authentication header", llm_provider="openai", model="m/e"
        )

    monkeypatch.setattr("factory.llm.client.litellm.acompletion", fail)
    row = LlmBackend(
        id="bk_0223456789ab",
        name="xiaomi",
        provider="custom",
        base_url="https://llm.example.com/v1",
        protocol="openai_chat",
        **_sealed_key("sk-live-abcdefgh1234"),
    )
    session.add(row)
    await session.flush()
    models = ModelsConfig(
        version=1,
        roles={
            "extractor": RoleConfig(model="xiaomi/mimo-v2.6-flash", backend_id="bk_0223456789ab")
        },
    )
    gateway = build_stub_gateway(session, never_called(), str(tmp_path), models=models)
    gateway._transport = None
    with pytest.raises(LlmResponseError, match="empreinte") as excinfo:
        await gateway.complete(
            session=session, role="extractor", messages=_messages(), schema=A, idempotency_key="k1"
        )
    message = str(excinfo.value)
    assert "xiaomi" in message
    assert "sk-live" not in message, "la clé ne fuit jamais dans un message"


# --- coût SDK (D-M22) --------------------------------------------------------


def test_provider_reported_cost_wins_over_the_catalog() -> None:
    """Le coût explicite du provider prime sur la carte du SDK."""
    data = _chat()
    data["usage"] = {"prompt_tokens": 10, "completion_tokens": 5, "cost": 0.0042}
    assert sdk_cost("openai/x", _FakeResponse(data)) == 0.0042


def test_provider_reported_cost_from_hidden_params() -> None:
    """OpenRouter range le coût facturé dans les paramètres cachés du SDK."""

    class _HiddenResponse:
        _hidden_params = {
            "additional_headers": {"llm_provider-x-litellm-response-cost": 0.0075}
        }

        def model_dump(self, mode: str = "json") -> dict[str, Any]:
            del mode
            return _chat()

    assert sdk_cost("openrouter/x", _HiddenResponse()) == 0.0075


def test_cost_fallback_uses_the_provider_model_id(monkeypatch: pytest.MonkeyPatch) -> None:
    """Le repli catalogue interroge l'id provider d'origine, jamais l'id forcé `openai/`."""
    seen: list[Any] = []

    def fake_completion_cost(*, completion_response: Any, model: str) -> float:
        del completion_response
        seen.append(model)
        return 0.5

    monkeypatch.setattr("factory.llm.client.litellm.completion_cost", fake_completion_cost)
    assert sdk_cost("xiaomi/mimo-v2.6-flash", _FakeResponse(_chat())) == 0.5
    assert seen == ["xiaomi/mimo-v2.6-flash"]


def test_unknown_cost_is_none_not_zero(monkeypatch: pytest.MonkeyPatch) -> None:
    """Hors carte et sans coût provider : coût inconnu (`None`), jamais 0 silencieux."""

    def fail(**kwargs: Any) -> float:
        del kwargs
        raise litellm.exceptions.ModelNotMappedError("not mapped")

    monkeypatch.setattr("factory.llm.client.litellm.completion_cost", fail)
    assert sdk_cost("local/unknown-model", _FakeResponse(_chat())) is None


async def test_unknown_cost_warns_once_per_run(
    session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Un coût inconnu est stocké à 0 mais signalé une fois (modèle nommé)."""

    def fail(**kwargs: Any) -> float:
        del kwargs
        raise litellm.exceptions.ModelNotMappedError("not mapped")

    async def fake_acompletion(**kwargs: Any) -> _FakeResponse:
        del kwargs
        return _FakeResponse(_chat())

    monkeypatch.setattr("factory.llm.client.litellm.completion_cost", fail)
    monkeypatch.setattr("factory.llm.client.litellm.acompletion", fake_acompletion)
    gateway = build_stub_gateway(session, never_called(), str(tmp_path), run_id="run-cost")
    gateway._transport = None
    with caplog.at_level(logging.WARNING, logger="factory.llm.budget"):
        _parsed, first = await gateway.complete(
            session=session, role="extractor", messages=_messages(), schema=A, idempotency_key="k1"
        )
        await gateway.complete(
            session=session, role="extractor", messages=_messages(), schema=A, idempotency_key="k2"
        )
    assert first.cost_usd == 0.0
    records = [record for record in caplog.records if record.name == "factory.llm.budget"]
    assert len(records) == 1
    assert "anthropic/claude-sonnet-4-5" in records[0].getMessage()


async def test_provider_reported_cost_is_logged_exactly(
    session: AsyncSession, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Le montant provider est journalise tel quel (aucun recalcul, pas de doublon)."""
    data = _chat()
    data["usage"] = {"prompt_tokens": 10, "completion_tokens": 5, "cost": 0.0042}

    async def fake_acompletion(**kwargs: Any) -> _FakeResponse:
        del kwargs
        return _FakeResponse(data)

    def fail(**kwargs: Any) -> float:
        del kwargs
        raise AssertionError("la carte du SDK ne doit pas etre consultee quand le provider chiffre")

    monkeypatch.setattr("factory.llm.client.litellm.acompletion", fake_acompletion)
    monkeypatch.setattr("factory.llm.client.litellm.completion_cost", fail)
    gateway = build_stub_gateway(session, never_called(), str(tmp_path))
    gateway._transport = None
    _parsed, call = await gateway.complete(
        session=session, role="extractor", messages=_messages(), schema=A, idempotency_key="k1"
    )
    assert call.cost_usd == 0.0042


# --- journalisation (invariant 9) --------------------------------------------


async def test_ok_and_error_rows_are_logged(session: AsyncSession, tmp_path) -> None:
    gateway = build_stub_gateway(session, make_transport(lambda m, b: '{"a": 1}'), tmp_path)
    _parsed, call = await gateway.complete(
        session=session, role="extractor", messages=_messages(), schema=A, idempotency_key="k1"
    )
    assert call.status == "ok" and call.model == "anthropic/claude-sonnet-4-5"
    assert call.cost_usd == 0.0, "coût 0 hors carte (stub sans tarif)"

    def boom(model: str, body: dict) -> str:
        raise LlmResponseError("panne")

    failing = build_stub_gateway(session, make_transport(boom), tmp_path)
    with pytest.raises(LlmResponseError):
        await failing.complete(
            session=session, role="extractor", messages=_messages(), schema=A, idempotency_key="k2"
        )
    await session.commit()
    rows = (await session.execute(select(LlmCall).order_by(LlmCall.id))).scalars().all()
    assert [row.status for row in rows] == ["ok", "error"]
    assert rows[1].payload_ref is None, "un échec n'est jamais un cache"


async def test_debug_payloads_are_off_by_default(session: AsyncSession, tmp_path) -> None:
    """Sans `llm_debug_payloads`, aucune colonne de debug n'est ecrite."""
    gateway = build_stub_gateway(session, make_transport(lambda m, b: '{"a": 1}'), tmp_path)
    _parsed, call = await gateway.complete(
        session=session, role="extractor", messages=_messages(), schema=A, idempotency_key="k1"
    )
    await session.commit()
    assert call.request_payload is None
    assert call.response_payload is None
    assert call.request_bytes is None
    assert call.response_bytes is None
    assert call.thinking is None


async def test_debug_payloads_capture_request_response_and_sizes(
    session: AsyncSession, tmp_path
) -> None:
    """Active : requete, reponse, tailles UTF-8 et leviers reellement utilises."""
    models = ModelsConfig(
        version=1,
        roles={"extractor": RoleConfig(model="m/e", reasoning_effort="high")},
    )
    gateway = build_stub_gateway(
        session,
        make_transport(lambda m, b: '{"a": 1}'),
        tmp_path,
        models=models,
        debug_payloads=True,
    )
    _parsed, call = await gateway.complete(
        session=session, role="extractor", messages=_messages(), schema=A, idempotency_key="k1"
    )
    await session.commit()
    request = call.request_payload
    assert isinstance(request, dict)
    assert request["model"] == "m/e"
    assert request["messages"] == _messages()
    assert request["temperature"] == 0.0
    assert request["tools"], "le corps effectivement envoye porte le transport structure"
    assert request["reasoning_effort"] == "high"
    assert call.thinking == {"reasoning_effort": "high"}
    assert call.response_payload == '{"a": 1}'
    assert call.model == "m/e"
    assert call.latency_ms >= 0
    assert call.cost_usd == 0.0
    expected_request = json.dumps(
        request, ensure_ascii=False, separators=(",", ":")
    ).encode("utf-8")
    assert call.request_bytes == len(expected_request)
    assert call.response_bytes == len(b'{"a": 1}')
    assert "api_key" not in json.dumps(request), "aucun secret dans le payload"


async def test_debug_payloads_capture_error_request_and_available_text(
    session: AsyncSession, tmp_path
) -> None:
    """Echec : la requete et le texte d'erreur disponible sont conserves."""
    def boom(model: str, body: dict) -> str:
        raise LlmResponseError("panne debug")

    gateway = build_stub_gateway(
        session, make_transport(boom), tmp_path, debug_payloads=True
    )
    with pytest.raises(LlmResponseError):
        await gateway.complete(
            session=session, role="extractor", messages=_messages(), schema=A, idempotency_key="k1"
        )
    await session.commit()
    row = (await session.execute(select(LlmCall))).scalars().one()
    assert row.status == "error"
    assert isinstance(row.request_payload, dict)
    assert row.request_payload["messages"] == _messages()
    assert row.response_payload == "panne debug"
    assert row.request_bytes == len(
        json.dumps(row.request_payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    )
    assert row.response_bytes == len(b"panne debug")


async def test_debug_payloads_capture_canceled_request(
    session: AsyncSession, tmp_path
) -> None:
    """Annulation : la requete est conservee, sans reponse inventee."""
    def cancel(model: str, body: dict) -> str:
        raise asyncio.CancelledError()

    gateway = build_stub_gateway(
        session, make_transport(cancel), tmp_path, debug_payloads=True
    )
    with pytest.raises(asyncio.CancelledError):
        await gateway.complete(
            session=session, role="extractor", messages=_messages(), schema=A, idempotency_key="k1"
        )
    await session.commit()
    row = (await session.execute(select(LlmCall))).scalars().one()
    assert row.status == "canceled"
    assert isinstance(row.request_payload, dict)
    assert row.request_payload["messages"] == _messages()
    assert row.response_payload is None
    assert row.response_bytes is None


async def test_debug_payloads_toggle_off_again_writes_nothing(
    session: AsyncSession, tmp_path
) -> None:
    """Desactiver le reglage (nouvelle passerelle) ne reecrit plus de payload."""
    enabled = build_stub_gateway(
        session, make_transport(lambda m, b: '{"a": 1}'), tmp_path, debug_payloads=True
    )
    await enabled.complete(
        session=session, role="extractor", messages=_messages(), schema=A, idempotency_key="k1"
    )
    disabled = build_stub_gateway(
        session, make_transport(lambda m, b: '{"a": 1}'), tmp_path, debug_payloads=False
    )
    _parsed, call = await disabled.complete(
        session=session, role="extractor", messages=_messages(), schema=A, idempotency_key="k2"
    )
    await session.commit()
    rows = (await session.execute(select(LlmCall).order_by(LlmCall.id))).scalars().all()
    assert rows[0].request_payload is not None, "la ligne activee garde sa capture"
    assert call.request_payload is None
    assert call.response_payload is None
    assert call.request_bytes is None
    assert call.response_bytes is None
    assert call.thinking is None


async def test_failure_callback_logs_sdk_attempts(session: AsyncSession, tmp_path) -> None:
    """§5.2 : chaque tentative SDK échouée (retries inclus) → une ligne `error`."""
    journal = AttemptJournal(
        session=session,
        run_id=None,
        role="extractor",
        model="m/e",
        prompt_version="v1",
        idempotency_key="k1",
        bible_version=2,
        backend_id=None,
    )
    _sdk_failure_callback(
        {
            "litellm_params": {"metadata": {"factory_attempt": journal.id}},
            "exception": LlmResponseError("tentative SDK avortée"),
        }
    )
    assert journal.logged_attempts == 1
    journal.log_failure(LlmResponseError("issue"), usage=Usage(), latency_ms=1, payload_ref=None)
    assert journal.logged_attempts == 1, "pas de double ligne quand le callback a journalisé"
    journal.close()
    await session.commit()
    rows = (await session.execute(select(LlmCall))).scalars().all()
    assert len(rows) == 1 and rows[0].status == "error" and rows[0].bible_version == 2


async def test_failure_callback_carries_debug_payload(
    session: AsyncSession, tmp_path
) -> None:
    """Echec SDK journalise par la callback : requete et texte conserves."""
    journal = AttemptJournal(
        session=session,
        run_id=None,
        role="extractor",
        model="m/e",
        prompt_version="v1",
        idempotency_key="k1",
        bible_version=None,
        backend_id=None,
    )
    capture = DebugCapture()
    capture.record_request({"model": "m/e", "messages": _messages()})
    journal.capture = capture
    _sdk_failure_callback(
        {
            "litellm_params": {"metadata": {"factory_attempt": journal.id}},
            "exception": LlmResponseError("SDK echec"),
        }
    )
    journal.log_failure(
        LlmResponseError("issue"),
        usage=Usage(),
        latency_ms=1,
        payload_ref=None,
        **debug_fields(capture),
    )
    journal.close()
    await session.commit()
    row = (await session.execute(select(LlmCall))).scalars().one()
    assert row.status == "error"
    assert row.request_payload == {"model": "m/e", "messages": _messages()}
    assert row.response_payload == "SDK echec"
    assert row.response_bytes == len(b"SDK echec")


async def test_call_context_journals_provenance_without_changing_the_call(
    session: AsyncSession, tmp_path
) -> None:
    """Provenance optionnelle : champs ecrits quand fournis, NULL sinon.

    Le contexte ne doit rien changer au resultat, aux tokens ni au cout : deux
    appels identiques (avec et sans provenance) restent un comportement stable.
    """
    gateway = build_stub_gateway(
        session, make_transport(lambda m, b: '{"a": 1}'), tmp_path
    )
    context = CallContext(
        job_id=7,
        chapter_id="w1.c0001",
        window_id="w1.c0001.w00001-00002",
        pass_index=1,
        judge_passes=3,
        batch_index=2,
        hard_window_reason="hard_window+scene_risk",
    )
    with_context, call = await gateway.complete(
        session=session,
        role="extractor",
        messages=_messages(),
        schema=A,
        idempotency_key="k-context",
        call_context=context,
    )
    without_context, plain = await gateway.complete(
        session=session,
        role="extractor",
        messages=_messages(),
        schema=A,
        idempotency_key="k-plain",
    )
    await session.commit()

    assert with_context == without_context == A(a=1)
    assert call.status == plain.status == "ok"
    assert call.input_tokens == plain.input_tokens
    assert call.output_tokens == plain.output_tokens
    assert call.cost_usd == plain.cost_usd
    assert call.idempotency_key == "k-context"
    assert plain.idempotency_key == "k-plain"

    rows = {
        row.idempotency_key: row
        for row in (await session.execute(select(LlmCall))).scalars().all()
    }
    logged = rows["k-context"]
    assert logged.job_id == 7
    assert logged.chapter_id == "w1.c0001"
    assert logged.window_id == "w1.c0001.w00001-00002"
    assert logged.pass_index == 1
    assert logged.judge_passes == 3
    assert logged.batch_index == 2
    assert logged.hard_window_reason == "hard_window+scene_risk"

    absent = rows["k-plain"]
    assert (
        absent.job_id,
        absent.chapter_id,
        absent.window_id,
        absent.pass_index,
        absent.judge_passes,
        absent.batch_index,
        absent.hard_window_reason,
    ) == (None,) * 7


async def test_attempt_journal_carries_call_context_on_error(
    session: AsyncSession, tmp_path
) -> None:
    """Une tentative echouee porte la provenance fournie, NULL sans contexte."""
    context = CallContext(
        job_id=11,
        chapter_id="w1.c0002",
        window_id="w1.c0002.w00001-00001",
        pass_index=0,
        judge_passes=3,
        batch_index=0,
        hard_window_reason="scene_risk",
    )
    journal = AttemptJournal(
        session=session,
        run_id=None,
        role="judge",
        model="m/j",
        prompt_version="v1",
        idempotency_key="k1",
        bible_version=None,
        backend_id=None,
        call_context=context,
    )
    journal.log_failure(
        LlmResponseError("echec"), usage=Usage(), latency_ms=1, payload_ref=None
    )
    journal.close()
    plain = AttemptJournal(
        session=session,
        run_id=None,
        role="judge",
        model="m/j",
        prompt_version="v1",
        idempotency_key="k2",
        bible_version=None,
        backend_id=None,
    )
    plain.log_failure(
        LlmResponseError("echec"), usage=Usage(), latency_ms=1, payload_ref=None
    )
    plain.close()
    await session.commit()

    rows = {
        row.idempotency_key: row
        for row in (await session.execute(select(LlmCall))).scalars().all()
    }
    logged = rows["k1"]
    assert logged.job_id == 11
    assert logged.chapter_id == "w1.c0002"
    assert logged.window_id == "w1.c0002.w00001-00001"
    assert logged.pass_index == 0
    assert logged.judge_passes == 3
    assert logged.batch_index == 0
    assert logged.hard_window_reason == "scene_risk"

    absent = rows["k2"]
    assert (
        absent.job_id,
        absent.chapter_id,
        absent.window_id,
        absent.pass_index,
        absent.judge_passes,
        absent.batch_index,
        absent.hard_window_reason,
    ) == (None,) * 7


async def test_idempotent_replay_skips_the_backend(session: AsyncSession, tmp_path) -> None:
    calls = {"n": 0}

    def handler(model: str, body: dict) -> str:
        calls["n"] += 1
        return '{"a": 1}'

    gateway = build_stub_gateway(session, make_transport(handler), tmp_path)
    first, call = await gateway.complete(
        session=session, role="extractor", messages=_messages(), schema=A, idempotency_key="k1"
    )
    second, replayed = await gateway.complete(
        session=session, role="extractor", messages=_messages(), schema=A, idempotency_key="k1"
    )
    assert first.a == second.a == 1
    assert calls["n"] == 1, "rejeu : repris du journal, le backend n'est pas rappelé"
    assert replayed.id == call.id


async def test_error_row_with_payload_is_not_a_cache(session: AsyncSession, tmp_path) -> None:
    """Une ligne demotee (status error) garde son artefact mais n'est pas un cache."""
    session.add(
        LlmCall(
            role="extractor",
            model="m/e",
            status="error",
            payload_ref="deadbeef",
            idempotency_key="k1",
        )
    )
    await session.flush()
    calls = {"n": 0}

    def handler(model: str, body: dict) -> str:
        calls["n"] += 1
        return '{"a": 1}'

    gateway = build_stub_gateway(session, make_transport(handler), tmp_path)
    parsed, call = await gateway.complete(
        session=session, role="extractor", messages=_messages(), schema=A, idempotency_key="k1"
    )
    assert parsed.a == 1
    assert calls["n"] == 1, "une ligne error n'est jamais rejouee comme cache"
    assert call.status == "ok"


async def test_budget_blocks_further_calls(session: AsyncSession, tmp_path) -> None:
    session.add(
        LlmCall(
            role="extractor",
            model="m/e",
            cost_usd=10.0,
            idempotency_key="prior",
            status="ok",
        )
    )
    await session.flush()
    gateway = build_stub_gateway(
        session, make_transport(lambda m, b: '{"a": 1}'), tmp_path, budget_usd=5.0
    )
    with pytest.raises(BudgetExceeded):
        await gateway.complete(
            session=session, role="extractor", messages=_messages(), schema=A, idempotency_key="k1"
        )


# --- parseur de réponse (frontière SDK) --------------------------------------


def test_parse_completion_refuses_truncated_structured_output() -> None:
    data = {
        "choices": [
            {"finish_reason": "length", "message": {"role": "assistant", "content": '{"a": 1'}}
        ],
        "usage": {"prompt_tokens": 10, "completion_tokens": 8192},
    }
    with pytest.raises(LlmTruncatedError) as excinfo:
        parse_completion(data, structured=True, latency_ms=5, cost=0.0)
    assert excinfo.value.usage is not None and excinfo.value.usage.output_tokens == 8192
    assert excinfo.value.raw == '{"a": 1'


def test_parse_completion_accepts_truncated_text() -> None:
    data = {
        "choices": [
            {"finish_reason": "length", "message": {"role": "assistant", "content": "début"}}
        ],
        "usage": {"prompt_tokens": 10, "completion_tokens": 8192},
    }
    content, usage, _latency, cost = parse_completion(data, structured=False, latency_ms=5, cost=0.0)
    assert content == "début" and usage.output_tokens == 8192 and cost == 0.0


@pytest.mark.parametrize("bad", [{}, {"choices": []}, {"choices": [{}]}])
def test_parse_completion_normalizes_broken_bodies(bad: dict) -> None:
    with pytest.raises(LlmResponseError):
        parse_completion(bad, structured=False, latency_ms=1, cost=0.0)


def test_parse_completion_tolerates_null_usage() -> None:
    data = {
        "choices": [{"message": {"role": "assistant", "content": "ok"}}],
        "usage": {
            "prompt_tokens": None,
            "completion_tokens": None,
            "prompt_tokens_details": {"cached_tokens": None},
            "completion_tokens_details": {"reasoning_tokens": None},
        },
    }
    _content, usage, _latency, _cost = parse_completion(
        data, structured=False, latency_ms=1, cost=0.0
    )
    assert (usage.input_tokens, usage.output_tokens, usage.cached_tokens, usage.reasoning_tokens) == (
        0,
        0,
        0,
        0,
    )


# --- erreurs typées et replis de livraison -----------------------------------


def test_sdk_error_classification(tmp_path: Path) -> None:
    gateway = LlmGateway(
        models=ModelsConfig(version=1, roles={}),
        artifacts=build_stub_gateway(None, never_called(), str(tmp_path)).artifacts,
        budget=Budget(limit_usd=1.0, run_id=None),
        base_url="http://stub",
        transport=never_called(),
    )
    assert isinstance(
        gateway._sdk_error(
            ValueError("response_format: json_schema is not supported"), latency_ms=1
        ),
        JsonSchemaUnsupported,
    )
    assert isinstance(
        gateway._sdk_error(ValueError("Reasoning is mandatory"), latency_ms=1),
        ReasoningMandatory,
    )
    raw = gateway._sdk_error(RuntimeError("APIConnectionError: boom"), latency_ms=1)
    assert raw is not None and not isinstance(raw, LlmResponseError)
    assert isinstance(gateway._sdk_error(ValueError("autre"), latency_ms=1), LlmResponseError)


async def test_mandatory_reasoning_relaxes_the_kill_switch(
    session: AsyncSession, tmp_path
) -> None:
    """Un backend qui exige la pensée voit la requête relâchée, jamais échouée."""
    bodies: list[dict] = []

    def handler(model: str, body: dict) -> str:
        bodies.append(body)
        if body.get("thinking") == {"type": "disabled"}:
            raise ReasoningMandatory("Reasoning is mandatory for this endpoint")
        return '{"a": 1}'

    models = ModelsConfig(
        version=1, roles={"extractor": RoleConfig(model="m/e", thinking=False)}
    )
    gateway = build_stub_gateway(session, make_transport(handler), tmp_path, models=models)
    parsed, call = await gateway.complete(
        session=session, role="extractor", messages=_messages(), schema=A, idempotency_key="k1"
    )
    assert parsed.a == 1
    assert len(bodies) == 2
    assert "thinking" not in bodies[1], "le kill-switch est levé"
    assert call.status == "ok"


# --- parité avant/après (§5.5, garde-fou 4) ----------------------------------


async def test_sdk_params_match_the_httpx_request_corpus(
    session: AsyncSession, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Corpus de comparaison : les params SDK reproduisent la requête `httpx`
    historique (messages, température, plafond, transport structuré) — seule
    différence assumée : le dialecte de thinking maison est remplacé par les
    leviers natifs (annexe 1c, D-M21)."""
    seen: list[dict[str, Any]] = []

    async def fake_acompletion(**kwargs: Any) -> _FakeResponse:
        seen.append(kwargs)
        return _FakeResponse(_chat())

    monkeypatch.setattr("factory.llm.client.litellm.acompletion", fake_acompletion)
    models = ModelsConfig(
        version=1,
        roles={
            "extractor": RoleConfig(model="m/e", max_token=4096, thinking=True),
            "judge": RoleConfig(model="m/j", output_mode="json_schema", thinking=False),
        },
    )
    gateway = build_stub_gateway(session, never_called(), str(tmp_path), models=models)
    gateway._transport = None
    await gateway.complete(
        session=session,
        role="extractor",
        messages=_messages(),
        schema=A,
        idempotency_key="k1",
        temperature=0.2,
    )
    await gateway.complete(
        session=session, role="judge", messages=_messages(), schema=A, idempotency_key="k2"
    )
    extractor, judge = seen
    # Corps historique du client `httpx` (chat completions) — à l'identique.
    assert extractor["messages"] == _messages()
    assert extractor["temperature"] == 0.2
    assert extractor["max_tokens"] == 4096
    assert extractor["tools"][0]["function"]["name"] == "extractor_output"
    assert extractor["tool_choice"] == {
        "type": "function",
        "function": {"name": "extractor_output"},
    }
    assert judge["response_format"]["type"] == "json_schema"
    assert "tools" not in judge
    assert "max_tokens" not in judge, "sans plafond, le champ n'est pas envoyé"
    # Seule différence assumée : les leviers natifs remplacent le dialecte maison
    # (`metadata.enable_thinking`, objet `reasoning`) — `metadata` ne porte plus
    # que le jeton de journalisation des tentatives.
    assert extractor["metadata"].keys() == {"factory_attempt"}
    assert "reasoning" not in extractor and "enable_thinking" not in str(extractor)
    assert extractor.get("thinking") in (None, {"type": "enabled"})


# --- repli nommé (complete_resilient) ----------------------------------------


async def test_complete_resilient_replays_with_distinct_keys(
    session: AsyncSession, tmp_path
) -> None:
    from factory.llm.client import CallPlan

    bodies: list[dict] = []

    def handler(model: str, body: dict) -> str:
        bodies.append(body)
        if len(bodies) == 1:
            raise LlmTruncatedError("réponse structurée tronquée")
        return '{"a": 2}'

    gateway = build_stub_gateway(session, make_transport(handler), tmp_path)
    plan = CallPlan(
        role="judge",
        messages=_messages(),
        key="plan-a",
        thinking=None,
    )
    replay = CallPlan(
        role="judge",
        messages=_messages(),
        key="plan-b",
        thinking=False,
    )
    parsed, call = await gateway.complete_resilient(
        session=session,
        plan=plan,
        schema=A,
        replays=(replay,),
    )
    assert parsed.a == 2
    assert call.idempotency_key not in {"plan-a", "plan-b"}, (
        "le repli a sa propre clé, dérivée du plan et de la mention de rejet (invariant 6)"
    )
    assert len(bodies) == 2


async def test_complete_resilient_replay_carries_rejection_detail(
    session: AsyncSession, tmp_path
) -> None:
    """Le repli porte le **détail du rejet réel** (champ fautif, valeur refusée).

    Une correction générique (« JSON absent ou mal formé ») ne décrit pas un
    rejet de schéma : le JSON est bien formé, c'est une valeur d'énumération
    qui est refusée, et le modèle reproduit sa réponse. La mention ciblée du
    rejet est la seule parade hors édition de prompt. La clé reste celle du
    plan fourni (les clés sont calculées sur les IDs et versions, jamais sur du
    texte brut), et le plan partagé n'est jamais muté.
    """
    from factory.llm.client import CallPlan

    bodies: list[dict] = []

    def handler(model: str, body: dict) -> str:
        bodies.append(body)
        if len(bodies) == 1:
            raise LlmResponseError(
                "schéma non conforme : register.dominant : input_value='surnaturel'"
            )
        return '{"a": 2}'

    gateway = build_stub_gateway(session, make_transport(handler), tmp_path)
    plan = CallPlan(role="judge", messages=_messages(), key="plan-a", thinking=None)
    replay = CallPlan(role="judge", messages=_messages(), key="plan-b", thinking=False)
    parsed, call = await gateway.complete_resilient(
        session=session,
        plan=plan,
        schema=A,
        replays=(replay,),
    )
    assert parsed.a == 2
    assert call.idempotency_key != "plan-b", "la clé reflète la mention de rejet ajoutée"
    assert len(call.idempotency_key) == 64, "digest, jamais de texte brut"
    first, second = bodies[0]["messages"], bodies[1]["messages"]
    assert first[-1]["content"] == "x", "l'appel nominal part à l'identique"
    assert second[-1]["content"].startswith("x"), "le message du plan est conservé"
    assert "register.dominant" in second[-1]["content"]
    assert "surnaturel" in second[-1]["content"]
    assert plan.messages[-1]["content"] == "x", "jamais de mutation du plan partagé"


def test_request_temperature_gpt_reasoning_family() -> None:
    """D-J1 (30/10, fournisseur réel) : la famille GPT-5+ raisonnante
    n'accepte `temperature` qu'à 1 — ailleurs, la demande part telle quelle."""
    assert _request_temperature("openai/gpt-6.1-sol", 0.0, None) == 1.0
    assert _request_temperature("openai/gpt-6.1-sol", 0.0, {}) == 1.0
    assert _request_temperature("openai/gpt-6.1-sol", 1.0, None) == 1.0
    assert (
        _request_temperature("openai/gpt-6.1-sol", 0.0, {"thinking": {"type": "disabled"}})
        == 0.0
    ), "kill-switch : raisonnement coupé, contrainte levée"
    assert (
        _request_temperature("openai/gpt-6.1-sol", 0.0, {"reasoning_effort": "none"})
        == 0.0
    ), "effort none explicite : raisonnement résolu à none, contrainte levée"
    assert (
        _request_temperature("xiaomi/mimo-v2.6-pro", 0.0, {"reasoning_effort": "high"}) == 0.0
    ), "hors famille GPT-5+ : la température demandée part à l'identique"
