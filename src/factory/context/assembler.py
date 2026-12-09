"""Deterministic assembly of the translation context (invariant 3).

Five blocks, in order:
1. stable prefix (style guide + work summary + bible core) - stable
   over the work, at the head for prompt caching;
2. arc block (arc summary from the pre-pass);
3. present entities (decisions + dated cards + address matrix);
4. continuity (previous chapter summary + last translated lines);
5. source window with IDs.

The **work summary** (`scope="work"`, fold of the arc summaries from the pre-pass)
is injected into the stable prefix: stable over the whole work, it gives the
translator the global frame (plot, characters, tone) that neither the arc summary
nor the previous chapter summary carries - in particular at chapter 1 and at arc
boundaries. Absent from the bible, the section is omitted (the prefix and the
fingerprint remain identical to the old format).

The `context_hash` is computed on blocks 1-5 + prompt version + role config,
relying only on IDs and versions (invariant 1: never raw text in a cache key).
The scene fingerprint (`scene_hash`) covers the **real** entries of the scene
message (R12/F10: without the style guide - F-4: the injected voice/tense excerpt
is covered by its content fingerprint - and without the translator model).
"""

from __future__ import annotations

import hashlib
import json
import weakref
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from factory.context.alias_index import AliasIndex
from factory.languages import get_profile, truncate_head
from factory.llm.roles import RoleConfig, escalate_effort
from factory.llm.tokens import estimate_tokens
from factory.models.bible import (
    ENTITY_TYPE_WEIGHTS,
    FACT_CARD_LIMIT,
    GENDER_LABELS,
    AddressRule,
    Alias,
    Bible,
    CharacterFact,
    Entity,
    EntityRelation,
    SegmentRisk,
    Summary,
    TermDecision,
    genders_at_date,
)
from factory.models.ir import Arc, Segment, SegmentType
from factory.translation_policy import (
    has_measurement_policy,
    measurement_policy_block,
    measurements_for,
    resolve_time_format,
    time_policy_block,
    times_for,
)

CORE_DECISION_LIMIT = 50
LAST_LINES_LIMIT = 3

#: Version of the **rendering** of the context blocks (`_block_*`).
#:
#: Idempotency keys carry IDs and versions (invariant 1): the
#: `context_hash` covers the *inputs* of the blocks, not the way to render them.
#: Like `prepass.map.MAP_INPUT_VERSION` for the map input, this version
#: enters the fingerprint: a rendering change changes the prompt, it must
#: therefore change the keys and re-process (invariant 6), not serve results
#: produced by the old format.
#:
#: - `1` = historical rendering (style guide as a Python dict repr; scene
#:   prefix identical to the translation prefix);
#: - `2` = structured style guide (sections, `register_by_scene` as lines -
#:   F9/R13) and scene prefix without the style guide (F10/R12).
# : 3 = A-1/A-2 + D-1/F-3/A-7 (alias/core/summary hashes, anti-spoiler,
#   segment type and rendering typos; grouped bump documented by the plans).
# : 4 = pre-pass v2 (J5): bounded fact card (D-5), style guide on
#   excerpts (D-6), status/camp facets.
# : 5 = gender rendering and directed address matrix (J6, C-3/P9): line
#   `gender:` / expected pronouns, dated alias link consumed (D-1), arc end
#   state (D-7), composite core and prefix budget (D-8).
# : 6 = F-4 (J7, campaign 2): the scene prefix carries the voice/tense excerpt
#   of the style guide. The other rendering changes of campaign 2 (F-8)
#   bump **cumulatively** into this version - re-translation is grouped
#   at the end of the campaign, no intermediate change needs a distinct key.
# : 7 = time convention (06/12): block always injected into the translator
#   (universal rule of times in digits), so the whole stable prefix changes.
#   Explicit rendering bump in addition to the `times` key of the `context_hash`;
#   `scene_prefix` and the judge remain without this block.
CONTEXT_RENDER_VERSION = 7

#: Base budget of the work summary in the stable prefix (characters).
#:
#: The work summary is a fold of the arc summaries (capped at
#: `prepass.summaries.MAX_SUMMARY_CHARS`): sent in full at each chapter,
#: it would inflate the stable prefix out of all proportion with the global
#: anchoring it brings. Deterministic truncation **from the head** (D-7).
WORK_SUMMARY_CHARS = 2000
#: **Proportional** work summary cap (D-7): +N characters per additional
#: arc, capped. Pre-registered starting values, to calibrate.
WORK_SUMMARY_CHARS_PER_ARC = 400
WORK_SUMMARY_MAX_CHARS = 3200
#: Floor of the work summary in the shared fallback (characters): unchanged
#: since the pre-fix. The cut can still fall below this threshold after snapping
#: to a sentence end (no `min_chars` is imposed on the work).
WORK_MIN_CHARS = 200
#: Budget of the series summary (reference work, read through).
PRIOR_SUMMARY_CHARS = 2000
#: **Usable** floor of the series summary under prefix budget (D-8,
#: 08/12/2026): as soon as a series summary is present, the shared fallback no
#: longer reduces it below this threshold. The core then the work summary yield
#: before it (the style guide is never degraded). Without this floor, `truncate_head`
#: snapped the cut to a sentence end and left only 104 to 183
#: visible characters for summaries of 729 to 3047 characters. Starting value
#: pre-registered, to calibrate.
PRIOR_MIN_CHARS = 1000
#: Budget of the stable prefix in tokens (D-8): style guide + series summary +
#: work summary + bible core. Beyond it, deterministic degradation -
#: peripheral core first, then summaries - never silent truncation.
#: Starting value pre-registered, to calibrate.
PREFIX_BUDGET_TOKENS = 4000
#: Active entities rendered in the arc end state (D-7), bounded to the composite
#: criterion of the core (D-8).
ARC_STATE_ENTITY_LIMIT = 20

# Segment types signaling a hard window (C2.2: effort escalation).
HARD_SEGMENT_TYPES = (SegmentType.POEM, SegmentType.SYSTEM)

#: Share of hard segments from which a window is escalated (F-9,
#: T9): a window is no longer declared hard by a **single** `poem`/`system`
#: segment, but when these segments really weigh in the chapter.
#: Starting value pre-registered on 06/11/2026 (plan section 6.3).
HARD_WINDOW_SHARE = 0.2
#: Share from which the escalation goes to the top of the scale (two
#: steps instead of one) - proportionality of effort, not only of the signal.
HARD_WINDOW_FULL_SHARE = 0.5


@dataclass(frozen=True)
class Window:
    """Translation window: the segments of a chapter (IDs + source)."""

    work_id: str
    chapter_index: int
    segments: tuple[Segment, ...]

    @property
    def text(self) -> str:
        return "\n".join(s.source_text for s in self.segments)

    @property
    def segment_ids(self) -> list[str]:
        return [s.id for s in self.segments]


@dataclass(frozen=True)
class Continuity:
    """Continuity block: previous chapter summary + last translated lines."""

    prev_summary_ref: str | None = None
    prev_summary_version: int | None = None
    prev_summary_text: str | None = None
    # `(segment_id, text, translated)` - F-8: a fallback to the source is labeled
    # "untranslated source", never presented as a translation.
    last_translated: tuple[tuple[str, str, bool], ...] = field(default_factory=tuple)


@dataclass(frozen=True)
class ArcSummary:
    """Arc summary: text + reference + version (for the context fingerprint).

    The arc summary is injected into the prompt of **every** chapter of the arc:
    its version must therefore appear in the `context_hash` - without it, a
    correction of the summary did not invalidate the arc translations (hole
    of invariant 6, like the one of the chapter summary).
    """

    ref: str | None = None
    version: int | None = None
    text: str | None = None


@dataclass(frozen=True)
class WorkSummary:
    """Work summary: text + reference + version (for the context fingerprint).

    Fold of the arc summaries (pre-pass), injected into the **stable prefix**:
    its version must appear in the `context_hash` - without it, a correction
    of the work summary did not invalidate the translations (invariant 6, as
    for the chapter summary and the arc summary).
    """

    ref: str | None = None
    version: int | None = None
    text: str | None = None


def arc_summary_for(bible: Bible, work_id: str, arc: Arc | None) -> ArcSummary:
    """Arc summary from the bible (`scope="arc"`, ref `{work_id}.a{index:02d}`).

    Several versions of the same ref (append-only): the **last** one wins,
    as in `_latest_summaries` of the pre-pass.
    """
    if arc is None:
        return ArcSummary()
    arc_id = f"{work_id}.a{arc.index:02d}"
    best: Summary | None = None
    for s in bible.summaries:
        if s.scope == "arc" and s.ref_id == arc_id and (best is None or s.version > best.version):
            best = s
    if best is None:
        return ArcSummary()
    return ArcSummary(ref=best.ref_id, version=best.version, text=best.text)


def work_summary_for(bible: Bible, work_id: str) -> WorkSummary:
    """Work summary from the bible (`scope="work"`, ref `{work_id}`).

    Same regime as `arc_summary_for`: last version of the ref.
    """
    best: Summary | None = None
    for s in bible.summaries:
        if s.scope == "work" and s.ref_id == work_id and (best is None or s.version > best.version):
            best = s
    if best is None:
        return WorkSummary()
    return WorkSummary(ref=best.ref_id, version=best.version, text=best.text)


@dataclass
class AssembledContext:
    work_id: str
    chapter_index: int
    window: Window
    blocks: list[str]  # 5 text blocks, in order
    context_hash: str
    present_entity_ids: list[str]
    translator_model: str
    prompt_version: str
    bible_version: int
    #: "Style guide" block alone (outside the bible core): the judge receives it,
    #: it scores the `style` axis of the MQM grid.
    style_guide: str = ""
    #: Work summary (truncated to the prefix budget): the judge receives it to
    #: score consistency with the global diegesis.
    work_summary: str = ""
    #: Literary series: summary of the reference work (truncated) - the judge
    #: receives it to score sequel / universe consistency.
    prior_work_summary: str = ""
    #: Scene analysis prefix: identical to the stable prefix **minus the
    #: style guide**, plus the **voice/tense** excerpt (F-4) - the full guide
    #: remains the translator's and judge's business (R12/F10: ~1 370 tok without
    #: measured utility on the analyst side), but the voice and tense of the narrative
    #: condition the register analysis.
    scene_prefix: str = ""
    #: Fingerprint of the **real inputs** of the scene message (key of
    #: `translation.scene.scene_key`): same refs/versions as the
    #: `context_hash`, minus the style guide (absent from the scene prefix - the
    #: aggregated version of the bible maxes it, it is replaced by the decisions +
    #: facts component, plus the content fingerprint of the voice/tense excerpt
    #: F-4) and minus the translator model (the call is identified by the analyst
    #: model). Without this dedicated fingerprint, a style touch changed
    #: the scene key and re-paid the analysis for an identical message.
    scene_hash: str = ""
    #: Unit conventions of the work (non-default measurement policy):
    #: binding block added to the stable prefix, and passed to the judge so
    #: that a required conversion is not flagged as an error.
    #: Empty when all dimensions are ``original`` (no change of
    #: prefix or `context_hash` for existing works).
    measurement_block: str = ""
    #: Time convention of the work (always injected: the rule "a time
    #: is written in digits" is universal). Binding block of the stable
    #: prefix, passed to the translator and to the repair path; absent from the
    #: namer prompt and from the scene analysis.
    time_block: str = ""

    @property
    def stable_prefix(self) -> str:
        return self.blocks[0]

    @property
    def variable_blocks(self) -> str:
        return "\n\n".join(self.blocks[1:])


def _entity_by_id(bible: Bible) -> dict[str, Entity]:
    return {e.id: e for e in bible.entities}


def _decision_by_entity(bible: Bible, chapter_index: int | None = None) -> dict[str, TermDecision]:
    """Last decision valid at the requested date, per entity."""
    out: dict[str, TermDecision] = {}
    for decision in bible.decisions:
        if chapter_index is not None:
            if decision.valid_from_chapter is not None and decision.valid_from_chapter > chapter_index:
                continue
            if decision.valid_to_chapter is not None and decision.valid_to_chapter < chapter_index:
                continue
        current = out.get(decision.entity_id)
        if current is None or decision.version > current.version:
            out[decision.entity_id] = decision
    return out


def _aliases_by_entity(bible: Bible, chapter_index: int | None = None) -> dict[str, list[str]]:
    """Aliases visible at date, canonical form in first position."""
    by_entity: dict[str, list[str]] = {}
    for alias in bible.aliases:
        if chapter_index is not None:
            if alias.from_chapter is not None and alias.from_chapter > chapter_index:
                continue
            if alias.to_chapter is not None and alias.to_chapter < chapter_index:
                continue
        forms = by_entity.setdefault(alias.entity_id, [])
        if alias.alias_form not in forms:
            forms.append(alias.alias_form)
    canonical = {e.id: e.canonical_form for e in bible.entities}
    for eid, forms in by_entity.items():
        head = canonical.get(eid)
        if head is not None and head in forms:
            forms.remove(head)
            forms.insert(0, head)
    return by_entity


def _alias_visible(alias: Alias, chapter_index: int) -> bool:
    return not (
        (alias.from_chapter is not None and alias.from_chapter > chapter_index)
        or (alias.to_chapter is not None and alias.to_chapter < chapter_index)
    )


def _present_entities_at_date(alias_index: AliasIndex, window: Window, bible: Bible) -> list[str]:
    """Post-detection filter: neither future alias nor unrevealed entity enters the context.

    D-1 (remainder): an entity linked by `alias_of` **reveals** its target from the
    revelation chapter - the detection of "the old beggar" then also brings
    the card of "the Emperor". Before the revelation, both entities
    remain distinct (the anti-spoiler never consumes a future link): the
    filter dates on the revelation, not on the first occurrence of the surfaces.
    """
    entities = {entity.id: entity for entity in bible.entities}
    aliases = {(alias.entity_id, alias.alias_form): alias for alias in bible.aliases}
    present: set[str] = set()
    for match in alias_index.detect(window.text):
        entity = entities.get(match.entity_id)
        alias = aliases.get((match.entity_id, match.form))
        if entity is None or alias is None or not _alias_visible(alias, window.chapter_index):
            continue
        if entity.first_chapter is not None and entity.first_chapter > window.chapter_index:
            continue
        if entity.revealed_at_chapter is not None and entity.revealed_at_chapter > window.chapter_index:
            continue
        present.add(match.entity_id)
        if (
            entity.alias_of
            and entity.alias_of_from_chapter is not None
            and entity.alias_of_from_chapter <= window.chapter_index
        ):
            target = entities.get(entity.alias_of)
            if target is not None and _entity_visible(target, window.chapter_index):
                present.add(target.id)
    return sorted(present)


def _entity_visible(entity: Entity, chapter_index: int) -> bool:
    if entity.first_chapter is not None and entity.first_chapter > chapter_index:
        return False
    return not (
        entity.revealed_at_chapter is not None
        and entity.revealed_at_chapter > chapter_index
    )


def _genders_a_date(bible: Bible, chapter_index: int) -> dict[str, str | None]:
    """Gender regimes per entity at the requested chapter (C-3, invariant 3).

    Material: the dated person markers (`genders_at_date`, a single
    sweep) - never a leak of a later regime. Fallback: the current
    regime of the `entities.gender` column for entities without markers
    (series inheritance, direct constructions), at the date of its entry. An
    explicit `unknown` (human erasure decision) is not an "unobserved"
    value: it does not trigger the fallback.
    """
    resolved = genders_at_date(bible.person_markers, chapter_index)
    genders: dict[str, str | None] = {}
    for entity in bible.entities:
        value = resolved.get(entity.id)
        if value is None and entity.gender and (
            entity.gender_from_chapter is None or entity.gender_from_chapter <= chapter_index
        ):
            value = entity.gender
        genders[entity.id] = value
    return genders


def _gender_line(gender: str | None, target_language: str) -> str | None:
    """Line `gender:` + expected pronouns (C-3); nothing if undecided.

    The pronouns come from the **target** profile (`GenderRules.pronouns`):
    they are the ones the translation must respect (C-6). An `unknown` or
    undecided gender renders no line - never guessed.
    """
    label = GENDER_LABELS.get(gender or "")
    if label is None:
        return None
    rules = get_profile(target_language).gender_rules
    pronouns = rules.pronouns.get(gender or "", ()) if rules is not None else ()
    if pronouns:
        return f"    gender: {label} - expected pronouns: {', '.join(pronouns)}"
    return f"    gender: {label}"


def _identity_line(bible: Bible, entity: Entity, chapter_index: int) -> str | None:
    """Dated alias link consumed (D-1): alias of X, from the revelation on.

    Before `alias_of_from_chapter`, nothing is rendered: both entities remain
    distinct (anti-spoiler) - the date is that of the revelation of the
    identity, never the first occurrence of the surface (D-4).
    """
    if not entity.alias_of or entity.alias_of_from_chapter is None:
        return None
    if entity.alias_of_from_chapter > chapter_index:
        return None
    target = _entity_by_id(bible).get(entity.alias_of)
    label = target.canonical_form if target is not None else entity.alias_of
    return f"    identity: alias of {label} (revealed in chapter {entity.alias_of_from_chapter})"


def _entity_card_lines(
    bible: Bible,
    entity: Entity,
    chapter_index: int,
    *,
    target_language: str,
    decisions: dict[str, TermDecision],
    aliases_by_entity: dict[str, list[str]],
    genders: dict[str, str | None],
) -> list[str]:
    """Shared entity card: decision, alias, gender, identity, status/camp, facts.

    Rendered for present entities (block 3) and for the arc end state
    (D-7) - a single implementation of the card.
    """
    label = entity.canonical_form
    etype = entity.type.value
    dec = decisions.get(entity.id)
    fr = dec.target_form if dec is not None else "(undecided)"
    # Aliases are the forms **actually present in the text**;
    # the canonical form is only one of them. Without them, the scene analysis
    # cannot produce the `entity` "exact alias" that its schema requires,
    # and the translator cannot link the form of the text to the
    # terminology decision.
    forms = aliases_by_entity.get(entity.id, [])
    alias_part = f" - alias: {', '.join(forms)}" if forms else ""
    lines = [f"- {label} → {fr} ({etype}){alias_part}"]
    gender = genders.get(entity.id)
    gender_line = _gender_line(gender, target_language)
    if gender_line:
        lines.append(gender_line)
    identity = _identity_line(bible, entity, chapter_index)
    if identity:
        lines.append(identity)
    facts = _facts_a_date(bible, entity.id, chapter_index)
    statut = next((f.statut for f in facts if f.statut), None)
    camp = next((f.camp for f in facts if f.camp), None)
    if statut:
        lines.append(f"    status: {statut}")
    if camp:
        lines.append(f"    camp: {camp}")
    for fact in facts:
        lines.append(f"    fact: {fact.fact}")
    return lines


def _core_decisions(
    bible: Bible, limit: int = CORE_DECISION_LIMIT, chapter_index: int | None = None
) -> list[TermDecision]:
    """Core decisions, ordered by the composite criterion (D-8), filtered at date.

    Criterion: distinct chapters x type weight (`ENTITY_TYPE_WEIGHTS`),
    priority `role == protagonist`; tie by entity ID (deterministic).
    The periphery is at the **tail**: the prefix budget (D-8) removes it
    first, without ever touching the heart.
    """
    freq: dict[str, int] = {}
    for alias in bible.aliases:
        freq[alias.entity_id] = max(freq.get(alias.entity_id, 0), alias.frequency)
    entities = _entity_by_id(bible)

    def rank(decision: TermDecision) -> tuple[int, int, str]:
        ent = entities.get(decision.entity_id)
        weight = ENTITY_TYPE_WEIGHTS.get(ent.type.value, 1) if ent is not None else 1
        protagonist = 1 if ent is not None and ent.role == "protagonist" else 0
        score = freq.get(decision.entity_id, 0) * weight
        return (-protagonist, -score, decision.entity_id)

    decisions = sorted(
        _decision_by_entity(bible, chapter_index).values(),
        key=rank,
    )
    return decisions[: max(0, limit)]


def _facts_a_date(bible: Bible, entity_id: str, chapter_index: int) -> list[CharacterFact]:
    """Entity facts revealed at date, **bounded** card (D-5).

    Last version of each current fact, from the most recent to the oldest at
    date; beyond `FACT_CARD_LIMIT`, the old surplus is discarded (visible
    bound shared with the pre-pass fold - never a silent cap).
    """
    facts = [
        f
        for f in bible.facts
        if f.entity_id == entity_id
        and f.revealed_at_chapter is not None
        and f.revealed_at_chapter <= chapter_index
    ]
    facts.sort(key=lambda f: (-f.revealed_at_chapter, -(f.version or 1), -(f.id or 0)))
    return facts[:FACT_CARD_LIMIT]


def _address_rules_a_date(bible: Bible, present: set[str], chapter_index: int) -> list[AddressRule]:
    matching = []
    for r in bible.address_rules:
        if r.entity_a not in present or r.entity_b not in present:
            continue
        if r.from_chapter is not None and chapter_index < r.from_chapter:
            continue
        if r.to_chapter is not None and chapter_index > r.to_chapter:
            continue
        matching.append(r)
    # A single rule per pair for the chapter. The legitimate ranges of a pair
    # are disjoint (compressed by the pre-pass); an overlap comes from an
    # append-only edit (W6): the `human` row wins over the `prepass`
    # projection, then the highest version.
    winners: dict[tuple[str, str], AddressRule] = {}
    for r in matching:
        key = (r.entity_a, r.entity_b)
        cur = winners.get(key)
        if cur is None or (r.auteur == "human", r.version) > (cur.auteur == "human", cur.version):
            winners[key] = r
    return sorted(winners.values(), key=lambda r: (r.entity_a, r.entity_b, -r.version))


def _relations_a_date(bible: Bible, present: set[str], chapter_index: int) -> list[EntityRelation]:
    """Relations between present entities, revealed at date (invariant 3).

    A single version per (subject, object, label): the **last** one (the
    earlier versions of the same label are revisions, append-only).
    Two successive labels (`enemy` then `ally`) coexist and read as
    an evolution, each dated from its `from_chapter`.
    """
    latest: dict[tuple[str, str, str], EntityRelation] = {}
    for r in bible.relations:
        if r.subject_id not in present or r.object_id not in present:
            continue
        if r.from_chapter is not None and chapter_index < r.from_chapter:
            continue
        key = (r.subject_id, r.object_id, r.relation)
        cur = latest.get(key)
        if cur is None or r.version > cur.version:
            latest[key] = r
    return sorted(
        latest.values(),
        key=lambda r: (r.subject_id, r.object_id, r.version),
    )


def _evidence_a_date(rel: EntityRelation, chapter_index: int) -> list[str]:
    """Evidence quotes revealed no later than the translated chapter.

    A quote extracted from chapter 200 never enters the prompt of an
    earlier chapter (invariant 3: no future spoiler).
    """
    return [ev.quote for ev in rel.evidence if ev.chapter <= chapter_index]


def window_risk_notes(window: Window, bible: Bible) -> list[SegmentRisk]:
    """Risk notes of the pre-pass persisted for the segments of the window."""
    ids = set(window.segment_ids)
    return sorted(
        (r for r in bible.risks if r.segment_id in ids),
        key=lambda r: (r.segment_id, r.version),
    )


def hard_segment_share(window: Window) -> float:
    """Share of `poem`/`system` segments in the window (F-9, T9).

    The difficulty signal is **proportional**: an isolated poem in a
    long window does not flip the whole chapter; a window where they
    weigh at least `HARD_WINDOW_SHARE` is escalated. Empty window -> 0.
    """
    total = len(window.segments)
    if not total:
        return 0.0
    hard = sum(1 for segment in window.segments if segment.type in HARD_SEGMENT_TYPES)
    return hard / total


def hard_window_steps(window: Window, bible: Bible) -> int:
    """Effort escalation steps of a window (C2.2, F-9): 0, 1 or 2.

    - 0: neither sufficient share of hard segments, nor persisted risk note;
    - 1: signal present (`HARD_WINDOW_SHARE`) or risk note;
    - 2: `poem`/`system` share >= `HARD_WINDOW_FULL_SHARE` - the effort goes to
      the top of the role scale (`escalate_effort(..., steps=2)`).

    A risk note is already a **localized** signal: it is always worth at
    least one step, never two on its own.
    """
    share = hard_segment_share(window)
    risk = bool(window_risk_notes(window, bible))
    if share < HARD_WINDOW_SHARE and not risk:
        return 0
    return 2 if share >= HARD_WINDOW_FULL_SHARE else 1


def is_hard_window(window: Window, bible: Bible) -> bool:
    """Difficulty signal of a window (C2.2), decided before assembly.

    Share of `poem`/`system` segments at the `HARD_WINDOW_SHARE` threshold OR
    risk notes of the pre-pass persisted for the window. Independent of
    `scene.risk_segments` (post scene analysis), which can escalate the initial
    pass by a second targeted call (F-9) and the repair.
    """
    return hard_window_steps(window, bible) > 0


def effective_translator(
    cfg: RoleConfig, window: Window, bible: Bible
) -> tuple[RoleConfig, str | None]:
    """Effective translator spec for the window (C2.2) + effort to send.

    Hard window -> **proportional** escalation (`hard_window_steps`):
    one step (`escalate_effort`, scale None/low/mid -> `high`, `high` ->
    `xhigh`) for a moderate signal, two steps (top of the scale) when the
    hard segments weigh half the window. The escalated spec enters the
    idempotency keys and the `context_hash` via
    `assemble_context(translator_model=...)` - the key differs from the low pass
    (invariant 6). Shared with `audit.invalidation._recompute_hash`: same
    inputs, same outputs, otherwise everything looks stale permanently.
    """
    steps = hard_window_steps(window, bible)
    if not steps:
        return cfg, None
    return escalate_effort(cfg, steps=steps)


#: Style guide fields (`StyleGuideContent`), in rendering order, with
#: their label. Unknown fields (future evolution of the model) are rendered
#: afterwards, in alphabetical order.
_STYLE_GUIDE_FIELDS: tuple[tuple[str, str], ...] = (
    ("voice", "voice"),
    ("tense", "tense"),
    ("register_by_scene", "registers by scene"),
    # D-6: neutral label (the old zh-specific `chengyu` key remains readable -
    # `_block_style_guide` normalizes it to `idioms_fixed_expressions`).
    ("idioms_fixed_expressions", "idioms and fixed expressions"),
    ("poetry", "poetry"),
    ("onomatopoeia", "onomatopoeia"),
    ("system_messages", "system messages"),
    ("address_and_names", "names and address forms"),
)


def _style_field_lines(label: str, value: object) -> list[str]:
    """Rendering of a style guide field: section for a mapping, line otherwise.

    R13/F9: `register_by_scene` is a `dict[str, str]` - the old rendering
    `f"{key}: {value}"` injected it as a Python repr (`{'dialogue': '...'}`), unreadable
    for the model. Each sub-key becomes a line.
    """
    if isinstance(value, dict):
        lines = [f"{label} :"]
        for sub_key in sorted(value):
            if value[sub_key]:
                lines.append(f"  - {sub_key} : {value[sub_key]}")
        return lines if len(lines) > 1 else []
    return [f"{label} : {value}"]


def _block_style_guide(bible: Bible) -> str:
    """Block "style guide": voice, tense, registers, conventions.

    Isolated from the bible core to be passed to the **judge**, which scores the
    `style` axis of the MQM grid: without a reference, this axis was not
    evaluable (the judge only received the entities and the window).
    """
    parts = ["== STYLE GUIDE =="]
    content = dict(bible.style_guide.content) if bible.style_guide is not None else {}
    # Tolerant reading of old guides (D-6): the historical `chengyu` key
    # is the old name of `idioms_fixed_expressions`.
    if "idioms_fixed_expressions" not in content and "chengyu" in content:
        content["idioms_fixed_expressions"] = content.pop("chengyu")
    if not content:
        parts.append("(no style guide)")
        return "\n".join(parts)
    known = {key for key, _ in _STYLE_GUIDE_FIELDS}
    for key, label in _STYLE_GUIDE_FIELDS:
        value = content.get(key)
        if value:
            parts.extend(_style_field_lines(label, value))
    for key in sorted(content):
        if key not in known and content[key]:
            parts.extend(_style_field_lines(key, content[key]))
    return "\n".join(parts)


#: Style guide facets useful to the scene analysis (F-4): voice and tense
#: of the narrative - "at least voice/tense" (plan J7), the full guide remains outside the
#: scene prefix (R12/F10).
_SCENE_STYLE_FIELDS: tuple[tuple[str, str], ...] = (("voice", "voice"), ("tense", "tense"))


def _style_voice_tense_block(bible: Bible) -> str:
    """Voice/tense excerpt of the style guide for the scene prefix (F-4).

    Rendering **strictly identical** for the scene message and the content
    fingerprint that covers it (`scene_hash`): a single source of truth, never
    two renderings that could diverge.
    """
    content = dict(bible.style_guide.content) if bible.style_guide is not None else {}
    lines = ["== NARRATIVE VOICE AND TENSE =="]
    for key, label in _SCENE_STYLE_FIELDS:
        value = content.get(key)
        if value:
            lines.extend(_style_field_lines(label, value))
    return "\n".join(lines) if len(lines) > 1 else ""


def _core_line(
    bible: Bible,
    decision: TermDecision,
    chapter_index: int | None,
    aliases_by_entity: dict[str, list[str]],
) -> str:
    """Core line with alias and strategy (D-8): the imposed terminology."""
    ent = _entity_by_id(bible).get(decision.entity_id)
    label = ent.canonical_form if ent is not None else decision.entity_id
    etype = ent.type.value if ent is not None else "?"
    forms = aliases_by_entity.get(decision.entity_id, [])
    alias_part = f" - alias: {', '.join(forms)}" if forms else ""
    strategy_part = (
        f" - strategy: {decision.strategie}" if decision.strategie else ""
    )
    return f"- {label} → {decision.target_form} ({etype}){alias_part}{strategy_part}"


def _clip_summary(
    text: str, limit: int = WORK_SUMMARY_CHARS, *, min_chars: int = 0
) -> str:
    """Deterministic truncation **from the head** (D-7): the end of the summary is kept.

    Shared implementation (`languages.truncate_head`) with the fallback bound
    of the folds - never two truncations that would diverge. `min_chars` bounds
    the floor after snapping to a sentence end (fallback to a hard tail).
    """
    return truncate_head(text, limit, min_chars=min_chars)[0]


def _work_summary_budget(bible: Bible) -> int:
    """**Proportional** cap of the work summary (D-7): base + per arc.

    The budget grows with the number of arcs folded into the summary, capped:
    a short work keeps the base budget, a long saga gets room
    proportional to its mass - without inflating without bound.
    """
    arcs = {s.ref_id for s in bible.summaries if s.scope == "arc"}
    return min(
        WORK_SUMMARY_MAX_CHARS,
        WORK_SUMMARY_CHARS + WORK_SUMMARY_CHARS_PER_ARC * max(0, len(arcs) - 1),
    )


def _prior_work_label(bible: Bible) -> str:
    return (
        "PREVIOUS WORK SUMMARY"
        if bible.prior_kind is not None and bible.prior_kind.value == "sequel"
        else "SAME-UNIVERSE CONTEXT"
    )


@dataclass(frozen=True)
class PrefixParts:
    """Decomposed stable prefix (D-8): truncated sections, held core, notes.

    `core_decisions` carries exactly the **rendered** decisions (after
    budget degradation): their ref enters the `context_hash` - a
    degradation therefore changes the key, never served from an old budget.
    """

    style_guide: str
    prior_block: str
    work_block: str
    core_lines: tuple[str, ...]
    core_decisions: tuple[TermDecision, ...]
    notes: tuple[str, ...] = ()
    work_text: str = ""
    prior_text: str = ""


_CORE_HEADER = "== BIBLE CORE (mandatory terminology) =="


def _render_prefix_parts(parts: PrefixParts, *, with_style: bool) -> str:
    blocks = []
    if with_style:
        blocks.append(parts.style_guide)
    if parts.prior_block:
        blocks.append(parts.prior_block)
    if parts.work_block:
        blocks.append(parts.work_block)
    core = [_CORE_HEADER, *(parts.core_lines or ["(no decision)"])]
    blocks.append("\n".join(core))
    if parts.notes:
        blocks.append("\n".join(parts.notes))
    return "\n\n".join(block for block in blocks if block)


def _build_prefix_parts(
    bible: Bible,
    work_summary: WorkSummary,
    *,
    core_limit: int,
    chapter_index: int,
    budget_tokens: int = PREFIX_BUDGET_TOKENS,
) -> PrefixParts:
    """Stable prefix under **token budget** (D-8): visible degradation.

    `budget_tokens` can be reduced to reserve room for a binding block
    added to the prefix (measurement conventions and time
    convention).

    Four components: style guide (never degraded), series summary,
    work summary, bible core. Beyond `PREFIX_BUDGET_TOKENS`, the
    periphery of the core yields **first** (the composite order keeps the heart),
    then the work summary, then the series summary, which nevertheless keeps
    a usable floor (`PRIOR_MIN_CHARS`): beyond it, it no longer yields, even
    if the prefix remains above the budget (reservation bounded by
    `PRIOR_SUMMARY_CHARS`). Each removal is announced by a note: never
    silent truncation (A-8).

    Overrun bound: if the style guide (never degraded) plus the
    floors still exceeds the budget, the prefix remains above it. The
    overrun is then bounded by `tokens(guide) + tokens(series block at
    the PRIOR_MIN_CHARS floor) + tokens(work block at the WORK_MIN_CHARS floor) +
    headers, notes and binding blocks - PREFIX_BUDGET_TOKENS`. The series summary
    is capped at `PRIOR_SUMMARY_CHARS`, so nothing grows without bound;
    compared to the pre-fix, the reservation adds at most `PRIOR_MIN_CHARS`
    characters.
    """
    style = _block_style_guide(bible)
    work_text = (
        _clip_summary(work_summary.text or "", _work_summary_budget(bible))
        if work_summary.text
        else ""
    )
    prior_text = (
        _clip_summary(
            bible.prior_summary.text,
            PRIOR_SUMMARY_CHARS,
            min_chars=PRIOR_MIN_CHARS,
        )
        if bible.prior_summary is not None and bible.prior_summary.text
        else ""
    )
    work_block = "\n".join(["== WORK SUMMARY ==", work_text]) if work_text else ""
    prior_block = (
        "\n".join([f"== {_prior_work_label(bible)} ==", prior_text]) if prior_text else ""
    )
    decisions = list(_core_decisions(bible, core_limit, chapter_index))
    aliases_by_entity = _aliases_by_entity(bible, chapter_index)
    core_lines = [
        _core_line(bible, d, chapter_index, aliases_by_entity) for d in decisions
    ]

    dropped = False
    work_degraded = False
    prior_degraded = False

    def render() -> tuple[str, PrefixParts]:
        notes = []
        if dropped:
            notes.append(
                f"NOTE: bible core reduced to {len(core_lines)} entries"
                " (prefix budget, D-8)."
            )
        if work_degraded:
            notes.append("NOTE: work summary truncated (prefix budget, D-8).")
        if prior_degraded:
            notes.append("NOTE: series summary truncated (prefix budget, D-8).")
        parts = PrefixParts(
            style_guide=style,
            prior_block=prior_block,
            work_block=work_block,
            core_lines=tuple(core_lines),
            core_decisions=tuple(decisions),
            notes=tuple(notes),
            work_text=work_text,
            prior_text=prior_text,
        )
        return _render_prefix_parts(parts, with_style=True), parts

    text, parts = render()
    # 1. Peripheral core first (the tail of the composite order).
    while core_lines and estimate_tokens(text) > budget_tokens:
        core_lines.pop()
        decisions.pop()
        dropped = True
        text, parts = render()
    # 2. Then the summaries: the work yields before the series. The series summary
    #    keeps a usable floor: once PRIOR_MIN_CHARS is reached, it no longer
    #    yields (the prefix can then remain above the budget, see the
    #    bound documented in the docstring). The work summary keeps its
    #    historical floor WORK_MIN_CHARS.
    for _which in ("work", "prior"):
        floor = PRIOR_MIN_CHARS if _which == "prior" else WORK_MIN_CHARS
        while estimate_tokens(text) > budget_tokens:
            over = estimate_tokens(text) - budget_tokens
            source = work_text if _which == "work" else prior_text
            if not source:
                break
            shrunk = _clip_summary(
                source,
                max(floor, len(source) - 3 * over),
                min_chars=floor if _which == "prior" else 0,
            )
            if len(shrunk) >= len(source):
                break
            if _which == "work":
                work_text = shrunk
                work_block = "\n".join(["== WORK SUMMARY ==", work_text])
                work_degraded = True
            else:
                prior_text = shrunk
                prior_block = "\n".join(
                    [f"== {_prior_work_label(bible)} ==", prior_text]
                )
                prior_degraded = True
            text, parts = render()
    return parts


def _address_matrix_lines(
    bible: Bible, present: Sequence[str], chapter_index: int
) -> list[str]:
    """**Directed** address matrix (P9): form used by A toward B, level."""
    rules = _address_rules_a_date(bible, set(present), chapter_index)
    if not rules:
        return ["(no applicable address rule)"]
    entities = _entity_by_id(bible)
    lines = []
    for r in rules:
        a = entities.get(r.entity_a)
        b = entities.get(r.entity_b)
        la = a.canonical_form if a is not None else r.entity_a
        lb = b.canonical_form if b is not None else r.entity_b
        niveau = f" ({r.niveau})" if r.niveau else ""
        lines.append(f"- {la} → {lb} : {r.form}{niveau}")
    return lines


#: Bounded cache of the arc end state: `(bible, previous arc, language)`.
#: Key = identity (`id`) + bible version: the same object is **immutable**
#: between the windows of a sweep (edits go through re-read bibles) - the
#: state is therefore computed only once per (bible, arc), not per
#: window. The value carries a `weakref`: the bible is never retained in
#: memory (R7) and an `id` reused after collection is a miss, never a false
#: positive (dead reference -> recompute).
_ARC_STATE_CACHE_LIMIT = 32
_ARC_STATE_CACHE: dict[
    tuple[int, int, int, int, int, str],
    tuple[weakref.ReferenceType[Bible], tuple[str, ...]],
] = {}


def _arc_end_state_lines(
    bible: Bible, prev_arc: Arc, target_language: str
) -> list[str]:
    """Structured arc end state (D-7), memoized per bible.

    The rendering depends only on `(bible, previous arc, target language)`: it is
    shared by all the windows of the same sweep (`_render_arc_end_state`).
    """
    key = (
        id(bible),
        bible.version,
        prev_arc.index,
        prev_arc.chapter_start,
        prev_arc.chapter_end,
        target_language,
    )
    cached = _ARC_STATE_CACHE.get(key)
    if cached is not None and cached[0]() is bible:
        return list(cached[1])
    lines = _render_arc_end_state(bible, prev_arc, target_language)
    _ARC_STATE_CACHE[key] = (weakref.ref(bible), tuple(lines))
    while len(_ARC_STATE_CACHE) > _ARC_STATE_CACHE_LIMIT:
        _ARC_STATE_CACHE.pop(next(iter(_ARC_STATE_CACHE)))
    return lines


def _render_arc_end_state(
    bible: Bible, prev_arc: Arc, target_language: str
) -> list[str]:
    """Structured arc end state (D-7): active entities, cards, matrix.

    Starting point of parallel arcs (invariant 8): computed at the end of
    the previous arc from the bible **at that date** (never from its
    translations), it seeds the next arc without spoiling beyond the date.
    Active entities: mention whose range overlaps the arc, visible at its end;
    bounded to the composite criterion (D-8) - never a silent cap.
    """
    end = prev_arc.chapter_end
    decisions = _decision_by_entity(bible, end)
    aliases_by_entity = _aliases_by_entity(bible, end)
    genders = _genders_a_date(bible, end)
    aliases_by_ent: dict[str, list[Alias]] = {}
    for alias in bible.aliases:
        aliases_by_ent.setdefault(alias.entity_id, []).append(alias)

    def overlaps(alias: Alias) -> bool:
        return (alias.from_chapter is None or alias.from_chapter <= end) and (
            alias.to_chapter is None or alias.to_chapter >= prev_arc.chapter_start
        )

    active = [
        ent
        for ent in bible.entities
        if _entity_visible(ent, end)
        and any(overlaps(alias) for alias in aliases_by_ent.get(ent.id, ()))
    ]

    def rank(ent: Entity) -> tuple[int, int, str]:
        freq = max(
            (alias.frequency for alias in aliases_by_ent.get(ent.id, ())), default=0
        )
        protagonist = 1 if ent.role == "protagonist" else 0
        return (
            -protagonist,
            -(freq * ENTITY_TYPE_WEIGHTS.get(ent.type.value, 1)),
            ent.id,
        )

    active.sort(key=rank)
    kept = active[:ARC_STATE_ENTITY_LIMIT]
    lines = [f"== END STATE OF PREVIOUS ARC (through chapter {end}) =="]
    if kept:
        for ent in kept:
            lines.extend(
                _entity_card_lines(
                    bible,
                    ent,
                    end,
                    target_language=target_language,
                    decisions=decisions,
                    aliases_by_entity=aliases_by_entity,
                    genders=genders,
                )
            )
    else:
        lines.append("(no entity active at the end of the arc)")
    lines.append("")
    lines.append("Address matrix:")
    lines.extend(_address_matrix_lines(bible, [ent.id for ent in kept], end))
    return lines


def _block_arc(
    arc: Arc | None,
    arc_summary: str | None,
    end_state_lines: Sequence[str] = (),
) -> str:
    parts = ["== ARC =="]
    if arc is not None:
        name = arc.name or f"arc {arc.index}"
        parts.append(f"Name: {name} (chapters {arc.chapter_start}-{arc.chapter_end})")
    else:
        parts.append("(unknown arc)")
    parts.append(f"Summary: {arc_summary or '(no arc summary)'}")
    if end_state_lines:
        parts.append("")
        parts.extend(end_state_lines)
    return "\n".join(parts)


def _block_entities(
    bible: Bible,
    present: list[str],
    chapter_index: int,
    relations: list[EntityRelation],
    risks: list[SegmentRisk],
    *,
    target_language: str = "fr",
) -> str:
    entities = _entity_by_id(bible)
    decisions = _decision_by_entity(bible, chapter_index)
    aliases_by_entity = _aliases_by_entity(bible, chapter_index)
    genders = _genders_a_date(bible, chapter_index)
    parts = ["== PRESENT ENTITIES (mandatory terminology) =="]
    if present:
        for eid in present:
            ent = entities.get(eid)
            if ent is None:
                parts.append(f"- {eid} → (undecided) (?)")
                continue
            parts.extend(
                _entity_card_lines(
                    bible,
                    ent,
                    chapter_index,
                    target_language=target_language,
                    decisions=decisions,
                    aliases_by_entity=aliases_by_entity,
                    genders=genders,
                )
            )
    else:
        parts.append("(no known entity in the window)")
    parts.append("")
    parts.append("== ADDRESS MATRIX (A -> B: form used by A toward B) ==")
    parts.extend(_address_matrix_lines(bible, present, chapter_index))
    parts.append("")
    parts.append("== TRANSLATION CUES ==")
    if relations or risks:
        for rel in relations:
            a = entities.get(rel.subject_id)
            b = entities.get(rel.object_id)
            la = a.canonical_form if a is not None else rel.subject_id
            lb = b.canonical_form if b is not None else rel.object_id
            born = f" (from chapter {rel.from_chapter})" if rel.from_chapter is not None else ""
            quotes = _evidence_a_date(rel, chapter_index)
            ev = f" — {' ; '.join(quotes)}" if quotes else ""
            parts.append(f"- {la} → {lb} : {rel.relation}{born}{ev}")
        for risk in risks:
            parts.append(f"- [{risk.segment_id}] risque : {risk.note}")
    else:
        parts.append("(no cue)")
    return "\n".join(parts)


def _block_continuity(continuity: Continuity, prior_text: str | None = None) -> str:
    parts = ["== CONTINUITY =="]
    if continuity.prev_summary_text:
        parts.append(f"Previous chapter summary: {continuity.prev_summary_text}")
    elif prior_text:
        # Literary series: at chapter 1 of a sequel (or start of an arc without
        # a local summary), the continuity comes from the previous work - the start
        # is never bare (invariant 3).
        parts.append(f"Previous work summary: {prior_text}")
    else:
        parts.append("Previous chapter summary: (start of the work)")
    # F-8: on the **first pass** (nothing is translated yet before the window -
    # N-1 in progress or parallel arcs), the whole section is omitted: bare
    # source does not help style continuity. The mix (partially translated)
    # remains displayed, labeled fallback.
    has_translated = any(translated for _id, _text, translated in continuity.last_translated)
    if continuity.last_translated and has_translated:
        parts.append("Last translated lines (verbatim):")
        for seg_id, fr, translated in continuity.last_translated:
            # F-8: a fallback to the source is labeled, never presented as
            # a translation (parallel arcs: N-1 not translated yet).
            label = "" if translated else " (untranslated source)"
            parts.append(f"[{seg_id}]{label} {fr}")
    return "\n".join(parts)


def _block_window(window: Window) -> str:
    parts = ["== SOURCE WINDOW (to translate) =="]
    for seg in window.segments:
        parts.append(f"[{seg.id}|{seg.type.value}] {seg.source_text}")
    return "\n".join(parts)


def slice_context(context: AssembledContext, segment_ids: Sequence[str]) -> AssembledContext:
    """Restrict the context to a subset of segments (work batch).

    The parent context is reused as-is - stable prefix, arc, entities
    present, continuity: they describe the work and the window, not the batch -;
    only the **source window** is restricted to the requested segments (in
    the order of the parent context).

    The `context_hash` remains that of the full window: it covers the source
    and the bible, so any modification of one or the other changes the
    idempotency key. The batch limits are also covered: the key of a
    judge pass includes the fingerprint of the batch translations (invariant 1).
    """
    wanted = list(segment_ids)
    kept = tuple(seg for seg in context.window.segments if seg.id in set(wanted))
    window = Window(
        work_id=context.window.work_id,
        chapter_index=context.window.chapter_index,
        segments=kept,
    )
    blocks = list(context.blocks)
    blocks[4] = _block_window(window)
    return AssembledContext(
        work_id=context.work_id,
        chapter_index=context.chapter_index,
        window=window,
        blocks=blocks,
        context_hash=context.context_hash,
        present_entity_ids=list(context.present_entity_ids),
        translator_model=context.translator_model,
        prompt_version=context.prompt_version,
        bible_version=context.bible_version,
        style_guide=context.style_guide,
        work_summary=context.work_summary,
        prior_work_summary=context.prior_work_summary,
        scene_prefix=context.scene_prefix,
        # Same regime as the `context_hash`: the fingerprint remains that of the
        # full window (the scene analysis only runs on full windows,
        # never on a batch).
        scene_hash=context.scene_hash,
        measurement_block=context.measurement_block,
        time_block=context.time_block,
    )


@dataclass(frozen=True)
class ArcEndState:
    """Arc end state (D-7): ref of the previous arc + rendered text.

    Derived from the bible at the arc end date (no stored version): the ref
    of the `context_hash` digests the rendered text - any visible variation
    re-processes, an invisible one does not (invariant 6 without over-invalidation).
    """

    ref: str | None = None
    text: str | None = None


def _gender_identity_refs(
    bible: Bible,
    entity: Entity | None,
    chapter_index: int,
    target_language: str,
    genders: dict[str, str | None],
) -> dict[str, object]:
    """Refs `gv` (gender) and `ao` (dated alias link) - keys **only if** rendered.

    Gender has no row version (`entities` is updated in place):
    the ref digests the **rendered** line (C-3), like the `h` of aliases - any
    visible variant changes the key, an invisible one does not. The alias link
    carries its target and its date (D-1: consumed at the revelation, not before).
    """
    refs: dict[str, object] = {}
    if entity is None:
        return refs
    gender_line = _gender_line(genders.get(entity.id), target_language)
    if gender_line is not None:
        refs["gv"] = {"h": hashlib.sha256(gender_line.encode("utf-8")).hexdigest()}
    identity = _identity_line(bible, entity, chapter_index)
    if identity is not None:
        refs["ao"] = {
            "t": entity.alias_of,
            "c": entity.alias_of_from_chapter,
            "h": hashlib.sha256(identity.encode("utf-8")).hexdigest(),
        }
    return refs


def _context_hashes(
    *,
    window: Window,
    present: list[str],
    decisions: dict[str, TermDecision],
    aliases: list[Alias],
    core_decisions: Sequence[TermDecision],
    facts: list[CharacterFact],
    address_rules: list[AddressRule],
    relations: list[EntityRelation],
    risks: list[SegmentRisk],
    continuity: Continuity,
    arc_summary: ArcSummary,
    arc_state: ArcEndState | None,
    work_summary: WorkSummary,
    prior_summary: WorkSummary,
    prior_kind: str | None,
    bible_version: int,
    prompt_version: str,
    translator_model: str,
    bible: Bible,
    target_language: str,
    core_lines: Sequence[str],
    voice_tense_block: str,
    measurements: Mapping[str, str] | None = None,
    times: Mapping[str, str] | None = None,
) -> tuple[str, str]:
    """Context fingerprints: `(context_hash, scene_hash)`.

    `context_hash`: blocks 1-5 + prompt version + role config.

    Computed only on IDs and versions (invariant 1). The refs of the
    relations (subject, object, version + fingerprints of the revealed quotes),
    of the risks (segment_id, version), of the facts (max version per entity at date),
    of the address ranges (chapter bounds), of the **arc summary** and of the
    **work summary** (ref, version) are included: without them, a change
    of risk, relation, fact, matrix or summary did not re-invalidate
    (invariant 6 hole). The quotes are hashed (sha256), never put in
    clear in the key.

    `context_render` carries the **rendering version** of the blocks
    (`CONTEXT_RENDER_VERSION`): the inputs are covered by the refs, not the
    way to render them - a block format change must re-process, like
    an input change (invariant 6).

    `scene_hash` covers the **real inputs of the scene message** (R12/F10):
    same refs, but **without the full style guide** (absent from the scene prefix
    - the aggregated version of the bible maxes it, it is replaced by the
    decisions + facts component) and **without the translator model** (the scene
    call is identified by the analyst model in `scene_key`). The injected
    voice/tense excerpt (F-4) enters by its **content fingerprint** (`vt`, same
    regime as the hashed quotes): a touch of `voice`/`tense` re-pays
    the analysis (the message changes), a touch of the other facets of the guide
    does not (identical message - R12/F10 preserved). The translator model and the
    aggregated version remain covered by `context_hash` (the stable prefix carries
    the style guide).
    """
    fact_versions: dict[str, int] = {}
    for f in facts:
        if f.entity_id not in present:
            continue
        if f.revealed_at_chapter is not None and f.revealed_at_chapter > window.chapter_index:
            continue
        fact_versions[f.entity_id] = max(fact_versions.get(f.entity_id, 0), f.version)
    def _alias_ref(entity_id: str) -> dict[str, object]:
        rendered = sorted(
            (
                alias
                for alias in aliases
                if alias.entity_id == entity_id and _alias_visible(alias, window.chapter_index)
            ),
            key=lambda alias: (alias.alias_form, alias.version),
        )
        return {
            "v": max((alias.version for alias in rendered), default=0),
            "h": _digest(
                [
                    {"form": alias.alias_form, "f": alias.from_chapter, "t": alias.to_chapter}
                    for alias in rendered
                ]
            ),
        }

    entity_map = _entity_by_id(bible)
    genders = _genders_a_date(bible, window.chapter_index)
    entity_refs = sorted(
        (
            {
                "id": eid,
                # The type is rendered in the card (`({type})`): exact ref.
                "t": entity_map[eid].type.value if eid in entity_map else None,
                "v": decisions[eid].version if eid in decisions else 0,
                "fv": fact_versions.get(eid, 0),
                "a": _alias_ref(eid),
                **_gender_identity_refs(
                    bible,
                    entity_map.get(eid),
                    window.chapter_index,
                    target_language,
                    genders,
                ),
            }
            for eid in present
        ),
        key=lambda r: str(r["id"]),
    )
    address_refs = [
        {"a": r.entity_a, "b": r.entity_b, "v": r.version, "f": r.from_chapter, "t": r.to_chapter}
        for r in sorted(address_rules, key=lambda r: (r.entity_a, r.entity_b, r.version))
    ]
    relation_refs = [
        {
            "a": rel.subject_id,
            "b": rel.object_id,
            "v": rel.version,
            "ev": [
                {"c": ev.chapter, "h": hashlib.sha256(ev.quote.encode("utf-8")).hexdigest()}
                for ev in sorted(rel.evidence, key=lambda ev: (ev.chapter, ev.quote))
                if ev.chapter <= window.chapter_index
            ],
        }
        for rel in sorted(relations, key=lambda rel: (rel.subject_id, rel.object_id, rel.version))
    ]
    risk_refs = [
        {"id": risk.segment_id, "v": risk.version}
        for risk in sorted(risks, key=lambda risk: (risk.segment_id, risk.version))
    ]
    last_refs = sorted(
        (
            {
                "id": seg_id,
                "h": hashlib.sha256(f"{int(translated)}|{fr}".encode()).hexdigest(),
            }
            for seg_id, fr, translated in continuity.last_translated
        ),
        key=lambda r: r["id"],
    )
    refs = {
        "work_id": window.work_id,
        "chapter_index": window.chapter_index,
        "window": [s.source_hash for s in window.segments],
        "entities": entity_refs,
        # Core: the ref digests the **rendered** line (D-8: alias and strategy
        # of entities not present - outside the `a` refs of `entities`).
        "core": [
            {
                "id": decision.entity_id,
                "v": decision.version,
                "h": hashlib.sha256(
                    (core_lines[index] if index < len(core_lines) else "").encode("utf-8")
                ).hexdigest(),
            }
            for index, decision in enumerate(core_decisions)
        ],
        "address": address_refs,
        "relations": relation_refs,
        "risks": risk_refs,
        "prev_summary": (
            {
                "ref": continuity.prev_summary_ref,
                "v": continuity.prev_summary_version,
                "h": hashlib.sha256((continuity.prev_summary_text or "").encode("utf-8")).hexdigest(),
            }
            if (
                continuity.prev_summary_ref is not None
                or continuity.prev_summary_version is not None
                or continuity.prev_summary_text is not None
            )
            else None
        ),
        "last_translated": last_refs,
        "arc_summary": (
            {
                "ref": arc_summary.ref,
                "v": arc_summary.version,
                "h": hashlib.sha256((arc_summary.text or "").encode("utf-8")).hexdigest(),
            }
            if arc_summary.ref is not None or arc_summary.text is not None
            else None
        ),
        # Arc end state (D-7): the key exists only if the state is injected -
        # derived from the bible, its ref digests the rendered text (exact invariant 6).
        **(
            {
                "arc_state": {
                    "ref": arc_state.ref,
                    "h": hashlib.sha256((arc_state.text or "").encode("utf-8")).hexdigest(),
                }
            }
            if arc_state is not None and arc_state.text
            else {}
        ),
        # Work summary: the key exists only if the section is injected (same
        # condition as `_block_prefix`) - without a summary, neither the prompt nor
        # the fingerprint change, so no phantom stale (invariant 6).
        **(
            {
                "work_summary": {
                    "ref": work_summary.ref,
                    "v": work_summary.version,
                    "h": hashlib.sha256(work_summary.text.encode("utf-8")).hexdigest(),
                }
            }
            if work_summary.text
            else {}
        ),
        # Literary series: summary of the reference work (read through). Same
        # regime - and the nature of the relation enters the key: the label of the
        # block and the chapter 1 continuity depend on it.
        **(
            {
                "prior_work": {
                    "ref": prior_summary.ref,
                    "v": prior_summary.version,
                    "kind": prior_kind,
                    "h": hashlib.sha256(prior_summary.text.encode("utf-8")).hexdigest(),
                }
            }
            if prior_summary.text
            else {}
        ),
    }
    context_payload = {
        **refs,
        # Measurement conventions: the key exists only if the policy is not
        # default; a work without an explicit choice keeps exactly the historical
        # hash (invariant 6), a dimension change invalidates it.
        **({"measurements": dict(measurements)} if measurements is not None else {}),
        # Time convention: the key always exists (block always injected) -
        # an explicit format change or a target profile change invalidates it.
        **({"times": dict(times)} if times is not None else {}),
        "bible_version": bible_version,
        "prompt_version": prompt_version,
        "translator_model": translator_model,
        "context_render": CONTEXT_RENDER_VERSION,
    }
    # Decisions + facts component of the bible version (outside the style guide):
    # same regime as the aggregated version of `db.persist.load_bible`, minus the
    # style - covers the bible core of the scene prefix without the guide.
    data_version = max(
        max((d.version for d in decisions.values()), default=0),
        max((f.version for f in facts), default=0),
    )
    scene_payload = {
        "kind": "scene",
        **refs,
        "bible_data_version": data_version,
        # Voice/tense excerpt of the scene prefix (F-4): content fingerprint of the
        # block **as rendered** - a touch of `voice`/`tense` changes the
        # scene message, it must re-pay the analysis; the other facets
        # of the guide, absent from the message, must not (R12/F10).
        "vt": {"h": hashlib.sha256(voice_tense_block.encode("utf-8")).hexdigest()},
        "prompt_version": prompt_version,
        "context_render": CONTEXT_RENDER_VERSION,
    }
    return _digest(context_payload), _digest(scene_payload)


def _digest(payload: object) -> str:
    return hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()


def assemble_context(
    *,
    window: Window,
    bible: Bible,
    alias_index: AliasIndex,
    arc: Arc | None,
    arc_summary: ArcSummary | None,
    continuity: Continuity,
    translator_model: str,
    prompt_version: str,
    core_limit: int = CORE_DECISION_LIMIT,
    prev_arc: Arc | None = None,
    target_language: str = "fr",
    translation_policy: Mapping[str, Any] | None = None,
) -> AssembledContext:
    """Assemble the five context blocks and compute the `context_hash`.

    `prev_arc`: the arc preceding the current arc - its **end state** (D-7)
    seeds the arc (starting point of parallel arcs, invariant 8). Both
    call paths (translation and invalidation) go through here: the parity of
    the fingerprint is structural, not conventional.

    `translation_policy`: policy of the work. Its measurement conventions
    enter the stable prefix and the `context_hash` only if at least
    one dimension is not ``original``; a default policy (or absent)
    reproduces exactly the historical prefix and hash. The time
    convention, for its part, is **always** injected (universal rule of times in
    digits): introducing this block deliberately changes the prefix and the
    `context_hash` of every work, hence re-translates existing content.
    """
    present = _present_entities_at_date(alias_index, window, bible)
    decisions = _decision_by_entity(bible, window.chapter_index)
    address_rules = _address_rules_a_date(bible, set(present), window.chapter_index)
    relations = _relations_a_date(bible, set(present), window.chapter_index)
    risks = window_risk_notes(window, bible)
    arc_sum = arc_summary if arc_summary is not None else ArcSummary()
    # Work summary derived from the bible; the prefix (D-8) truncates under budget.
    work_sum = work_summary_for(bible, window.work_id)
    # Unit conventions: binding block in the stable prefix only
    # when the policy is not default. The hash payload follows the same
    # condition: an existing work keeps historical prefix and hash. The
    # prefix budget is reduced accordingly to not exceed D-8.
    measurement_block = (
        measurement_policy_block(translation_policy)
        if has_measurement_policy(translation_policy)
        else ""
    )
    measurements = measurements_for(translation_policy) if measurement_block else None
    # Time convention: always present (universal rule of digits).
    # The resolved effective format enters the hash with the stored choice.
    time_block = time_policy_block(translation_policy, target_language)
    times = {
        "setting": times_for(translation_policy),
        "format": resolve_time_format(translation_policy, target_language),
    }
    parts = _build_prefix_parts(
        bible,
        work_sum,
        core_limit=core_limit,
        chapter_index=window.chapter_index,
        budget_tokens=(
            PREFIX_BUDGET_TOKENS
            - estimate_tokens(measurement_block)
            - estimate_tokens(time_block)
        ),
    )
    prior_sum = (
        WorkSummary(
            ref=bible.prior_summary.ref_id,
            version=bible.prior_summary.version,
            text=parts.prior_text,
        )
        if bible.prior_summary is not None and bible.prior_summary.text
        else WorkSummary()
    )
    prior_kind = bible.prior_kind.value if bible.prior_kind is not None else None
    # D-7: end state of the previous arc, derived from the bible at its date.
    state_lines: list[str] = []
    arc_state: ArcEndState | None = None
    if prev_arc is not None:
        state_lines = _arc_end_state_lines(bible, prev_arc, target_language)
        arc_state = ArcEndState(
            ref=f"{window.work_id}.a{prev_arc.index:02d}",
            text="\n".join(state_lines),
        )
    work_for_hash = WorkSummary(
        ref=work_sum.ref, version=work_sum.version, text=parts.work_text
    )
    # F-4: voice/tense excerpt of the guide, at the head of the scene prefix (in place
    # of the full guide). Single rendering shared with the `scene_hash` fingerprint.
    voice_tense = _style_voice_tense_block(bible)
    prefix = _render_prefix_parts(parts, with_style=True)
    if measurement_block:
        prefix = f"{prefix}\n\n{measurement_block}"
    if time_block:
        prefix = f"{prefix}\n\n{time_block}"

    blocks = [
        prefix,
        _block_arc(arc, arc_sum.text, state_lines),
        _block_entities(
            bible,
            present,
            window.chapter_index,
            relations,
            risks,
            target_language=target_language,
        ),
        _block_continuity(continuity, parts.prior_text),
        _block_window(window),
    ]
    context_hash, scene_hash = _context_hashes(
        window=window,
        present=present,
        decisions=decisions,
        aliases=bible.aliases,
        core_decisions=parts.core_decisions,
        core_lines=parts.core_lines,
        facts=bible.facts,
        address_rules=address_rules,
        relations=relations,
        risks=risks,
        continuity=continuity,
        arc_summary=arc_sum,
        arc_state=arc_state,
        work_summary=work_for_hash,
        prior_summary=prior_sum,
        prior_kind=prior_kind,
        bible_version=bible.version,
        prompt_version=prompt_version,
        translator_model=translator_model,
        bible=bible,
        target_language=target_language,
        voice_tense_block=voice_tense,
        measurements=measurements,
        times=times,
    )
    return AssembledContext(
        work_id=window.work_id,
        chapter_index=window.chapter_index,
        window=window,
        blocks=blocks,
        context_hash=context_hash,
        present_entity_ids=present,
        translator_model=translator_model,
        prompt_version=prompt_version,
        bible_version=bible.version,
        style_guide=_block_style_guide(bible),
        work_summary=parts.work_text,
        prior_work_summary=parts.prior_text,
        scene_prefix="\n\n".join(
            block
            for block in (voice_tense, _render_prefix_parts(parts, with_style=False))
            if block
        ),
        scene_hash=scene_hash,
        measurement_block=measurement_block,
        time_block=time_block,
    )
