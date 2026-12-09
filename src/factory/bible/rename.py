"""Migration of "identity" bibles: renaming of non-decisions (N7).

Bibles frozen before N1 carry `auteur="nomenclature"` fallbacks,
strategy "identity" - **non-decisions** persisted then applied as
mandatory terminology (invariant 2). This migration corrects them on
request, idempotent and append-only:

1. `rename_preview`: selection of the **current** identity decisions and
   impact preview **without writing** (same mechanics as
   `bible.edit.impact_preview`, invariants 2/6);
2. `run_rename`: the namer re-decides each entity in **v+1**
   (`rename_entities`, the history remains, D-N8), the targeted review
   (reviewer -> council, risk-based routing N3) re-reads **these decisions
   alone**, then `invalidate_stale` marks the dependent chapters.

Selection safety: `load_bible` only re-reads one decision per entity -
the **last version**. An entity already re-decided (`namer`, `council`,
`human` or `inherited`) is never re-selected (D-N8): the command is
idempotent by construction, a replay only re-pays for what remains.

Scopes (N6): `identity` migrates the historical fallbacks above;
`undecided` names the entities **without a current decision** - the mass action
"rerun naming on the undecided" of the Bible screen. Same chain
(namer -> targeted review -> invalidation), same idempotence: a named entity
leaves the scope on replay, a `human`/`inherited` entity (decided) never
enters it (D-N8).
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from factory.audit.invalidation import find_stale_chapters, invalidate_stale
from factory.bible.edit import alias_index_of
from factory.config import Settings
from factory.db import persist
from factory.db.orm import Segment
from factory.llm.client import LlmGateway
from factory.llm.config_store import effective_models
from factory.llm.roles import ModelsConfig
from factory.models.bible import Bible
from factory.models.bible import Entity as BibleEntity
from factory.models.bible import TermDecision as TermDecisionModel
from factory.models.ir import Work
from factory.orchestration.errors import NamingIncomplete
from factory.prepass import naming as naming_mod
from factory.prepass import nomenclature as nomenclature_mod
from factory.prepass import review as review_mod
from factory.prepass.reduce import ResolvedEntity

#: Renaming scopes (N6): `identity` = current "identity" fallbacks
#: (N7); `undecided` = entities without a current decision. The parameter lives in
#: the job options (`params.scope`) and the web preview (`?scope=`).
RENAME_SCOPES: tuple[str, ...] = ("identity", "undecided")

#: Selection pair: the current decision (`identity`) or `None` (`undecided`
#: - the entity has no decision, that is what the run fills in).
ScopePair = tuple[TermDecisionModel | None, BibleEntity]


def _validate_scope(scope: str) -> None:
    """An unknown scope never silently falls back to `identity`."""
    if scope not in RENAME_SCOPES:
        raise ValueError(f"périmètre de re-nommage inconnu : {scope}")


@dataclass(frozen=True)
class RenamePreview:
    """Renaming preview: selection + impact, **without writing** (N7.4)."""

    work_id: str
    #: Current "identity" entities (fallback decision to re-decide)
    selected: int
    #: `{entity_id, canonical_form, target_form, version}` per selected entity
    entities: list[dict[str, Any]] = field(default_factory=list)
    #: Translated chapters whose fingerprint would change (upper bound, N7.4)
    chapter_count: int = 0
    segment_count: int = 0
    stale_chapters: list[int] = field(default_factory=list)


@dataclass
class RenameResult:
    """Renaming summary (jobs `rename`, CLI, webui)."""

    work_id: str
    #: "identity" entities selected before the run
    selected: int
    #: Aggregated bible version **after** the run (max of live versions)
    bible_version: int = 0
    #: Entities re-decided by the namer (v+1 written)
    renamed: int = 0
    #: Scope entities left as is: silent namer or discarded form
    not_renamed: int = 0
    #: Council corrections on the targeted review
    corrections: int = 0
    remaining_collisions: int = 0
    remaining_composite_issues: int = 0
    #: Chapters marked `stale` (re-translation queue, invariant 6)
    stale_chapters: list[int] = field(default_factory=list)
    segment_count: int = 0
    #: Visible degradations (A-8/D-Q9): nothing degrades silently
    degradations: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        """Serializable summary (`jobs.result`, identical CLI/webui)."""
        return {
            "work_id": self.work_id,
            "selected": self.selected,
            "bible_version": self.bible_version,
            "renamed": self.renamed,
            "not_renamed": self.not_renamed,
            "corrections": self.corrections,
            "remaining_collisions": self.remaining_collisions,
            "remaining_composite_issues": self.remaining_composite_issues,
            "stale_chapters": len(self.stale_chapters),
            "stale_sample": self.stale_chapters[:10],
            "segment_count": self.segment_count,
            "degradations": self.degradations,
        }


def identity_selection(bible: Bible) -> list[tuple[TermDecisionModel, BibleEntity]]:
    """**Current** "identity" fallback decisions (N7.1, D-N1/D-N8).

    `load_bible` only re-reads per entity the decision of highest version: the
    "last version" criterion is carried by the loader, not by a dedicated
    query - a more recent `human`, `inherited`, `namer` or `council` decision
    excludes the entity from renaming (never re-decided). Stable sort by
    entity ID (invariant 1).
    """
    entities = {e.id: e for e in bible.entities}
    out: list[tuple[TermDecisionModel, BibleEntity]] = []
    for d in bible.decisions:
        if d.auteur != "nomenclature" or d.strategie != nomenclature_mod.IDENTITY_STRATEGY:
            continue
        entity = entities.get(d.entity_id)
        if entity is not None:
            out.append((d, entity))
    return sorted(out, key=lambda pair: pair[0].entity_id)


def undecided_selection(bible: Bible) -> list[BibleEntity]:
    """Entities **without a current decision** (N6, "rerun naming").

    `load_bible` exposes only one decision per entity (the last version):
    those absent from `bible.decisions` are the undecided ones - a `human`,
    `inherited`, `namer`, `council` or mechanical entity is decided and
    never enters this scope (D-N8). Stable sort by ID (invariant 1).
    """
    decided = {d.entity_id for d in bible.decisions}
    return sorted(
        (e for e in bible.entities if e.id not in decided),
        key=lambda e: e.id,
    )


def scope_selection(
    bible: Bible,
    scope: str,
    *,
    entity_ids: set[str] | None = None,
) -> list[ScopePair]:
    """Current selection of the requested scope (source of truth: `load_bible`).

    `entity_ids` bounds the selection to a subset (automatic routing of the delta
    entities at the end of translation) without changing the public scopes:
    `None` keeps the historical behavior of manual jobs.
    """
    _validate_scope(scope)
    if scope == "identity":
        selection: list[ScopePair] = list(identity_selection(bible))
    else:
        selection = [(None, e) for e in undecided_selection(bible)]
    if entity_ids is not None:
        selection = [(d, e) for d, e in selection if e.id in entity_ids]
    return selection


def _simulated_bible(bible: Bible, selection: list[ScopePair]) -> Bible:
    """Worst-case simulated bible (preview, N7.4/N6) - without writing.

    `identity`: the target forms are not yet known (the namer
    decides) - the scope entities become undecided at rendering (the
    placeholder rendered by `assembler._block_entities`), and the version pre-bump
    (same mechanics as `edit._with_decision`) makes the fingerprint bifurcate
    for any chapter mentioning a selected entity: the bound is
    conservative, the actual invalidation (after writing) remains exact.

    `undecided`: the upcoming v1 is simulated by a **placeholder** decision
    (canonical form, the only neutral material available without the namer) - the
    rendering leaves the undecided placeholder and the entity ref goes `v: 0 -> 1`
    (`assembler`), so any chapter mentioning a selected entity is
    counted; the others are not (the bible version does not move as long
    as a decision already exists elsewhere; a blank bible goes 0 -> 1).
    """
    modified = bible.model_copy(deep=True)
    if any(d is None for d, _ in selection):
        # `undecided`: placeholder v1 (canonical form, neutral material
        # without the namer) - the simulation ID never leaves this computation.
        placeholders = [
            TermDecisionModel(
                id=f"sim:{entity.id}",
                entity_id=entity.id,
                target_form=entity.canonical_form,
                strategie="keep",
                justification="",
                version=1,
                auteur="namer",
            )
            for _d, entity in selection
        ]
        modified.decisions = list(modified.decisions) + placeholders
        modified.version = max(bible.version, 1)
        return modified
    selected_ids = {d.entity_id for d, _ in selection if d is not None}
    modified.decisions = [
        d for d in modified.decisions if d.entity_id not in selected_ids
    ]
    modified.version = max(
        bible.version, max((d.version for d, _ in selection if d is not None), default=0) + 1
    )
    return modified


async def _segment_count(session: AsyncSession, work_id: str, chapters: list[int]) -> int:
    """Number of segments of the listed chapters (same query as `edit.py`)."""
    if not chapters:
        return 0
    chapter_ids = [f"{work_id}.c{index:04d}" for index in chapters]
    count = (
        await session.execute(select(func.count(Segment.id)).where(Segment.chapter_id.in_(chapter_ids)))
    ).scalar_one()
    return int(count)


def _resolved_scope(
    bible: Bible, selection: list[ScopePair]
) -> list[ResolvedEntity]:
    """Rebuild the scope's `ResolvedEntity` from the aggregated bible.

    Usual naming starts from freshly reduced entities; the migration must
    restart from the database. `frequency` is the frequency of the entity's most
    frequent alias - an observable proxy of the chapter frequency (the
    exact value is not persisted per entity): it only orders the
    batches, deterministically (invariant 1). The chapter ranges per
    form are not kept in the DB: each alias is dated by its
    `from_chapter`, the alias table is the exact matching (invariant 3) and the
    actual occurrences are recomputed by the namer.
    """
    by_entity: dict[str, list[str]] = {}
    frequency: dict[str, int] = {}
    for a in bible.aliases:
        forms = by_entity.setdefault(a.entity_id, [])
        if a.alias_form not in forms:
            forms.append(a.alias_form)
        frequency[a.entity_id] = max(frequency.get(a.entity_id, 0), a.frequency)
    out: list[ResolvedEntity] = []
    for _d, entity in selection:
        first = entity.first_chapter or 1
        forms = by_entity.get(entity.id) or [entity.canonical_form]
        out.append(
            ResolvedEntity(
                canonical_form=entity.canonical_form,
                type=entity.type,
                first_chapter=first,
                revealed_at_chapter=entity.revealed_at_chapter or first,
                frequency=frequency.get(entity.id, 1),
                chapters=[first],
                aliases={form: [first] for form in forms},
            )
        )
    return sorted(out, key=lambda e: (-e.frequency, e.canonical_form))


def _retained_forms(bible: Bible, selected_ids: set[str]) -> dict[str, str]:
    """Target forms already taken by entities **outside the scope** (N7.2).

    These forms bound the namer's coherence (header "decisions already
    settled") and exclude collisions; the scope's forms are
    replaced, they do not count as taken. The "identity" fallback
    justification is never presented to the namer (acquiescence bias, D-N5).
    """
    return {
        d.target_form: d.strategie or ""
        for d in bible.decisions
        if d.entity_id not in selected_ids
    }


async def rename_preview(
    session: AsyncSession, work_id: str, settings: Settings, *, scope: str = "identity"
) -> RenamePreview | None:
    """Renaming preview: selection + impact, **without writing** (N7.4/N6).

    Return `None` if the work is not found. The impact is the **upper bound**
    of the chapters/segments that would become `stale`: the new forms are
    unknown before the namer, the simulation (`_simulated_bible`) removes the
    identity decisions (`identity`) or adds the placeholder v1
    (`undecided`) and pre-bumps the bible version.
    """
    _validate_scope(scope)
    bible = await persist.load_bible(session, work_id)
    if bible is None:
        return None
    selection = scope_selection(bible, scope)
    if not selection:
        return RenamePreview(work_id=work_id, selected=0)
    translator_cfg = (await effective_models(session)).get("translator")
    modified = _simulated_bible(bible, selection)
    stale = await find_stale_chapters(
        session, work_id, modified, alias_index_of(bible), translator_cfg, settings.prompts_version
    )
    return RenamePreview(
        work_id=work_id,
        selected=len(selection),
        entities=[
            {
                "entity_id": entity.id,
                "canonical_form": entity.canonical_form,
                "target_form": d.target_form if d is not None else None,
                "version": d.version if d is not None else 0,
            }
            for d, entity in selection
        ],
        chapter_count=len(stale),
        segment_count=await _segment_count(session, work_id, stale),
        stale_chapters=stale,
    )


async def run_rename(
    session: AsyncSession,
    session_factory: async_sessionmaker[AsyncSession] | None,
    work: Work,
    gateway: LlmGateway,
    settings: Settings,
    models: ModelsConfig,
    *,
    invalidate: bool = True,
    scope: str = "identity",
    entity_ids: set[str] | None = None,
    checkpoint: Callable[[], Awaitable[None]] | None = None,
    progress: Callable[[dict[str, Any]], Awaitable[None]] | None = None,
    concurrency: int | None = None,
    resolve_collisions: bool = False,
) -> RenameResult:
    """Full renaming (N7.2-N7.5, N6): selection -> namer v+1 -> targeted review -> invalidation.

    The history is never deleted (append-only, invariant 9); an entity
    already re-decided is skipped by the selection (idempotent, N7.5); the
    targeted review re-reads the new decisions **alone** with the same risk
    routing as the pre-pass (N3); invalidation recomputes the fingerprints on
    the rewritten bible (invariant 6). Assumed gaps: the collisions and
    composite inconsistencies are evaluated in the re-read scope (the next
    pre-pass run finds the full coverage again).

    `scope`: `identity` (current "identity" fallbacks, N7) or `undecided`
    (entities without a current decision, N6 - the namer writes their v1).
    `entity_ids`: internal bound to a subset of the scope (automatic delta
    routing); never exposed as a job option.
    `resolve_collisions`: automatic routing of `delta` entities (w003) -
    a target form collision no longer discards the decision, it is kept
    and marked in the justification (deterministic rank) then submitted to the council;
    the namer always finishes on its scope. Never enabled for manual jobs
    (historical behavior kept).
    """
    _validate_scope(scope)
    if concurrency is None:
        concurrency = settings.llm_phase_concurrency
    prompt_version = settings.prompts_version
    if scope == "undecided":
        empty_message = "aucune entité non décidée à nommer"
        miss_message = "{n} entité(s) non décidée(s) à nommer"
        not_renamed_message = (
            "{n} entité(s) restée(s) non décidée(s) "
            "(namer muet, forme vide ou collision) — re-sélectionnées au run suivant"
        )
        naming_message = "nommage des entités non décidées"
    else:
        empty_message = "aucune décision « identité » de repli à re-trancher"
        miss_message = "{n} entité(s) « identité » à re-trancher"
        not_renamed_message = (
            "{n} entité(s) laissée(s) « identité » "
            "(namer muet, forme vide ou collision) — re-sélectionnées au run suivant"
        )
        naming_message = "re-nommage des décisions identité héritées"

    async def _report(phase: str, current: int, total: int, message: str = "") -> None:
        if progress is not None:
            payload: dict[str, Any] = {"phase": phase, "current": current, "total": total}
            if message:
                payload["message"] = message
            await progress(payload)

    bible = await persist.load_bible(session, work.id)
    if bible is None:
        raise ValueError(f"bible introuvable : {work.id}")
    selection = scope_selection(bible, scope, entity_ids=entity_ids)
    result = RenameResult(work_id=work.id, selected=len(selection), bible_version=bible.version)

    async def _invalidate() -> None:
        """Invalidation (N7.4) on the **reloaded** bible: idempotent, marks only
        the chapters whose fingerprint actually changed (invariant 6)."""
        updated = await persist.load_bible(session, work.id)
        if updated is None:
            updated = bible
        result.bible_version = updated.version
        await _report("invalidation", 0, 1, "recherche des segments dépendants")
        stale = await invalidate_stale(
            session,
            work.id,
            updated,
            alias_index_of(updated),
            models.get("translator"),
            prompt_version,
        )
        result.stale_chapters = stale
        result.segment_count = await _segment_count(session, work.id, stale)
        await _report(
            "invalidation",
            1,
            1,
            f"{len(stale)} chapitre(s) stale, {result.segment_count} segment(s)",
        )
        await session.commit()

    if not selection:
        await _report("sélection", 1, 1, empty_message)
        # Resume: a previous run interrupted after writing the v+1 (review
        # failed, stop) did not invalidate; the selection is then empty (entities
        # already re-decided). The idempotent invalidation catches up.
        if invalidate:
            await _invalidate()
        return result
    await _report("sélection", 1, 1, miss_message.format(n=len(selection)))

    # Optional `namer` role (`analyst` fallback, D-N9); the targeted review follows
    # the same resolution as the pre-pass (`reviewer`, `judge` fallback).
    namer_role = "namer" if "namer" in models.roles else "analyst"
    reviewer_role = "reviewer" if "reviewer" in models.roles else "judge"
    # All roles are resolved **before** any write: an unassigned role
    # fails here, never between writing the v+1 and invalidation.
    namer_model = models.get(namer_role).spec
    reviewer_model = models.get(reviewer_role).spec
    council_model = models.get("council").spec
    models.get("translator")
    namer_prompt = naming_mod.namer_system_prompt(
        settings.prompts_dir, prompt_version, work.source_language, work.target_language
    )
    if namer_prompt is None:
        # Visible degradation (D-Q9): the prompts version does not embed
        # `namer.md` - nothing is re-decided, the identity decision remains.
        result.degradations.append(
            f"prompt namer absent de prompts/{prompt_version} : "
            "aucune entité re-tranchée"
        )
        await _report("nommage", 0, 0, result.degradations[-1])
        return result

    # 1. Namer: v+1 append-only per re-decided entity (N7.2 - v1 for the
    # undecided ones, `_persist_rename_decisions` writes max+1).
    selected_ids = {e.id for _, e in selection}
    resolved = _resolved_scope(bible, selection)
    renamed: list[Any] = []
    failed = False
    try:
        renamed = await naming_mod.rename_entities(
            gateway,
            session,
            work,
            resolved,
            system_prompt=namer_prompt,
            prompt_version=prompt_version,
            model=namer_model,
            role=namer_role,
            taken_forms=_retained_forms(bible, selected_ids),
            checkpoint=checkpoint,
            progress=progress,
            session_factory=session_factory,
            concurrency=concurrency,
            progress_message=naming_message,
            resolve_collisions=resolve_collisions,
        )
        await session.commit()
        result.renamed = len(renamed)
        result.not_renamed = len(selection) - len(renamed)
        if result.not_renamed:
            result.degradations.append(not_renamed_message.format(n=result.not_renamed))

        # 2. Targeted review on **these entities only** (N7.3): reviewer then
        # council with the pre-pass risk routing (unconfirmed keep,
        # low confidence, collision, composite entity) - coverage bounded to
        # the re-decided scope.
        if renamed:
            outcome = await review_mod.review_decisions(
                gateway,
                session,
                work,
                renamed,
                prompt_version=prompt_version,
                reviewer_model=reviewer_model,
                reviewer_role=reviewer_role,
                council_model=council_model,
                confidence_threshold=settings.naming_confidence_threshold,
                progress=progress,
                session_factory=session_factory,
                concurrency=concurrency,
            )
            result.corrections = len(outcome.corrections)
            result.remaining_collisions = len(outcome.remaining_collisions)
            result.remaining_composite_issues = len(outcome.remaining_composite_issues)
            await session.commit()
    except BaseException:
        failed = True
        raise
    finally:
        # 3. Invalidation (N7.4): recompute the fingerprints on the rewritten
        # bible - only the actually impacted chapters become `stale`
        # (the preview was an upper bound). Also executed when the review
        # fails or is stopped after writing the v+1: a re-decided entity
        # is never re-selected, the missed invalidation would not be caught up
        # otherwise (invariant 6). The v+1 already committed
        # are kept; the original error remains propagated.
        if invalidate and (renamed or failed):
            if failed:
                await session.rollback()
            await _invalidate()
    if not invalidate:
        updated = await persist.load_bible(session, work.id)
        result.bible_version = (updated or bible).version
    return result


@dataclass
class DeltaNamingResult:
    """Summary of the automatic routing of the entities discovered by the delta."""

    selected: int = 0
    renamed: int = 0
    not_renamed: int = 0
    bible_version: int = 0


async def name_delta_entities(
    session: AsyncSession,
    session_factory: async_sessionmaker[AsyncSession] | None,
    work: Work,
    gateway: LlmGateway,
    settings: Settings,
    models: ModelsConfig,
    *,
    checkpoint: Callable[[], Awaitable[None]] | None = None,
    progress: Callable[[dict[str, Any]], Awaitable[None]] | None = None,
) -> DeltaNamingResult:
    """Automatically decide the `delta` entities still undecided.

    Called **after the delta phase and before the audit**: the entities created during
    translation must not remain undecided until a manual job
    `rename scope=undecided` (finding w002: 109 entities). The namer writes their
    v1 (or v+1), the targeted review follows the same chain as the manual
    renaming; no existing decision is re-decided (`undecided` selection only).

    Idempotence: a replay finds zero undecided delta entities and
    calls **no** model. Invalidation is carried by the audit loop
    (targeted `blocking` segments): we do not mark `stale` chapters here
    that the audit would not re-translate. A target form collision (w003) no
    longer leaves the entity undecided: it is kept, marked in the
    justification (deterministic rank) and routed to the council - the namer
    **always** finishes on the delta scope. Explicit failure (`NamingIncomplete`)
    only if an entity really remains without a decision (empty form or
    silent response).
    """
    from factory.prepass.delta import delta_undecided_entity_ids

    pending = await delta_undecided_entity_ids(session, work.id)
    if not pending:
        return DeltaNamingResult()
    result = await run_rename(
        session,
        session_factory,
        work,
        gateway,
        settings,
        models,
        invalidate=False,
        scope="undecided",
        entity_ids=set(pending),
        checkpoint=checkpoint,
        progress=progress,
        resolve_collisions=True,
    )
    remaining = await delta_undecided_entity_ids(session, work.id)
    if remaining:
        raise NamingIncomplete(
            f"{len(remaining)} entité(s) delta restée(s) non décidée(s) après "
            f"le namer (forme vide, collision ou réponse muette) — "
            f"périmètre : {', '.join(remaining[:10])}"
        )
    await session.commit()
    return DeltaNamingResult(
        selected=result.selected,
        renamed=result.renamed,
        not_renamed=result.not_renamed,
        bible_version=result.bible_version,
    )
