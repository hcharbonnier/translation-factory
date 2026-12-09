"""Temporal translation activities (M3): stateless, idempotent, bounded.

Each activity is re-executable without a double side effect: the idempotency
key is consulted before any LLM call (gateway) and the finalization of a
chapter is checked before re-translation (`context_hash`, invariant 6).
Timeout + retry with backoff are bounded by `ACTIVITY_TIMEOUT` and
`RETRY_POLICY`.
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

# Bounds per activity (M3): close timeout + retry with backoff.
# 20 min: a chapter chains several successive LLM calls (scene,
# translation, judge, possible repair), each bounded by
# `FACTORY_LLM_TIMEOUT` (600 s by default) -- 5 min no longer covered even a
# single slow call. Temporal resumes are idempotent: calls already
# logged (`llm_calls` in `ok`) are not replayed.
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
    """Translate a chapter (idempotent): context -> scene -> translation -> QA -> repair.

    `force` (forced re-translation, BF-02): same segments, new attempts
    via `retranslate_segments` -- exactly the semantics of local mode, QA and
    routing included. Without `force`, idempotency skips a finalized chapter with
    the same `context_hash`.
    """
    deps = get_deps()
    async with session_scope(deps.sessions) as session:
        # Effective settings (D-M23): `app_settings` takes precedence over `.env` -- never
        # the startup settings, stale as soon as an admin modifies them.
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
    """Metadata step (E-4): title and author of the work in the target language.

    Idempotent (key on source hash + prompt fingerprint): replayed by
    Temporal resume, it does not call the model again without a change.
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
    """Run budget state: `ok` (< 90 %), `pause` (90-100 %), `stop` (>= 100 %)."""
    deps = get_deps()
    async with session_scope(deps.sessions) as session:
        settings = await effective_settings(session, deps.settings)
        budget = Budget(
            settings.budget_usd,
            # A-5: the ceiling aggregates all production runs -- translation,
            # seams **and** corrections of the audit loop (G-1, A-5).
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
    # Second chance (flagged segments): segments whose published text comes from
    # the dedicated attempt (`used` = current publication), attempts executed
    # and cost of the `second_chance_translator` role (cumulative calls of the arc
    # and seam passes, logged in `llm_calls`, invariant 9).
    second_chance_used: int = 0
    second_chance_attempts: int = 0
    second_chance_cost_usd: float = 0.0
    # D-9: entities discovered by the delta phases (append-only, undecided
    # until the namer) -- aggregated from the DB (idempotent), never a sum of
    # activity results.
    delta_entities: int = 0


@activity.defn
async def summarize_activity(work_id: str) -> BookSummary:
    """Aggregate the final translations of the work from the DB (idempotent, bounded)."""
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
        # Second chance: a single scope for the three counters (ablation,
        # `docs/rapport.md` section 6) -- the calls of the arc passes (`translate-{work_id}`)
        # **and** seam (`seam-{work_id}`), and the final lines produced by
        # one of the specs actually logged under the dedicated role (never the
        # current spec alone, which would omit publications from an earlier
        # configuration). `used` = current publication; `attempts`/`cost` =
        # cumulative calls of the work -- `used > 0` implies `attempts > 0`.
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
