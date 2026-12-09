"""Pre-pass, orchestration: map -> reduce -> mechanical candidates -> style -> naming -> review -> freeze.

Bible v0 freeze: version + run manifest (models, prompts, config, Git commit)
for reproducibility and ablations (invariant 9).
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from factory.config import Settings
from factory.db.orm import CharacterFact, Entity, Run, StyleGuide, TermDecision, utcnow
from factory.db.orm import Work as WorkRow
from factory.languages import fallback_language_codes
from factory.llm.client import LlmGateway, litellm_version, prompt_fingerprint
from factory.llm.roles import ModelsConfig, ModelWindowLimits, without_thinking
from factory.models.ir import Work
from factory.models.prepass import ChapterExtraction
from factory.orchestration.progress import counter, enrich, progress_event
from factory.prepass import map as map_mod
from factory.prepass import naming as naming_mod
from factory.prepass import nomenclature
from factory.prepass import reduce as reduce_mod
from factory.prepass import review as review_mod
from factory.prepass import style_guide as style_mod
from factory.prepass import summaries as summaries_mod
from factory.provenance import git_commit as _git_commit
from factory.translation_policy import name_policy_fingerprint


@dataclass
class PrepassResult:
    work_id: str
    bible_version: int
    entity_count: int
    decision_count: int
    collision_count: int
    #: Composite entity inconsistencies left as-is after the council (N4):
    #: visible in the summary, resubmitted on the next run.
    composite_issue_count: int
    run_id: str
    #: Synthesis summaries mechanically bounded (output over budget): the
    #: degradation is visible in the job summary (invariant 9).
    degraded_folds: int = 0
    #: Characters removed by the fallback bound of the folds (D-7/A-8): the
    #: mechanical fallback is measured, not only signaled.
    summary_chars_dropped: int = 0
    #: Visible degradations (D-Q9, A-8): variant pairs **without verdict**
    #: (leftover of batch processing, D-3 -- never merged), extracted forms not
    #: found in the text, and languages served by the fallback profile `other`.
    variant_pairs_dropped: int = 0
    unfound_forms: list[str] = field(default_factory=list)
    profile_fallbacks: dict[str, str] = field(default_factory=dict)


def _run_id(work: Work) -> str:
    return f"prepass-{work.id}"


async def _persist_reduction(
    session: AsyncSession,
    work: Work,
    entities: list[reduce_mod.ResolvedEntity],
    extractions: dict[int, ChapterExtraction],
) -> None:
    """Persist the reduction, **one transaction per family**.

    The families are idempotent (projection rebuild or append-only) and do not
    depend on a strict transactional order: each family is committed before the
    next. A crash leaves the already finished families acquired (partial progress
    assumed) and the faulty family is cancelled by the session rollback: never a
    half-written family. The resume replays without duplicate from the persisted
    data.

    This split also bounds the duration of the SQLite write lock: a single family
    in progress at a time, never all the reduction writes.
    """
    await reduce_mod.persist_entities(session, work, entities)
    await session.commit()
    await reduce_mod.persist_facts(session, work, extractions, entities)
    await session.commit()
    await reduce_mod.persist_person_markers(session, work, extractions, entities)
    await session.commit()
    await reduce_mod.persist_address_rules(session, work, extractions, entities)
    await session.commit()
    await reduce_mod.persist_relations(session, work, extractions, entities)
    await session.commit()
    await reduce_mod.persist_risks(session, work, extractions)
    await session.commit()


async def run_prepass(
    session: AsyncSession,
    session_factory: async_sessionmaker[AsyncSession],
    work: Work,
    gateway: LlmGateway,
    settings: Settings,
    models: ModelsConfig,
    *,
    concurrency: int | None = None,
    checkpoint: Callable[[], Awaitable[None]] | None = None,
    progress: Callable[[dict[str, Any]], Awaitable[None]] | None = None,
    inherit: bool = True,
) -> PrepassResult:
    """Full pre-pass. `checkpoint` (D-W3): cooperative pause between units (each
    chapter of the map, then each phase) -- never in the middle of a unit.
    `progress` (W6): progress `{phase, current, total, message}` **per phase**:
    each request type restarts from zero, one step per chapter on the map, per
    fold call on the summaries, per validation call on the reduction, one unit
    per simple phase. Each finished unit is persisted along the way (commit): a
    stop then a resume replays from the `llm_calls` cache without regenerating
    (invariant 6).
    `concurrency`: phase parallelism (independent units in parallel: chapters of
    the map, arc folds, validations, review batches, disagreements) -- default
    `settings.llm_phase_concurrency`, 0 = unlimited; the global cap of in-flight
    requests remains `FACTORY_LLM_MAX_CONCURRENCY` and the rate
    `llm_rate_limit_per_second`.
    """
    if concurrency is None:
        concurrency = settings.llm_phase_concurrency

    async def _tick() -> None:
        if checkpoint is not None:
            await checkpoint()

    # Per-phase progress: `current`/`total` remain at the scale of the current
    # phase (compatibility of historical clients). The structured counters add a
    # global gauge (extracted chapters / total) and a task gauge (current
    # sub-phase).
    chapters_total = len(work.chapters)
    chapters_done = 0

    def _overall() -> dict[str, Any]:
        return counter(chapters_done, chapters_total, "chapters", "prepass")

    async def _report(
        phase: str,
        current: int,
        total: int,
        message: str = "",
        *,
        task_label: str | None = None,
        task_unit: str | None = None,
    ) -> None:
        if progress is not None:
            task = counter(current, total, task_unit, task_label) if task_label else None
            await progress(
                progress_event(phase, current, total, message, overall=_overall(), task=task)
            )

    async def _map_progress(event: dict[str, Any]) -> None:
        nonlocal chapters_done
        # Map events already at the phase scale (processed chapters).
        chapters_done = max(chapters_done, int(event.get("current") or 0))
        if progress is not None:
            await progress(
                enrich(
                    event,
                    overall=_overall(),
                    task=counter(
                        int(event.get("current") or 0),
                        int(event.get("total") or chapters_total),
                        "chapters",
                        "map",
                    ),
                )
            )

    async def _child_progress(event: dict[str, Any]) -> None:
        if progress is not None:
            await progress(enrich(event, overall=_overall()))

    prompt_version = settings.prompts_version
    # Effective identifiers (model + reasoning): enter the idempotency keys --
    # changing `thinking`/`reasoning_effort` re-processes the role (invariant 6).
    extractor_model = models.get("extractor").spec
    analyst_model = models.get("analyst").spec
    # **Without reasoning trace** variant of the `analyst` role: fallback for a
    # truncated call (the trace can loop in repetition: w009, 21/10). It is a
    # different call, so it carries its own idempotency key (invariant 6).
    analyst_model_plain = without_thinking(models.get("analyst")).spec
    council_model = models.get("council").spec
    # Nomenclature review: distinct role from `judge` (small model dedicated to
    # translation, high volume). The bible review concerns terminology decisions
    # and belongs to the most capable model; without this role, it would fall
    # back to `judge` -- a 4B on the step that "deserves the largest QA
    # investment" (AGENTS.md). `judge` fallback for earlier configurations, which
    # do not define this role.
    reviewer_role = "reviewer" if "reviewer" in models.roles else "judge"
    reviewer_model = models.get(reviewer_role).spec
    # **Folding** role (hierarchical summaries): the synthesis does not need a
    # long reasoning trace, and this trace is the measured vector of generation
    # loops (w009, 21/10: 80,840 characters of trace in repetition, output
    # truncated at 16,384 tokens, pre-pass failed). Distinct role from `analyst`,
    # which keeps thinking for the scene analysis. `analyst` fallback for earlier
    # configurations.
    summarizer_role = "summarizer" if "summarizer" in models.roles else "analyst"
    summarizer_model = models.get(summarizer_role).spec
    # **Editorial naming** role (naming plan N2/D-N2): settles the entities
    # without a mechanical rule. Optional -- it is not part of the required roles
    # ("ready"): without assignment, naming falls back to `analyst`.
    namer_role = "namer" if "namer" in models.roles else "analyst"
    namer_model = models.get(namer_role).spec
    run_id = _run_id(work)

    # 0. Cross-work inheritance (literary series): idempotent copy of the
    # reference work lexicon (aliases, decisions, facts, matrix, guide) before
    # extraction -- `reduce` preserves the inherited entities from pruning and
    # `persist_decisions` does not re-settle an already inherited decision: the
    # continuity of the lexicon between volumes is guaranteed (D2/D3,
    # invariant 2).
    if inherit:
        from factory.bible.inherit import refresh_inheritance

        inheritance = await refresh_inheritance(session, work.id)
        if inheritance.reports:
            await session.commit()
            await _report(
                "héritage",
                1,
                1,
                ", ".join(
                    f"{r.kind.value} de {r.related_work_id} "
                    f"({r.entities} entités, {r.decisions} décisions)"
                    for r in inheritance.reports
                ),
                task_label="heritage",
                task_unit="steps",
            )
        # The name policy may have been inherited in the same transaction: the
        # in-memory `work` (loaded before the inheritance) must see it for the
        # naming of this run, otherwise the first heir volume would name under
        # `auto`.
        work_row = await session.get(WorkRow, work.id)
        if work_row is not None:
            work.translation_policy = work_row.translation_policy

    # 0bis. Visible degradation (A-8, D-Q9): languages served by the fallback
    # profile `other` -- identity typography, no T-V rule, no word boundaries.
    # Announced at map launch: it conditions all the prompts, then carried by the
    # job summary.
    profile_fallbacks = fallback_language_codes(
        source=work.source_language, target=work.target_language
    )
    map_message = "extraction par chapitre"
    if profile_fallbacks:
        detail = ", ".join(
            f"{role} ({code})" for role, code in sorted(profile_fallbacks.items())
        )
        map_message += f" · repli de profil other actif : {detail}"

    # 1. Map: structured extraction per chapter (parallelized, or per batch if batch).
    # Series context (S12.1): the summary of the reference work is **read
    # through** (never copied) and enters the extraction input -- dedicated prompt
    # `prompts/v6/extract.md` and idempotency key. Outside a series, the global
    # version and the prompt remain unchanged (targeted invalidation,
    # invariant 6).
    series_state = await map_mod.load_series_context(session, work.id)
    series = series_state.context
    if series_state.missing_related_work_id is not None:
        reason = "résumé vide" if series_state.degradation == "empty" else "résumé absent"
        map_message += (
            f" · contexte série indisponible ({reason} pour "
            f"{series_state.missing_related_work_id})"
        )
    if series is not None:
        map_message += f" · contexte série {series.ref_id}@v{series.version} ({series.kind.value})"
    extract_prompt_version = (
        map_mod.EXTRACT_PROMPT_VERSION if series is not None else prompt_version
    )
    # Versioned system prompt (`prompts/{version}/extract.md`): a text change
    # carries a different prompt version (idempotency keys).
    system_prompt = map_mod.system_prompt_for(
        settings.prompts_dir,
        extract_prompt_version,
        work.source_language,
        work.target_language,
        series_context=series,
    )
    extract_prompt_fingerprint = prompt_fingerprint(system_prompt)
    await _report(
        "map", 0, len(work.chapters), map_message, task_label="map", task_unit="chapters"
    )
    # Unit path only: the in-house batch client is removed (appendix 1e).
    extractions = await map_mod.map_work(
        gateway,
        session_factory,
        work,
        prompt_version=extract_prompt_version,
        model=extractor_model,
        concurrency=concurrency,
        system_prompt=system_prompt,
        series=series,
        checkpoint=checkpoint,
        progress=_map_progress if progress is not None else None,
    )
    # The map covered all chapters (including those served from cache): the
    # global gauge never remains stuck below the total.
    chapters_done = max(chapters_done, chapters_total)
    # A-8 (D-Q9): reduction degradations visible in the summary -- extracted forms
    # not found in the text (extraction hallucinations); the variant leftover
    # (D-3) is measured after the reduction itself.
    unfound = reduce_mod.unfound_forms(work, extractions)

    # 2. Hierarchical summaries: reduction chapter -> arc -> work (invariant 3).
    await _tick()
    total_folds = await summaries_mod.summary_fold_plan(session, work)
    await _report(
        "résumés",
        0,
        total_folds,
        "réduction chapitre → arc → œuvre",
        task_label="summaries",
        task_unit="calls",
    )
    done_folds = 0

    async def _fold_progress(message: str) -> None:
        nonlocal done_folds
        done_folds += 1
        await _report(
            "résumés",
            done_folds,
            total_folds,
            message,
            task_label="summaries",
            task_unit="calls",
        )

    arc_outcome = await summaries_mod.build_arc_summaries(
        gateway,
        session,
        work,
        prompt_version=prompt_version,
        model=summarizer_model,
        role=summarizer_role,
        progress=_fold_progress,
        session_factory=session_factory,
        concurrency=concurrency,
    )
    work_outcome = await summaries_mod.build_work_summary(
        gateway,
        session,
        work,
        prompt_version=prompt_version,
        model=summarizer_model,
        role=summarizer_role,
        progress=_fold_progress,
        session_factory=session_factory,
        concurrency=concurrency,
    )
    degraded_folds = arc_outcome.degraded + work_outcome.degraded
    summary_chars_dropped = arc_outcome.dropped_chars + work_outcome.dropped_chars
    await session.commit()
    if degraded_folds:
        await _report(
            "résumés",
            done_folds,
            total_folds,
            f"{degraded_folds} résumé(s) borné(s) (sortie hors budget, "
            f"{summary_chars_dropped} caractères retirés)",
            task_label="summaries",
            task_unit="calls",
        )

    # 3. Reduce: entity resolution, frequencies, first appearance.
    # "Variant validation" / "type validation" segments emitted by
    # `resolve_entities`: one step per LLM call, reset per request type (like the
    # map and the summaries).
    await _tick()
    entities = await reduce_mod.resolve_entities(
        gateway,
        session,
        work,
        extractions,
        prompt_version=prompt_version,
        model=analyst_model,
        model_plain=analyst_model_plain,
        progress=_child_progress,
        session_factory=session_factory,
        concurrency=concurrency,
    )
    await _report(
        "réduction",
        0,
        1,
        "persistance des entités et faits",
        task_label="reduction",
        task_unit="steps",
    )
    await _persist_reduction(session, work, entities, extractions)
    reduce_message = "persistance des entités et faits"
    variant_pairs_dropped = entities.reliquat
    if variant_pairs_dropped or unfound:
        parts: list[str] = []
        if variant_pairs_dropped:
            parts.append(
                f"{variant_pairs_dropped} paire(s) de variantes "
                "sans verdict (reliquat, jamais fusionnées)"
            )
        if unfound:
            parts.append(f"{len(unfound)} forme(s) extraite(s) introuvable(s) dans le texte")
        reduce_message += " · dégradations : " + " ; ".join(parts)
    # Commit **before** any progress report: `jobs.progress` is written on
    # another connection -- during the transaction, SQLite would block it
    # (shared lock = deadlock on timeout).
    await session.commit()
    await _report(
        "réduction", 1, 1, reduce_message, task_label="reduction", task_unit="steps"
    )

    # 3b. Fact sheet fold (D-5): cap K, superseded contradictions.
    folded_facts = await reduce_mod.fold_facts(
        gateway,
        session,
        work,
        entities,
        prompt_version=prompt_version,
        model=analyst_model,
        model_plain=analyst_model_plain,
        progress=_child_progress,
        session_factory=session_factory,
        concurrency=concurrency,
    )
    if folded_facts:
        await session.commit()
        await _report(
            "réduction",
            1,
            1,
            f"{folded_facts} fait(s) replié(s) (fiches bornées)",
            task_label="reduction",
            task_unit="steps",
        )

    # 4. Nomenclature: mechanical candidates by decreasing frequency. Since D-N2,
    # the mechanical form is a **candidate** (indicative form and variants) and the
    # normal path does not persist it as a decision: the `namer` settles at step
    # 5bis. If the namer prompt is absent, the degraded fallback explicitly
    # persists the mechanical proposals (visible load, step 5bis).
    await _tick()
    await _report(
        "nomenclature",
        0,
        1,
        "candidats mécaniques (non décidés)",
        task_label="nomenclature",
        task_unit="steps",
    )
    proposals = nomenclature.build_decisions(entities, work.source_language)
    namer_prompt = naming_mod.namer_system_prompt(
        settings.prompts_dir, prompt_version, work.source_language, work.target_language
    )
    decisions: list[nomenclature.NomenclatureDecision]
    if namer_prompt is None:
        await nomenclature.persist_decisions(session, work, proposals)
        decisions = nomenclature.decided_decisions(proposals)
    else:
        # No mechanical decision is written: an entity not settled by the namer
        # remains undecided, never an implicit "keep" (D-N1).
        decisions = []
    # A decision already **inherited** from a series work or **human** is never
    # re-read: the review (review -> council) only revises the local part -- the
    # lexicon of the previous volume decides (invariant 2), the human edition
    # always wins (D-N6/D-N8); the local divergence remains a human act.
    final_eids = set(
        (
            await session.execute(
                select(TermDecision.entity_id)
                .join(Entity, TermDecision.entity_id == Entity.id)
                .where(
                    Entity.work_id == work.id,
                    TermDecision.auteur.in_(("human", "inherited")),
                )
            )
        ).scalars()
    )
    if final_eids:
        decisions = [
            d
            for d in decisions
            if reduce_mod.entity_id(work.id, d.entity.canonical_form) not in final_eids
        ]
    await session.commit()
    await _report("nomenclature", 1, 1, task_label="nomenclature", task_unit="steps")

    # 5. Style guide (role analyst).
    await _tick()
    await _report(
        "style guide", 0, 1, "rédaction du guide", task_label="style", task_unit="steps"
    )
    await style_mod.build_style_guide(
        gateway,
        session,
        work,
        extractions,
        prompt_version=prompt_version,
        model=analyst_model,
        model_plain=analyst_model_plain,
    )
    await session.commit()
    await _report("style guide", 1, 1, task_label="style", task_unit="steps")

    # 5bis. Editorial naming (role `namer`, naming plan N2/D-N2): all the still
    # undecided entities are settled by the namer, not only those that no
    # mechanical rule settled (the mechanical form is only a candidate, D-N2).
    # Human/inherited decisions remain out of scope (D-N8). Naming comes **after**
    # the style guide (the batch header embeds it) and **before** the review: the
    # review, at full coverage since N3, re-reads the namer decisions and routes
    # by risk.
    await _tick()
    if namer_prompt is None:
        # Visible degradation (D-Q9): the prompts version does not embed
        # `namer.md`. The fallback persists the mechanical candidates of step 4
        # and submits them to the review; the degraded state is announced without
        # ambiguity.
        await _report(
            "nommage",
            0,
            0,
            f"prompt namer absent de prompts/{prompt_version} : décisions "
            "mécaniques persistées (repli dégradé, non éditorial)",
            task_label="naming",
            task_unit="calls",
        )
    else:
        naming_decisions = await naming_mod.name_entities(
            gateway,
            session,
            work,
            entities,
            system_prompt=namer_prompt,
            prompt_version=prompt_version,
            model=namer_model,
            role=namer_role,
            checkpoint=checkpoint,
            progress=_child_progress,
            session_factory=session_factory,
            concurrency=concurrency,
        )
        await session.commit()
        # The review receives the namer decisions; an entity it omits remains
        # explicitly undecided (D-N1), never a silent mechanical fallback.
        decisions = decisions + naming_decisions

    # 6. Cross review (2nd family) at full coverage + council: risk-based routing
    # (N3/D-N6) -- disagreements, unconfirmed keepings, low confidence,
    # collisions. "Review" segments (per decision batch) / "arbitration" /
    # "persistence" emitted by `review_decisions` (each unit committed along the
    # way).
    await _tick()
    outcome = await review_mod.review_decisions(
        gateway,
        session,
        work,
        decisions,
        prompt_version=prompt_version,
        reviewer_model=reviewer_model,
        reviewer_role=reviewer_role,
        council_model=council_model,
        max_decisions=settings.review_max_decisions,
        confidence_threshold=settings.naming_confidence_threshold,
        progress=_child_progress,
        session_factory=session_factory,
        concurrency=concurrency,
    )
    await session.commit()

    # 7. Bible v0 freeze + manifest.
    await _tick()
    await _report("gel", 0, 1, "gel de la bible v0", task_label="freeze", task_unit="steps")
    bible_version, run_entry_id = await _freeze(
        session,
        work,
        settings,
        models,
        run_id,
        extract_prompt_version,
        series_state=series_state,
        extract_prompt_fingerprint=extract_prompt_fingerprint,
    )
    run_id = run_entry_id
    await session.commit()
    await _report("gel", 1, 1, task_label="freeze", task_unit="steps")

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
        composite_issue_count=len(outcome.remaining_composite_issues),
        run_id=run_id,
        degraded_folds=degraded_folds,
        summary_chars_dropped=summary_chars_dropped,
        variant_pairs_dropped=variant_pairs_dropped,
        unfound_forms=unfound,
        profile_fallbacks=profile_fallbacks,
    )


async def _freeze(
    session: AsyncSession,
    work: Work,
    settings: Settings,
    models: ModelsConfig,
    run_id: str,
    extract_prompt_version: str,
    *,
    series_state: map_mod.SeriesContextState | None = None,
    extract_prompt_fingerprint: str | None = None,
) -> tuple[int, str]:
    """Freeze the bible: **append-only** journal of run manifests (invariant 9).

    One row per distinct manifest (models, prompts, config, commit, bible
    version): a replay with an identical manifest is idempotent (no duplicate), a
    different manifest is **appended** -- never overwritten. The run history is
    kept for ablations. The manifest `bible_version` is the one that actually
    feeds the `context_hash` (max of the decision and style guide versions, same
    notion as `persist.load_bible`) -- no more hard-coded value.

    Returns `(bible_version, journal entry id)`.
    """
    bible_version = await _bible_version(session, work.id)
    fields = _manifest_fields(
        models,
        settings,
        bible_version,
        work,
        extract_prompt_version,
        series_state=series_state,
        extract_prompt_fingerprint=extract_prompt_fingerprint,
    )
    prefix = f"{run_id}#"
    rows = (
        (await session.execute(select(Run).where(or_(Run.id == run_id, Run.id.like(f"{prefix}%")))))
        .scalars()
        .all()
    )
    # Run lineage: `run_id`, then `run_id#n` for the following manifests.
    journal = [r for r in rows if r.id == run_id or r.id.startswith(prefix)]
    for row in journal:
        if _same_manifest(row, fields):
            return bible_version, row.id
    # Max suffix + 1: never reuse a number (PK), even after a gap in the
    # numbering.
    next_n = 1
    for row in journal:
        suffix = row.id[len(prefix) :] if row.id.startswith(prefix) else None
        if suffix is not None and suffix.isdigit():
            next_n = max(next_n, int(suffix) + 1)
    entry_id = f"{run_id}#{next_n}"
    session.add(Run(id=entry_id, finished_at=utcnow(), **fields))
    await session.flush()
    return bible_version, entry_id


async def _bible_version(session: AsyncSession, work_id: str) -> int:
    """Effective bible version: max of the decision, guide and fact versions.

    Same notion as `persist.load_bible` -- the manifest version is the one that
    enters the `context_hash` (invariant 6): an added or revised fact must make it
    move.
    """
    max_decision = (
        await session.execute(
            select(func.max(TermDecision.version))
            .join(Entity, TermDecision.entity_id == Entity.id)
            .where(Entity.work_id == work_id)
        )
    ).scalar_one_or_none()
    max_style = (
        await session.execute(
            select(func.max(StyleGuide.version)).where(StyleGuide.work_id == work_id)
        )
    ).scalar_one_or_none()
    max_fact = (
        await session.execute(
            select(func.max(CharacterFact.version))
            .join(Entity, CharacterFact.entity_id == Entity.id)
            .where(Entity.work_id == work_id)
        )
    ).scalar_one_or_none()
    return max(int(max_decision or 0), int(max_style or 0), int(max_fact or 0))


def _manifest_fields(
    models: ModelsConfig,
    settings: Settings,
    bible_version: int,
    work: Work,
    extract_prompt_version: str,
    *,
    series_state: map_mod.SeriesContextState | None = None,
    extract_prompt_fingerprint: str | None = None,
) -> dict[str, object]:
    # Enriched manifest (section 3.2): `backend_id` (stable id, D-M8) and complete
    # request settings; **without** `fallback` (appendix 1a -- the fallback model
    # is removed). Old manifests (with `fallback`) remain readable.
    # Namer resolution **identical** to the run (`run_prepass`): the manifest
    # carries the effective spec, including for the `analyst` fallback.
    namer_role = "namer" if "namer" in models.roles else "analyst"
    namer_model = models.get(namer_role).spec
    config: dict[str, object] = {
        "budget_usd": settings.budget_usd,
        "arc_concurrency": settings.arc_concurrency,
        # Pinned SDK version: the drift of a version bump becomes visible in
        # provenance (section 5.5, safeguard 3).
        "litellm": litellm_version(),
        # Editorial naming (N5/D-N2): the effective spec of the namer -- the
        # configured `namer` role or the `analyst` fallback -- and its prompt
        # version (already carried by `prompts_version`) bind the decisions.
        # `mode="namer_all"`: all undecided entities go to the namer, the
        # mechanical candidates are never persisted alone.
        "naming": {
            "role": namer_role,
            "model": namer_model,
            "input_version": naming_mod.NAMING_INPUT_VERSION,
            "mode": "namer_all",
            "candidate_version": nomenclature.MECHANICAL_CANDIDATE_VERSION,
            # Name translation policy: a fingerprint in the manifest forces a new
            # pre-pass when it changes. Already decided entities remain outside
            # the namer scope (invariant 2): only the decisions not taken are
            # replayed.
            "policy": name_policy_fingerprint(work.translation_policy),
        },
    }
    # Series context (S12.1): the extraction prompt version, the reference and
    # the version of the read-through summary, as well as the fingerprint of the
    # effective prompt are carried in the manifest (provenance, invariant 9). A
    # new summary version or a prompt edit thus forces a new journal entry. A
    # series relation without usable context (missing or empty summary) is also
    # traced: the degradation becomes durable, not only a progress message.
    # Outside a series, the manifest remains identical.
    if series_state is not None and series_state.context is not None:
        series = series_state.context
        config["extract_prompt_version"] = extract_prompt_version
        config["series_context"] = {
            "ref_id": series.ref_id,
            "version": series.version,
            "kind": series.kind.value,
        }
        if extract_prompt_fingerprint is not None:
            config["extract_prompt_fingerprint"] = extract_prompt_fingerprint
    elif series_state is not None and series_state.degradation is not None:
        config["series_degradation"] = {
            "related_work_id": series_state.missing_related_work_id,
            "reason": series_state.degradation,
        }
    return {
        "models": {
            role: {
                "backend_id": cfg.backend_id,
                "model": cfg.model,
                "thinking": cfg.thinking,
                "reasoning_effort": cfg.reasoning_effort,
                "reasoning_budget": cfg.reasoning_budget,
                "max_token": cfg.max_token,
                "output_mode": cfg.output_mode,
                "window_limits": models.window_limits.get(role, ModelWindowLimits()).to_dict(),
            }
            for role, cfg in models.roles.items()
        },
        "prompts_version": settings.prompts_version,
        "bible_version": bible_version,
        "config": config,
        "config_version": models.version,
        "git_commit": _git_commit(),
        "status": "frozen",
        # Real coverage of the freeze (BF-03): index of the chapters sampled by
        # this pre-pass. A manifest **without** coverage (earlier than this field)
        # is never taken for a complete pre-pass -- its extent is unknown. The
        # "already done" criterion compares this coverage to the requested run
        # (`_prepass_frozen_after`).
        "coverage": sorted(c.index for c in work.chapters),
    }


def _same_models_manifest(stored: object, current: object) -> bool:
    """Tolerate the addition of `window_limits` to manifests earlier than 26/10.

    The metadata is additive: its absence in a historical row must not create a
    duplicate during a replay with unchanged configuration. As soon as a row
    carries the field, it is compared normally.
    """
    if not isinstance(stored, dict) or not isinstance(current, dict):
        return stored == current
    if stored.keys() != current.keys():
        return False
    for role, current_cfg in current.items():
        stored_cfg = stored[role]
        if (
            isinstance(stored_cfg, dict)
            and isinstance(current_cfg, dict)
            and "window_limits" not in stored_cfg
        ):
            current_cfg = {key: value for key, value in current_cfg.items() if key != "window_limits"}
        if stored_cfg != current_cfg:
            return False
    return True


def _same_manifest(row: Run, fields: dict[str, object]) -> bool:
    stored_config = row.config
    current_config = fields["config"]
    # Additive tolerance: manifests earlier than the name policy do not have
    # `naming.policy`. Existing works (NULL = auto) must not replay their pre-pass
    # only because of this field.
    if (
        isinstance(stored_config, dict)
        and isinstance(current_config, dict)
        and isinstance(stored_config.get("naming"), dict)
        and isinstance(current_config.get("naming"), dict)
        and "policy" not in stored_config["naming"]
    ):
        stored_config = {
            **stored_config,
            "naming": {
                **stored_config["naming"],
                "policy": current_config["naming"].get("policy"),
            },
        }
    return bool(
        _same_models_manifest(row.models, fields["models"])
        and row.prompts_version == fields["prompts_version"]
        and row.bible_version == fields["bible_version"]
        and stored_config == current_config
        and row.config_version == fields["config_version"]
        and row.git_commit == fields["git_commit"]
        and row.status == fields["status"]
        and row.coverage == fields["coverage"]
    )
