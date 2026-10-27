"""Activités Temporal M4 : couture (seam), audit, invalidation.

Sans état, idempotentes. La couture retraduit les premiers chapitres de l'arc
suivant avec les vraies traductions de l'arc précédent (invariant 8). L'audit
et l'invalidation sont des contrôles déterministes sur les traductions finales.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta

from temporalio import activity
from temporalio.common import RetryPolicy

from factory.audit.arc_audit import audit_work
from factory.audit.invalidation import invalidate_stale
from factory.context.alias_index import AliasIndex
from factory.db import persist
from factory.db.engine import session_scope
from factory.llm.budget import BudgetExceeded
from factory.llm.config_store import effective_models, effective_settings
from factory.temporal.deps import get_deps
from factory.translation.pipeline import ChapterResult, translate_chapter

ACTIVITY_TIMEOUT = timedelta(minutes=10)
RETRY_POLICY = RetryPolicy(
    maximum_attempts=3,
    initial_interval=timedelta(seconds=1),
    backoff_coefficient=2.0,
    maximum_interval=timedelta(seconds=30),
    non_retryable_error_types=[BudgetExceeded.__name__],
)


@activity.defn
async def seam_activity(work_id: str, chapter_indices: list[int]) -> list[ChapterResult]:
    """Couture (M4) : retraduit les premiers chapitres de l'arc suivant.

    Les `_last_translated` trouvent maintenant les vraies traductions de l'arc
    précédent (achevé) ; le `context_hash` change et la re-traduction est
    déclenchée (idempotent : chapitres déjà à jour sont sautés).
    """
    deps = get_deps()
    results: list[ChapterResult] = []
    for ci in chapter_indices:
        async with session_scope(deps.sessions) as session:
            # Réglages effectifs (D-M23) : `app_settings` prime sur `.env`.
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


@activity.defn
async def arc_audit_activity(work_id: str) -> AuditSummary:
    """Audit de cohérence (M4) : contrôles déterministes sur les traductions finales."""
    deps = get_deps()
    async with session_scope(deps.sessions) as session:
        bible = await persist.load_bible(session, work_id)
        if bible is None:
            return AuditSummary(work_id, 0, 0, 0, 0)
        alias_index = AliasIndex([(a.alias_form, a.entity_id) for a in bible.aliases])
        result = await audit_work(session, work_id, bible, alias_index)
        return AuditSummary(
            work_id=work_id,
            total_findings=len(result.findings),
            term_variants=len(result.term_variants),
            new_entities=len(result.new_entities),
            tu_vous_issues=len(result.tu_vous_issues),
        )


@activity.defn
async def invalidate_activity(work_id: str) -> list[int]:
    """Invalidation (M4) : recalcule le `context_hash`, marque `stale`, file de re-traduction."""
    deps = get_deps()
    async with session_scope(deps.sessions) as session:
        # Réglages effectifs (D-M23) : `app_settings` prime sur `.env`.
        settings = await effective_settings(session, deps.settings)
        translator_cfg = (await effective_models(session)).get("translator")
        bible = await persist.load_bible(session, work_id)
        if bible is None:
            return []
        alias_index = AliasIndex([(a.alias_form, a.entity_id) for a in bible.aliases])
        return await invalidate_stale(
            session, work_id, bible, alias_index, translator_cfg, settings.prompts_version
        )
