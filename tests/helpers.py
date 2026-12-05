"""Aides de test : construction d'une passerelle LLM stub (sans réseau)."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any, Literal

from sqlalchemy.ext.asyncio import AsyncSession

from factory.llm.artifacts import ArtifactStore
from factory.llm.budget import Budget
from factory.llm.client import LlmGateway, Transport, Usage
from factory.llm.rate_limit import RateLimitRegistry
from factory.llm.roles import ModelsConfig, RoleConfig


def default_models() -> ModelsConfig:
    roles = {
        "extractor": RoleConfig(model="anthropic/claude-sonnet-4-5"),
        "analyst": RoleConfig(model="anthropic/claude-sonnet-4-5"),
        "translator": RoleConfig(model="anthropic/claude-opus-4-1"),
        "judge": RoleConfig(model="openai/gpt-5"),
        "council": RoleConfig(model="anthropic/claude-opus-4-1"),
        "chapter_rule_generator": RoleConfig(model="anthropic/claude-sonnet-4-5"),
        # Relecture de la nomenclature (pré-passe) : rôle distinct du `judge`.
        "reviewer": RoleConfig(model="anthropic/claude-opus-4-1"),
        # Seconde chance (segments flaggés) : modèle tiers. Gate fermé par défaut
        # (`Settings.second_chance`) : inerte en test sauf expérience explicite.
        "second_chance_translator": RoleConfig(model="unsloth/qwen3.8-27b"),
    }
    return ModelsConfig(version=1, roles=roles)


def make_transport(
    handler: Callable[[str, dict[str, Any]], Any], *, cost: float = 0.0
) -> Transport:
    async def transport(model: str, body: dict[str, Any]) -> tuple[str, Usage, int, float]:
        return handler(model, body), Usage(input_tokens=10, output_tokens=5), 1, cost

    return transport


def alias_batch_response(verdicts: list[tuple[str, str, bool]]) -> str:
    """Réponse stub d'un lot de validation de variantes (D-3).

    `verdicts` = (forme courte, forme longue, même entité ?) — les verdicts
    sont rattachés à leur paire par les formes exactes, jamais par l'ordre.
    """
    import json

    return json.dumps(
        {
            "verdicts": [
                {"short": short, "long": long, "same_entity": same}
                for short, long, same in verdicts
            ]
        }
    )


def never_called() -> Transport:
    async def transport(model: str, body: dict[str, Any]) -> tuple[str, Usage, int, float]:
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
    data_collection: Literal["deny", "allow"] | None = None,
    zdr: bool = True,
    debug_payloads: bool = False,
    rate_limiters: RateLimitRegistry | None = None,
    rate_limit_per_second: float = 0.0,
    max_attempts: int = 3,
    retry_base_delay_s: float = 1.0,
    retry_max_delay_s: float = 30.0,
    sleep: Any = None,
    clock: Any = None,
    limiter: Any = None,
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
        data_collection=data_collection,
        zdr=zdr,
        debug_payloads=debug_payloads,
        rate_limiters=rate_limiters,
        rate_limit_per_second=rate_limit_per_second,
        max_attempts=max_attempts,
        retry_base_delay_s=retry_base_delay_s,
        retry_max_delay_s=retry_max_delay_s,
        sleep=sleep,
        clock=clock,
        limiter=limiter,
    )
