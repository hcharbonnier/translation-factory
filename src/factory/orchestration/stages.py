"""Pipeline stages executable by the orchestration layer (D-W3).

Each stage receives a `StageContext`: DB session, parameters, `checkpoint`
(cooperative pause between units -- never in the middle of a unit) and
`progress` (SSE events). The existing pipelines are reused as-is:
the CLI and the webui go through these same functions.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime
from pathlib import Path
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from factory.config import Settings
from factory.db import persist
from factory.llm.artifacts import artifact_id
from factory.llm.client import LlmGateway, role_usage
from factory.llm.config_store import effective_models
from factory.llm.roles import SECOND_CHANCE_ROLE, ModelsConfig
from factory.orchestration.errors import AuditIncomplete, JobCanceled
from factory.orchestration.guards import ModelDriftGuard
from factory.orchestration.progress import counter, progress_event

Checkpoint = Callable[[], Awaitable[None]]
ProgressFn = Callable[[dict[str, Any]], Awaitable[None]]
#: Gateway factory per run: asynchronous (the role config comes from the
#: DB -- D-M1); the built gateway carries the resolved config (`models`).
GatewayFactory = Callable[[str], Awaitable[LlmGateway]]


async def _noop_checkpoint() -> None:
    return None


async def _noop_progress(event: dict[str, Any]) -> None:
    del event


async def _report(
    ctx: StageContext,
    phase: str,
    current: int,
    total: int,
    message: str = "",
    *,
    overall: dict[str, Any] | None = None,
    task: dict[str, Any] | None = None,
) -> None:
    """Coarse progress (short stages), legacy + structured counters."""
    await ctx.progress(
        progress_event(phase, current, total, message, overall=overall, task=task)
    )


def _checkpointed_progress(ctx: StageContext) -> ProgressFn:
    """Progress bounded by cooperative pause/stop points (BF-07).

    Each progress step is the boundary of a work unit: the
    checkpoint is consulted **before** continuing -- a requested pause
    suspends the stage at the planned boundary (never in the middle of a unit),
    a requested stop is taken into account at the same point. For stages that
    do not call `ctx.checkpoint` directly: ingestion, audit, export,
    bench.
    """

    async def _progress(event: dict[str, Any]) -> None:
        await ctx.checkpoint()
        await ctx.progress(event)

    return _progress


@dataclass
class StageContext:
    work_id: str
    params: dict[str, Any]
    session_factory: async_sessionmaker[AsyncSession]
    settings: Settings
    gateway_factory: GatewayFactory
    checkpoint: Checkpoint = _noop_checkpoint
    progress: ProgressFn = _noop_progress
    job_id: int | None = None
    # Manager stage registry: the full pipeline chains **these**
    # executables (not the global registry) -- tests inject their fakes.
    runners: dict[str, StageRunner] | None = None
    model_guard: ModelDriftGuard | None = None


@dataclass
class StageSummary:
    """Execution summary of a stage (persisted in `jobs.result`)."""

    data: dict[str, Any] = field(default_factory=dict)


def _sampled_work(work: Any, chapters: int) -> Any:
    """Restrict the IR to the first N chapters (pilot, `--chapters` of the CLI)."""
    from factory.models.ir import Work

    if chapters <= 0 or chapters >= len(work.chapters):
        return work
    kept = sorted(work.chapters, key=lambda c: c.index)[:chapters]
    return Work(
        id=work.id,
        title=work.title,
        author=work.author,
        source_language=work.source_language,
        target_language=work.target_language,
        source_file=work.source_file,
        source_sha256=work.source_sha256,
        chapters=kept,
        arcs=work.arcs,
    )


def _filter_chapters(work: Any, wanted: set[int]) -> Any:
    """Restrict the IR to the chapters with the given indices (targeted re-translation)."""
    from factory.models.ir import Work

    kept = [c for c in work.chapters if c.index in wanted]
    return Work(
        id=work.id,
        title=work.title,
        author=work.author,
        source_language=work.source_language,
        target_language=work.target_language,
        source_file=work.source_file,
        source_sha256=work.source_sha256,
        chapters=kept,
        arcs=work.arcs,
    )


def _chapter_selection(work: Any, raw: Any) -> Any:
    """`chapters` sampling (pilot): first N chapters or explicit indices.

    Two accepted forms, never silently ignored: an integer (`20` =
    the first 20 chapters, `--chapters` of the CLI) or a list of indices
    (`[1, 2, 5]`, "chapters" field of the webui).
    """
    if not raw:
        return work
    if isinstance(raw, (list, tuple, set)):
        return _filter_chapters(work, {int(i) for i in raw})
    return _sampled_work(work, int(raw))


def _required_prepass_coverage(
    chapter_indexes: set[int], translate_options: dict[str, Any]
) -> set[int]:
    """Chapters whose text the pre-pass must have covered (BF-03).

    The bible serves the run translation: its coverage must suffice for the requested
    scope (`only_chapters` / `chapters` of the translation, otherwise the whole
    work). A sampled pre-pass that does not cover this scope is
    never "already done".
    """
    only = translate_options.get("only_chapters")
    if only:
        return {int(i) for i in only} & chapter_indexes
    sample = translate_options.get("chapters")
    if sample:
        if isinstance(sample, (list, tuple, set)):
            return {int(i) for i in sample} & chapter_indexes
        return set(sorted(chapter_indexes)[: int(sample)])
    return set(chapter_indexes)


async def run_ingest_stage(ctx: StageContext) -> dict[str, Any]:
    """Ingestion of a source file (params: `path`, `work_id`, `source_lang`,
    `target_lang`, `chapter_regex`, `relation`, `related_work_id`).

    `path` optional: defaults to the work's already registered source file
    (`works.source_file` -- webui case after an upload import); with an
    explicit `path` (new import), the languages come from the parameters or from
    auto-detection, otherwise from the work. Re-ingestion
    **replaces** the IR (chapters/segments recreated, translations and QA of the
    segments deleted). Progress is broadcast by `ingest_file`
    (`parsing` -> `building` -> `saving` -> `done`).
    `relation` / `related_work_id` (literary series): declaration
    `sequel`/`same_universe`/`prequel` toward the reference work, validated then
    recorded in `work_relations` (D1/D7).
    """
    from factory.db.orm import Work as WorkRow
    from factory.ingestion import pipeline as ingest_pipeline
    from factory.models.relations import RelationKind

    target_work_id = ctx.params.get("work_id") or ctx.work_id
    async with ctx.session_factory() as session:
        work_row = await session.get(WorkRow, target_work_id)
        path = ctx.params.get("path") or (work_row.source_file if work_row else None)
        if not path:
            raise ValueError(
                "paramètre `path` requis pour l'étape ingest : "
                f"aucun fichier source enregistré pour l'œuvre {target_work_id}"
            )
        if not Path(path).is_file():
            raise ValueError(f"fichier source introuvable : {path}")
        if ctx.params.get("path"):
            # New import: explicit languages, or auto-detection (never the
            # provisional value of the record created on receipt).
            source_lang = ctx.params.get("source_lang") or None
            target_lang = ctx.params.get("target_lang") or None
        else:
            # Re-ingestion: the work's recorded languages are authoritative.
            source_lang = work_row.source_language if work_row else None
            target_lang = work_row.target_language if work_row else None
        relation_raw = ctx.params.get("relation") or None
        relation = RelationKind(str(relation_raw)) if relation_raw else None
        work, report = await ingest_pipeline.ingest_file(
            session,
            Path(path),
            target_work_id,
            source_lang,
            target_lang,
            ctx.params.get("chapter_regex") or None,
            progress=_checkpointed_progress(ctx),
            relation=relation,
            related_work_id=(ctx.params.get("related_work_id") or None),
        )
        await session.commit()
    # The full report (provenance: encoding, fallback, supplied rule) is carried
    # by `jobs.result`: the GET endpoint rebuilds a report from the IR and
    # loses these fields (see `report.IngestionReport`).
    report_payload: dict[str, Any] = dict(asdict(report))
    report_payload.update(fatal=report.fatal, summary=report.summary(), title=work.title)
    return {
        "work_id": work.id,
        "title": work.title,
        "chapters": len(work.chapters),
        "summary": report.summary(),
        "report": report_payload,
    }


async def run_prepass_stage(ctx: StageContext) -> dict[str, Any]:
    """Corpus pre-pass (params: `concurrency`, `chapters` for the pilot,
    `no_inherit` to ignore series inheritance).

    Literary series: unless `no_inherit`, the lexicon of the declared reference
    work (`work_relations`) is inherited before extraction (idempotent)."""
    from factory.prepass import pipeline as prepass_pipeline

    settings = ctx.settings
    async with ctx.session_factory() as session:
        work = await persist.load_work(session, ctx.work_id)
        if work is None:
            raise ValueError(f"œuvre introuvable : {ctx.work_id}")
        work = _chapter_selection(work, ctx.params.get("chapters"))
        gateway = await ctx.gateway_factory(f"prepass-{ctx.work_id}")
        models = gateway.models
        result = await prepass_pipeline.run_prepass(
            session,
            ctx.session_factory,
            work,
            gateway,
            settings,
            models,
            concurrency=(
                int(ctx.params["concurrency"]) if ctx.params.get("concurrency") else None
            ),
            checkpoint=ctx.checkpoint,
            progress=ctx.progress,
            inherit=not bool(ctx.params.get("no_inherit")),
        )
        await session.commit()
    return {
        "work_id": result.work_id,
        "bible_version": result.bible_version,
        "entity_count": result.entity_count,
        "decision_count": result.decision_count,
        "collision_count": result.collision_count,
        "composite_issue_count": result.composite_issue_count,
        "degraded_folds": result.degraded_folds,
        "summary_chars_dropped": result.summary_chars_dropped,
        # Visible degradations (A-8, D-Q9): nothing degrades silently.
        "variant_pairs_dropped": result.variant_pairs_dropped,
        "unfound_forms": len(result.unfound_forms),
        "unfound_form_sample": result.unfound_forms[:10],
        "profile_fallbacks": result.profile_fallbacks,
    }


async def run_rename_stage(ctx: StageContext) -> dict[str, Any]:
    """Re-naming of historical "identity" decisions (naming plan N7).

    params: `invalidate` (default `true`) -- mark dependent chapters `stale`
    after re-deciding; `scope` (default `identity`) -- `undecided`
    names the entities without a current decision (N6, bulk action of the Bible
    screen). Idempotent selection: an entity already re-decided (`namer`,
    `council`, `human`, `inherited`) is skipped; the `namer` prompt absent from
    the current version degrades without writing (visible in `degradations`)."""
    from factory.bible import rename as rename_mod

    scope = str(ctx.params.get("scope", "identity"))
    if scope not in rename_mod.RENAME_SCOPES:
        raise ValueError(
            f"périmètre de re-nommage inconnu : {scope} "
            f"(attendus : {', '.join(rename_mod.RENAME_SCOPES)})"
        )
    async with ctx.session_factory() as session:
        work = await persist.load_work(session, ctx.work_id)
        if work is None:
            raise ValueError(f"œuvre introuvable : {ctx.work_id}")
        gateway = await ctx.gateway_factory(f"rename-{ctx.work_id}")
        result = await rename_mod.run_rename(
            session,
            ctx.session_factory,
            work,
            gateway,
            ctx.settings,
            gateway.models,
            invalidate=bool(ctx.params.get("invalidate", True)),
            scope=scope,
            checkpoint=ctx.checkpoint,
            progress=ctx.progress,
        )
        await session.commit()
    return result.to_dict()


async def run_translate_stage(ctx: StageContext) -> dict[str, Any]:
    """Translation (params: `only_chapters`, `segment_ids`, `force`, `delta_sweep`).

    Without `force`: idempotency skips finalized chapters -- only `stale` or
    missing segments are processed. With `force`: targeted re-translation
    (new `attempt`) of the segments of the selected chapters.
    `delta_sweep` (default `true`) cuts delta discovery (D-9) -- explicit
    opt-out of the per-chapter `extractor` sweep (cost of the initial backfill),
    announced in the report (`delta_sweep_skipped`).
    Durable mode (Temporal) is driven by the job manager bridge.
    """
    from factory.translation import pipeline as translation_pipeline

    settings = ctx.settings
    async with ctx.session_factory() as session:
        work = await persist.load_work(session, ctx.work_id)
        if work is None:
            raise ValueError(f"œuvre introuvable : {ctx.work_id}")
        # Delta date (D-9) computed on the full work, even when the
        # translation is bounded (`chapters` / `only_chapters`): the written
        # aliases are permanent and must not be dated from the window.
        full_work = work
        work = _chapter_selection(work, ctx.params.get("chapters"))
        only = ctx.params.get("only_chapters")
        if only:
            wanted = {int(i) for i in only}
            work = _filter_chapters(work, wanted)
        gateway = await ctx.gateway_factory(f"translate-{ctx.work_id}")
        models = gateway.models

        async def _metadata_step() -> None:
            """Metadata step (E-4): target title/author for DC export.

            Idempotent (key on source hash + prompt fingerprint): a
            re-run without change does not call the model again. LLM errors
            propagated -- the job replays them, the already committed translation holds.
            """
            from factory.translation import metadata as metadata_step

            await metadata_step.translate_work_metadata(
                session,
                gateway,
                models,
                work_id=work.id,
                title=work.title,
                author=work.author or "",
                source_language=work.source_language,
                target_language=work.target_language,
            )

        if bool(ctx.params.get("force")):
            requested_segments = ctx.params.get("segment_ids")
            segment_ids = (
                [str(segment_id) for segment_id in requested_segments]
                if requested_segments is not None
                else [s.id for c in work.chapters for s in c.segments]
            )
            summary = await translation_pipeline.retranslate_segments(
                session,
                ctx.session_factory,
                work,
                gateway,
                settings,
                models,
                segment_ids,
                checkpoint=ctx.checkpoint,
                progress=ctx.progress,
                job_id=ctx.job_id,
            )
            await session.commit()
            await _metadata_step()
            return {
                "work_id": ctx.work_id,
                "chapters": len(work.chapters),
                "total_segments": summary["segments"],
                "total_accepted": summary.get("accepted", 0),
                "total_flagged": summary.get("flagged", 0),
                "total_repairs": 0,
                "second_chance_used": 0,
                "second_chance_attempts": 0,
                "second_chance_cost_usd": 0.0,
                "missing": summary["missing"],
            }
        # Cost of the second chance of the **current** job: delta on the shared run
        # `translate-{work_id}` -- the calls of previous jobs of the same work
        # must not inflate the cost at the expense of the per-job counters
        # (`second_chance_used` / `second_chance_attempts`), otherwise the three
        # ablation fields contradict each other on a resume or a re-run.
        _sc_calls_before, sc_cost_before = await role_usage(
            session, run_id=f"translate-{ctx.work_id}", role=SECOND_CHANCE_ROLE
        )
        result = await translation_pipeline.run_translation(
            session,
            ctx.session_factory,
            work,
            gateway,
            settings,
            models,
            checkpoint=ctx.checkpoint,
            progress=ctx.progress,
            delta_work=full_work,
            delta_sweep=bool(ctx.params.get("delta_sweep", True)),
            job_id=ctx.job_id,
        )
        _sc_calls, sc_cost_after = await role_usage(
            session, run_id=f"translate-{ctx.work_id}", role=SECOND_CHANCE_ROLE
        )
        sc_cost_usd = sc_cost_after - sc_cost_before
        await session.commit()
        await _metadata_step()
    return {
        "work_id": result.work_id,
        "chapters": len(result.chapters),
        "total_segments": result.total_segments,
        "total_accepted": result.total_accepted,
        "total_flagged": result.total_flagged,
        "total_repairs": result.total_repairs,
        "second_chance_used": result.total_second_chance,
        "second_chance_attempts": result.total_second_chance_attempts,
        "second_chance_cost_usd": sc_cost_usd,
        # Visible degradations (A-8, D-Q9): seam skipped (single-arc work)
        # and languages served by the `other` fallback profile.
        "seam_skipped": result.seam_skipped,
        "profile_fallbacks": result.profile_fallbacks,
        # D-9: delta discovery report (never silent).
        "delta_new_entities": len(result.delta_new_entities),
        "delta_sweep_failures": len(result.delta_sweep_failures),
        "delta_sweep_skipped": result.delta_sweep_skipped,
        "delta_invalidated_chapters": result.delta_invalidated_chapters,
        # Delta re-translation (one bounded pass): chapters actually
        # re-translated and segments covered. The accepted/flagged totals carry
        # the final lines, not the cumulative of the two passes.
        "delta_retranslated_chapters": result.delta_retranslated_chapters,
        "delta_retranslation_segments": result.delta_retranslation_segments,
    }


def _export_params_key(params: dict[str, Any]) -> str:
    """Key of the export options that commit the output (glossary, notes, directory)."""
    glossary = bool(params.get("glossary", True))
    notes = bool(params.get("notes", False))
    output = str(params.get("output_dir") or "")
    return f"glossary={int(glossary)}|notes={int(notes)}|output={output}"


def _naive_utc(value: datetime | None) -> datetime | None:
    """Comparison of stored timestamps (SQLite naive, PostgreSQL UTC)."""
    if value is None:
        return None
    return value.replace(tzinfo=None) if value.tzinfo is not None else value


# Final translations: what the audit and export consider "translated".
FINAL_TRANSLATION_STATUSES = ("accepted", "flagged")


async def _work_inputs_stamp(
    session: AsyncSession, work_id: str, *, params_key: str = ""
) -> str:
    """Fingerprint of the audit and export inputs ("already done" vs "to redo").

    Invariant 9: data tables are **append-only** -- counting the
    rows (plus `works.ingested_at`, which changes on each IR replacement)
    distinguishes exactly "no input changed" from "inputs modified".
    `params_key` embeds the options that commit the output: an export
    requested with other options is never "already done".
    """
    from sqlalchemy import func, select

    from factory.db.orm import (
        AddressRule,
        Alias,
        Chapter,
        CharacterFact,
        Entity,
        EntityRelation,
        Segment,
        SegmentTerm,
        StyleGuide,
        TermDecision,
        Translation,
    )
    from factory.db.orm import (
        Work as WorkRow,
    )

    segments = (
        select(Segment.id).join(Chapter, Segment.chapter_id == Chapter.id).where(Chapter.work_id == work_id)
    )

    def _via_entity(model: Any, link: Any) -> Any:
        return select(model.id).join(Entity, link == Entity.id).where(Entity.work_id == work_id)

    scoped: list[Any] = [
        select(Entity.id).where(Entity.work_id == work_id),
        _via_entity(Alias, Alias.entity_id),
        _via_entity(TermDecision, TermDecision.entity_id),
        _via_entity(CharacterFact, CharacterFact.entity_id),
        _via_entity(EntityRelation, EntityRelation.subject_id),
        _via_entity(AddressRule, AddressRule.entity_a),
        select(StyleGuide.id).where(StyleGuide.work_id == work_id),
        segments,
        select(SegmentTerm.id).where(SegmentTerm.segment_id.in_(segments)),
        select(Translation.id).where(Translation.segment_id.in_(segments)),
    ]
    parts: list[str] = []
    for stmt in scoped:
        count = (
            await session.execute(select(func.count()).select_from(stmt.subquery()))
        ).scalar_one()
        parts.append(str(int(count)))
    max_translation_id = (
        await session.execute(select(func.max(Translation.id)).where(Translation.segment_id.in_(segments)))
    ).scalar_one_or_none()
    parts.append(str(int(max_translation_id or 0)))
    ingested_at = (
        await session.execute(select(WorkRow.ingested_at).where(WorkRow.id == work_id))
    ).scalar_one_or_none()
    parts.append(str(_naive_utc(ingested_at)))
    return f"v1:{'|'.join(parts)}|{params_key}"


async def _last_inputs_stamp(session: AsyncSession, work_id: str, stage: str) -> str | None:
    """Last fingerprint recorded by a successful execution of `stage`.

    Read from `jobs.result` (runner summary, standalone execution or within a
    pipeline): it is the trace of "what has already been done".
    """
    from sqlalchemy import select

    from factory.db.orm import Job

    rows = (
        (
            await session.execute(
                select(Job).where(Job.work_id == work_id, Job.status == "done").order_by(Job.id)
            )
        )
        .scalars()
        .all()
    )
    best: str | None = None
    for job in rows:
        result = job.result or {}
        if job.stage == stage:
            stamp = result.get("inputs")
        elif job.stage == "pipeline":
            entry = (result.get("results") or {}).get(stage)
            stamp = entry.get("inputs") if isinstance(entry, dict) else None
        else:
            continue
        if isinstance(stamp, str):
            best = stamp
    return best


async def _prepass_frozen_after(
    session: AsyncSession, work_id: str, ingested_at: datetime | None, required_chapters: set[int]
) -> bool:
    """Is the pre-pass already frozen with sufficient coverage (BF-03)?

    Freezing (`_freeze`) only happens at the end of a successful pre-pass: an
    interrupted pre-pass has no manifest and will be resumed, not redone.
    A manifest earlier than the IR replacement (`works.ingested_at`) no longer
    covers the current text: the pre-pass becomes due again.

    The manifest coverage (`runs.coverage`, indices of sampled
    chapters) must include `required_chapters` (the scope translated by
    the requested run): a pilot pre-pass over a subset is never
    "already done" for a run that translates more -- and a manifest without
    coverage (earlier than the field) either, its extent is unknown.
    """
    from sqlalchemy import or_, select

    from factory.db.orm import Run

    rows = (
        (
            await session.execute(
                select(Run).where(
                    or_(
                        Run.id == f"prepass-{work_id}",
                        Run.id.like(f"prepass-{work_id}#%"),
                    ),
                    Run.status == "frozen",
                )
            )
        )
        .scalars()
        .all()
    )
    threshold = _naive_utc(ingested_at)
    for run in rows:
        finished = _naive_utc(run.finished_at)
        if finished is not None and (threshold is None or finished >= threshold):
            if run.coverage is None:
                continue
            covered = {int(i) for i in run.coverage}
            if required_chapters <= covered:
                return True
    return False


async def _translation_pending(
    session: AsyncSession, work_id: str, *, second_chance_model: str | None = None
) -> bool:
    """Is there translation work left? (same selection as `run_translation`).

    Yes if there is an `ingested`/`stale` chapter or a segment without a final
    translation (`accepted`/`flagged`) -- otherwise the stage would run for nothing: its
    idempotency keys would skip everything.

    `second_chance_model` (second-chance gate open): a finalized `flagged`
    window without any line from the dedicated model remains **due** (the deferred phase
    of an interrupted run did not happen) -- without this signal, the stage would be skipped
    and the attempt lost (invariant 9: one attempt per window, never two).
    """
    from sqlalchemy import and_, exists, func, not_, select

    from factory.db.orm import Chapter, Segment, Translation

    todo = (
        await session.execute(
            select(func.count(Chapter.id)).where(
                Chapter.work_id == work_id, Chapter.status.in_(("ingested", "stale"))
            )
        )
    ).scalar_one()
    if todo:
        return True
    missing = (
        await session.execute(
            select(func.count(Segment.id))
            .join(Chapter, Segment.chapter_id == Chapter.id)
            .outerjoin(
                Translation,
                and_(
                    Translation.segment_id == Segment.id,
                    Translation.status.in_(FINAL_TRANSLATION_STATUSES),
                ),
            )
            .where(Chapter.work_id == work_id, Translation.id.is_(None))
        )
    ).scalar_one()
    if int(missing) > 0:
        return True
    if second_chance_model:
        # Chapter whose current lines are all `flagged`, without a line from the
        # second-chance model: the window remains due. An edit or a
        # human draft (open unflagged line) removes it from the queue.
        has_flagged = (
            select(Translation.id)
            .join(Segment, Segment.id == Translation.segment_id)
            .where(Segment.chapter_id == Chapter.id, Translation.status == "flagged")
        )
        has_other_open = (
            select(Translation.id)
            .join(Segment, Segment.id == Translation.segment_id)
            .where(
                Segment.chapter_id == Chapter.id,
                Translation.status.in_(persist.OPEN_STATUSES),
                Translation.status != "flagged",
            )
        )
        has_sc = (
            select(Translation.id)
            .join(Segment, Segment.id == Translation.segment_id)
            .where(Segment.chapter_id == Chapter.id, Translation.model == second_chance_model)
        )
        pending_sc = (
            await session.execute(
                select(func.count(Chapter.id)).where(
                    Chapter.work_id == work_id,
                    exists(has_flagged),
                    not_(exists(has_other_open)),
                    not_(exists(has_sc)),
                )
            )
        ).scalar_one()
        return int(pending_sc) > 0
    return False


async def _translation_has_stale_window(
    session: AsyncSession,
    work_id: str,
    *,
    models: ModelsConfig,
    settings: Settings,
) -> bool:
    """Does a finalized chapter have a stale `context_hash` (seam to re-sew)?

    The `stale` queue covers bible invalidation; a seam whose upstream
    changed during a resume is not marked `stale` and yet its text
    is no longer served by the current context. Same rule as the CLI/Temporal
    fixpoint (`_is_finalized`): windows are replayed, and the stage can
    only be skipped if no hash diverges. A missing pre-pass leaves the
    outcome to the translation stage (it will fail explicitly), not to a silent
    skip.
    """
    from factory.audit.invalidation import find_stale_chapters
    from factory.context.alias_index import AliasIndex

    bible = await persist.load_bible(session, work_id)
    if bible is None:
        return False
    translator_cfg = models.roles.get("translator")
    if translator_cfg is None:
        # No configured model: windows cannot be replayed (and the
        # translation will fail explicitly). Does not mask a silent skip.
        return False
    alias_index = AliasIndex([(a.alias_form, a.entity_id) for a in bible.aliases])
    stale = await find_stale_chapters(
        session,
        work_id,
        bible,
        alias_index,
        translator_cfg,
        settings.prompts_version,
    )
    return bool(stale)


async def run_audit_stage(ctx: StageContext) -> dict[str, Any]:
    """Per-work consistency audit + closed loop (M4, G-1).

    The deterministic audit reports; `blocking` discrepancies that carry a
    segment are **targeted**-invalidated, re-translated then re-audited (bounded by
    `audit_max_rounds`, stop if discrepancies no longer decrease). Rounds are
    persisted in `audit_findings`. Before the audit, the entities discovered by
    delta during translation and still undecided are decided by the
    namer (automatic routing, invariant 2; explicit failure if the namer leaves them
    undecided). Fine progress (W6): one step per chapter for
    the checks, `tu/vous` phase, then one phase per correction round. A
    `blocking` discrepancy still present at the end of the loop raises `AuditIncomplete`: the
    job fails explicitly instead of being marked `done` with an inconclusive audit
    (finding w002).
    """
    from factory.audit import closed_loop
    from factory.bible import rename as rename_mod
    from factory.prepass.delta import delta_undecided_entity_ids

    async with ctx.session_factory() as session:
        bible = await persist.load_bible(session, ctx.work_id)
        if bible is None:
            raise ValueError(f"bible introuvable pour l'œuvre {ctx.work_id} (pré-passe requis)")
        work = await persist.load_work(session, ctx.work_id)
        if work is None:
            raise ValueError(f"œuvre introuvable : {ctx.work_id}")

        async def _gateway() -> Any:
            return await ctx.gateway_factory(f"audit-{ctx.work_id}")

        # Global audit gauge: the checks are replayed after each correction
        # round; the counter must never go back nor change stage.
        audit_overall = {"current": 0, "total": 0}

        async def _audit_progress(event: dict[str, Any]) -> None:
            await ctx.checkpoint()
            payload = dict(event)
            overall = payload.get("overall")
            if isinstance(overall, dict):
                if overall.get("label") == "audit":
                    audit_overall["total"] = max(
                        audit_overall["total"], int(overall.get("total") or 0)
                    )
                audit_overall["current"] = max(
                    audit_overall["current"], int(overall.get("current") or 0)
                )
            if audit_overall["total"] > 0:
                payload["overall"] = counter(
                    min(audit_overall["current"], audit_overall["total"]),
                    audit_overall["total"],
                    "segments",
                    "audit",
                )
            await ctx.progress(payload)

        # Delta -> namer automatic routing (invariants 2/6): entities
        # discovered during translation are decided **before** the audit.
        # Zero entity = zero call (no gateway built); a replay
        # re-decides nothing; a silent namer raises an explicit error.
        if await delta_undecided_entity_ids(session, ctx.work_id):
            naming_gateway = await _gateway()
            naming = await rename_mod.name_delta_entities(
                session,
                ctx.session_factory,
                work,
                naming_gateway,
                ctx.settings,
                naming_gateway.models,
                checkpoint=ctx.checkpoint,
                progress=_audit_progress,
            )
            await session.commit()
        else:
            naming = rename_mod.DeltaNamingResult()

        result = await closed_loop.run_audit_correction(
            session,
            ctx.session_factory,
            ctx.work_id,
            ctx.settings,
            _gateway,
            checkpoint=ctx.checkpoint,
            progress=_audit_progress,
            job_id=ctx.job_id,
        )
        await session.commit()
    # An audit job cannot be `done` with unresolved `blocking`
    # discrepancies (finding w002): the bounded loop did what it could
    # (targeted invalidation, re-translation, re-audit); the final state is an explicit
    # failure, never a misleading `done`. Warnings remain reported.
    if result.unresolved_findings:
        raise AuditIncomplete(
            f"audit incomplet : {result.unresolved_findings} écart(s) blocking "
            f"non résolu(s), {len(result.unresolved)} segment(s) ciblé(s), "
            f"{result.rounds} ronde(s), arrêt « {result.stop_reason} »"
        )
    # Inputs fingerprint **after** the loop: the correction changes the
    # translations, hence the state on which the audit concluded. A following
    # execution on this same state skips the stage (`_work_inputs_stamp`).
    async with ctx.session_factory() as session:
        inputs = await _work_inputs_stamp(session, ctx.work_id)
    await _report(
        ctx,
        "audit",
        1,
        1,
        f"{len(result.findings)} signalement(s), {result.rounds} ronde(s)",
        overall=(
            counter(
                min(audit_overall["current"], audit_overall["total"]),
                audit_overall["total"],
                "segments",
                "audit",
            )
            if audit_overall["total"] > 0
            else counter(result.segments_checked, result.segments_checked, "segments", "audit")
        ),
        task=counter(result.rounds, max(1, result.rounds), "rounds", "audit_correction"),
    )
    return {
        "work_id": result.work_id,
        "segments_checked": result.segments_checked,
        "findings": len(result.findings),
        "finding_kinds": sorted({finding.kind for finding in result.findings}),
        "rounds": result.rounds,
        "repaired_segments": len(result.repaired_segments),
        "unresolved": len(result.unresolved),
        "remaining_blocking": result.unresolved_findings,
        # Delta -> namer routing executed before the audit (zero = no call).
        "delta_named_entities": naming.renamed,
        "delta_naming_remaining": naming.not_renamed,
        "inputs": inputs,
    }


async def run_export_stage(ctx: StageContext) -> dict[str, Any]:
    """EPUB + bilingual JSONL export (params: `glossary`, `notes`, `output_dir`).

    `output_dir` is relative to the artifact repository (never an arbitrary path);
    default `artifacts/export`. `notes` (E-5) adds the "Notes" appendix
    (paratext removed at ingestion, not translated).
    """
    from factory.export import epub as epub_mod

    settings = ctx.settings
    artifacts_dir = Path(settings.artifacts_dir).resolve()
    raw_dir = ctx.params.get("output_dir")
    if raw_dir:
        output_dir = (artifacts_dir / str(raw_dir)).resolve()
        try:
            output_dir.relative_to(artifacts_dir)
        except ValueError as exc:
            raise ValueError(
                "paramètre `output_dir` hors du dépôt d'artefacts (chemin relatif attendu)"
            ) from exc
    else:
        output_dir = artifacts_dir / "export"
    glossary = bool(ctx.params.get("glossary", True))
    notes = bool(ctx.params.get("notes", False))
    async with ctx.session_factory() as session:
        # Validity trace ("already done and still valid"): the options
        # that commit the output are part of the fingerprint.
        inputs = await _work_inputs_stamp(
            session, ctx.work_id, params_key=_export_params_key(ctx.params)
        )
        result = await epub_mod.build_epub(
            session,
            ctx.work_id,
            output_dir,
            glossary=glossary,
            notes=notes,
            progress=_checkpointed_progress(ctx),
        )
        await session.commit()
    await _report(ctx, "export", 1, 1, f"{result.chapter_count} chapitre(s)")
    return {
        "work_id": result.work_id,
        "epub_path": str(result.epub_path),
        "jsonl_path": str(result.jsonl_path),
        "epub_artifact": artifact_id(result.epub_path, settings.artifacts_dir),
        "jsonl_artifact": artifact_id(result.jsonl_path, settings.artifacts_dir),
        "chapter_count": result.chapter_count,
        "segment_count": result.segment_count,
        "inputs": inputs,
    }


async def run_bench_stage(ctx: StageContext) -> dict[str, Any]:
    """Bench (W6, params: `sample_size`, `is_witness`, `probe_size`).

    Stratified sample + contamination probes + extrapolation -- same
    pipeline as `translate-factory bench`, controllable as a job (pause/resume).
    """
    from factory.evaluation import bench as bench_mod

    settings = ctx.settings
    sample_size = int(ctx.params.get("sample_size", bench_mod.DEFAULT_SAMPLE_SIZE))
    probe_size = int(ctx.params.get("probe_size", bench_mod.DEFAULT_PROBE_SIZE))
    async with ctx.session_factory() as session:
        work = await persist.load_work(session, ctx.work_id)
        if work is None:
            raise ValueError(f"œuvre introuvable : {ctx.work_id}")
        gateway = await ctx.gateway_factory(f"bench-{ctx.work_id}")
        models = gateway.models
        result = await bench_mod.run_bench(
            session,
            ctx.session_factory,
            work,
            gateway,
            settings,
            models,
            sample_size=sample_size,
            is_witness=bool(ctx.params.get("is_witness", False)),
            probe_size=probe_size,
            progress=_checkpointed_progress(ctx),
        )
        await session.commit()
    await _report(ctx, "banc", 1, 1, "extrapolation calculée")
    return result.as_dict()


StageRunner = Callable[[StageContext], Awaitable[dict[str, Any]]]

# Production order of the full pipeline (`stage.pipeline`): `bench` is
# outside the chain (evaluation, not production). `ingest` is only chained if
# the work has no chapter yet (see `pipeline_plan`).
PIPELINE_STAGES: tuple[str, ...] = ("ingest", "prepass", "translate", "audit", "export")


@dataclass
class PipelinePlan:
    """Chain plan of the full pipeline.

    The plan describes **which stages are candidates** (ingestion only
    for an empty work), the options of each stage, and the coverage scope
    required from the pre-pass. Skips ("already done and valid") are **not**
    frozen here: they are recomputed at each stage from the current
    database state (`pipeline_stage_skip_reason`), because an executed stage
    changes the inputs of the next ones (translation -> audit/export).
    """

    work_id: str
    stages: list[str]
    options: dict[str, dict[str, Any]]
    translate_options: dict[str, Any]
    force_all: bool
    chapter_count: int
    ingested_at: datetime | None
    required_prepass: set[int]
    skipped: list[str]

    def stage_params(self, stage: str) -> dict[str, Any]:
        """Parameters passed to the standalone stage (nested form of the pipeline)."""
        if stage == "translate":
            return dict(self.translate_options)
        return dict(self.options.get(stage, {}))


async def pipeline_plan(
    session_factory: async_sessionmaker[AsyncSession],
    work_id: str,
    params: dict[str, Any] | None,
) -> PipelinePlan:
    """Compute the chain plan from the database state (no frozen skip).

    `force` (relaunch) is propagated to `translate` and neutralizes all skips
    (except `ingest`): the plan carries this flag, the skip evaluation
    (`pipeline_stage_skip_reason`) respects it. The durable mode of `translate`
    (`temporal`) is **accepted**: in sequence, the stage is an ordinary job and
    the coordinator waits for its final state (see `JobManager.start_sequence`).
    """
    raw = dict(params or {})
    options: dict[str, dict[str, Any]] = {
        stage: dict(raw[stage])
        for stage in PIPELINE_STAGES
        if isinstance(raw.get(stage), dict)
    }
    translate_options = dict(options.get("translate", {}))
    force_all = bool(raw.get("force"))
    if force_all:
        translate_options.setdefault("force", True)

    from sqlalchemy import select

    from factory.db.orm import Chapter
    from factory.db.orm import Work as WorkRow

    async with session_factory() as session:
        chapter_indexes = {
            int(i)
            for i in (
                await session.execute(select(Chapter.index).where(Chapter.work_id == work_id))
            ).scalars()
        }
        ingested_at = (
            await session.execute(select(WorkRow.ingested_at).where(WorkRow.id == work_id))
        ).scalar_one_or_none()
    chapter_count = len(chapter_indexes)
    # Coverage required from the pre-pass (BF-03): the scope that this run
    # actually translates -- a sampled bible that does not cover it is
    # never "already done".
    required_prepass = _required_prepass_coverage(chapter_indexes, translate_options)
    stages = [stage for stage in PIPELINE_STAGES if stage != "ingest" or chapter_count == 0]
    skipped = ["ingest"] if chapter_count > 0 else []
    return PipelinePlan(
        work_id=work_id,
        stages=stages,
        options=options,
        translate_options=translate_options,
        force_all=force_all,
        chapter_count=chapter_count,
        ingested_at=ingested_at,
        required_prepass=required_prepass,
        skipped=skipped,
    )


async def pipeline_stage_skip_reason(
    plan: PipelinePlan,
    session_factory: async_sessionmaker[AsyncSession],
    stage: str,
    *,
    settings: Settings,
) -> str | None:
    """Skip reason if the stage is already done and still valid, otherwise `None`.

    Single source of skips, shared by in-process execution
    (`run_pipeline_stage`, compatibility) and the sequence of ordinary jobs
    (`JobManager.start_sequence`). The read is done **at the stage time**:
    the `audit`/`export` inputs include the translations that
    the previous stage has just written.
    """
    if plan.force_all:
        return None
    if stage == "prepass":
        async with session_factory() as session:
            frozen = await _prepass_frozen_after(
                session, plan.work_id, plan.ingested_at, plan.required_prepass
            )
        return "déjà fait et valide" if frozen else None
    if stage == "translate":
        if plan.translate_options.get("force") or plan.translate_options.get("only_chapters"):
            return None
        from factory.translation import pipeline as translation_pipeline

        async with session_factory() as session:
            models = await effective_models(session)
            sc_cfg = translation_pipeline._second_chance_cfg(models, settings)
            pending = await _translation_pending(
                session,
                plan.work_id,
                second_chance_model=sc_cfg.spec if sc_cfg else None,
            )
            if not pending:
                # Resume: a seam whose upstream changed is not `stale`
                # in the DB; the resume plan must still replay it
                # (never stale text served as "up to date").
                pending = await _translation_has_stale_window(
                    session, plan.work_id, models=models, settings=settings
                )
        return None if pending else "toutes les traductions sont à jour"
    if stage in ("audit", "export"):
        key = (
            _export_params_key(plan.options.get("export", {})) if stage == "export" else ""
        )
        async with session_factory() as session:
            current = await _work_inputs_stamp(session, plan.work_id, params_key=key)
            last = await _last_inputs_stamp(session, plan.work_id, stage)
        return "aucune entrée changée depuis la dernière exécution" if last == current else None
    return None


async def run_pipeline_stage(ctx: StageContext) -> dict[str, Any]:
    """Full in-process pipeline: chains the stages, **stops at the first error**.

    Compatibility: the webui now goes through the sequence of ordinary jobs
    (`JobManager.start_sequence`); this runner remains the executable of the `pipeline`
    stage for direct calls (CLI, tests) and shares exactly the
    same plan/skip logic (`pipeline_plan` / `pipeline_stage_skip_reason`).

    **Never a restart from scratch**: a stage already done and still valid is
    *skipped* (mentioned in `skipped` of the report) -- only what remains runs.
    - `ingest`: skipped as soon as the work has chapters (re-ingestion
      **replaces** the IR and destroys translations, never automatic);
    - `prepass`: skipped if the bible is already frozen for the current IR
      (`prepass-<work>` manifest, `_prepass_frozen_after`);
    - `translate`: skipped if nothing remains to translate (`_translation_pending`,
      same selection as `run_translation`) -- a final translation is
      never redone, only a `stale` or missing segment is touched up;
    - `audit` / `export`: skipped if their inputs have not changed since their
      last successful execution (`_work_inputs_stamp` / `_last_inputs_stamp`).

    params:
    - `<stage>`: dict of parameters passed to this stage alone
      (`{"translate": {"force": true}, "export": {"glossary": false}}`);
    - `force` (relaunch): propagated to `translate` **and** neutralizes all
      skips -- the chain then re-executes each stage (except `ingest`);
    - `translate.force` / `translate.only_chapters`: force the execution of
      `translate` even without pending work.

    Durable mode (`translate` -> `temporal`) does not apply to an **in-process**
    chain: the `translate` stage must be launched alone
    (or the job sequence, which accepts `temporal`) -- explicit refusal, never
    a silent fallback.
    """
    runners = ctx.runners if ctx.runners is not None else REGISTRY
    raw_translate = (ctx.params or {}).get("translate")
    if isinstance(raw_translate, dict) and raw_translate.get("temporal"):
        raise ValueError(
            "pipeline complet : le mode durable (`temporal`) ne s'applique pas à un "
            "enchaînement en processus — lancer l'étape `translate` seule (ou la "
            "séquence de jobs) pour l'activer"
        )
    plan = await pipeline_plan(ctx.session_factory, ctx.work_id, ctx.params)
    missing = [stage for stage in plan.stages if stage not in runners]
    if missing:
        raise ValueError(f"étape(s) indisponible(s) dans le pipeline : {', '.join(missing)}")

    results: dict[str, Any] = {}
    executed: list[str] = []
    skipped: list[str] = list(plan.skipped)
    for index, stage in enumerate(plan.stages, start=1):
        await ctx.checkpoint()
        if ctx.model_guard is not None:
            await ctx.model_guard.check(ctx.session_factory)
        reason = await pipeline_stage_skip_reason(
            plan, ctx.session_factory, stage, settings=ctx.settings
        )
        if reason is not None:
            skipped.append(stage)
            await _report(ctx, stage, index, len(plan.stages), f"sautée — {reason}")
            continue
        await _report(ctx, stage, index, len(plan.stages))
        sub_ctx = replace(ctx, params=plan.stage_params(stage))
        try:
            results[stage] = await runners[stage](sub_ctx)
        except (JobCanceled, asyncio.CancelledError):
            raise
        except Exception as exc:  # noqa: BLE001 -- a stage failure interrupts the chain
            message = str(exc) or exc.__class__.__name__
            raise RuntimeError(f"pipeline interrompu à l'étape `{stage}` : {message}") from exc
        executed.append(stage)
    await _report(ctx, "done", len(plan.stages), len(plan.stages))
    summary: dict[str, Any] = {
        "work_id": ctx.work_id,
        "steps": len(executed),
        "results": results,
    }
    if ctx.model_guard is not None:
        summary["model_switches"] = ctx.model_guard.model_switches
        if ctx.model_guard.divergences:
            summary["model_drift"] = ctx.model_guard.divergences
    if executed:
        summary["completed"] = " → ".join(executed)
    if skipped:
        summary["skipped"] = ", ".join(skipped)
    return summary


REGISTRY: dict[str, StageRunner] = {
    "ingest": run_ingest_stage,
    "prepass": run_prepass_stage,
    "rename": run_rename_stage,
    "translate": run_translate_stage,
    "audit": run_audit_stage,
    "export": run_export_stage,
    "bench": run_bench_stage,
    "pipeline": run_pipeline_stage,
}
