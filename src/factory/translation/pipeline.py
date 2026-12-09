"""Translation pipeline (M2): context -> scene -> translation -> QA -> repair.

Per-chapter orchestration (window = chapter), sequential for continuity.
Idempotent: a chapter already finalized with the same `context_hash` is skipped.
Each LLM call goes through the gateway (logged); the idempotency key is
consulted before any call (invariant 6: invalidation as in a build).
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from contextlib import AsyncExitStack
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, cast

from sqlalchemy import CursorResult, delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from factory.audit.invalidation import mark_segments_stale, rebuild_window_context
from factory.config import Settings
from factory.context.alias_index import AliasIndex
from factory.context.assembler import (
    AssembledContext,
    Window,
    effective_translator,
    is_hard_window,
)
from factory.context.continuity import (
    current_final_rows,
    latest_final_by_segment,
    window_form_candidates,
    window_groups,
)
from factory.db import persist
from factory.db.orm import Chapter as ChapterRow
from factory.db.orm import QaResult, Segment, SegmentTerm, Translation
from factory.db.qa_payload import decode_qa_payload, encode_qa_payload
from factory.languages import fallback_language_codes, get_profile, translate_rule_blocks
from factory.llm.budget import BudgetExceeded
from factory.llm.client import (
    CallContext,
    LlmGateway,
    find_llm_call,
    idempotency_key,
    prompt_fingerprint,
)
from factory.llm.parallel import fan_out
from factory.llm.roles import (
    SECOND_CHANCE_ROLE,
    ModelsConfig,
    ModelWindowLimits,
    RoleConfig,
    escalate_effort,
    without_thinking,
)
from factory.models.bible import Bible, TermDecision
from factory.models.ir import Arc, Chapter, Work
from factory.models.ir import Segment as IrSegment
from factory.models.qa import DeterministicCheck, JudgeResult, QaIssue, RoutingDecision
from factory.models.translation import SceneAnalysis
from factory.orchestration.errors import JobCanceled
from factory.orchestration.progress import counter, enrich, progress_event
from factory.prepass.delta import (
    DeltaObservation,
    run_delta_phase,
    speaker_observations,
)
from factory.qa import deterministic, routing, term_check
from factory.qa import judge as judge_mod
from factory.qa.generic import GenericThresholds
from factory.qa.thresholds import build_threshold_set
from factory.translation import repair as repair_mod
from factory.translation import scene as scene_mod
from factory.translation import translator as translator_mod

#: Open/final statuses: single set defined by persistence
#: (`persist.OPEN_STATUSES`) - never rewritten here (invariant 9).
FINAL_STATUSES = persist.FINAL_STATUSES
OPEN_STATUSES = persist.OPEN_STATUSES
#: Attempt index of the **second targeted call** for scene at-risk segments
#: (F-9): it is the first text published for these segments (the initial pass
#: persisted no row), hence attempt 1 - its key namespace
#: distinguishes it from the low pass and from the repair rounds.
SCENE_RISK_ATTEMPT = 1

# Intra-chapter progress sub-events (W6 fine): `(phase, message,
# task)`. The `current`/`total` scale remains that of the calling step
# (chapters); `task` describes the current window.
ChapterSubProgress = Callable[[str, str, dict[str, Any] | None], Awaitable[None]]


async def _sub_emit(
    sub: ChapterSubProgress | None,
    phase: str,
    message: str,
    task: dict[str, Any] | None = None,
) -> None:
    if sub is not None:
        await sub(phase, message, task)


def _window_id(window: Window) -> str:
    """Stable identifier of a window for provenance (`llm_calls`).

    Built on the chapter ID and the covered segment indices: no
    raw text, deterministic and readable in a log. An empty window remains
    identified by its chapter.
    """
    chapter_id = f"{window.work_id}.c{window.chapter_index:04d}"
    segments = window.segments
    if not segments:
        return chapter_id
    return f"{chapter_id}.w{segments[0].index:05d}-{segments[-1].index:05d}"


def _call_context(
    window: Window,
    *,
    job_id: int | None = None,
    hard_window_reason: str | None = None,
) -> CallContext:
    """Immutable provenance context of a window (job, chapter, window)."""
    return CallContext(
        job_id=job_id,
        chapter_id=f"{window.work_id}.c{window.chapter_index:04d}",
        window_id=_window_id(window),
        hard_window_reason=hard_window_reason,
    )


def _hard_window_reason(
    window: Window, bible: Bible, scene: SceneAnalysis | None
) -> str | None:
    """Reason for reinforced mode, without changing the pass decision.

    Reproduces exactly the historical condition (`is_hard_window` or scene
    risk); the string is only a provenance trace.
    """
    reasons: list[str] = []
    if is_hard_window(window, bible):
        reasons.append("hard_window")
    if scene is not None and scene.risk_segments:
        reasons.append("scene_risk")
    return "+".join(reasons) if reasons else None


def _generic_thresholds(settings: Settings) -> GenericThresholds:
    """Thresholds of the generic checks (B-5) from `Settings` - fixed before measurement."""
    return GenericThresholds(
        copy_of_source_ratio=settings.generic_copy_of_source_ratio,
        ngram_min_repeats=settings.generic_ngram_min_repeats,
        lingua_enabled=settings.generic_lingua_enabled,
        lingua_min_confidence=settings.generic_lingua_min_confidence,
    )


def _politeness_rules_block(target_language: str) -> str:
    """Block "ADDRESS MATRIX" of the translator prompt, per target profile.

    Injected only if the target language profile defines a T-V distinction
    (`PolitenessRules`); empty string otherwise (the placeholder is removed). The
    roles and displayed forms are read from the profile - no pair of forms
    is hardcoded here. When the displayed form differs from the canonical
    label (`de`: ``du`` / ``Sie``), the label is recalled in
    parentheses so that the translator links it to the provided matrix.
    """
    profile = get_profile(target_language)
    if profile.politeness is None:
        return ""
    rules = profile.politeness
    forms = " or ".join(
        f"« {rules.forms.get(role, role)} »"
        + ("" if rules.forms.get(role, role) == role else f" ({role})")
        for role in sorted(rules.markers)
    )
    return (
        f"# - ADDRESS MATRIX ({profile.name}): strictly apply the form of "
        f"each character pair - {forms}; never mix the forms "
        "within the same pair."
    )


def _format_prompt_text(prompt: str, source_language: str, target_language: str) -> str:
    """Replace the language and rule placeholders of a prompt template.

    F-1: the rule blocks (`__..._RULES__`, `__NARRATIVE_TENSE__`) are
    filled by the **target** profile (`translate_rule_blocks`) - dialogues and
    gender derived from the profile, written subjects carried by `TranslateRules`.
    """
    src = get_profile(source_language).name
    target = get_profile(target_language)
    out = (
        prompt.replace("__SOURCE_LANGUAGE__", src)
        .replace("__TARGET_LANGUAGE__", target.name)
        .replace("__POLITENESS_RULES__", _politeness_rules_block(target_language))
    )
    for token, block in translate_rule_blocks(target).items():
        out = out.replace(token, block)
    return out


def production_prompt_fingerprints(
    prompts_dir: str | Path,
    prompt_version: str,
    *,
    source_language: str,
    target_language: str,
) -> set[str]:
    """Fingerprints of the **effective** prompts that produce the translation rows.

    A row is produced by the translation prompt or by the repair prompt
    (targeted repair, second chance); its stored fingerprint compares to this
    set - a mismatch signals "produced by an earlier version of the prompt"
    (review screen, plan section 2.3, J4). A prompt absent from the version does
    not contribute (prompts prior to its file).
    """
    from factory.translation.repair import load_repair_prompt
    from factory.translation.translator import load_translate_prompt

    out: set[str] = set()
    for loader in (load_translate_prompt, load_repair_prompt):
        try:
            raw = loader(prompts_dir, prompt_version)
        except FileNotFoundError:
            continue
        out.add(prompt_fingerprint(_format_prompt_text(raw, source_language, target_language)))
    return out


def _format_prompts(
    scene_prompt: str,
    translate_prompt: str,
    judge_prompt: str,
    repair_prompt: str,
    judge_confirm_prompt: str | None,
    source_language: str,
    target_language: str,
) -> tuple[str, str, str, str, str | None]:
    """Replace the language placeholders in the prompt templates.

    `judge_confirm_prompt` is optional (prompts prior to `judge_confirm.md`):
    `None` passes through as-is - no confirmation without a prompt (never a call
    with an empty template).
    """

    def _fmt(p: str) -> str:
        return _format_prompt_text(p, source_language, target_language)

    return (
        _fmt(scene_prompt),
        _fmt(translate_prompt),
        _fmt(judge_prompt),
        _fmt(repair_prompt),
        _fmt(judge_confirm_prompt) if judge_confirm_prompt is not None else None,
    )


@dataclass
class ChapterResult:
    chapter_index: int
    segment_count: int
    accepted: int = 0
    flagged: int = 0
    repair_attempts: int = 0
    # Second chance (flagged segments): `second_chance_used` = segments whose
    # published text comes from the second chance attempt; `second_chance_attempts`
    # = number of attempts executed (bound: 0 or 1 per window).
    second_chance_used: int = 0
    second_chance_attempts: int = 0
    context_hash: str = ""
    skipped: bool = False
    # D-9: non-trivial speaker forms of the scene analysis (outside
    # "unknown"), collected for delta discovery at batch boundary.
    # The diff against known forms is done by `prepass.delta`.
    delta_speakers: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class _AttemptRecord:
    """Provenance of a guided attempt: row key, attempt, spec, produced text.

    Covers targeted repair and second chance. The key is computed on the
    **pre-repair** material of the round (like the call key `repair_key` /
    `second_chance_key`, plus the segment ID - invariant 6) and the model is
    the one that actually produced the text (invariant 9).
    """

    idempotency_key: str
    attempt: int
    model: str
    texte: str
    #: Content fingerprint of the production prompt (J4, invariant 6) - carried
    #: down to the persisted row for the review indicator.
    prompt_fingerprint: str = ""


@dataclass
class _SecondChanceCandidate:
    """Deferred second chance candidate, collected at the end of `_translate_chapter`.

    Material frozen at translation time (context, window, pre-repair QA)
    to be replayed as-is by `_run_second_chance_phase` at the end of the run:
    one attempt per window, keys `second_chance_key` / `second_chance_row_key`
    computed on this material (invariant 6). `initial_rows` covers all the
    segments of the window (rows published by step 5) and `published_row_ids`
    pins their row IDs - the anti-overwrite guard of the phase
    re-checks them before any write (invariant 9).
    """

    chapter_result: ChapterResult
    chapter_index: int
    context: AssembledContext
    window: Window
    scene: SceneAnalysis
    sc_targets: list[str]
    issues: list[QaIssue]
    checks: list[DeterministicCheck]
    translations: dict[str, str]
    initial_rows: dict[str, _AttemptRecord]
    published_row_ids: dict[str, int]
    #: Statuses **pinned** at collection time (B-3: the status is per
    #: segment): the anti-overwrite guard accepts only a row whose status
    #: is **unchanged** - a human mark (`accepted` <-> `flagged`) makes the
    #: segment ineligible, even without a new row.
    published_statuses: dict[str, str]
    baseline_decision: RoutingDecision
    #: `None` = judge unavailable at collection: no fabricated score.
    baseline_score: float | None
    # Segments `accepted` of the reference (B-3 section 6, finding T8): breaks
    # ties between two candidates of the same verdict before the scores.
    baseline_accepted: int
    judge_passes: int
    repair_round: int
    sc_model: str
    sc_reasoning_effort: str | None
    #: Originating job (provenance `llm_calls`); `None` outside orchestration.
    job_id: int | None = None


@dataclass
class TranslationResult:
    work_id: str
    chapters: list[ChapterResult] = field(default_factory=list)
    # Visible degradations (D-Q9, A-8): the seam pass (M4 stabilization)
    # only runs on multi-arc works - the skip is carried by the
    # job report, never silent; `profile_fallbacks` signals the languages
    # served by the fallback profile `other` (identity typography, degraded QA).
    seam_skipped: bool = False
    profile_fallbacks: dict[str, str] = field(default_factory=dict)
    # D-9: entities discovered by the end-of-run delta phase (append-only,
    # undecided until the namer) - announced in the report, never silent.
    delta_new_entities: list[str] = field(default_factory=list)
    #: Delta sweep failures per chapter (`(index, cause)`) and channel 2
    #: inactive (prompt absent or opt-out): visible degradation (A-8).
    delta_sweep_failures: list[tuple[int, str]] = field(default_factory=list)
    delta_sweep_skipped: bool = False
    delta_invalidated_chapters: list[int] = field(default_factory=list)
    #: Chapters of the run re-translated **once** after the delta invalidation, in
    #: canonical order, and number of segments covered by this pass. The
    #: totals `total_accepted` / `total_flagged` carry the final rows
    #: (first pass included for non-re-translated chapters), never the
    #: sum of both passes.
    delta_retranslated_chapters: list[int] = field(default_factory=list)
    delta_retranslation_segments: int = 0

    @property
    def total_segments(self) -> int:
        return sum(c.segment_count for c in self.chapters)

    @property
    def total_accepted(self) -> int:
        return sum(c.accepted for c in self.chapters)

    @property
    def total_flagged(self) -> int:
        return sum(c.flagged for c in self.chapters)

    @property
    def total_repairs(self) -> int:
        return sum(c.repair_attempts for c in self.chapters)

    @property
    def total_second_chance(self) -> int:
        """Segments whose published text comes from the second chance."""
        return sum(c.second_chance_used for c in self.chapters)

    @property
    def total_second_chance_attempts(self) -> int:
        """Second chance attempts executed (at most one per window)."""
        return sum(c.second_chance_attempts for c in self.chapters)


def _arc_for(work: Work, chapter_index: int) -> Arc | None:
    for arc in work.arcs:
        if arc.chapter_start <= chapter_index <= arc.chapter_end:
            return arc
    return None


def _arc_groups(work: Work, chapters: list[Chapter]) -> list[list[Chapter]]:
    """Chapter groups per arc: sequential within, parallel between.

    Continuity constraint (invariant 3): chapter N depends on the
    translations of N-1 - the chain remains sequential PER ARC. Between arcs,
    independence is that of invariant 8 (each starts from its pre-pass
    summaries). Seam chapters (first chapter of an arc, whose
    predecessor is the last chapter of the previous arc) are **excluded** from
    the parallel fan-out: they are translated only in the ordered sequential
    pass (local M4, `_seam_arc`/Temporal stabilization). The inter-arc
    dependency is therefore never executed in the concurrent block.
    """
    groups: dict[str, list[Chapter]] = {}
    order: list[str] = []
    for chapter in chapters:
        arc = _arc_for(work, chapter.index)
        key = f"a{arc.index:02d}" if arc is not None else "-"
        if key not in groups:
            groups[key] = []
            order.append(key)
        groups[key].append(chapter)
    return [groups[key] for key in order]


def _seam_chapter_indices(
    groups: Sequence[Sequence[Chapter]],
) -> set[int]:
    """Indices of seam chapters: first chapter of a non-initial arc
    whose predecessor belongs to a previous group (real dependency).

    Pure and deterministic function; shared by the local run and the tests.
    An empty group (arc without remaining chapter) is ignored cleanly.
    """
    seams: set[int] = set()
    seen: set[int] = set()
    for position, group in enumerate(groups):
        ordered = sorted(group, key=lambda chapter: chapter.index)
        if position > 0 and ordered and ordered[0].index - 1 in seen:
            seams.add(ordered[0].index)
        seen.update(chapter.index for chapter in ordered)
    return seams


def _parallel_arc_groups(
    groups: Sequence[Sequence[Chapter]], seams: set[int]
) -> list[list[Chapter]]:
    """Parallel fan-out groups: seams removed, empty groups ignored."""
    parallel: list[list[Chapter]] = []
    for group in groups:
        remaining = [chapter for chapter in group if chapter.index not in seams]
        if remaining:
            parallel.append(remaining)
    return parallel


def resume_stabilization_order(chapter_indices: Iterable[int]) -> list[int]:
    """Resume stabilization plan, shared by the CLI and Temporal.

    A `stale` segment can be outside the seams, and a re-translated seam
    changes the `context_hash` of the next chapter (cascade N-1 -> N,
    invariant 6). The common rule is therefore the complete view of chapters in
    dependency order: `_is_finalized` skips without an LLM call any up-to-date
    chapter, so the plan costs nothing in steady state and never leaves a
    stale text outside the perimeter. Idempotent: same input, same plan.
    """
    return sorted({int(index) for index in chapter_indices})


async def _is_finalized(session: AsyncSession, context_hash: str, segment_count: int) -> bool:
    """True if all segments have a final translation for this `context_hash`."""
    count = (
        (
            await session.execute(
                select(func.count(Translation.id)).where(
                    Translation.context_hash == context_hash,
                    Translation.status.in_(FINAL_STATUSES),
                )
            )
        )
        .scalar_one()
    )
    return count >= segment_count


async def _persist_translation(
    session: AsyncSession,
    *,
    segment_id: str,
    attempt: int,
    texte: str,
    context_hash: str,
    idempotency_key: str,
    model: str,
    prompt_version: str,
    bible_version: int,
    status: str,
    prompt_fingerprint: str | None = None,
) -> Translation:
    existing = (
        (
            await session.execute(
                select(Translation).where(Translation.idempotency_key == idempotency_key)
            )
        )
        .scalars()
        .first()
    )
    if existing is not None:
        existing.status = status
        await session.flush()
        return existing
    row = Translation(
        segment_id=segment_id,
        attempt=attempt,
        texte=texte,
        context_hash=context_hash,
        idempotency_key=idempotency_key,
        model=model,
        prompt_version=prompt_version,
        bible_version=bible_version,
        status=status,
        prompt_fingerprint=prompt_fingerprint or None,
    )
    session.add(row)
    await session.flush()
    return row


async def _build_window_context(
    session: AsyncSession,
    work: Work,
    bible: Bible,
    alias_index: AliasIndex,
    window: Window,
    *,
    translator_cfg: RoleConfig,
    prompt_version: str,
    effort_window: Window | None = None,
) -> tuple[AssembledContext, RoleConfig, str | None]:
    """Assemble the context of a window (continuity, arc, effective model).

    Single assembly shared by translation and the evaluation of a
    manual proposal - delegated to `rebuild_window_context` (production and
    invalidation replay: same implementation, otherwise the hashes become
    irreproducible, invariant 6). `effort_window` carries the difficulty
    computation (C2.2) when the judged window differs from the window actually
    translated: difficulty is decided on the whole chapter, never on the single
    candidate segment (the effective spec enters `context_hash`, invariant 6).
    """
    chapter = next(c for c in work.chapters if c.index == window.chapter_index)
    return await rebuild_window_context(
        session,
        work,
        bible,
        alias_index,
        chapter,
        window.segments,
        translator_cfg,
        prompt_version,
        effort_window=effort_window,
    )


def _window_source_units(window: Window, source_language: str) -> int:
    """Source volume of the window for the normalized MQM score (batch B-2).

    Unit per profile (`LanguageProfile.is_cjk`): words in alphabetic,
    characters in CJK - no per-language-pair rule.
    """
    return routing.count_source_units(
        "\n".join(seg.source_text for seg in window.segments),
        is_cjk=get_profile(source_language).is_cjk,
    )


async def evaluate_candidate(
    session: AsyncSession,
    session_factory: async_sessionmaker[AsyncSession],
    work: Work,
    gateway: LlmGateway,
    settings: Settings,
    models: ModelsConfig,
    *,
    segment_id: str,
    texte: str,
    translation_id: int,
) -> tuple[list[DeterministicCheck], JudgeResult | None, RoutingDecision]:
    """Evaluate a translation proposal (human review) **without finalizing it** (W9).

    Full QA on the proposed segment alone: deterministic checks + multi-pass
    judge (`judge` role, family different from the translator - invariant 5).
    The context is that of the real window of the chapter (continuity, arc,
    bible); the results are logged on the concerned `translations` row
    (`qa_results`, judge issues included). The verdict is
    advisory: it is the human who accepts or flags next. The score is
    normalized on the **segment** (B-3, `routing.SEGMENT_SCORE_VERSION`): it never
    compares to a window score (section 6.1).
    """
    bible = await persist.load_bible(session, work.id)
    if bible is None:
        raise ValueError(f"bible introuvable pour l'œuvre {work.id} (pré-passe requis)")
    alias_index = AliasIndex([(a.alias_form, a.entity_id) for a in bible.aliases])

    chapter = next(
        (c for c in work.chapters if any(s.id == segment_id for s in c.segments)), None
    )
    if chapter is None:
        raise ValueError(f"segment introuvable : {segment_id}")
    seg = next(s for s in chapter.segments if s.id == segment_id)

    window = Window(work_id=work.id, chapter_index=chapter.index, segments=(seg,))
    chapter_window = Window(
        work_id=work.id, chapter_index=chapter.index, segments=tuple(chapter.segments)
    )
    # Context of the real window of the chapter: continuity and arc shared;
    # difficulty (and model escalation) is decided on the whole chapter.
    context, _eff_cfg, _effort = await _build_window_context(
        session,
        work,
        bible,
        alias_index,
        window,
        translator_cfg=models.get("translator"),
        prompt_version=settings.prompts_version,
        effort_window=chapter_window,
    )

    translations = {seg.id: texte}
    checks = deterministic.run_deterministic_checks(
        window,
        translations,
        bible,
        alias_index,
        source_language=work.source_language,
        target_language=work.target_language,
        generic=_generic_thresholds(settings),
    )
    _, _, _, judge_prompt, judge_confirm_prompt = _format_prompts(
        "",
        "",
        judge_mod.load_judge_prompt(settings.prompts_dir, settings.prompts_version),
        "",
        judge_mod.load_judge_confirm_prompt(settings.prompts_dir, settings.prompts_version),
        work.source_language,
        work.target_language,
    )
    judge_model = models.get("judge").spec
    judge_outcome: judge_mod.JudgeOutcome | None = None
    judge_unavailable: str | None = None
    try:
        judge_outcome = await judge_mod.judge_window(
            gateway,
            session,
            context,
            translations,
            judge_prompt=judge_prompt,
            confirm_prompt=judge_confirm_prompt,
            prompt_version=settings.prompts_version,
            judge_model=judge_model,
            passes=settings.judge_passes,
            target_language=work.target_language,
            bible_version=bible.version,
            session_factory=session_factory,
            concurrency=settings.llm_phase_concurrency,
            call_context=_call_context(window),
        )
    except judge_mod.JudgeUnavailableError as exc:
        # Advisory opinion (D-J30/D-J33): an unavailable judge does not block
        # the deterministic evaluation nor the proposal.
        judge_unavailable = exc.reason
    judge_result = judge_outcome.result if judge_outcome is not None else None
    decision = routing.route(checks, judge_result, settings=settings)

    threshold_set_id = build_threshold_set(settings).id
    await _persist_qa(
        session,
        translation_id=translation_id,
        kind="deterministic",
        checks=checks,
        score=None,
        verdict=decision.value,
        judge_model=None,
        threshold_set=threshold_set_id,
    )
    await _persist_qa(
        session,
        translation_id=translation_id,
        kind="judge",
        checks=None,
        score=(
            None
            if judge_result is None
            else routing.score(
                judge_result,
                source_units=_window_source_units(window, work.source_language),
                settings=settings,
            )
        ),
        verdict=decision.value,
        judge_model=judge_model,
        judge_passes=(
            [p.to_dict() for p in judge_outcome.passes] if judge_outcome is not None else None
        ),
        judge_result=judge_result,
        judge_unavailable=judge_unavailable,
        score_version=routing.SEGMENT_SCORE_VERSION,
        threshold_set=threshold_set_id,
    )
    return checks, judge_result, decision


@dataclass(frozen=True)
class SegmentProposal:
    """AI proposal of a segment: text and call provenance, not persisted.

    `cached` is true when the idempotency key was already served (no
    new LLM request). `reasoning_fallback` is true when a reasoning lever of the
    translator role was not compatible with the published profile
    of the chosen model: the call then left **without** reasoning, never with
    an incompatible lever (the stored role parameters are not modified).
    """

    text: str
    model: str
    model_label: str
    latency_ms: int
    cost_usd: float
    thinking: bool | None
    cached: bool
    reasoning_fallback: bool
    reasoning_note: str | None


def proposal_idempotency_key(
    context: AssembledContext,
    *,
    segment_id: str,
    model_id: int,
    translator_model: str,
    prompt_version: str,
    translate_prompt: str,
    bible_version: int | None,
    analyst_model: str,
    reasoning_effort: str | None,
) -> str:
    """Stable key of an AI proposal (invariant 1/4/6/9).

    It carries only IDs, versions and content fingerprints: segment,
    `context_hash` (source + continuity + bible + prompt + model), bible
    version, prompt version, chosen model ID, analyst model, effective translator
    spec (model + levers) and fingerprint of the translation prompt. Never
    raw text and never a random key: a repeated request starts from the cache.
    """
    return (
        "ai-proposal:"
        + idempotency_key(
            "ai-proposal",
            segment_id,
            context.context_hash,
            str(bible_version),
            prompt_version,
            str(model_id),
            translator_model,
            analyst_model,
            reasoning_effort or "",
            prompt_fingerprint(translate_prompt),
        )
    )


async def propose_segment(
    session: AsyncSession,
    work: Work,
    bible: Bible,
    alias_index: AliasIndex,
    chapter: Chapter,
    segment: IrSegment,
    *,
    gateway: LlmGateway,
    settings: Settings,
    translator_cfg: RoleConfig,
    model_id: int,
    model_label: str,
    prompt_version: str,
    reasoning_fallback: bool = False,
    reasoning_note: str | None = None,
) -> SegmentProposal:
    """Translate **one** segment with the production context, persisting nothing.

    Same assembly as the real translation (`_build_window_context`: bible,
    summaries, intra-chapter continuity, arc, scene analysis), same translation
    prompt, same gateway/logging. Only the model and backend of the
    translator role are replaced, in memory, for this call: the stored config
    is never modified. No `translations` row, no draft,
    no segment status, no judge call.
    """
    window = Window(work_id=work.id, chapter_index=chapter.index, segments=(segment,))
    # Difficulty (C2.2) evaluated on the whole chapter, as in production.
    effort_window = Window(
        work_id=work.id, chapter_index=chapter.index, segments=tuple(chapter.segments)
    )
    context, eff_cfg, translator_effort = await _build_window_context(
        session,
        work,
        bible,
        alias_index,
        window,
        translator_cfg=translator_cfg,
        prompt_version=prompt_version,
        effort_window=effort_window,
    )
    scene_prompt, translate_prompt, _, _, _ = _format_prompts(
        scene_mod.load_scene_prompt(settings.prompts_dir, prompt_version),
        translator_mod.load_translate_prompt(settings.prompts_dir, prompt_version),
        "",
        "",
        None,
        work.source_language,
        work.target_language,
    )
    analyst_cfg = gateway.models.get("analyst")
    analyst_model = analyst_cfg.spec
    analyst_model_plain = without_thinking(analyst_cfg).spec
    # Transaction boundary: the scene analysis and the translation are
    # out-of-request calls; no endpoint write remains open.
    await session.commit()
    scene = await scene_mod.analyze_scene(
        gateway,
        session,
        context,
        scene_prompt=scene_prompt,
        prompt_version=prompt_version,
        analyst_model=analyst_model,
        analyst_model_plain=analyst_model_plain,
        bible_version=bible.version,
    )
    await session.commit()

    # The gateway resolves the role at each call: we give it the effective
    # variant (chosen model + compatible levers), in memory only.
    gateway.models = replace(
        gateway.models,
        roles={**gateway.models.roles, "translator": eff_cfg},
    )
    key = proposal_idempotency_key(
        context,
        segment_id=segment.id,
        model_id=model_id,
        translator_model=eff_cfg.spec,
        prompt_version=prompt_version,
        translate_prompt=translate_prompt,
        bible_version=bible.version,
        analyst_model=analyst_model,
        reasoning_effort=translator_effort,
    )
    existing = await find_llm_call(session, key)
    cached = (
        existing is not None
        and existing.status == "ok"
        and existing.payload_ref is not None
    )
    text, call = await translator_mod.translate_segment_proposal(
        gateway,
        session,
        context,
        scene,
        key=key,
        translate_prompt=translate_prompt,
        prompt_version=prompt_version,
        analyst_model=analyst_model,
        translator_model=eff_cfg.spec,
        reasoning_effort=translator_effort,
        target_language=work.target_language,
        bible_version=bible.version,
        call_context=_call_context(window),
    )
    thinking = (
        False
        if eff_cfg.thinking is False
        else (
            True
            if (
                eff_cfg.thinking is True
                or eff_cfg.reasoning_effort is not None
                or eff_cfg.reasoning_budget is not None
            )
            else None
        )
    )
    return SegmentProposal(
        text=text,
        model=call.model,
        model_label=model_label,
        latency_ms=call.latency_ms,
        cost_usd=call.cost_usd,
        thinking=thinking,
        cached=cached,
        reasoning_fallback=reasoning_fallback,
        reasoning_note=reasoning_note,
    )


async def rejudge_windows(
    session: AsyncSession,
    session_factory: async_sessionmaker[AsyncSession],
    work: Work,
    gateway: LlmGateway,
    settings: Settings,
    models: ModelsConfig,
    *,
    chapter_indices: set[int] | None = None,
) -> dict[str, int]:
    """Re-judge the published windows with the current `judge` role - without repair (D-J1).

    Replaces the QA pair of each window: the `qa_results` rows
    (`deterministic` + `judge`) of the **published machine** rows of the chapter
    are deleted, then each pair is re-written on the first published
    machine row of its window - the windows are the groups of
    `context_hash` actually produced (F-7): the convention "one pair per
    window" (29/10) holds, never two coexisting verdicts. The published
    translations are **never**
    touched (no repair, no re-translation): the verdict remains
    advisory (W9). The judged texts are those **published** (human editions
    included); the scene (B-7) goes through `analyze_scene` - replayed from the
    idempotency cache when the window already produced it. Returns the counters:
    `windows`, `skipped`, `judge_calls` (0 fully cached).
    """
    bible = await persist.load_bible(session, work.id)
    if bible is None:
        raise ValueError(f"bible introuvable pour l'œuvre {work.id} (pré-passe requis)")
    alias_index = AliasIndex([(a.alias_form, a.entity_id) for a in bible.aliases])
    prompt_version = settings.prompts_version
    scene_prompt, _translate_prompt, judge_prompt, _repair_prompt, judge_confirm_prompt = _format_prompts(
        scene_mod.load_scene_prompt(settings.prompts_dir, prompt_version),
        "",
        judge_mod.load_judge_prompt(settings.prompts_dir, prompt_version),
        "",
        judge_mod.load_judge_confirm_prompt(settings.prompts_dir, prompt_version),
        work.source_language,
        work.target_language,
    )
    analyst_model = models.get("analyst").spec
    analyst_model_plain = without_thinking(models.get("analyst")).spec
    translator_cfg = models.get("translator")
    judge_model = models.get("judge").spec
    threshold_set_id = build_threshold_set(settings).id
    counts = {"windows": 0, "skipped": 0, "judge_calls": 0}
    for chapter in work.chapters:
        if chapter_indices is not None and chapter.index not in chapter_indices:
            continue
        rows = (
            (
                await session.execute(
                    select(Translation)
                    .where(
                        Translation.segment_id.in_([s.id for s in chapter.segments]),
                        Translation.status.in_(FINAL_STATUSES),
                    )
                )
            )
            .scalars()
            .all()
        )
        published = latest_final_by_segment(rows)
        if not published:
            counts["skipped"] += 1
            continue
        # F-7 windows: the groups of `context_hash` of the current rows -
        # each translation window actually produced is re-judged for
        # itself.
        groups = window_groups(chapter.segments, published)
        # One pair per window: the old pair is replaced in the same
        # transaction as the new one, after the judge calls. A failure therefore
        # leaves the previous pairs intact (chapter atomicity); only
        # the machine rows carry a pair (BF-10).
        machine_row_ids = [
            row.id for row in rows if not persist.is_human_model(row.model)
        ]
        pending: list[
            tuple[
                int,
                list[DeterministicCheck],
                str,
                judge_mod.JudgeOutcome | None,
                str | None,
                int,
            ]
        ] = []
        for group_segments in groups.values():
            # The `None` group (without provenance) remains judgeable: the key only
            # serves to delimit the window. Segments without a final row
            # have no published text - out of window.
            group_segments = [seg for seg in group_segments if seg.id in published]
            if not group_segments:
                continue
            window = Window(
                work_id=work.id,
                chapter_index=chapter.index,
                segments=tuple(group_segments),
            )
            effort_window = Window(
                work_id=work.id,
                chapter_index=chapter.index,
                segments=tuple(chapter.segments),
            )
            context, _eff_cfg, _effort = await _build_window_context(
                session,
                work,
                bible,
                alias_index,
                window,
                translator_cfg=translator_cfg,
                prompt_version=prompt_version,
                effort_window=effort_window,
            )
            translations = {seg.id: published[seg.id].texte for seg in group_segments}
            scene: SceneAnalysis = await scene_mod.analyze_scene(
                gateway, session, context,
                scene_prompt=scene_prompt, prompt_version=prompt_version, analyst_model=analyst_model,
                analyst_model_plain=analyst_model_plain,
                bible_version=bible.version,
            )
            # The scene can write its `llm_calls` row in this session; validating it
            # before the judge releases the SQLite lock (the pairs are only
            # replaced after all the calls of the chapter).
            await session.commit()
            checks = deterministic.run_deterministic_checks(
                window,
                translations,
                bible,
                alias_index,
                source_language=work.source_language,
                target_language=work.target_language,
                generic=_generic_thresholds(settings),
            )
            judge_outcome: judge_mod.JudgeOutcome | None = None
            judge_unavailable: str | None = None
            try:
                judge_outcome = await judge_mod.judge_window(
                    gateway, session, context, translations,
                    judge_prompt=judge_prompt, confirm_prompt=judge_confirm_prompt,
                    prompt_version=prompt_version, judge_model=judge_model,
                    passes=settings.judge_passes, target_language=work.target_language,
                    scene=scene,
                    bible_version=bible.version,
                    session_factory=session_factory,
                    concurrency=settings.llm_phase_concurrency,
                    call_context=_call_context(window),
                )
            except judge_mod.JudgeUnavailableError as exc:
                judge_unavailable = exc.reason
            judge_result = judge_outcome.result if judge_outcome is not None else None
            decision = routing.route(checks, judge_result, settings=settings)
            # Anchor: first published **machine** row (human rows keep
            # their own QA - BF-10 convention); a fully human window
            # has no machine pair to replace.
            anchor = next(
                (
                    published[seg.id]
                    for seg in window.segments
                    if not persist.is_human_model(published[seg.id].model)
                ),
                None,
            )
            if anchor is None:
                counts["skipped"] += 1
                continue
            pending.append(
                (
                    anchor.id,
                    checks,
                    decision.value,
                    judge_outcome,
                    judge_unavailable,
                    _window_source_units(window, work.source_language),
                )
            )
            counts["windows"] += 1
            counts["judge_calls"] += len(judge_outcome.passes) if judge_outcome else 0
        if pending:
            # Atomic replacement of the chapter pairs: the rows
            # `llm_calls` of the calls above are already validated (judge
            # session), the local transaction only carries the `qa_results`.
            for translation_id in machine_row_ids:
                for qa in (
                    await session.execute(
                        select(QaResult).where(
                            QaResult.translation_id == translation_id,
                            QaResult.kind.in_(("deterministic", "judge")),
                        )
                    )
                ).scalars():
                    await session.delete(qa)
            for (
                anchor_id,
                checks,
                verdict,
                judge_outcome,
                judge_unavailable,
                source_units,
            ) in pending:
                judge_result = judge_outcome.result if judge_outcome is not None else None
                await _persist_qa(
                    session, translation_id=anchor_id, kind="deterministic",
                    checks=checks, score=None, verdict=verdict, judge_model=None,
                    threshold_set=threshold_set_id,
                )
                await _persist_qa(
                    session, translation_id=anchor_id, kind="judge",
                    checks=None,
                    score=(
                        None
                        if judge_result is None
                        else routing.score(
                            judge_result,
                            source_units=source_units,
                            settings=settings,
                        )
                    ),
                    verdict=verdict, judge_model=judge_model,
                    judge_passes=(
                        [p.to_dict() for p in judge_outcome.passes]
                        if judge_outcome is not None
                        else None
                    ),
                    judge_result=judge_result,
                    judge_unavailable=judge_unavailable,
                    score_version=routing.SCORE_VERSION,
                    threshold_set=threshold_set_id,
                )
            await session.commit()
    return counts


async def _persist_qa(
    session: AsyncSession,
    *,
    translation_id: int,
    kind: str,
    checks: list[DeterministicCheck] | None,
    score: float | None,
    verdict: str | None,
    judge_model: str | None,
    judge_passes: list[dict[str, object]] | None = None,
    judge_result: JudgeResult | None = None,
    judge_unavailable: str | None = None,
    score_version: str | None = None,
    threshold_set: str | None = None,
) -> None:
    """Log the QA result; on the judge side, `judge_passes` pins the provenance
    of each pass (model spec + key + confidence - invariant 9).

    `judge_result` (review) enriches the payload with the aggregated issues of the
    judge: without them, the human cannot evaluate the quality of a proposal.
    `judge_unavailable` (bounded code `truncated`/`schema`/`response`/`empty`)
    marks an **unavailable** evaluation - distinct from a clean verdict: the
    score remains `None`, never a fabricated `1.0`. `empty` = empty pass (no
    issue, confidence 0.0), discarded from aggregation.
    `score_version` (`qa/routing.SCORE_VERSION`, migration `0021`) marks the
    protocol of the `score`: never a comparison between two versions.
    `threshold_set` (`qa/thresholds.ThresholdSet.id`, migration `0022`) marks
    the applied threshold set: never a comparison between two sets (section 2.1).
    """
    if checks is not None:
        payload: Any = [c.model_dump() for c in checks]
    elif judge_passes is not None or judge_result is not None or judge_unavailable is not None:
        # Single envelope for the judge: passes + aggregated issues + confidence -
        # a single schema for provenance readers and the review screen.
        # `unavailable` is a bounded code, never the raw text of the model.
        payload = {
            "passes": judge_passes or [],
            "issues": [i.model_dump() for i in judge_result.issues] if judge_result else [],
            "confidence": judge_result.confidence if judge_result else None,
            "notes": judge_result.notes if judge_result else None,
        }
        if judge_unavailable is not None:
            payload["unavailable"] = judge_unavailable
    else:
        payload = None
    session.add(
        QaResult(
            translation_id=translation_id,
            kind=kind,
            checks=encode_qa_payload(payload),
            score=score,
            score_version=score_version,
            threshold_set=threshold_set,
            verdict=verdict,
            judge_model=judge_model,
        )
    )
    await session.flush()


async def sync_chapter_status(session: AsyncSession, work_id: str, chapter_index: int) -> str:
    """Reset `chapters.status` to the real state of the chapter translations (W6).

    Values: `ingested` (no final translation) -> `translated` / `flagged`
    (QA verdict of the window) -> `stale` (bible invalidation, to re-translate).
    Idempotent: called at the end of a chapter and on skipped chapters.
    """
    chapter_id = f"{work_id}.c{chapter_index:04d}"
    statuses = (
        (
            await session.execute(
                select(Translation.status)
                .join(Segment, Segment.id == Translation.segment_id)
                .where(Segment.chapter_id == chapter_id)
            )
        )
        .scalars()
        .all()
    )
    if any(s == "flagged" for s in statuses):
        status = "flagged"
    elif any(s == "accepted" for s in statuses):
        status = "translated"
    elif any(s == "stale" for s in statuses):
        status = "stale"
    else:
        status = "ingested"
    await session.execute(
        update(ChapterRow).where(ChapterRow.id == chapter_id).values(status=status)
    )
    return status


async def _persist_segment_terms(
    session: AsyncSession,
    segments: list[IrSegment],
    alias_index: AliasIndex,
    decisions: dict[str, TermDecision],
) -> None:
    """Persist the segment<->entity dependencies (invariant 6: feeds invalidation)."""
    for seg in segments:
        counts = alias_index.counts_by_entity(seg.source_text)
        for entity_id, count in counts.items():
            decision = decisions.get(entity_id)
            version = decision.version if decision is not None else 0
            existing = (
                (
                    await session.execute(
                        select(SegmentTerm).where(
                            SegmentTerm.segment_id == seg.id,
                            SegmentTerm.entity_id == entity_id,
                        )
                    )
                )
                .scalars()
                .first()
            )
            if existing is not None:
                existing.decision_version = version
                existing.occurrence_count = count
            else:
                session.add(
                    SegmentTerm(
                        segment_id=seg.id,
                        entity_id=entity_id,
                        decision_version=version,
                        occurrence_count=count,
                    )
                )
    await session.flush()


def _second_chance_cfg(models: ModelsConfig, settings: Settings) -> RoleConfig | None:
    """Second chance role, or `None` if the gate is closed (no default).

    The mechanism activates only if the setting `settings.second_chance` is set
    (`FACTORY_SECOND_CHANCE=1`) **and** the `SECOND_CHANCE_ROLE` role is
    configured in the webui - gate, never a default: measurable A/B objective
    (ablation) before any default activation.
    """
    if not settings.second_chance:
        return None
    return models.roles.get(SECOND_CHANCE_ROLE)


async def _translate_chapter(
    session: AsyncSession,
    work: Work,
    bible: Bible,
    alias_index: AliasIndex,
    chapter: Chapter,
    *,
    gateway: LlmGateway,
    settings: Settings,
    prompt_version: str,
    analyst_model: str,
    analyst_model_plain: str | None = None,
    translator_cfg: RoleConfig,
    judge_model: str,
    scene_prompt: str,
    translate_prompt: str,
    judge_prompt: str,
    judge_confirm_prompt: str | None,
    repair_prompt: str,
    second_chance_cfg: RoleConfig | None = None,
    sc_queue: list[_SecondChanceCandidate] | None = None,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
    sub: ChapterSubProgress | None = None,
    translator_limits: ModelWindowLimits | None = None,
    job_id: int | None = None,
) -> ChapterResult:
    """Translate a chapter by adaptive sub-windows (F-7).

    A priori split (`plan_translation_windows`) beyond the estimated output
    token threshold, division fallback on `LlmTruncatedError` (in
    `translate_window`), intra-chapter continuity overlap
    (`window_tail`), `context_hash` per sub-window. A long chapter no longer
    fails entirely: the smallest untranslated unit carries the single
    failure. Difficulty (C2.2) is decided on the whole chapter - same
    effective spec for all sub-windows (invalidation replay).

    `translator_limits` is resolved once per run (before the fan-out of
    arcs) and passed as an immutable value: no concurrent chapter writes into
    the shared state of the gateway (`gateway.models.window_limits`).
    """
    chapter_window = Window(
        work_id=work.id,
        chapter_index=chapter.index,
        segments=tuple(chapter.segments),
    )
    if translator_limits is None:
        translator_limits = await _translator_window_limits(
            session, gateway, translator_cfg
        )
    limits = translator_limits
    eff_cfg, _effort = effective_translator(translator_cfg, chapter_window, bible)
    units = translator_mod.plan_translation_windows(chapter.segments, role=eff_cfg, limits=limits)
    result = ChapterResult(chapter_index=chapter.index, segment_count=len(chapter.segments))
    skipped = 0
    total_units = len(units)
    for unit_index, unit_segments in enumerate(units, start=1):
        unit_sub = sub
        if sub is not None:

            async def unit_sub(
                phase: str,
                message: str,
                task: dict[str, Any] | None = None,
                *,
                _index: int = unit_index,
                _total: int = total_units,
            ) -> None:
                await sub(
                    phase,
                    message,
                    task
                    or counter(
                        _index,
                        _total,
                        "windows",
                        "qa" if phase == "qa" else "translation",
                    ),
                )

        unit_skipped = await _translate_window_unit(
            session,
            work,
            bible,
            alias_index,
            chapter,
            unit_segments,
            gateway=gateway,
            settings=settings,
            prompt_version=prompt_version,
            analyst_model=analyst_model,
            analyst_model_plain=analyst_model_plain,
            translator_cfg=translator_cfg,
            judge_model=judge_model,
            scene_prompt=scene_prompt,
            translate_prompt=translate_prompt,
            judge_prompt=judge_prompt,
            judge_confirm_prompt=judge_confirm_prompt,
            repair_prompt=repair_prompt,
            second_chance_cfg=second_chance_cfg,
            sc_queue=sc_queue,
            session_factory=session_factory,
            sub=unit_sub,
            chapter_result=result,
            job_id=job_id,
        )
        skipped += 1 if unit_skipped else 0
    result.skipped = bool(units) and skipped == len(units)
    return result


async def _translator_window_limits(
    session: AsyncSession, gateway: LlmGateway, translator_cfg: RoleConfig
) -> ModelWindowLimits:
    """Window limits of the translator model (pinned, never "unlimited").

    Read-only: the value already pinned by the configuration is preferred;
    otherwise it is resolved without being written into the shared state of the gateway.
    The caller resolves once per run and passes the immutable value to the chapters.
    """
    limits = gateway.models.window_limits.get("translator")
    if limits is None:
        from factory.llm.config_store import resolve_model_window_limits

        limits = await resolve_model_window_limits(session, translator_cfg)
    return limits


async def _translate_window_unit(
    session: AsyncSession,
    work: Work,
    bible: Bible,
    alias_index: AliasIndex,
    chapter: Chapter,
    unit_segments: Sequence[IrSegment],
    *,
    gateway: LlmGateway,
    settings: Settings,
    prompt_version: str,
    analyst_model: str,
    analyst_model_plain: str | None = None,
    translator_cfg: RoleConfig,
    judge_model: str,
    scene_prompt: str,
    translate_prompt: str,
    judge_prompt: str,
    judge_confirm_prompt: str | None,
    repair_prompt: str,
    second_chance_cfg: RoleConfig | None = None,
    sc_queue: list[_SecondChanceCandidate] | None = None,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
    sub: ChapterSubProgress | None = None,
    chapter_result: ChapterResult,
    job_id: int | None = None,
) -> bool:
    """Translate a sub-window; accumulate into `chapter_result` (F-7).

    Returns True if the window was already finalized (skip, zero LLM call).
    """
    window = Window(
        work_id=work.id,
        chapter_index=chapter.index,
        segments=tuple(unit_segments),
    )
    # Provenance common to the calls of this window (job, chapter, window).
    base_context = _call_context(window, job_id=job_id)
    # C2.2: difficulty on the whole chapter, never on the single sub-window.
    effort_window = Window(
        work_id=work.id,
        chapter_index=chapter.index,
        segments=tuple(chapter.segments),
    )
    context, eff_cfg, translator_effort = await _build_window_context(
        session,
        work,
        bible,
        alias_index,
        window,
        translator_cfg=translator_cfg,
        prompt_version=prompt_version,
        effort_window=effort_window,
    )
    translator_model = eff_cfg.spec

    # M4: persist the segment<->entity dependencies (invariant 6: invalidation).
    decisions_map: dict[str, TermDecision] = {d.entity_id: d for d in bible.decisions}
    await _persist_segment_terms(session, list(window.segments), alias_index, decisions_map)
    # Commit at step boundaries: no write transaction remains
    # open during LLM calls nor during parallel fan-outs (judge passes,
    # dedicated sessions) - otherwise shared SQLite lock = deadlock.
    await session.commit()

    if not chapter_result.context_hash:
        chapter_result.context_hash = context.context_hash
    if await _is_finalized(session, context.context_hash, len(window.segments)):
        await _sub_emit(sub, "traduction", "déjà finalisé (saut)")
        await sync_chapter_status(session, work.id, chapter.index)
        # Resume: the finalized `flagged` window without a persisted attempt remains
        # due (the queue of an interrupted run is lost with it) - re-collect if
        # the gate is open (invariant 6: one attempt per window, never two).
        if sc_queue is not None and second_chance_cfg is not None:
            await _recover_sc_candidate(
                session, window, context,
                gateway=gateway,
                scene_prompt=scene_prompt,
                prompt_version=prompt_version,
                analyst_model=analyst_model,
                analyst_model_plain=analyst_model_plain,
                bible_version=bible.version,
                source_language=work.source_language,
                second_chance_cfg=second_chance_cfg,
                sc_queue=sc_queue,
                chapter_result=chapter_result,
                settings=settings,
                job_id=job_id,
            )
        return True

    # 1. Scene analysis.
    await _sub_emit(sub, "traduction", "analyse de scène")
    scene: SceneAnalysis = await scene_mod.analyze_scene(
        gateway, session, context,
        scene_prompt=scene_prompt, prompt_version=prompt_version, analyst_model=analyst_model,
        analyst_model_plain=analyst_model_plain,
        bible_version=bible.version,
    )
    await session.commit()

    # D-9: "scene speakers" channel - non-trivial forms travel
    # with the chapter result up to the delta phase (batch boundary).
    # Source guard: only verbatim surfaces of the chapter are kept.
    chapter_source = "\n".join(seg.source_text for seg in chapter.segments)
    chapter_result.delta_speakers.extend(
        obs.form
        for obs in speaker_observations(
            scene,
            chapter.index,
            source_text=chapter_source,
            source_language=work.source_language,
        )
    )

    # C2.2: `scene.risk_segments` arrives after assembly - its risks can
    # only escalate the repair (the effective spec enters
    # `repair_key`).
    repair_cfg, repair_effort = (
        escalate_effort(eff_cfg) if scene.risk_segments else (eff_cfg, translator_effort)
    )
    repair_model = repair_cfg.spec

    # 2. Translation pass.
    await _sub_emit(sub, "traduction", "passe de traduction")
    translations = await translator_mod.translate_window(
        gateway, session, context, scene,
        translate_prompt=translate_prompt, prompt_version=prompt_version,
        analyst_model=analyst_model, translator_model=translator_model,
        reasoning_effort=translator_effort, target_language=work.target_language,
        bible_version=bible.version,
        call_context=base_context,
    )
    await session.commit()

    # 2 bis. F-9: `scene.risk_segments` escalates the initial pass by a
    # **second targeted call**. The scene analysis arrives after the context
    # assembly: the escalated spec cannot enter its `context_hash`,
    # so the escalation is a distinct call (namespace `scene_risk`,
    # `goal="reformulate"`), only on the at-risk segments of the window.
    # `repaired_rows` carries the provenance of the texts thus produced.
    repaired_rows: dict[str, _AttemptRecord] = {}
    risk_targets = [
        seg_id for seg_id in window.segment_ids if seg_id in set(scene.risk_segments)
    ]
    if risk_targets:
        await _sub_emit(
            sub,
            "traduction",
            f"second appel ciblé (scène) : {len(risk_targets)} segment(s) à risque",
        )
        risk_translations = dict(translations)
        risk_texts = await repair_mod.repair_window(
            gateway, session, context, window, risk_targets, translations, [], [],
            repair_prompt=repair_prompt, prompt_version=prompt_version,
            translator_model=repair_model, attempt=SCENE_RISK_ATTEMPT,
            reasoning_effort=repair_effort or repair_cfg.reasoning_effort,
            target_language=work.target_language,
            bible_version=bible.version,
            key_namespace="scene_risk", scene=scene, goal="reformulate",
            call_context=base_context,
        )
        for seg_id in risk_targets:
            if seg_id not in risk_texts:
                continue
            translations[seg_id] = risk_texts[seg_id]
            repaired_rows[seg_id] = _AttemptRecord(
                idempotency_key=repair_mod.scene_risk_row_key(
                    context, risk_targets, [], [], SCENE_RISK_ATTEMPT,
                    repair_model, seg_id,
                    repair_prompt=repair_prompt, scene=scene, goal="reformulate",
                    window=window, translations=risk_translations,
                ),
                attempt=SCENE_RISK_ATTEMPT,
                model=repair_model,
                prompt_fingerprint=prompt_fingerprint(repair_prompt),
                texte=risk_texts[seg_id],
            )
        await session.commit()

    # 3. Deterministic QA + multi-pass judge, repair loop (max
    # `MAX_REPAIR_ATTEMPTS` repair rounds).
    # C2.1: reinforced mode on the at-stake windows (difficulty C2.2 or scene
    # risks) - the judge passes are aggregated (majority, median).
    judge_reason = _hard_window_reason(window, bible, scene)
    judge_passes = (
        settings.judge_passes_reinforced if judge_reason else settings.judge_passes
    )
    judge_context = replace(base_context, hard_window_reason=judge_reason)
    checks: list[DeterministicCheck] = []
    judge_result: JudgeResult | None = None
    judge_outcome: judge_mod.JudgeOutcome | None = None
    judge_unavailable: str | None = None
    decision = RoutingDecision.ACCEPTED
    repair_round = 0
    # Segments actually repaired: key + spec of the **last round** that touched
    # them, computed on its pre-repair QA (invariant 6 and 9).
    while True:
        await _sub_emit(sub, "qa", f"vérifications déterministes + juge ({judge_passes} passe(s))")
        checks = deterministic.run_deterministic_checks(
            window, translations, bible, alias_index,
            source_language=work.source_language, target_language=work.target_language,
            scene=scene, generic=_generic_thresholds(settings),
        )
        judge_outcome = None
        judge_unavailable = None
        try:
            judge_outcome = await judge_mod.judge_window(
                gateway, session, context, translations,
                judge_prompt=judge_prompt, confirm_prompt=judge_confirm_prompt,
                prompt_version=prompt_version, judge_model=judge_model,
                passes=judge_passes, target_language=work.target_language,
                scene=scene,
                bible_version=bible.version,
                session_factory=session_factory,
                concurrency=settings.llm_phase_concurrency,
                call_context=judge_context,
            )
        except judge_mod.JudgeUnavailableError as exc:
            # Advisory opinion (D-J30/D-J33): judge unavailable -> the pipeline
            # continues on the deterministic checks alone, without a fabricated score.
            judge_unavailable = exc.reason
            await _sub_emit(sub, "qa", f"juge indisponible ({exc.reason}) : verdict omis")
        judge_result = judge_outcome.result if judge_outcome is not None else None
        decision = routing.route(checks, judge_result, settings=settings)
        # B-6: reinforced re-judge **before** `flagged` publication, triggered by
        # inter-pass disagreement on the presence of a `major+` defect (never the
        # self-declared confidence as long as H9 is undecided); threshold
        # `judge_disagreement_rejudge` fixed before measurement. A single switch:
        # after re-judge, `judge_passes` is already in reinforced mode. The verdict
        # `repair` (then its rounds, which re-judge) is not concerned - "before
        # flagged" applies to the `flagged` verdict.
        if (
            judge_outcome is not None
            and decision == RoutingDecision.FLAGGED
            and judge_passes < settings.judge_passes_reinforced
        ):
            disagreement = judge_mod.interpass_disagreement(judge_outcome.passes)
            if disagreement >= settings.judge_disagreement_rejudge:
                judge_passes = settings.judge_passes_reinforced
                await _sub_emit(
                    sub,
                    "qa",
                    f"re-juge renforcé ({judge_passes} passe(s)) : désaccord inter-passes "
                    f"{disagreement:.2f} ≥ {settings.judge_disagreement_rejudge:.2f}",
                )
                continue
        if decision != RoutingDecision.REPAIR or repair_round >= repair_mod.MAX_REPAIR_ATTEMPTS:
            break
        # Targeted repair: only the **suspects of the failed deterministic
        # checks** (`segment_ids`) can target a repair (D-J30); the
        # judge is advisory and never triggers a repair.
        # F-6: **local** repair - a deterministic failure without a segment
        # no longer entails the repair of the whole window (T6): it
        # is attributed to the probable loci (at-risk segments of the scene) or
        # degraded to `warning` (`repair_targets`).
        judge_issues = list(judge_result.issues) if judge_result is not None else []
        failed_ids = routing.repair_targets(
            window.segment_ids, judge_issues, checks,
            risk_segments=scene.risk_segments,
        )
        if not failed_ids:
            await _sub_emit(sub, "qa", "défauts non localisés : warning (aucune réparation)")
            break
        failed_set = set(failed_ids)
        repair_round += 1
        chapter_result.repair_attempts += 1
        await _sub_emit(sub, "qa", f"réparation ronde {repair_round} · {len(failed_ids)} segment(s)")
        repaired = await repair_mod.repair_window(
            gateway, session, context, window, failed_ids, translations, judge_issues, checks,
            repair_prompt=repair_prompt, prompt_version=prompt_version,
            translator_model=repair_model, attempt=repair_round,
            reasoning_effort=repair_effort or repair_cfg.reasoning_effort,
            target_language=work.target_language,
            bible_version=bible.version,
            scene=scene,
            call_context=base_context,
        )
        for seg_id, texte in repaired.items():
            if seg_id not in failed_set:
                continue  # repair only touches the flagged segments
            repaired_rows[seg_id] = _AttemptRecord(
                idempotency_key=repair_mod.repair_row_key(
                    context, failed_ids, judge_issues, checks, repair_round, repair_model, seg_id,
                    repair_prompt=repair_prompt, scene=scene,
                    window=window, translations=translations,
                ),
                attempt=repair_round,
                model=repair_model,
                prompt_fingerprint=prompt_fingerprint(repair_prompt),
                texte=texte,
            )
        translations = {
            **translations,
            **{seg_id: rec.texte for seg_id, rec in repaired_rows.items()},
        }
        # Step boundary: releases the writes before the next QA round
        # (the judge passes run on their own sessions).
        await session.commit()

    # 4. Second chance: deferred mechanism - the eligible candidate (exit of the
    # "flagged" loop, gate open) is collected at the end of the function and processed
    # at the end of the run by `_run_second_chance_phase` (continuous batch of the dedicated
    # model, invariant 8). Here, the initial candidate **is** the published state.

    # 5. Finalization: accepted / flagged status, persistence of translations + QA.
    # Invariant 9: each row carries the spec that actually produced it - the
    # non-repaired segments keep their initial row (`translation_row_key`,
    # translator model, attempt 1, written if absent); the repaired segments
    # are persisted under the key of the round that produced their final text
    # (repair model, round attempt). The second chance rows (kept or discarded)
    # are persisted by the deferred phase.
    final_status = "accepted" if decision == RoutingDecision.ACCEPTED else "flagged"
    # Judge unavailable: no fabricated score (never the `1.0` of `score(None)`).
    final_score = (
        None
        if judge_result is None
        else routing.score(
            judge_result,
            source_units=_window_source_units(window, work.source_language),
            settings=settings,
        )
    )
    # **Per-segment** verdict (B-3): each published row carries the status of
    # **its** localized issues + deterministic suspects - the window verdict
    # (`final_status`, aggregate) remains that of the shared QA and of the repair
    # routing (B-3 section 4).
    seg_statuses = routing.segment_statuses(
        window.segment_ids, checks, judge_result, settings=settings
    )
    await _sub_emit(
        sub, "qa", f"verdict {final_status} · {len(window.segments)} segment(s)"
    )
    await _sub_emit(sub, "traduction", "finalisation")
    # A single current row per segment (invariant 9): final **and**
    # drafts of a previous context (M4 seam, invalidation, resume,
    # pending human proposal) are kept but superseded. Their
    # verdicts disappear with the text they described (single rule).
    await persist.supersede_open_translations_for_segments(session, window.segment_ids)
    published: dict[str, _AttemptRecord] = dict(repaired_rows)
    # Complete provenance for the deferred second chance phase: the `_AttemptRecord`
    # equivalent of each persisted row (key, model, attempt, text)
    # and its row ID (material of the anti-overwrite guard).
    initial_rows: dict[str, _AttemptRecord] = {}
    published_row_ids: dict[str, int] = {}
    final_row_id = 0
    for seg_id in window.segment_ids:
        record = published.get(seg_id)
        if record is None:
            record = _AttemptRecord(
                idempotency_key=translator_mod.translation_row_key(
                    context, analyst_model, translator_model, seg_id,
                    translate_prompt=translate_prompt,
                ),
                attempt=1,
                model=translator_model,
                prompt_fingerprint=prompt_fingerprint(translate_prompt),
                texte=translations.get(seg_id, ""),
            )
        row = await _persist_translation(
            session,
            segment_id=seg_id,
            attempt=record.attempt,
            texte=record.texte,
            context_hash=context.context_hash,
            idempotency_key=record.idempotency_key,
            model=record.model,
            prompt_version=prompt_version,
            bible_version=bible.version,
            status=seg_statuses[seg_id].value,
            prompt_fingerprint=record.prompt_fingerprint or None,
        )
        initial_rows[seg_id] = record
        published_row_ids[seg_id] = row.id
        if seg_id == window.segment_ids[0]:
            final_row_id = row.id

    threshold_set_id = build_threshold_set(settings).id
    await _persist_qa(
        session, translation_id=final_row_id, kind="deterministic",
        checks=checks, score=None, verdict=final_status, judge_model=None,
        threshold_set=threshold_set_id,
    )
    await _persist_qa(
        session, translation_id=final_row_id, kind="judge",
        checks=None, score=final_score, verdict=final_status, judge_model=judge_model,
        judge_passes=[p.to_dict() for p in judge_outcome.passes] if judge_outcome else None,
        judge_result=judge_result,
        judge_unavailable=judge_unavailable,
        score_version=routing.SCORE_VERSION,
        threshold_set=threshold_set_id,
    )

    # Count per **segment** (B-3 section 1): no longer a block `len(window.segment_ids)`.
    # Accumulation into the chapter aggregate (F-7: one window per sub-window).
    chapter_result.accepted += sum(
        1 for st in seg_statuses.values() if st == RoutingDecision.ACCEPTED
    )
    chapter_result.flagged += sum(
        1 for st in seg_statuses.values() if st == RoutingDecision.FLAGGED
    )
    await sync_chapter_status(session, work.id, chapter.index)

    flagged_segments = [sid for sid in window.segment_ids if seg_statuses[sid] == RoutingDecision.FLAGGED]
    # B-3 section 3: second chance triggers on the presence of at least one
    # doubtful segment (`flagged` or signaled) - the window verdict is its
    # aggregate (`final_status`) - and `sc_targets` focuses the doubtful
    # segments (never the clean segments).
    if sc_queue is not None and second_chance_cfg is not None and (
        final_status == "flagged" or flagged_segments
    ):
        # Collection of the second chance candidate (B-3 section 3): targets **limited
        # to the doubtful segments** (`flagged` or signaled) - never the clean
        # segments (cost and degradation risk). The rest of the material is
        # frozen here for the deferred phase (keys computed on this pre-repair
        # QA).
        sc_targets = _sc_targets(
            window,
            list(judge_result.issues) if judge_result else [],
            list(checks),
            settings=settings,
        )
        sc_queue.append(
            _SecondChanceCandidate(
                chapter_result=chapter_result,
                chapter_index=chapter.index,
                context=context,
                window=window,
                scene=scene,
                sc_targets=sc_targets,
                issues=list(judge_result.issues) if judge_result else [],
                checks=list(checks),
                translations=dict(translations),
                initial_rows=dict(initial_rows),
                published_row_ids=dict(published_row_ids),
                published_statuses={seg: st.value for seg, st in seg_statuses.items()},
                # The reference is the **published** status: after exhaustion of the
                # repairs, a REPAIR decision is published as FLAGGED.
                baseline_decision=(
                    decision
                    if decision == RoutingDecision.ACCEPTED
                    else RoutingDecision.FLAGGED
                ),
                baseline_score=(
                    None
                    if judge_result is None
                    else routing.score(
                        judge_result,
                        source_units=_window_source_units(window, work.source_language),
                        settings=settings,
                    )
                ),
                baseline_accepted=sum(
                    1 for st in seg_statuses.values() if st == RoutingDecision.ACCEPTED
                ),
                judge_passes=judge_passes,
                repair_round=repair_round,
                sc_model=second_chance_cfg.spec,
                sc_reasoning_effort=second_chance_cfg.reasoning_effort,
                job_id=job_id,
            )
        )
    return False


def _sc_targets(
    window: Window,
    issues: list[QaIssue],
    checks: list[DeterministicCheck],
    *,
    settings: Settings,
) -> list[str]:
    """Targets of a second chance attempt: the **doubtful** segments (B-3 section 3).

    Mechanism distinct from repair (D-J30): the judge issues can
    participate in the targeting of this deferred re-translation, but never in a
    repair; the repair routing reads only the deterministic part.

    Signaled segments (localized judge issues UNION deterministic check
    suspects) or `flagged` by their segment verdict - the whole window
    only when no signal localizes (non-localizable doubt). Never the clean
    segments: second chance does not degrade the `accepted` segments.
    """
    window_ids = set(window.segment_ids)
    signaled = {
        i.segment_id for i in issues if i.segment_id in window_ids
    } | {
        sid for c in checks if not c.passed for sid in c.segment_ids if sid in window_ids
    }
    statuses = routing.segment_statuses(
        window.segment_ids, checks, JudgeResult(issues=issues), settings=settings
    )
    flagged = {sid for sid, st in statuses.items() if st == RoutingDecision.FLAGGED}
    targets = sorted(signaled | flagged)
    return targets if targets else list(window.segment_ids)


async def _writable_segments(
    sc_session: AsyncSession, candidate: _SecondChanceCandidate
) -> list[str]:
    """Anti-overwrite guard: segments whose published row is **still** the
    pinned row, at the **unchanged status** since collection (B-3: the status
    is per segment), without any other open row (human draft included).

    The current row is verified by its **pinned ID** (`published_row_ids`) and
    its **pinned status** (`published_statuses`), never by the highest
    attempt: the superseded history can carry higher attempts
    (repairs, old second chances) than the current published row
    (invariant 9), and a human mark (`accepted` <-> `flagged`, without a new
    row) changes the status - human decision, never overwritten.
    """
    writable: list[str] = []
    for seg_id in candidate.window.segment_ids:
        pinned_id = candidate.published_row_ids.get(seg_id)
        expected_status = candidate.published_statuses.get(seg_id)
        if pinned_id is None or expected_status is None:
            continue
        pinned = (
            (await sc_session.execute(select(Translation).where(Translation.id == pinned_id)))
            .scalars()
            .first()
        )
        if pinned is None or pinned.status != expected_status:
            continue
        other = (
            await sc_session.execute(
                select(Translation.id)
                .where(
                    Translation.segment_id == seg_id,
                    Translation.status.in_(OPEN_STATUSES),
                    Translation.id != pinned_id,
                )
                .limit(1)
            )
        ).first()
        if other is not None:
            continue  # human edition or pending proposal
        writable.append(seg_id)
    return writable


async def _recover_sc_candidate(
    session: AsyncSession,
    window: Window,
    context: AssembledContext,
    *,
    gateway: LlmGateway,
    scene_prompt: str,
    prompt_version: str,
    analyst_model: str,
    analyst_model_plain: str | None,
    bible_version: int | None,
    source_language: str,
    second_chance_cfg: RoleConfig,
    sc_queue: list[_SecondChanceCandidate],
    chapter_result: ChapterResult,
    settings: Settings,
    job_id: int | None = None,
) -> bool:
    """Re-collect a second chance candidate for a finalized window.

    Resume after pause or failure: the in-memory queue dies with the run, but
    a `flagged` window remains **due** as long as no attempt has been
    persisted (row of the dedicated model) - one attempt per window, never two
    (invariant 9). The frozen material is re-read from the database: current published
    rows, QA attached to the anchor row (checks + judge issues);
    the context is the one assembled for the chapter (identical to the translation
    pass, invariant 6). A human edition or draft makes the
    window ineligible (never against a human decision).

    F-5: the scene analysis is rebuilt here (replayed from the `scene_key`
    cache when the window has already been translated - zero LLM call). Without
    it, the resumed second chance attempt would diverge from the normal flow
    (empty scene block, different idempotency key -> never replayed).
    """
    if any(c.chapter_index == window.chapter_index for c in sc_queue):
        return False  # already collected by this run (the seam re-sees the chapters)
    rows = (
        (
            await session.execute(
                select(Translation).where(Translation.segment_id.in_(window.segment_ids))
            )
        )
        .scalars()
        .all()
    )
    current: dict[str, Translation] = {}
    for row in rows:
        if row.model == second_chance_cfg.spec:
            return False  # attempt already persisted for this window
        if row.status in OPEN_STATUSES:
            if row.segment_id in current or row.status != "flagged":
                return False  # non-flagged row or pending edition/draft
            current[row.segment_id] = row
    if set(current) != set(window.segment_ids):
        return False

    # Frozen QA material re-read from the pair attached to the anchor row
    # (`_persist_qa`: one pair per nature per window).
    anchor_id = current[window.segment_ids[0]].id
    qa_rows = (
        (
            await session.execute(
                select(QaResult)
                .where(QaResult.translation_id == anchor_id)
                .order_by(QaResult.id)
            )
        )
        .scalars()
        .all()
    )
    checks: list[DeterministicCheck] = []
    judge = JudgeResult()
    judge_available = True
    judge_passes = judge_mod.JUDGE_PASSES_DEFAULT
    for qa in qa_rows:
        payload = decode_qa_payload(qa.checks)
        if qa.kind == "deterministic" and payload:
            checks = [DeterministicCheck.model_validate(c) for c in payload]
        elif qa.kind == "judge" and payload:
            if isinstance(payload, dict) and payload.get("unavailable"):
                # Judge unavailable at publication: no fabricated score.
                judge_available = False
                continue
            judge = JudgeResult(
                issues=[QaIssue.model_validate(i) for i in payload.get("issues", [])],
                confidence=float(payload.get("confidence") or 0.0),
                notes=payload.get("notes"),
            )
            passes = len(payload.get("passes") or [])
            if passes >= 1:
                judge_passes = passes
    scene = await scene_mod.analyze_scene(
        gateway, session, context,
        scene_prompt=scene_prompt, prompt_version=prompt_version,
        analyst_model=analyst_model, analyst_model_plain=analyst_model_plain,
        bible_version=bible_version,
    )
    await session.commit()
    sc_targets = _sc_targets(window, list(judge.issues), checks, settings=settings)
    sc_queue.append(
        _SecondChanceCandidate(
            chapter_result=chapter_result,
            chapter_index=window.chapter_index,
            context=context,
            window=window,
            scene=scene,
            sc_targets=sc_targets,
            issues=list(judge.issues),
            checks=checks,
            translations={seg: current[seg].texte for seg in window.segment_ids},
            initial_rows={
                seg: _AttemptRecord(
                    idempotency_key=current[seg].idempotency_key,
                    attempt=current[seg].attempt,
                    model=current[seg].model or "",
                    texte=current[seg].texte,
                    prompt_fingerprint=current[seg].prompt_fingerprint or "",
                )
                for seg in window.segment_ids
            },
            published_row_ids={seg: current[seg].id for seg in window.segment_ids},
            published_statuses={seg: current[seg].status for seg in window.segment_ids},
            baseline_decision=RoutingDecision.FLAGGED,
            baseline_score=(
                routing.score(
                    judge,
                    source_units=_window_source_units(window, source_language),
                    settings=settings,
                )
                if judge_available
                else None
            ),
            baseline_accepted=sum(
                1 for seg in window.segment_ids if current[seg].status == "accepted"
            ),
            judge_passes=judge_passes,
            repair_round=0,
            sc_model=second_chance_cfg.spec,
            sc_reasoning_effort=second_chance_cfg.reasoning_effort,
            job_id=job_id,
        )
    )
    return True


async def _run_second_chance_phase(
    candidates: list[_SecondChanceCandidate],
    *,
    session_factory: async_sessionmaker[AsyncSession] | None,
    work: Work,
    bible: Bible,
    alias_index: AliasIndex,
    gateway: LlmGateway,
    settings: Settings,
    judge_model: str,
    judge_prompt: str,
    judge_confirm_prompt: str | None,
    repair_prompt: str,
    prompt_version: str,
    session: AsyncSession | None = None,
    checkpoint: Callable[[], Awaitable[None]] | None = None,
    progress: Callable[[dict[str, Any]], Awaitable[None]] | None = None,
    overall: dict[str, Any] | None = None,
) -> None:
    """Deferred and grouped second chance phase (invariant 8: after
    translation, before the per-arc consistency audit).

    A single continuous batch of the dedicated model (avoids translator <-> second
    chance ping-pong); one - and only one - attempt per window and per run;
    anti-overwrite guard: a segment is re-eligible only if the published row
    is still its current `flagged` row, without a pending draft
    (human decision or new attempt = silent abandonment); the context
    is that of the translation (frozen at collection). Selection of the best
    candidate by `routing.is_better`, never against the judge verdict - the
    discarded second chance candidate is kept `superseded` with its
    re-QA (provenance for ablation, invariant 9).

    `session_factory` opens a work session per candidate; without a factory,
    the calling session `session` is reused (single-chapter fallback).
    """
    threshold_set_id = build_threshold_set(settings).id
    ordered = sorted(candidates, key=lambda c: c.chapter_index)
    total = len(ordered)
    for i, candidate in enumerate(ordered, start=1):
        if checkpoint is not None:
            await checkpoint()
        async with AsyncExitStack() as stack:
            sc_session: AsyncSession | None
            if session_factory is not None:
                sc_session = await stack.enter_async_context(session_factory())
            else:
                sc_session = session
            if sc_session is None:
                raise ValueError("session_factory ou session requis pour la seconde chance")

            # Anti-overwrite guard: the published row must still be the
            # current `flagged` row, without a pending human proposal -
            # verified before **any** write of the phase (invariant 9): an
            # edited segment (human or draft) is silently abandoned.
            # Re-verified at write time (see below): LLM calls are
            # long, an edition can occur in between.
            writable = await _writable_segments(sc_session, candidate)
            writable_set = set(writable)
            # Eligible targets: `sc_targets` INTERSECT rewritable segments (in
            # the order of `sc_targets`) - the same filtered material feeds the call
            # key and the row keys.
            eligible = [seg_id for seg_id in candidate.sc_targets if seg_id in writable_set]

            if eligible:
                # Key material filtered to the eligible segments: `failed_ids`
                # and issues enter `second_chance_key` (via the digest);
                # the checks are filtered by `segment_ids`, their digest
                # using only the names of the failing checks.
                eligible_set = set(eligible)
                issues_f = [iss for iss in candidate.issues if iss.segment_id in eligible_set]
                checks_f = [
                    c for c in candidate.checks if not c.segment_ids or set(c.segment_ids) & eligible_set
                ]
                # `attempt = max + 1` (rule `persist.next_attempt`, all
                # rows included) integrating the in-flight attempts of this run.
                sc_attempt = max(
                    await persist.next_attempt(sc_session, eligible),
                    max(1, candidate.repair_round) + 1,
                )
                base_context = _call_context(
                    candidate.window, job_id=candidate.job_id
                )
                # The reason is carried only if the passes were actually
                # reinforced: a call with default passes must not suggest
                # an extra pass cost.
                judge_context = replace(
                    base_context,
                    hard_window_reason=(
                        _hard_window_reason(candidate.window, bible, candidate.scene)
                        if candidate.judge_passes > settings.judge_passes
                        else None
                    ),
                )
                sc_texts = await repair_mod.repair_window(
                    gateway, sc_session, candidate.context, candidate.window,
                    eligible, candidate.translations, issues_f, checks_f,
                    repair_prompt=repair_prompt, prompt_version=prompt_version,
                    translator_model=candidate.sc_model, attempt=sc_attempt,
                    reasoning_effort=candidate.sc_reasoning_effort,
                    target_language=work.target_language,
                    bible_version=bible.version,
                    role=SECOND_CHANCE_ROLE,
                    key_namespace="second_chance",
                    scene=candidate.scene,
                    call_context=base_context,
                )
                sc_records: dict[str, _AttemptRecord] = {}
                for seg_id, texte in sc_texts.items():
                    if seg_id not in eligible_set:
                        continue  # second chance only touches the concerned segments
                    sc_records[seg_id] = _AttemptRecord(
                        idempotency_key=repair_mod.second_chance_row_key(
                            candidate.context, eligible, issues_f, checks_f,
                            sc_attempt, candidate.sc_model, seg_id,
                            repair_prompt=repair_prompt, scene=candidate.scene,
                            window=candidate.window, translations=candidate.translations,
                        ),
                        attempt=sc_attempt,
                        prompt_fingerprint=prompt_fingerprint(repair_prompt),
                        model=candidate.sc_model,
                        texte=texte,
                    )
                # Step boundary: releases the writes of the attempt before
                # the re-QA (the judge passes run on their sessions).
                await sc_session.commit()
                sc_translations = {
                    **candidate.translations,
                    **{s: r.texte for s, r in sc_records.items()},
                }
                sc_checks = deterministic.run_deterministic_checks(
                    candidate.window, sc_translations, bible, alias_index,
                    source_language=work.source_language, target_language=work.target_language,
                    scene=candidate.scene, generic=_generic_thresholds(settings),
                )
                sc_outcome: judge_mod.JudgeOutcome | None = None
                sc_unavailable: str | None = None
                try:
                    sc_outcome = await judge_mod.judge_window(
                        gateway, sc_session, candidate.context, sc_translations,
                        judge_prompt=judge_prompt, confirm_prompt=judge_confirm_prompt,
                        prompt_version=prompt_version,
                        judge_model=judge_model,
                        passes=candidate.judge_passes, target_language=work.target_language,
                        scene=candidate.scene,
                        bible_version=bible.version,
                        session_factory=session_factory,
                        concurrency=settings.llm_phase_concurrency,
                        call_context=judge_context,
                    )
                except judge_mod.JudgeUnavailableError as exc:
                    sc_unavailable = exc.reason
                sc_judge = sc_outcome.result if sc_outcome is not None else None
                sc_decision = routing.route(sc_checks, sc_judge, settings=settings)
                # B-6: same re-judge gate as the main QA loop - the
                # `flagged` verdict that is about to be compared (and sometimes published) here
                # is not left to a judgment with inter-pass disagreement.
                # A single switch (guard `candidate.judge_passes <
                # judge_passes_reinforced`), never a loop; the verdict
                # `repair` remains outside the gate (plan section 5 rule).
                if (
                    sc_outcome is not None
                    and sc_decision == RoutingDecision.FLAGGED
                    and candidate.judge_passes < settings.judge_passes_reinforced
                ):
                    disagreement = judge_mod.interpass_disagreement(sc_outcome.passes)
                    if disagreement >= settings.judge_disagreement_rejudge:
                        try:
                            sc_outcome = await judge_mod.judge_window(
                                gateway, sc_session, candidate.context, sc_translations,
                                judge_prompt=judge_prompt, confirm_prompt=judge_confirm_prompt,
                                prompt_version=prompt_version,
                                judge_model=judge_model,
                                passes=settings.judge_passes_reinforced,
                                target_language=work.target_language,
                                scene=candidate.scene,
                                bible_version=bible.version,
                                session_factory=session_factory,
                                concurrency=settings.llm_phase_concurrency,
                                call_context=judge_context,
                            )
                        except judge_mod.JudgeUnavailableError as exc:
                            sc_outcome = None
                            sc_unavailable = exc.reason
                        sc_judge = sc_outcome.result if sc_outcome is not None else None
                        sc_decision = routing.route(sc_checks, sc_judge, settings=settings)
                sc_score = (
                    None
                    if sc_judge is None
                    else routing.score(
                        sc_judge,
                        source_units=_window_source_units(
                            candidate.window, work.source_language
                        ),
                        settings=settings,
                    )
                )
                sc_statuses = routing.segment_statuses(
                    candidate.window.segment_ids, sc_checks, sc_judge, settings=settings
                )
                sc_selected = routing.is_better(
                    sc_decision,
                    sc_score,
                    candidate.baseline_decision,
                    candidate.baseline_score,
                    candidate_accepted=sum(
                        1 for st in sc_statuses.values() if st == RoutingDecision.ACCEPTED
                    ),
                    baseline_accepted=candidate.baseline_accepted,
                    min_gain=settings.second_chance_min_gain,
                )
                # Attempt executed, whatever the selection.
                candidate.chapter_result.second_chance_attempts += 1

                # Anti-overwrite guard **re-verified at write time**: since the
                # first verification, two long LLM calls have elapsed -
                # an edition or human draft occurring during the call
                # excludes the segment from any write (TOCTOU).
                writable = await _writable_segments(sc_session, candidate)
                writable_set = set(writable)

                if sc_selected:
                    # The second chance candidate wins: it becomes the
                    # published candidate (status, persisted QA, translation rows).
                    # The guard applies to any write: an edited segment
                    # is never superseded nor rewritten (invariant 9) - and only
                    # the **pinned** row is superseded, never a human row
                    # that would have been published in the meantime.
                    published = dict(candidate.initial_rows)
                    published.update(sc_records)
                    final_status = (
                        "accepted" if sc_decision == RoutingDecision.ACCEPTED else "flagged"
                    )
                    final_row_id = 0
                    for seg_id in candidate.window.segment_ids:
                        if seg_id not in writable_set:
                            continue  # guard: edited segment, never rewritten
                        superseded = cast(
                            "CursorResult[Any]",
                            await sc_session.execute(
                                update(Translation)
                                .where(
                                    Translation.id == candidate.published_row_ids[seg_id],
                                    Translation.status
                                    == candidate.published_statuses.get(seg_id, "flagged"),
                                )
                                .values(status="superseded")
                            ),
                        )
                        if superseded.rowcount != 1:
                            continue  # concurrent edition during the phase: abandon
                        # The pinned row is replaced: its verdict no longer
                        # describes the published text (single lifecycle rule).
                        await persist.delete_qa_for_translations(
                            sc_session, [candidate.published_row_ids[seg_id]]
                        )
                        record = published[seg_id]
                        row = await _persist_translation(
                            sc_session,
                            segment_id=seg_id,
                            attempt=record.attempt,
                            texte=record.texte,
                            context_hash=candidate.context.context_hash,
                            idempotency_key=record.idempotency_key,
                            model=record.model,
                            prompt_version=prompt_version,
                            bible_version=bible.version,
                            status=sc_statuses[seg_id].value,
                            prompt_fingerprint=record.prompt_fingerprint or None,
                        )
                        if final_row_id == 0:
                            final_row_id = row.id
                    if final_row_id:
                        # A single QA pair per row and per nature: the row
                        # re-published identically already carried the pre-SC pair
                        # (contradictory verdict on the same text) - it is
                        # replaced, the verdict describes the current text.
                        await sc_session.execute(
                            delete(QaResult).where(
                                QaResult.translation_id == final_row_id,
                                QaResult.kind.in_(("deterministic", "judge")),
                            )
                        )
                        await _persist_qa(
                            sc_session, translation_id=final_row_id, kind="deterministic",
                            checks=sc_checks, score=None, verdict=final_status, judge_model=None,
                            threshold_set=threshold_set_id,
                        )
                        await _persist_qa(
                            sc_session, translation_id=final_row_id, kind="judge",
                            checks=None, score=sc_score, verdict=final_status, judge_model=judge_model,
                            judge_passes=(
                                [p.to_dict() for p in sc_outcome.passes]
                                if sc_outcome is not None
                                else None
                            ),
                            judge_result=sc_judge,
                            judge_unavailable=sc_unavailable,
                            score_version=routing.SCORE_VERSION,
                            threshold_set=threshold_set_id,
                        )
                    candidate.chapter_result.second_chance_used += sum(
                        1 for s in sc_records if s in writable_set
                    )
                elif sc_records:
                    # Second chance attempt discarded: the row is kept
                    # (never published, `superseded`) and its re-QA is attached to it -
                    # complete provenance for ablation (invariant 9).
                    sc_row_id = 0
                    for seg_id in sorted(sc_records):
                        if seg_id not in writable_set:
                            continue  # guard: edited segment, no write
                        rec = sc_records[seg_id]
                        row = await _persist_translation(
                            sc_session,
                            segment_id=seg_id,
                            attempt=rec.attempt,
                            texte=rec.texte,
                            context_hash=candidate.context.context_hash,
                            idempotency_key=rec.idempotency_key,
                            model=rec.model,
                            prompt_version=prompt_version,
                            bible_version=bible.version,
                            status="superseded",
                            prompt_fingerprint=rec.prompt_fingerprint or None,
                        )
                        if sc_row_id == 0:
                            sc_row_id = row.id
                    if sc_row_id:
                        await _persist_qa(
                            sc_session, translation_id=sc_row_id, kind="deterministic",
                            checks=sc_checks, score=None, verdict=sc_decision.value,
                            judge_model=None,
                            threshold_set=threshold_set_id,
                        )
                        await _persist_qa(
                            sc_session, translation_id=sc_row_id, kind="judge",
                            checks=None, score=sc_score, verdict=sc_decision.value,
                            judge_model=judge_model,
                            judge_passes=(
                                [p.to_dict() for p in sc_outcome.passes]
                                if sc_outcome is not None
                                else None
                            ),
                            judge_result=sc_judge,
                            judge_unavailable=sc_unavailable,
                            score_version=routing.SCORE_VERSION,
                            threshold_set=threshold_set_id,
                        )
                # Per-segment recount of the final state actually left in the
                # database - on **the whole chapter** (F-7: the sub-windows
                # share an aggregate): published verdict for the rows written
                # by the phase, current status unchanged for the segments kept
                # by the guard (never against a human edition).
                chapter_segments = [
                    seg.id
                    for ch in work.chapters
                    if ch.index == candidate.chapter_index
                    for seg in ch.segments
                ]
                final_rows = (
                    (
                        await sc_session.execute(
                            select(Translation).where(
                                Translation.segment_id.in_(chapter_segments),
                                Translation.status.in_(FINAL_STATUSES),
                            )
                        )
                    )
                    .scalars()
                    .all()
                )
                latest_final: dict[str, tuple[int, int, str]] = {}
                for row in final_rows:
                    key = (row.attempt, row.id)
                    if row.segment_id not in latest_final or key > latest_final[row.segment_id][:2]:
                        latest_final[row.segment_id] = (row.attempt, row.id, row.status)
                chapter_result = candidate.chapter_result
                chapter_result.accepted = 0
                chapter_result.flagged = 0
                for seg_id in chapter_segments:
                    state = latest_final.get(seg_id, (0, 0, "flagged"))[2]
                    if state == "accepted":
                        chapter_result.accepted += 1
                    else:
                        chapter_result.flagged += 1
                await sync_chapter_status(sc_session, work.id, candidate.chapter_index)
                await sc_session.commit()

        if progress is not None:
            await progress(
                progress_event(
                    "qa",
                    i,
                    total,
                    f"seconde chance · chapitre {candidate.chapter_index}",
                    overall=overall,
                    task=counter(i, total, "chapters", "second_chance"),
                )
            )


async def _retranslate_delta_chapters(
    session_factory: async_sessionmaker[AsyncSession],
    work: Work,
    chapters: Sequence[Chapter],
    chapter_indices: Sequence[int],
    *,
    gateway: LlmGateway,
    settings: Settings,
    prompt_version: str,
    analyst_model: str,
    analyst_model_plain: str | None,
    translator_cfg: RoleConfig,
    judge_model: str,
    scene_prompt: str,
    translate_prompt: str,
    judge_prompt: str,
    judge_confirm_prompt: str | None,
    repair_prompt: str,
    translator_limits: ModelWindowLimits,
    job_id: int | None,
    progress: Callable[[dict[str, Any]], Awaitable[None]] | None,
    overall: Callable[[], dict[str, Any]],
    checkpoint: Callable[[], Awaitable[None]] | None,
) -> list[ChapterResult]:
    """Re-translate once the chapters invalidated by the delta phase.

    **Bounded** pass (no recursion, no new delta, no new
    invalidation) on the only chapters of the run actually invalidated, in
    canonical order. The path is that of the initial pass
    (`_translate_chapter`: same models, prompts, budget and throughput). The bible
    is reloaded after the delta: the discovered entities and aliases must
    enter the context, otherwise the re-translation would replay the old hash and
    would not apply the discovery.

    The deferred second chance remains a pre-delta phase: this pass does not
    collect any candidate (a single pass, no ping-pong). The `stale` rows
    remain in the history (append-only); `sync_chapter_status`
    resets the chapter to its final rows. A re-translation failure
    propagates a clear error: the job must never end in success
    with `stale` chapters. Budget and cancellation are re-raised as-is.

    Continuity cascade: re-translating a chapter changes its final verbatim,
    so the `context_hash` of the next chapter may no longer be reproducible.
    This **bounded** pass does not follow this cascade: a chapter not
    invalidated by the delta is not re-translated here (it remains `translated` /
    `flagged`, hence visible to the audit). A later invalidation will
    flag it; this is the explicit trade-off between immediate correction and
    absence of a delta -> re-translation -> delta loop.
    """
    by_index = {chapter.index: chapter for chapter in chapters}
    targets = sorted({int(index) for index in chapter_indices if int(index) in by_index})
    if not targets:
        return []
    async with session_factory() as load_session:
        bible = await persist.load_bible(load_session, work.id)
    if bible is None:
        raise RuntimeError(
            f"re-traduction apres delta impossible : bible introuvable pour {work.id}"
        )
    alias_index = AliasIndex([(a.alias_form, a.entity_id) for a in bible.aliases])
    results: list[ChapterResult] = []
    total = len(targets)
    for position, chapter_index in enumerate(targets, start=1):
        if checkpoint is not None:
            await checkpoint()
        chapter = by_index[chapter_index]

        async def _sub(
            phase: str,
            message: str,
            task: dict[str, Any] | None = None,
            *,
            _position: int = position,
            _chapter_index: int = chapter_index,
        ) -> None:
            if progress is None:
                return
            await progress(
                progress_event(
                    "re_translation",
                    _position,
                    total,
                    f"chapitre {_chapter_index} - {message}",
                    overall=overall(),
                    task=task
                    or counter(_position, total, "chapters", "re_translation"),
                )
            )

        async with session_factory() as chapter_session:
            try:
                chapter_result = await _translate_chapter(
                    chapter_session,
                    work,
                    bible,
                    alias_index,
                    chapter,
                    gateway=gateway,
                    settings=settings,
                    prompt_version=prompt_version,
                    analyst_model=analyst_model,
                    analyst_model_plain=analyst_model_plain,
                    translator_cfg=translator_cfg,
                    judge_model=judge_model,
                    scene_prompt=scene_prompt,
                    translate_prompt=translate_prompt,
                    judge_prompt=judge_prompt,
                    judge_confirm_prompt=judge_confirm_prompt,
                    repair_prompt=repair_prompt,
                    second_chance_cfg=None,
                    sc_queue=None,
                    session_factory=session_factory,
                    sub=_sub,
                    translator_limits=translator_limits,
                    job_id=job_id,
                )
            except (BudgetExceeded, JobCanceled):
                raise
            except Exception as exc:
                await chapter_session.rollback()
                raise RuntimeError(
                    "re-traduction apres delta echouee pour le chapitre "
                    f"{chapter_index}: {exc}"
                ) from exc
            await chapter_session.commit()
            status = await sync_chapter_status(chapter_session, work.id, chapter_index)
            await chapter_session.commit()
        if status not in ("translated", "flagged"):
            raise RuntimeError(
                "re-traduction apres delta : chapitre "
                f"{chapter_index} non final (statut {status})"
            )
        results.append(chapter_result)
    return results


async def run_translation(
    session: AsyncSession,
    session_factory: async_sessionmaker[AsyncSession],
    work: Work,
    gateway: LlmGateway,
    settings: Settings,
    models: ModelsConfig,
    *,
    checkpoint: Callable[[], Awaitable[None]] | None = None,
    progress: Callable[[dict[str, Any]], Awaitable[None]] | None = None,
    delta_work: Work | None = None,
    delta_sweep: bool = True,
    job_id: int | None = None,
) -> TranslationResult:
    """Translate the work chapter by chapter (M2).

    `checkpoint` (cooperative pause, D-W3) is consulted before each chapter:
    a pause never interrupts an in-flight window, the resume restarts at the
    next non-finalized chapter (idempotency by `context_hash`: zero duplicate).
    `progress` (W6): `{phase, current, total, message}` after each chapter -
    phases emitted: `traduction` (one step per translated chapter), then
    `couture` (M4 stabilization, one step per verified chapter, multi-arc
    works only), then `qa` (deferred second chance, one step per processed
    candidate), then `delta` (D-9, one step per swept chapter), then
    `re_translation` (a single pass on the chapters invalidated by the delta,
    if the delta signaled some).
    Fine intra-chapter progress: `traduction`
    (scene, pass, finalization) and `qa` (judge, repair, verdict) - the
    message carries the chapter and the sub-step, the scale remains the chapters.

    Arcs in parallel (invariant 8); with several arcs, a sequential **M4
    stabilization** closes the run on a fixed point (see below). The
    **second chance** is grouped at the end of the run: a single continuous batch of the
    dedicated model (no translator <-> second chance ping-pong), one attempt per
    window, context frozen at translation time (the translator sees the
    pre-second-chance state of the previous chapter - assumed drift).
    """
    bible = await persist.load_bible(session, work.id)
    if bible is None:
        raise ValueError(f"bible introuvable pour l'œuvre {work.id} (pré-passe requis)")

    alias_index = AliasIndex([(a.alias_form, a.entity_id) for a in bible.aliases])
    prompt_version = settings.prompts_version
    scene_prompt, translate_prompt, judge_prompt, repair_prompt, judge_confirm_prompt = (
        _format_prompts(
            scene_mod.load_scene_prompt(settings.prompts_dir, prompt_version),
            translator_mod.load_translate_prompt(settings.prompts_dir, prompt_version),
            judge_mod.load_judge_prompt(settings.prompts_dir, prompt_version),
            repair_mod.load_repair_prompt(settings.prompts_dir, prompt_version),
            judge_mod.load_judge_confirm_prompt(settings.prompts_dir, prompt_version),
            work.source_language,
            work.target_language,
        )
    )
    # Effective identifiers (model + reasoning): enter `context_hash`
    # and the idempotency keys - changing `thinking`/`reasoning_effort` re-translates
    # (invariant 6). The translator role is passed as config: the effective spec is
    # escalated per window (C2.2, `effective_translator`).
    analyst_model = models.get("analyst").spec
    analyst_model_plain = without_thinking(models.get("analyst")).spec
    translator_cfg = models.get("translator")
    judge_model = models.get("judge").spec
    second_chance_cfg = _second_chance_cfg(models, settings)

    chapters = sorted(work.chapters, key=lambda c: c.index)
    groups = _arc_groups(work, chapters)
    seams = _seam_chapter_indices(groups)
    parallel_groups = _parallel_arc_groups(groups, seams)
    # F2: window limits resolved once, before any fan-out.
    # They are passed as an immutable value to `_translate_chapter`; no
    # concurrent chapter mutates `gateway.models.window_limits`.
    translator_limits = await _translator_window_limits(session, gateway, translator_cfg)
    result = TranslationResult(work_id=work.id)
    result.profile_fallbacks = fallback_language_codes(
        source=work.source_language, target=work.target_language
    )
    by_index: dict[int, ChapterResult] = {}
    done = 0
    total_segments = sum(len(chapter.segments) for chapter in chapters)
    done_segments = 0
    # Chapters already counted in the gauge (seams only go through M4).
    counted_chapters: set[int] = set()
    # Arcs translate in parallel: the global gauge never goes backward,
    # even if an event from one arc starts before the increment of the previous one.
    reported_segments = 0
    # Second chance candidates collected by the chapters, processed at the end of
    # the run by `_run_second_chance_phase` (continuous batch of the dedicated model).
    sc_queue: list[_SecondChanceCandidate] = []

    def _overall() -> dict[str, Any]:
        nonlocal reported_segments
        reported_segments = max(reported_segments, done_segments)
        return counter(reported_segments, total_segments, "segments", "translate")

    def _chapter_sub(
        chapter: Chapter, *, position: int | None = None, prefix: str = ""
    ) -> ChapterSubProgress:
        """Sub-events of a chapter: global scale (chapters) + detail."""

        async def _sub(
            phase: str, message: str, task: dict[str, Any] | None = None
        ) -> None:
            if progress is None:
                return
            current = done if position is None else position
            label = f"{prefix}chapitre {chapter.index} · {message}"
            await progress(
                progress_event(
                    phase,
                    current,
                    len(chapters),
                    label,
                    overall=_overall(),
                    task=task
                    or counter(current, len(chapters), "chapters", "translation"),
                )
            )

        return _sub

    async def _one(group: list[Chapter]) -> list[ChapterResult]:
        nonlocal done, done_segments
        group_results: list[ChapterResult] = []
        async with session_factory() as session:
            for chapter in group:
                if checkpoint is not None:
                    await checkpoint()
                chapter_result = await _translate_chapter(
                    session, work, bible, alias_index, chapter,
                    gateway=gateway, settings=settings, prompt_version=prompt_version,
                    analyst_model=analyst_model, analyst_model_plain=analyst_model_plain,
                    translator_cfg=translator_cfg, judge_model=judge_model,
                    scene_prompt=scene_prompt, translate_prompt=translate_prompt,
                    judge_prompt=judge_prompt, judge_confirm_prompt=judge_confirm_prompt,
                    repair_prompt=repair_prompt,
                    second_chance_cfg=second_chance_cfg,
                    sc_queue=sc_queue,
                    session_factory=session_factory,
                    sub=_chapter_sub(chapter),
                    translator_limits=translator_limits,
                    job_id=job_id,
                )
                await session.commit()
                done += 1
                done_segments += chapter_result.segment_count
                counted_chapters.add(chapter.index)
                if progress is not None:
                    await progress(
                        progress_event(
                            "traduction",
                            done,
                            len(chapters),
                            f"chapitre {chapter.index}",
                            overall=_overall(),
                            task=counter(done, len(chapters), "chapters", "translation"),
                        )
                    )
                group_results.append(chapter_result)
        return group_results

    # Arcs in parallel (invariant 8, like `BookWorkflow`): continuity
    # N-1 -> N remains sequential within an arc. The seam chapters
    # (first chapter of a non-initial arc, depending on the last
    # chapter of the previous arc) are **excluded** from this fan-out: they are
    # translated only by the ordered M4 pass below. A group that became empty
    # (arc reduced to its sole seam) is ignored cleanly. The inter-arc
    # dependency is therefore never executed in the concurrent block.
    for group_results in await fan_out(
        parallel_groups, _one, limit=max(1, settings.arc_concurrency)
    ):
        for chapter_result in group_results:
            by_index[chapter_result.chapter_index] = chapter_result

    # M4: sequential stabilization on a fixed point (multi-arc works).
    # The seams excluded from the fan-out are translated here, in dependency
    # order N-1 -> N; a non-seam chapter already finalized is skipped
    # without an LLM call (`_is_finalized`). Any re-translation of a chapter makes
    # the next one stale (cascade, `context_hash` includes the verbatim continuity):
    # the complete sweep converges to a deterministic fixed point, identical to
    # a sequential run, whatever the arc scheduling (invariant 6).
    if len(groups) > 1:
        chapters_by_index = {chapter.index: chapter for chapter in chapters}
        for stab_done, chapter_index in enumerate(
            resume_stabilization_order(chapters_by_index), start=1
        ):
            chapter = chapters_by_index[chapter_index]
            if checkpoint is not None:
                await checkpoint()
            async with session_factory() as session:
                chapter_result = await _translate_chapter(
                    session, work, bible, alias_index, chapter,
                    gateway=gateway, settings=settings, prompt_version=prompt_version,
                    analyst_model=analyst_model, analyst_model_plain=analyst_model_plain,
                    translator_cfg=translator_cfg, judge_model=judge_model,
                    scene_prompt=scene_prompt, translate_prompt=translate_prompt,
                    judge_prompt=judge_prompt, judge_confirm_prompt=judge_confirm_prompt,
                    repair_prompt=repair_prompt,
                    second_chance_cfg=second_chance_cfg,
                    sc_queue=sc_queue,
                    session_factory=session_factory,
                    sub=_chapter_sub(chapter, position=stab_done - 1, prefix="couture · "),
                    translator_limits=translator_limits,
                    job_id=job_id,
                )
                await session.commit()
            if chapter.index not in counted_chapters:
                # Seam translated only here: it feeds the global
                # gauge once, like a chapter of the arc pass.
                done_segments += chapter_result.segment_count
                counted_chapters.add(chapter.index)
            if not chapter_result.skipped:
                previous = by_index.get(chapter_result.chapter_index)
                if previous is not None:
                    # The seam re-translates the chapter: `used` describes the
                    # final publication (hence the replacement), but the
                    # second chance attempts already executed by the arc pass
                    # remain due for ablation (and their cost is in
                    # `llm_calls`).
                    chapter_result.second_chance_attempts += previous.second_chance_attempts
                    # D-9: the speakers seen by the seam pass are added
                    # to those of the arc pass (skipped windows = not re-seen).
                    chapter_result.delta_speakers = list(
                        dict.fromkeys([*chapter_result.delta_speakers, *previous.delta_speakers])
                    )
                by_index[chapter_result.chapter_index] = chapter_result
            if progress is not None:
                await progress(
                    progress_event(
                        "couture",
                        stab_done,
                        len(chapters),
                        f"chapitre {chapter.index}",
                        overall=_overall(),
                        task=counter(stab_done, len(chapters), "chapters", "seam"),
                    )
                )
    else:
        # A-8 (D-Q9): single-arc work - the sequential intra-arc continuity
        # suffices, the seam pass is useless. The skip is
        # carried by the job report, never silent.
        result.seam_skipped = True

    # Deferred second chance: a single continuous batch of the dedicated model, at the end of the
    # run (invariant 8: after translation, before the per-arc consistency
    # audit). The candidates carry their own `ChapterResult`: a candidate
    # stale by the seam never mutates the replaced result, and the anti-overwrite
    # guard skips it (its `published_row_ids` no longer match).
    await _run_second_chance_phase(
        sc_queue,
        session_factory=session_factory,
        work=work,
        bible=bible,
        alias_index=alias_index,
        gateway=gateway,
        settings=settings,
        judge_model=judge_model,
        judge_prompt=judge_prompt,
        judge_confirm_prompt=judge_confirm_prompt,
        repair_prompt=repair_prompt,
        prompt_version=prompt_version,
        checkpoint=checkpoint,
        progress=progress,
        overall=_overall(),
    )

    # D-9: delta phase at the end of the run - the local run is a **single** batch of arcs
    # (`fan_out` parallel, all arcs start from the same bible version);
    # the Temporal path, split into batches (`arc_concurrency`), executes the same
    # phase at each batch boundary. The sweep covers the chapters of the run
    # (idempotent, cache by key) and the speakers collected by the arc and seam
    # passes; the discoveries are append-only and undecided.
    # `delta_work` is the **complete** work: a bounded run (`only_chapters`,
    # pilot sample) would otherwise date the aliases of the only translated window,
    # permanent dates that would hide the entity outside the window.
    delta_observations = [
        DeltaObservation(form=form, chapter=by_index[index].chapter_index)
        for index in sorted(by_index)
        for form in by_index[index].delta_speakers
    ]
    if delta_sweep:
        async def _delta_progress(event: dict[str, Any]) -> None:
            if progress is None:
                return
            await progress(
                enrich(
                    event,
                    overall=_overall(),
                    task=counter(
                        int(event.get("current") or 0),
                        int(event.get("total") or len(chapters)),
                        "chapters",
                        "delta",
                    ),
                )
            )

        delta_result = await run_delta_phase(
            session,
            session_factory,
            delta_work if delta_work is not None else work,
            chapters,
            speaker_observations=delta_observations,
            gateway=gateway,
            settings=settings,
            models=models,
            progress=_delta_progress if progress is not None else None,
        )
        result.delta_new_entities = delta_result.new_entity_ids
        result.delta_sweep_failures = delta_result.sweep_failures
        result.delta_sweep_skipped = delta_result.sweep_skipped
        result.delta_invalidated_chapters = delta_result.invalidated_chapters
    else:
        result.delta_sweep_skipped = True

    # D-9: a delta invalidation leaves `stale` chapters while the
    # initial pass had finalized them. The job must end on final rows
    # (`accepted` / `flagged`), otherwise the audit has no entry. A
    # single bounded pass, on the invalidated chapters of the run, in canonical
    # order; the delta phase is never replayed. A failure fails the job
    # (never a silent success with `stale` chapters).
    if result.delta_invalidated_chapters:
        retranslated = await _retranslate_delta_chapters(
            session_factory,
            work,
            chapters,
            result.delta_invalidated_chapters,
            gateway=gateway,
            settings=settings,
            prompt_version=prompt_version,
            analyst_model=analyst_model,
            analyst_model_plain=analyst_model_plain,
            translator_cfg=translator_cfg,
            judge_model=judge_model,
            scene_prompt=scene_prompt,
            translate_prompt=translate_prompt,
            judge_prompt=judge_prompt,
            judge_confirm_prompt=judge_confirm_prompt,
            repair_prompt=repair_prompt,
            translator_limits=translator_limits,
            job_id=job_id,
            progress=progress,
            overall=_overall,
            checkpoint=checkpoint,
        )
        for chapter_result in retranslated:
            previous = by_index.get(chapter_result.chapter_index)
            # Idempotent resume: a window already finalized under the new
            # context (skip, zero call) does not replace the counters of the
            # initial pass (it must not reset them).
            if previous is not None and chapter_result.skipped:
                continue
            if previous is not None:
                # The second chance attempts of the pre-delta pass remain
                # counted for ablation; `second_chance_used` describes the text
                # published, which now comes from this re-translation.
                chapter_result.second_chance_attempts += previous.second_chance_attempts
            by_index[chapter_result.chapter_index] = chapter_result
            result.delta_retranslated_chapters.append(chapter_result.chapter_index)
            result.delta_retranslation_segments += chapter_result.segment_count

    result.chapters.extend(by_index[index] for index in sorted(by_index))
    return result


async def _repair_window_context(
    session: AsyncSession,
    work: Work,
    bible: Bible,
    alias_index: AliasIndex,
    chapter: Chapter,
    group_segments: Sequence[IrSegment],
    stored_hash: str | None,
    translator_cfg: RoleConfig,
    prompt_version: str,
) -> tuple[AssembledContext, RoleConfig, str | None]:
    """Repair context of a targeted group: the **replayable** window form.

    (F-7) Same set of forms as the invalidation replay
    (`window_form_candidates`): the first form that reproduces the stored hash
    is used - the published row carries the hash of the window actually
    translated, like its sibling rows (never a phantom stale). Without provenance
    (`stored_hash is None`), whole-chapter fallback (old behavior); if
    no form reproduces the stored hash (context actually changed), the
    group form: the chapter is legitimately stale.
    """
    built: list[tuple[AssembledContext, RoleConfig, str | None]] = []
    for window_segments in window_form_candidates(chapter, group_segments):
        item = await rebuild_window_context(
            session, work, bible, alias_index, chapter, window_segments,
            translator_cfg, prompt_version,
        )
        built.append(item)
        if stored_hash is not None and item[0].context_hash == stored_hash:
            return item
    return built[-1] if stored_hash is None else built[0]


def _term_constraints_satisfied(
    text: str,
    constraints: Sequence[repair_mod.TermConstraint],
    target_language: str,
) -> bool:
    """All decided target forms are present (same matcher as the audit)."""
    return all(
        term_check.term_present(
            constraint.target_form,
            text,
            term_check.MatchMode(constraint.mode),
            target_language=target_language,
        )
        for constraint in constraints
    )


async def retranslate_segments(
    session: AsyncSession,
    session_factory: async_sessionmaker[AsyncSession],
    work: Work,
    gateway: LlmGateway,
    settings: Settings,
    models: ModelsConfig,
    segment_ids: list[str],
    *,
    checkpoint: Callable[[], Awaitable[None]] | None = None,
    progress: Callable[[dict[str, Any]], Awaitable[None]] | None = None,
    invalidate: bool = False,
    job_id: int | None = None,
    issues_by_segment: Mapping[str, Sequence[QaIssue]] | None = None,
    term_constraints_by_segment: (
        Mapping[str, Sequence[repair_mod.TermConstraint]] | None
    ) = None,
) -> dict[str, Any]:
    """Targeted re-translation (webui W4): **new attempts** for the given segments.

    Reuses the targeted repair mechanics (`repair_window`) with goal
    `reformulate` (F-5: "another formulation, same fidelity" - no defect to
    fix, a reformulation to request): an idempotency key per
    attempt -> new `translations` row (`attempt = max + 1`), the previous
    rows remain consultable (intact provenance, invariant 9). Grouped
    by chapter to rebuild the context only once per window.
    `progress` (W6): one event per processed chapter.
    `invalidate` (G-1): marks `stale` the final rows **of the only targeted
    segments** just before their replacement. The invalidation occurs after the
    window reconstruction (`F-7`): the group keeps its hash and its
    sibling rows remain intact - a prior invalidation would make the
    whole chapter fall into the "chapter" fallback and widen the re-translation.

    `issues_by_segment` (audit loop, G-1): deterministic defects known per
    segment. The goal becomes `repair` and the prompt names each defect, instead
    of a blind reformulation that does not fix an imposed term (finding
    w002: 95 re-translations for 1 closed gap).

    `term_constraints_by_segment` (finding w005): exact decisions of the term
    gaps. Each attempt renders them (`source -> target`, literal form
    mandatory), then verifies their presence in the produced text. A
    **single strict** reprise (next attempt index, distinct key) is launched if
    the term is missing; if it fails again, the text is published and the
    `blocking` is kept by the next audit - never a loop.
    """
    bible = await persist.load_bible(session, work.id)
    if bible is None:
        raise ValueError(f"bible introuvable pour l'œuvre {work.id} (pré-passe requis)")

    alias_index = AliasIndex([(a.alias_form, a.entity_id) for a in bible.aliases])
    prompt_version = settings.prompts_version
    scene_prompt, _, judge_prompt, repair_prompt, judge_confirm_prompt = _format_prompts(
        scene_mod.load_scene_prompt(settings.prompts_dir, prompt_version),
        translator_mod.load_translate_prompt(settings.prompts_dir, prompt_version),
        judge_mod.load_judge_prompt(settings.prompts_dir, prompt_version),
        repair_mod.load_repair_prompt(settings.prompts_dir, prompt_version),
        judge_mod.load_judge_confirm_prompt(settings.prompts_dir, prompt_version),
        work.source_language,
        work.target_language,
    )
    analyst_model = models.get("analyst").spec
    analyst_model_plain = without_thinking(models.get("analyst")).spec
    translator_cfg = models.get("translator")
    judge_model = models.get("judge").spec
    threshold_set_id = build_threshold_set(settings).id

    targets = set(segment_ids)
    chapters = sorted(work.chapters, key=lambda c: c.index)
    target_chapters = [c for c in chapters if any(s.id in targets for s in c.segments)]
    # Continuity N-1 -> N: two adjacent target chapters cannot be
    # repaired in parallel (the second reads the translations of the first, invariant 3).
    # Waves of disjoint chains: a wave never contains two consecutive chapters,
    # the parallel chains are independent.
    waves: list[list[Chapter]] = []
    wave_of: dict[int, int] = {}
    for chapter in target_chapters:
        wave = wave_of.get(chapter.index - 1, -1) + 1
        if wave == len(waves):
            waves.append([])
        waves[wave].append(chapter)
        wave_of[chapter.index] = wave
    done: dict[str, str] = {}
    completed_chapters = 0
    accepted_count = 0
    flagged_count = 0

    async def _one(chapter: Chapter) -> None:
        nonlocal completed_chapters
        async with session_factory() as session:
            # Windows = groups of `context_hash` of the published rows (F-7):
            # the targeted re-translation publishes under the hash of its window, like
            # its sibling rows - never a mix that would make the chapter
            # stale (invalidation by groups). The `None` group (without
            # provenance: absent final row or empty hash) falls back on the
            # whole chapter (old behavior).
            current = await current_final_rows(session, chapter.segments)
            groups = window_groups(chapter.segments, current)
        for stored_hash, group_segments in groups.items():
            if any(seg.id in targets for seg in group_segments):
                await _one_group(chapter, group_segments, stored_hash)
        completed_chapters += 1
        if progress is not None:
            await progress(
                progress_event(
                    "re-traduction",
                    completed_chapters,
                    len(target_chapters),
                    f"chapitre {chapter.index}",
                    overall=counter(
                        completed_chapters, len(target_chapters), "chapters", "translate"
                    ),
                    task=counter(
                        completed_chapters, len(target_chapters), "chapters", "re_translation"
                    ),
                )
            )

    async def _one_group(
        chapter: Chapter, group_segments: list[IrSegment], stored_hash: str | None
    ) -> None:
        nonlocal completed_chapters, accepted_count, flagged_count
        chapter_targets = sorted(s.id for s in group_segments if s.id in targets)
        if not chapter_targets:
            return
        # Known defects (closed audit): the re-translation must fix them,
        # not reformulate blindly. Without a supplied defect (W4, delta), the goal
        # remains `reformulate` - historical behavior.
        group_issues = [
            issue
            for seg_id in chapter_targets
            for issue in (issues_by_segment or {}).get(seg_id, ())
        ]
        group_constraints = {
            seg_id: list((term_constraints_by_segment or {}).get(seg_id, ()))
            for seg_id in chapter_targets
            if (term_constraints_by_segment or {}).get(seg_id)
        }
        group_failures = (
            [
                DeterministicCheck(
                    name="audit",
                    passed=False,
                    segment_ids=list(chapter_targets),
                )
            ]
            if group_issues
            else []
        )
        repair_goal: repair_mod.RepairGoal = (
            "repair" if (group_issues or group_constraints) else "reformulate"
        )
        if checkpoint is not None:
            await checkpoint()
        async with session_factory() as session:
            # Window = the replayable form (F-7): the group of `context_hash`
            # as it arrived in the database, otherwise the whole chapter (old
            # rows of a single block, targets without provenance). The published row
            # carries the hash of the **actually translated** window, like its
            # sibling rows: after partial re-translation, the reformed group
            # replays exactly its hash (never a phantom stale).
            context, eff_cfg, translator_effort = await _repair_window_context(
                session,
                work,
                bible,
                alias_index,
                chapter,
                group_segments,
                stored_hash,
                translator_cfg,
                prompt_version,
            )
            window = context.window
            translator_model = eff_cfg.spec
            base_context = _call_context(window, job_id=job_id)
            current = await current_final_rows(session, window.segments)
            translations: dict[str, str] = {}
            for seg in window.segments:
                row = current.get(seg.id)
                translations[seg.id] = row.texte if row is not None else seg.source_text
            # Numbering on **all** rows (drafts included): single rule
            # shared with human editing (`persist.next_attempt`).
            attempt = await persist.next_attempt(session, chapter_targets)

            if progress is not None:
                await progress(
                    progress_event(
                        "re-traduction",
                        completed_chapters,
                        len(target_chapters),
                        (
                            f"chapitre {chapter.index} · réparation de "
                            f"{len(chapter_targets)} segment(s)"
                        ),
                        overall=counter(
                            completed_chapters, len(target_chapters), "chapters", "translate"
                        ),
                        task=counter(
                            completed_chapters,
                            len(target_chapters),
                            "chapters",
                            "re_translation",
                        ),
                    )
                )
            # F-5: the scene analysis feeds the frame of the attempt (the
            # same block as the translation pass) - replayed from the idempotency
            # cache when the window already produced it (zero LLM call).
            scene = await scene_mod.analyze_scene(
                gateway,
                session,
                context,
                scene_prompt=scene_prompt,
                prompt_version=prompt_version,
                analyst_model=analyst_model,
                analyst_model_plain=analyst_model_plain,
                bible_version=bible.version,
            )
            # Step boundary: the scene call flushed its row
            # `llm_calls`. It is committed before `repair_window` launches its
            # own LLM call, otherwise the SQLite write lock is held
            # during that call. Only the log provenance is committed
            # here; the re-translation unit (published rows + QA) remains
            # persisted and committed as a block below, so a later failure
            # never leaves a half-written unit. The scene call is
            # idempotent: an early commit is favorable to resume.
            await session.commit()
            # C2.2: same levers as the normal pass - a scene risk
            # escalates the reformulation (effective spec in the key); the publication
            # QA also resumes reinforced mode (see below).
            repair_cfg, repair_effort = (
                escalate_effort(eff_cfg) if scene.risk_segments else (eff_cfg, translator_effort)
            )
            repair_model = repair_cfg.spec
            repaired = await repair_mod.repair_window(
                gateway,
                session,
                context,
                window,
                chapter_targets,
                translations,
                group_issues,
                group_failures,
                repair_prompt=repair_prompt,
                prompt_version=prompt_version,
                translator_model=repair_model,
                attempt=attempt,
                reasoning_effort=repair_effort or repair_cfg.reasoning_effort,
                target_language=work.target_language,
                bible_version=bible.version,
                scene=scene,
                goal=repair_goal,
                call_context=base_context,
                term_constraints_by_segment=group_constraints or None,
            )
            # Step boundary: releases the writes before a possible
            # strict reprise or the QA round (the judge passes run on
            # their own sessions).
            await session.commit()
            # Term enforcement (finding w005): the repair must insert
            # the **exact** target form. Verification afterward; a single
            # stricter reprise, never a loop. If the term remains absent,
            # the text is published as-is and the next audit keeps the
            # `blocking` (explicit failure).
            strict_attempts: dict[str, int] = {}
            strict_failed_ids: dict[str, list[str]] = {}
            strict_issues: dict[str, list[QaIssue]] = {}
            strict_failures: dict[str, list[DeterministicCheck]] = {}
            strict_constraints_for: dict[str, Mapping[str, Sequence[repair_mod.TermConstraint]]] = {}
            missing_terms = [
                seg_id
                for seg_id in chapter_targets
                if group_constraints.get(seg_id)
                and not _term_constraints_satisfied(
                    repaired.get(seg_id, translations.get(seg_id, "")),
                    group_constraints[seg_id],
                    work.target_language,
                )
            ]
            if missing_terms:
                strict_ids = sorted(missing_terms)
                strict_id_set = set(strict_ids)
                strict_attempt = attempt + 1
                strict_issue_set = [
                    issue for issue in group_issues if issue.segment_id in strict_id_set
                ]
                strict_failure_set = [
                    DeterministicCheck(
                        name="audit", passed=False, segment_ids=strict_ids
                    )
                ]
                strict_constraints = {
                    seg_id: group_constraints[seg_id] for seg_id in strict_ids
                }
                strict_repaired = await repair_mod.repair_window(
                    gateway,
                    session,
                    context,
                    window,
                    strict_ids,
                    translations,
                    strict_issue_set,
                    strict_failure_set,
                    repair_prompt=repair_prompt,
                    prompt_version=prompt_version,
                    translator_model=repair_model,
                    attempt=strict_attempt,
                    reasoning_effort=repair_effort or repair_cfg.reasoning_effort,
                    target_language=work.target_language,
                    bible_version=bible.version,
                    scene=scene,
                    goal="repair",
                    call_context=base_context,
                    term_constraints_by_segment=strict_constraints,
                    strict=True,
                )
                await session.commit()
                for seg_id, texte in strict_repaired.items():
                    if seg_id not in strict_id_set:
                        continue
                    repaired[seg_id] = texte
                    strict_attempts[seg_id] = strict_attempt
                    strict_failed_ids[seg_id] = strict_ids
                    strict_issues[seg_id] = strict_issue_set
                    strict_failures[seg_id] = strict_failure_set
                    strict_constraints_for[seg_id] = strict_constraints
            # Publication QA (BF-04): **every** new machine translation
            # goes through the deterministic checks and the judge of the normal pass,
            # with the same routing - never an automatic `accepted`. The
            # whole window is evaluated (non-targeted segments carry their
            # current text); verdict `REPAIR` published `flagged`: the targeted
            # reprise is already a repair, the touch-up is left to the human.
            window_texts = dict(translations)
            for seg_id in chapter_targets:
                window_texts[seg_id] = repaired.get(seg_id, translations[seg_id])
            checks = deterministic.run_deterministic_checks(
                window, window_texts, bible, alias_index,
                source_language=work.source_language, target_language=work.target_language,
                scene=scene, generic=_generic_thresholds(settings),
            )
            judge_passes = (
                settings.judge_passes_reinforced
                if is_hard_window(window, bible) or scene.risk_segments
                else settings.judge_passes
            )
            judge_outcome: judge_mod.JudgeOutcome | None = None
            judge_unavailable: str | None = None
            try:
                judge_outcome = await judge_mod.judge_window(
                    gateway, session, context, window_texts,
                    judge_prompt=judge_prompt, confirm_prompt=judge_confirm_prompt,
                    prompt_version=prompt_version, judge_model=judge_model,
                    passes=judge_passes, target_language=work.target_language,
                    scene=scene,
                    bible_version=bible.version,
                    session_factory=session_factory,
                    concurrency=settings.llm_phase_concurrency,
                    call_context=base_context,
                )
            except judge_mod.JudgeUnavailableError as exc:
                judge_unavailable = exc.reason
            judge_result = judge_outcome.result if judge_outcome is not None else None
            decision = routing.route(checks, judge_result, settings=settings)
            # B-6: same re-judge gate as the main QA loop - a
            # `flagged` verdict is published only after reinforced re-judge if the
            # inter-pass disagreement reaches the threshold. A single switch, never
            # a loop; the verdict `repair` (published `flagged` here) remains outside
            # the gate (plan section 5 rule).
            if (
                judge_outcome is not None
                and decision == RoutingDecision.FLAGGED
                and judge_passes < settings.judge_passes_reinforced
            ):
                disagreement = judge_mod.interpass_disagreement(judge_outcome.passes)
                if disagreement >= settings.judge_disagreement_rejudge:
                    try:
                        judge_outcome = await judge_mod.judge_window(
                            gateway, session, context, window_texts,
                            judge_prompt=judge_prompt, confirm_prompt=judge_confirm_prompt,
                            prompt_version=prompt_version, judge_model=judge_model,
                            passes=settings.judge_passes_reinforced,
                            target_language=work.target_language,
                            scene=scene,
                            bible_version=bible.version,
                            session_factory=session_factory,
                            concurrency=settings.llm_phase_concurrency,
                            call_context=base_context,
                        )
                    except judge_mod.JudgeUnavailableError as exc:
                        judge_outcome = None
                        judge_unavailable = exc.reason
                    judge_result = judge_outcome.result if judge_outcome is not None else None
                    decision = routing.route(checks, judge_result, settings=settings)
            publish_status = "accepted" if decision == RoutingDecision.ACCEPTED else "flagged"
            final_score = (
                None
                if judge_result is None
                else routing.score(
                    judge_result,
                    source_units=_window_source_units(window, work.source_language),
                    settings=settings,
                )
            )
            published_rows: list[int] = []
            # G-1: targeted invalidation, at publication time (the
            # window is already rebuilt, its hash does not move). An
            # attempt that fails before this point therefore never leaves a
            # segment `stale` without final text: the old row remains
            # current and will be re-audited.
            if invalidate:
                await mark_segments_stale(
                    session, work.id, chapter.index, chapter_targets
                )
            # The republished window replaces its previous publication: the QA
            # of the old anchor and its sibling rows (same context) no longer
            # describe the final text. The invalidated targets have already
            # lost theirs; we also purge the non-re-translated sibling rows
            # so that no read aggregates a stale verdict (finding w007).
            # Without provenance (`stored_hash is None`), there is no old
            # publication to purge: the targets remain covered by
            # `mark_segments_stale` / `supersede_open_translations`.
            old_window_ids = (
                (
                    await session.execute(
                        select(Translation.id).where(
                            Translation.segment_id.in_(
                                [segment.id for segment in window.segments]
                            ),
                            Translation.status.in_(FINAL_STATUSES),
                            Translation.context_hash == stored_hash,
                        )
                    )
                )
                .scalars()
                .all()
                if stored_hash is not None
                else []
            )
            await persist.delete_qa_for_translations(session, old_window_ids)
            for seg_id in chapter_targets:
                texte = window_texts[seg_id]
                row_model = repair_model if seg_id in repaired else translator_model
                # Exact provenance of the call that produced the published text:
                # a strict reprise has its own attempt index, its
                # subset of defects and its `strict` mark (invariant 6/9).
                row_attempt = strict_attempts.get(seg_id, attempt)
                row_failed_ids = strict_failed_ids.get(seg_id, chapter_targets)
                row_issues = strict_issues.get(seg_id, group_issues)
                row_failures = strict_failures.get(seg_id, group_failures)
                row_constraints = strict_constraints_for.get(
                    seg_id, group_constraints or None
                )
                key = repair_mod.repair_row_key(
                    context, row_failed_ids, row_issues, row_failures, row_attempt,
                    row_model, seg_id,
                    repair_prompt=repair_prompt, scene=scene, goal=repair_goal,
                    window=window, translations=translations,
                    term_constraints_by_segment=row_constraints,
                    strict=seg_id in strict_attempts,
                )
                # A single current row per segment: final **and** previous
                # drafts remain consultable but are superseded (invariant 9).
                await persist.supersede_open_translations(session, seg_id)
                if seg_id in repaired:
                    seg_fingerprint: str | None = prompt_fingerprint(repair_prompt)
                else:
                    prev_row = current.get(seg_id)
                    seg_fingerprint = prev_row.prompt_fingerprint if prev_row is not None else None
                row = await _persist_translation(
                    session,
                    segment_id=seg_id,
                    attempt=row_attempt,
                    texte=texte,
                    context_hash=context.context_hash,
                    idempotency_key=key,
                    model=row_model,
                    prompt_version=prompt_version,
                    bible_version=bible.version,
                    status=publish_status,
                    prompt_fingerprint=seg_fingerprint,
                )
                published_rows.append(row.id)
                done[seg_id] = texte
                if publish_status == "accepted":
                    accepted_count += 1
                else:
                    flagged_count += 1
            # QA anchored on the first published row (same convention as the
            # normal pass: one pair per nature and per window publication;
            # review resolves the QA shared by context hash).
            if published_rows:
                await _persist_qa(
                    session, translation_id=published_rows[0], kind="deterministic",
                    checks=checks, score=None, verdict=publish_status, judge_model=None,
                    threshold_set=threshold_set_id,
                )
                await _persist_qa(
                    session, translation_id=published_rows[0], kind="judge",
                    checks=None, score=final_score, verdict=publish_status,
                    judge_model=judge_model,
                    judge_passes=(
                        [p.to_dict() for p in judge_outcome.passes]
                        if judge_outcome is not None
                        else None
                    ),
                    judge_result=judge_result,
                    judge_unavailable=judge_unavailable,
                    score_version=routing.SCORE_VERSION,
                    threshold_set=threshold_set_id,
                )
            await sync_chapter_status(session, work.id, chapter.index)
            await session.commit()

    for wave_chapters in waves:
        await fan_out(wave_chapters, _one, limit=settings.llm_phase_concurrency)
    missing = sorted(targets - set(done))
    return {
        "work_id": work.id,
        "segments": len(done),
        "accepted": accepted_count,
        "flagged": flagged_count,
        "missing": missing,
    }


async def translate_chapter(
    session: AsyncSession,
    work_id: str,
    chapter_index: int,
    *,
    gateway: LlmGateway,
    settings: Settings,
    models: ModelsConfig,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
) -> ChapterResult:
    """Translate a chapter (M3, Temporal activity unit).

    Idempotent: a chapter already finalized with the same `context_hash` is skipped,
    and each LLM call is deduplicated by idempotency key (invariant 6).
    Loads the work and the bible per call (stateless activity); commits "as it
    goes" at step boundaries (segment terms, scene, translation,
    repair, finalization) - no write transaction remains open
    during an LLM call nor a parallel fan-out (SQLite locks).
    `session_factory` (optional) opens the parallel sessions of the judge
    passes. The second
    chance is deferred then processed just after the chapter (<= 1 candidate):
    temporal equivalent of the old inline behavior for a single-chapter
    call - finalization is **committed** before the deferred phase,
    whose sessions do not see the uncommitted writes (anti-overwrite guard
    included).
    """
    work = await persist.load_work(session, work_id)
    if work is None:
        raise ValueError(f"œuvre introuvable : {work_id}")
    bible = await persist.load_bible(session, work_id)
    if bible is None:
        raise ValueError(f"bible introuvable pour l'œuvre {work_id} (pré-passe requis)")
    chapter = next((c for c in work.chapters if c.index == chapter_index), None)
    if chapter is None:
        raise ValueError(f"chapitre {chapter_index} introuvable dans {work_id}")

    alias_index = AliasIndex([(a.alias_form, a.entity_id) for a in bible.aliases])
    prompt_version = settings.prompts_version
    scene_prompt, translate_prompt, judge_prompt, repair_prompt, judge_confirm_prompt = (
        _format_prompts(
            scene_mod.load_scene_prompt(settings.prompts_dir, prompt_version),
            translator_mod.load_translate_prompt(settings.prompts_dir, prompt_version),
            judge_mod.load_judge_prompt(settings.prompts_dir, prompt_version),
            repair_mod.load_repair_prompt(settings.prompts_dir, prompt_version),
            judge_mod.load_judge_confirm_prompt(settings.prompts_dir, prompt_version),
            work.source_language,
            work.target_language,
        )
    )
    judge_model = models.get("judge").spec
    translator_cfg = models.get("translator")
    translator_limits = await _translator_window_limits(session, gateway, translator_cfg)
    sc_queue: list[_SecondChanceCandidate] = []
    result = await _translate_chapter(
        session, work, bible, alias_index, chapter,
        gateway=gateway, settings=settings, prompt_version=prompt_version,
        analyst_model=models.get("analyst").spec,
        analyst_model_plain=without_thinking(models.get("analyst")).spec,
        translator_cfg=translator_cfg,
        judge_model=judge_model,
        scene_prompt=scene_prompt, translate_prompt=translate_prompt,
        judge_prompt=judge_prompt, judge_confirm_prompt=judge_confirm_prompt,
        repair_prompt=repair_prompt,
        second_chance_cfg=_second_chance_cfg(models, settings),
        sc_queue=sc_queue,
        session_factory=session_factory,
        translator_limits=translator_limits,
    )
    # Step boundary: finalization must be committed before the deferred
    # phase - its sessions do not see the uncommitted writes of the
    # calling session (the anti-overwrite guard would read a stale state and
    # abandon everything), and an SQLite lock open during its LLM calls
    # is a deadlock (see the commit discipline above).
    await session.commit()
    await _run_second_chance_phase(
        sc_queue,
        session_factory=session_factory,
        session=session,
        work=work,
        bible=bible,
        alias_index=alias_index,
        gateway=gateway,
        settings=settings,
        judge_model=judge_model,
        judge_prompt=judge_prompt,
        judge_confirm_prompt=judge_confirm_prompt,
        repair_prompt=repair_prompt,
        prompt_version=prompt_version,
    )
    return result
