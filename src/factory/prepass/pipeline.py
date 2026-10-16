"""Pré-passe, orchestration : map → reduce → nomenclature → style → revue → gel.

Gel de la bible v0 : version + manifeste de run (modèles, prompts, config, commit Git)
pour la reproductibilité et les ablations (invariant 9).
"""

from __future__ import annotations

import subprocess
from dataclasses import dataclass

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from factory.config import Settings
from factory.db.orm import Entity, Run, TermDecision
from factory.llm.gateway import LlmGateway
from factory.llm.roles import ModelsConfig
from factory.models.ir import Work
from factory.prepass import map as map_mod
from factory.prepass import nomenclature
from factory.prepass import reduce as reduce_mod
from factory.prepass import review as review_mod
from factory.prepass import style_guide as style_mod


@dataclass
class PrepassResult:
    work_id: str
    bible_version: int
    entity_count: int
    decision_count: int
    collision_count: int
    run_id: str


def _git_commit() -> str | None:
    try:
        out = subprocess.run(
            ["git", "rev-parse", "HEAD"], capture_output=True, text=True, check=True, timeout=5
        )
        return out.stdout.strip()
    except Exception:
        return None


def _run_id(work: Work) -> str:
    return f"prepass-{work.id}"


async def run_prepass(
    session: AsyncSession,
    session_factory: async_sessionmaker[AsyncSession],
    work: Work,
    gateway: LlmGateway,
    settings: Settings,
    models: ModelsConfig,
    *,
    concurrency: int = 4,
) -> PrepassResult:
    prompt_version = settings.prompts_version
    # Identifiants effectifs (modèle + raisonnement) : entrent dans les clés
    # d'idempotence — changer `thinking`/`reasoning_effort` re-traite le rôle
    # (invariant 6).
    extractor_model = models.get("extractor").spec
    analyst_model = models.get("analyst").spec
    judge_model = models.get("judge").spec
    council_model = models.get("council").spec
    run_id = _run_id(work)

    # 1. Map : extraction structurée par chapitre (parallélisée, ou par lot si batch).
    schema_text = map_mod.load_extract_schema(settings.prompts_dir, prompt_version)
    if gateway.batch is not None:
        extractions = await map_mod.map_work_batch(
            gateway,
            session_factory,
            work,
            schema_text=schema_text,
            prompt_version=prompt_version,
            model=extractor_model,
        )
    else:
        extractions = await map_mod.map_work(
            gateway,
            session_factory,
            work,
            schema_text=schema_text,
            prompt_version=prompt_version,
            model=extractor_model,
            concurrency=concurrency,
        )

    # 2. Reduce : résolution d'entités, fréquences, 1re apparition.
    entities = await reduce_mod.resolve_entities(
        gateway, session, work, extractions, prompt_version=prompt_version, model=analyst_model
    )
    await reduce_mod.persist_entities(session, work, entities)
    await reduce_mod.persist_facts(session, work, extractions)

    # 3. Nomenclature : décisions par ordre de fréquence (règles déterministes).
    decisions = nomenclature.build_decisions(entities, work.source_language)
    await nomenclature.persist_decisions(session, work, decisions)

    # 4. Guide de style (rôle analyst).
    await style_mod.build_style_guide(
        gateway, session, work, extractions, prompt_version=prompt_version, model=analyst_model
    )

    # 5. Revue croisée (2e famille) + conseil : collisions et désaccords.
    outcome = await review_mod.review_decisions(
        gateway,
        session,
        work,
        decisions,
        prompt_version=prompt_version,
        judge_model=judge_model,
        council_model=council_model,
    )

    # 6. Gel de la bible v0 + manifeste.
    bible_version = await _freeze(session, work, settings, models, run_id)

    entity_count = len(entities)
    decision_count = (
        (
            await session.execute(
                select(func.count(TermDecision.id))
                .join(Entity, TermDecision.entity_id == Entity.id)
                .where(Entity.work_id == work.id)
            )
        )
        .scalar_one()
    )
    return PrepassResult(
        work_id=work.id,
        bible_version=bible_version,
        entity_count=entity_count,
        decision_count=decision_count,
        collision_count=len(outcome.remaining_collisions),
        run_id=run_id,
    )


async def _freeze(
    session: AsyncSession, work: Work, settings: Settings, models: ModelsConfig, run_id: str
) -> int:
    """Gèle la bible v0 : manifeste de run (append-only, idempotent par run_id)."""
    bible_version = 1
    existing = await session.get(Run, run_id)
    manifest_fields = dict(
        models={
            role: {
                "model": cfg.model,
                "fallback": cfg.fallback,
                "thinking": cfg.thinking,
                "reasoning_effort": cfg.reasoning_effort,
                "max_token": cfg.max_token,
            }
            for role, cfg in models.roles.items()
        },
        prompts_version=settings.prompts_version,
        bible_version=bible_version,
        config={
            "budget_usd": settings.budget_usd,
            "batch_enabled": settings.batch_enabled,
            "arc_concurrency": settings.arc_concurrency,
        },
        git_commit=_git_commit(),
        status="frozen",
    )
    if existing is None:
        session.add(Run(id=run_id, **manifest_fields))
    else:
        for key, value in manifest_fields.items():
            setattr(existing, key, value)
    await session.flush()
    return bible_version
