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

from factory.db.engine import session_scope
from factory.db.orm import Chapter, Segment, Translation
from factory.llm.budget import Budget
from factory.temporal.deps import get_deps
from factory.translation.pipeline import ChapterResult, translate_chapter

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
)

FINAL_STATUSES = ("accepted", "flagged")


@activity.defn
async def translate_chapter_activity(work_id: str, chapter_index: int) -> ChapterResult:
    """Traduit un chapitre (idempotent) : contexte → scène → traduction → QA → réparation."""
    deps = get_deps()
    async with session_scope(deps.sessions) as session:
        gateway = deps.gateway_factory(f"translate-{work_id}")
        return await translate_chapter(
            session, work_id, chapter_index,
            gateway=gateway, settings=deps.settings, models=deps.models,
            session_factory=deps.sessions,
        )


@activity.defn
async def budget_status_activity(work_id: str) -> str:
    """État du budget du run : `ok` (< 90 %), `pause` (90–100 %), `stop` (>= 100 %)."""
    deps = get_deps()
    async with session_scope(deps.sessions) as session:
        budget = Budget(deps.settings.budget_usd, run_id=f"translate-{work_id}")
        return await budget.status(session)


@dataclass
class BookSummary:
    work_id: str
    total_segments: int
    total_accepted: int
    total_flagged: int
    total_repairs: int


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
        return BookSummary(
            work_id=work_id,
            total_segments=total,
            total_accepted=accepted,
            total_flagged=total - accepted,
            total_repairs=repairs,
        )
