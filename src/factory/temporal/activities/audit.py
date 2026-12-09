"""Temporal activities M4: seam, audit, invalidation, delta (D-9).

Stateless, idempotent. The seam re-translates the first chapters of the next
arc with the real translations of the previous arc (invariant 8). The audit
is deterministic then **closed** (G-1): localized `blocking` discrepancies are
targeted-invalidated, re-translated and re-audited (LLM of the run `audit-{work_id}`);
the `invalidate_activity` invalidation remains the full hash recomputation.
Delta discovery enriches the bible between two arc batches and at the end of the run
(append-only, invariant 9).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from temporalio import activity
from temporalio.common import RetryPolicy

from factory.audit.closed_loop import run_audit_correction
from factory.audit.invalidation import invalidate_stale
from factory.bible import rename as rename_mod
from factory.context.alias_index import AliasIndex
from factory.db import persist
from factory.db.engine import session_scope
from factory.llm.budget import BudgetExceeded
from factory.llm.config_store import effective_models, effective_settings
from factory.orchestration.errors import AuditIncomplete, NamingIncomplete
from factory.prepass.delta import (
    DeltaObservation,
    DeltaPhaseResult,
    delta_undecided_entity_ids,
    run_delta_phase,
)
from factory.temporal.deps import get_deps
from factory.translation.pipeline import ChapterResult, translate_chapter

ACTIVITY_TIMEOUT = timedelta(minutes=10)
RETRY_POLICY = RetryPolicy(
    maximum_attempts=3,
    initial_interval=timedelta(seconds=1),
    backoff_coefficient=2.0,
    maximum_interval=timedelta(seconds=30),
    non_retryable_error_types=[
        BudgetExceeded.__name__,
        AuditIncomplete.__name__,
        NamingIncomplete.__name__,
    ],
)

#: The delta sweep chains one `extractor` call per chapter of the batch --
#: translation-family timeout (20 min), not the audit one (10 min).
DELTA_ACTIVITY_TIMEOUT = timedelta(minutes=20)


@activity.defn
async def seam_activity(work_id: str, chapter_indices: list[int]) -> list[ChapterResult]:
    """Seam (M4): re-translate the first chapters of the next arc.

    `_last_translated` now finds the real translations of the previous
    (finished) arc; the `context_hash` changes and re-translation is
    triggered (idempotent: chapters already up to date are skipped).
    """
    deps = get_deps()
    results: list[ChapterResult] = []
    for ci in chapter_indices:
        async with session_scope(deps.sessions) as session:
            # Effective settings (D-M23): `app_settings` takes precedence over `.env`.
            settings = await effective_settings(session, deps.settings)
            gateway = await deps.gateway_factory(f"seam-{work_id}")
            result = await translate_chapter(
                session, work_id, ci,
                gateway=gateway, settings=settings, models=gateway.models,
                session_factory=deps.sessions,
            )
            results.append(result)
    return results


@dataclass
class AuditSummary:
    work_id: str
    total_findings: int
    term_variants: int
    new_entities: int
    tu_vous_issues: int
    # G-1: closed loop -- rounds executed, segments fixed by a
    # targeted re-translation and `blocking` discrepancies still present at the end of the loop.
    rounds: int = 0
    repaired_segments: int = 0
    remaining_blocking: int = 0
    style_drifts: int = 0


@activity.defn
async def arc_audit_activity(work_id: str) -> AuditSummary:
    """Consistency audit + closed loop (M4, G-1): deterministic checks,
    targeted invalidation, re-translation and bounded re-audit.

    Correction calls carry the `run_id` `audit-{work_id}`: their cost
    enters the run budget on the same footing as translation and the seam
    (`budget_status_activity`), invariant 9.
    """
    deps = get_deps()
    async with session_scope(deps.sessions) as session:
        if not await persist.work_exists(session, work_id):
            return AuditSummary(work_id, 0, 0, 0, 0)
        # Effective settings (D-M23): `app_settings` takes precedence over `.env`.
        settings = await effective_settings(session, deps.settings)
        work = await persist.load_work(session, work_id)
        if work is None:
            return AuditSummary(work_id, 0, 0, 0, 0)

        async def _gateway() -> Any:
            return await deps.gateway_factory(f"audit-{work_id}")

        # Delta -> namer automatic routing **before** the audit: entities
        # discovered during translation are decided here (invariant 2);
        # zero entity = zero call (no gateway built), idempotent
        # replay. Explicit failure if the namer leaves some undecided
        # (`NamingIncomplete`, not retryable).
        if await delta_undecided_entity_ids(session, work_id):
            naming_gateway = await _gateway()
            await rename_mod.name_delta_entities(
                session,
                deps.sessions,
                work,
                naming_gateway,
                settings,
                naming_gateway.models,
            )
            await session.commit()

        loop = await run_audit_correction(
            session,
            deps.sessions,
            work_id,
            settings,
            _gateway,
        )
        findings = loop.findings
        # Same rule as the webui stage: never a `done` run with unresolved
        # `blocking` discrepancies. Non-retryable error (deterministic state).
        if loop.unresolved_findings:
            raise AuditIncomplete(
                f"audit incomplet : {loop.unresolved_findings} écart(s) blocking "
                f"non résolu(s), {len(loop.unresolved)} segment(s) ciblé(s), "
                f"{loop.rounds} ronde(s), arrêt « {loop.stop_reason} »"
            )
        return AuditSummary(
            work_id=work_id,
            total_findings=len(findings),
            term_variants=sum(1 for finding in findings if finding.kind == "term_variant"),
            new_entities=sum(1 for finding in findings if finding.kind == "new_entity"),
            tu_vous_issues=sum(1 for finding in findings if finding.kind == "tu_vous"),
            rounds=loop.rounds,
            repaired_segments=len(loop.repaired_segments),
            remaining_blocking=loop.unresolved_findings,
            style_drifts=sum(1 for finding in findings if finding.kind == "style_drift"),
        )


@activity.defn
async def invalidate_activity(work_id: str) -> list[int]:
    """Invalidation (M4): recompute the `context_hash`, mark `stale`, queue re-translation."""
    deps = get_deps()
    async with session_scope(deps.sessions) as session:
        # Effective settings (D-M23): `app_settings` takes precedence over `.env`.
        settings = await effective_settings(session, deps.settings)
        translator_cfg = (await effective_models(session)).get("translator")
        bible = await persist.load_bible(session, work_id)
        if bible is None:
            return []
        alias_index = AliasIndex([(a.alias_form, a.entity_id) for a in bible.aliases])
        return await invalidate_stale(
            session, work_id, bible, alias_index, translator_cfg, settings.prompts_version
        )


@activity.defn
async def delta_discovery_activity(
    work_id: str, chapter_indices: list[int], observations: list[DeltaObservation]
) -> DeltaPhaseResult:
    """D-9: delta discovery at the batch boundary (and end of run), append-only.

    Delta extraction sweep over the batch chapters + scene speakers
    collected by translation and the seam; new forms become
    `auteur="delta"` entities **undecided** until the namer, no existing
    decision is modified, then `invalidate_stale` only marks the
    windows whose text contains the new form.

    Idempotent: the sweep is cached by idempotency key and persistence
    filters already known forms -- a Temporal resume rediscovers nothing.
    Sweep calls carry the `run_id` `translate-{work_id}`: their
    cost counts in the run budget (invariant 9).
    """
    deps = get_deps()
    async with session_scope(deps.sessions) as session:
        # Effective settings (D-M23): `app_settings` takes precedence over `.env`.
        settings = await effective_settings(session, deps.settings)
        gateway = await deps.gateway_factory(f"translate-{work_id}")
        # Same model source as `translate_chapter_activity`: the config
        # actually carried by the run gateway (never a re-read).
        models = gateway.models
        work = await persist.load_work(session, work_id)
        if work is None:
            raise ValueError(f"œuvre introuvable : {work_id}")
        wanted = set(chapter_indices)
        chapters = sorted(
            (c for c in work.chapters if c.index in wanted), key=lambda c: c.index
        )
        return await run_delta_phase(
            session,
            deps.sessions,
            work,
            chapters,
            speaker_observations=observations,
            gateway=gateway,
            settings=settings,
            models=models,
        )
