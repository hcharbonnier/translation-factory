"""Aides de test : construction d'une passerelle LLM stub (sans réseau)."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from factory.llm.artifacts import ArtifactStore
from factory.llm.batch import BatchClient, BatchTransport
from factory.llm.budget import Budget
from factory.llm.gateway import LlmGateway, Transport, Usage
from factory.llm.roles import ModelPrice, ModelsConfig, RoleConfig

# Tarif stub uniforme : rend le coût calculable sans avertissement dans les tests.
_STUB_PRICE = ModelPrice(input_per_mtok=1.0, output_per_mtok=2.0)


def default_models() -> ModelsConfig:
    roles = {
        "extractor": RoleConfig(model="anthropic/claude-sonnet-4-5", fallback="openai/gpt-5"),
        "analyst": RoleConfig(model="anthropic/claude-sonnet-4-5", fallback="openai/gpt-5"),
        "translator": RoleConfig(model="anthropic/claude-opus-4-1", fallback="openai/gpt-5"),
        "judge": RoleConfig(model="openai/gpt-5", fallback="anthropic/claude-sonnet-4-5"),
        "council": RoleConfig(model="anthropic/claude-opus-4-1", fallback="openai/gpt-5"),
        "chapter_rule_generator": RoleConfig(model="anthropic/claude-sonnet-4-5"),
        # Relecture de la nomenclature (pré-passe) : rôle distinct du `judge`.
        "reviewer": RoleConfig(model="anthropic/claude-opus-4-1", fallback="openai/gpt-5"),
        # Seconde chance (segments flaggés) : modèle tiers, famille distincte du
        # traducteur (`claude`) et du juge (`gpt`) — contraintes de `load_models`.
        # Gate fermé par défaut (`Settings.second_chance`) : inerte en test sauf
        # expérience explicite.
        "second_chance_translator": RoleConfig(model="unsloth/qwen3.8-27b"),
    }
    prices = {cfg.model: _STUB_PRICE for cfg in roles.values()}
    prices.update({cfg.fallback: _STUB_PRICE for cfg in roles.values() if cfg.fallback})
    return ModelsConfig(version=1, roles=roles, prices=prices)


def make_transport(handler: Callable[[str, dict[str, Any]], str]) -> Transport:
    async def transport(model: str, body: dict[str, Any]) -> tuple[str, Usage, int]:
        return handler(model, body), Usage(input_tokens=10, output_tokens=5), 1

    return transport


def never_called() -> Transport:
    async def transport(model: str, body: dict[str, Any]) -> tuple[str, Usage, int]:
        raise AssertionError(f"transport stub appelé de façon inattendue ({model})")

    return transport


def build_stub_gateway(
    session: AsyncSession | None,
    transport: Transport,
    artifacts_dir: str | Path,
    *,
    run_id: str | None = None,
    budget_usd: float = 1000.0,
    json_mode: bool = True,
    models: ModelsConfig | None = None,
    retry_backoff: float = 0.0,
) -> LlmGateway:
    # `session` est conservé pour compatibilité : la passerelle reçoit la session
    # par appel (`complete(session=...)`), pas au constructeur.
    del session
    return LlmGateway(
        models=models if models is not None else default_models(),
        artifacts=ArtifactStore(artifacts_dir),
        budget=Budget(limit_usd=budget_usd, run_id=run_id),
        base_url="http://stub",
        transport=transport,
        run_id=run_id,
        json_mode=json_mode,
        retry_backoff=retry_backoff,
    )


def ok_batch_line(
    custom_id: str, content: str, *, prompt_tokens: int = 10, completion_tokens: int = 5
) -> dict[str, Any]:
    """Une ligne de sortie du lot, au format Batch API (réussite)."""
    return {
        "id": f"batch_req_{custom_id[:12]}",
        "custom_id": custom_id,
        "response": {
            "status_code": 200,
            "request_id": f"req_{custom_id[:12]}",
            "body": {
                "id": f"chatcmpl_{custom_id[:12]}",
                "object": "chat.completion",
                "choices": [{"index": 0, "message": {"role": "assistant", "content": content}}],
                "usage": {
                    "prompt_tokens": prompt_tokens,
                    "completion_tokens": completion_tokens,
                    "total_tokens": prompt_tokens + completion_tokens,
                },
            },
        },
        "error": None,
    }


def make_batch_transport(handler: Callable[[dict[str, Any]], dict[str, Any]]) -> BatchTransport:
    """Transport batch stub : applique `handler` à chaque ligne de requête."""

    async def transport(lines: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return [handler(line) for line in lines]

    return transport


def build_batch_client(
    artifacts_dir: str | Path,
    transport: BatchTransport,
    *,
    run_id: str | None = None,
    budget_usd: float = 1000.0,
    json_mode: bool = True,
    models: ModelsConfig | None = None,
) -> BatchClient:
    return BatchClient(
        models=models if models is not None else default_models(),
        artifacts=ArtifactStore(artifacts_dir),
        budget=Budget(limit_usd=budget_usd, run_id=run_id),
        base_url="http://stub",
        run_id=run_id,
        json_mode=json_mode,
        transport=transport,
    )
