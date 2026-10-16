"""Aides de test : construction d'une passerelle LLM stub (sans réseau)."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from factory.llm.artifacts import ArtifactStore
from factory.llm.budget import Budget
from factory.llm.gateway import LlmGateway, Transport, Usage
from factory.llm.roles import ModelsConfig, RoleConfig


def default_models() -> ModelsConfig:
    return ModelsConfig(
        version=1,
        roles={
            "extractor": RoleConfig(model="anthropic/claude-sonnet-4-5", fallback="openai/gpt-5"),
            "analyst": RoleConfig(model="anthropic/claude-sonnet-4-5", fallback="openai/gpt-5"),
            "translator": RoleConfig(model="anthropic/claude-opus-4-1", fallback="openai/gpt-5"),
            "judge": RoleConfig(model="openai/gpt-5", fallback="anthropic/claude-sonnet-4-5"),
            "council": RoleConfig(model="anthropic/claude-opus-4-1", fallback="openai/gpt-5"),
        },
    )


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
) -> LlmGateway:
    # `session` est conservé pour compatibilité : la passerelle reçoit la session
    # par appel (`complete(session=...)`), pas au constructeur.
    del session
    return LlmGateway(
        models=default_models(),
        artifacts=ArtifactStore(artifacts_dir),
        budget=Budget(limit_usd=budget_usd, run_id=run_id),
        base_url="http://stub",
        transport=transport,
        run_id=run_id,
        json_mode=json_mode,
    )
