"""Activités Temporal de traduction (M3) : sans état, idempotentes, bornées.

Chaque activité est ré-exécutable sans effet de bord double : la clé
d'idempotence est consultée avant tout appel LLM (passerelle) et la
finalisation d'un chapitre est vérifiée avant re-traduction (`context_hash`,
invariant 6). Timeout + retry avec backoff sont bornés par `ACTIVITY_TIMEOUT`
et `RETRY_POLICY`.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.sql import ColumnElement
from temporalio import activity
from temporalio.common import RetryPolicy

from factory.db import persist
from factory.db.engine import session_scope
from factory.db.orm import Alias, Chapter, Entity, LlmCall, Segment, Translation, Work
from factory.llm.budget import Budget, BudgetExceeded
from factory.llm.client import role_usage
from factory.llm.config_store import effective_models, effective_settings
from factory.llm.roles import SECOND_CHANCE_ROLE
from factory.temporal.deps import get_deps
from factory.translation import metadata as metadata_step
from factory.translation.pipeline import ChapterResult, retranslate_segments, translate_chapter

# Bornes par activité (M3) : timeout de fermeture + retry avec backoff.
# 20 min : un chapitre enchaîne plusieurs appels LLM successifs (scène,
# traduction, juge, réparation éventuelle), chacun borné par
# `FACTORY_LLM_TIMEOUT` (600 s par défaut) — 5 min ne couvrait même plus un
# seul appel lent. Les reprises Temporal sont idempotentes : les appels déjà
# journalisés (`llm_calls` en `ok`) ne sont pas rejoués.
ACTIVITY_TIMEOUT = timedelta(minutes=20)
RETRY_POLICY = RetryPolicy(
    maximum_attempts=3,
    initial_interval=timedelta(seconds=1),
    backoff_coefficient=2.0,
    maximum_interval=timedelta(seconds=30),
    non_retryable_error_types=[BudgetExceeded.__name__],
)

FINAL_STATUSES = ("accepted", "flagged")


@activity.defn
async def translate_chapter_activity(
    work_id: str, chapter_index: int, force: bool = False
) -> ChapterResult:
    """Traduit un chapitre (idempotent) : contexte → scène → traduction → QA → réparation.

    `force` (re-traduction forcée, BF-02) : mêmes segments, nouvelles tentatives
    via `retranslate_segments` — exactement la sémantique du mode local, QA et
    routage compris. Sans `force`, l'idempotence saute un chapitre finalisé avec
    le même `context_hash`.
    """
    deps = get_deps()
    async with session_scope(deps.sessions) as session:
        # Réglages effectifs (D-M23) : `app_settings` prime sur `.env` — jamais
        # les réglages de démarrage, périmés dès qu'un admin les modifie.
        settings = await effective_settings(session, deps.settings)
        gateway = await deps.gateway_factory(f"translate-{work_id}")
        if force:
            work = await persist.load_work(session, work_id)
            if work is None:
                raise ValueError(f"œuvre introuvable : {work_id}")
            chapter = next((c for c in work.chapters if c.index == chapter_index), None)
            if chapter is None:
                raise ValueError(f"chapitre {chapter_index} introuvable dans {work_id}")
            summary = await retranslate_segments(
                session,
                deps.sessions,
                work,
                gateway,
                settings,
                gateway.models,
                [s.id for s in chapter.segments],
            )
            return ChapterResult(
                chapter_index=chapter_index,
                segment_count=summary["segments"],
                accepted=summary.get("accepted", 0),
                flagged=summary.get("flagged", 0),
                repair_attempts=summary["segments"],
            )
        return await translate_chapter(
            session, work_id, chapter_index,
            gateway=gateway, settings=settings, models=gateway.models,
            session_factory=deps.sessions,
        )


@activity.defn
async def work_metadata_activity(work_id: str) -> None:
    """Étape « métadonnées » (E-4) : titre et auteur de l'œuvre en langue cible.

    Idempotente (clé sur hash des sources + empreinte du prompt) : re-jouée par
    reprise Temporal, elle ne rappelle pas le modèle sans changement.
    """
    deps = get_deps()
    async with session_scope(deps.sessions) as session:
        gateway = await deps.gateway_factory(f"translate-{work_id}")
        work = await session.get(Work, work_id)
        if work is None:
            raise ValueError(f"œuvre introuvable : {work_id}")
        await metadata_step.translate_work_metadata(
            session,
            gateway,
            gateway.models,
            work_id=work.id,
            title=work.title,
            author=work.author or "",
            source_language=work.source_language,
            target_language=work.target_language,
        )


@activity.defn
async def budget_status_activity(work_id: str) -> str:
    """État du budget du run : `ok` (< 90 %), `pause` (90–100 %), `stop` (>= 100 %)."""
    deps = get_deps()
    async with session_scope(deps.sessions) as session:
        settings = await effective_settings(session, deps.settings)
        budget = Budget(
            settings.budget_usd,
            # A-5 : le plafond agrège tous les runs de production — traduction,
            # coutures **et** corrections de la boucle d'audit (G-1, A-5).
            run_id=(
                f"translate-{work_id}",
                f"seam-{work_id}",
                f"audit-{work_id}",
            ),
            limit_tokens=settings.budget_token_cap,
        )
        return await budget.status(session)


@dataclass
class BookSummary:
    work_id: str
    total_segments: int
    total_accepted: int
    total_flagged: int
    total_repairs: int
    # Seconde chance (segments flaggés) : segments dont le texte publié vient de
    # la tentative dédiée (`used` = publication courante), tentatives exécutées
    # et coût du rôle `second_chance_translator` (cumul des appels des passes arc
    # et couture, journalisés dans `llm_calls`, invariant 9).
    second_chance_used: int = 0
    second_chance_attempts: int = 0
    second_chance_cost_usd: float = 0.0
    # D-9 : entités découvertes par les phases delta (append-only, non décidées
    # jusqu'au namer) — agrégé depuis la base (idempotent), jamais un cumul de
    # résultats d'activités.
    delta_entities: int = 0


@activity.defn
async def summarize_activity(work_id: str) -> BookSummary:
    """Agrège les traductions finales de l'œuvre depuis la base (idempotent, borné)."""
    deps = get_deps()

    def _final_count(status_clause: ColumnElement[bool]) -> Any:
        return (
            select(func.count(Translation.id))
            .select_from(Translation)
            .join(Segment, Translation.segment_id == Segment.id)
            .join(Chapter, Segment.chapter_id == Chapter.id)
            .where(Chapter.work_id == work_id, status_clause)
        )

    async with session_scope(deps.sessions) as session:
        total = (await session.execute(_final_count(Translation.status.in_(FINAL_STATUSES)))).scalar_one()
        accepted = (await session.execute(_final_count(Translation.status == "accepted"))).scalar_one()
        repairs = (
            (
                await session.execute(
                    select(func.count(func.distinct(Translation.segment_id)))
                    .select_from(Translation)
                    .join(Segment, Translation.segment_id == Segment.id)
                    .join(Chapter, Segment.chapter_id == Chapter.id)
                    .where(
                        Chapter.work_id == work_id,
                        Translation.status.in_(FINAL_STATUSES),
                        Translation.attempt > 1,
                    )
                )
            )
            .scalar_one()
        )
        # Seconde chance : un seul périmètre pour les trois compteurs (ablation,
        # `docs/rapport.md` §6) — les appels des passes arc (`translate-{work_id}`)
        # **et** couture (`seam-{work_id}`), et les lignes finales produites par
        # l'un des specs réellement journalisés sous le rôle dédié (jamais le
        # spec courant seul, qui omettrait les publications d'une configuration
        # antérieure). `used` = publication courante ; `attempts`/`cost` =
        # cumul des appels du travail — `used > 0` implique `attempts > 0`.
        second = (await effective_models(session)).roles.get(SECOND_CHANCE_ROLE)
        second_used = 0
        second_attempts = 0
        second_cost_usd = 0.0
        if second is not None:
            sc_run_ids = [f"translate-{work_id}", f"seam-{work_id}"]
            sc_specs = set(
                (
                    await session.execute(
                        select(func.distinct(LlmCall.model)).where(
                            LlmCall.run_id.in_(sc_run_ids), LlmCall.role == SECOND_CHANCE_ROLE
                        )
                    )
                ).scalars()
            )
            sc_specs.add(second.spec)
            second_used = (
                (
                    await session.execute(
                        select(func.count(func.distinct(Translation.segment_id)))
                        .select_from(Translation)
                        .join(Segment, Translation.segment_id == Segment.id)
                        .join(Chapter, Segment.chapter_id == Chapter.id)
                        .where(
                            Chapter.work_id == work_id,
                            Translation.status.in_(FINAL_STATUSES),
                            Translation.model.in_(sc_specs),
                        )
                    )
                )
                .scalar_one()
            )
            second_attempts, second_cost_usd = await role_usage(
                session, run_id=sc_run_ids, role=SECOND_CHANCE_ROLE
            )
        delta_entities = (
            await session.execute(
                select(func.count(func.distinct(Alias.entity_id)))
                .select_from(Alias)
                .join(Entity, Alias.entity_id == Entity.id)
                .where(Entity.work_id == work_id, Alias.auteur == "delta")
            )
        ).scalar_one()
        return BookSummary(
            work_id=work_id,
            total_segments=total,
            total_accepted=accepted,
            total_flagged=total - accepted,
            total_repairs=repairs,
            second_chance_used=second_used,
            second_chance_attempts=second_attempts,
            second_chance_cost_usd=second_cost_usd,
            delta_entities=delta_entities,
        )
