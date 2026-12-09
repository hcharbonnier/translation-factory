"""Pre-pass, reduce phase: entity resolution, variants, frequencies, first appearance.

Two-stage grouping (all languages, no per-pair rule):

1. **Spelling variant** (rule): case insignificant everywhere; spaces and
   apostrophes insignificant **only in a script without spaces** (D-2) --
   "林 黛 玉" is equivalent to "林黛玉", but "Ma Ry" is not equivalent to "Mary".
2. **Containment variant** (validated by LLM, role `analyst`): a short form
   contained in a long form (`黛玉` is a subset of `林黛玉`) may be a nickname of
   the same entity -- or a distinct entity (`Han` is a subset of `Hannah`). Each
   merge is decided by the LLM, never by the rule (invariant 2: the bible
   decides); the validations are processed **in batches** (D-3) with context
   (excerpts, relations, facts) and a leftover summary -- no silent cap.

Then: homonym separation (D-4, LLM `split` validation on divergent
disambiguators), **dated** alias links (`alias_of`: the merge date is the chapter
of identity revelation), reduced gender (C-2: majority vote weighted by evidence,
an explicit transition prevails to date), frequencies and first appearance. The
canonical form is the most frequent surface of the group (deterministic); all the
surfaces of the group become aliases.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import delete, or_, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from factory.db.orm import (
    AddressRule,
    Alias,
    CharacterFact,
    Entity,
    EntityRelation,
    PersonMarker,
    SegmentRisk,
    SegmentTerm,
    TermDecision,
    current_fact_rows,
)
from factory.languages import (
    alias_form_word_bounded_anywhere,
    alias_match_word_bounded,
    compact_form_key,
    get_profile,
)
from factory.llm.client import CallPlan, LlmGateway, idempotency_key
from factory.llm.parallel import DEFAULT_PHASE_CONCURRENCY, fan_out, unit_limit, unit_session
from factory.models.bible import FACT_CARD_LIMIT, EntityType, reduce_gender
from factory.models.ir import Work
from factory.models.prepass import (
    AliasBatchResolution,
    ChapterExtraction,
    EntitySplit,
    FactFold,
    TypeResolution,
)
from factory.orchestration.progress import counter, progress_event

#: Minimum short form of a merge pair, fallback outside the profile (D-3).
_MIN_VARIANT_LEN = 2
#: Size of a variant validation batch (D-3: batch processing -- one call covers
#: several pairs, the tail is no longer cut by a cap).
_VARIANT_BATCH_SIZE = 10
#: Context excerpt per form in the merge messages (D-3).
_FORM_EXCERPT_LIMIT = 3
#: Maximum length of a context excerpt (around the first occurrence).
_EXCERPT_RADIUS = 60

# Reduction progress step: `{phase, current, total, message}` event.
ReduceProgressFn = Callable[[dict[str, Any]], Awaitable[None]]


async def _reduce_report(
    progress: ReduceProgressFn | None, current: int, total: int, message: str
) -> None:
    """Reduction progress segment: restarts from zero per request type."""
    if progress is not None:
        await progress(
            progress_event(
                "réduction",
                current,
                total,
                message,
                task=counter(current, total, "calls", "reduction"),
            )
        )


@dataclass
class ResolvedEntity:
    canonical_form: str
    type: EntityType
    first_chapter: int
    revealed_at_chapter: int
    frequency: int
    chapters: list[int] = field(default_factory=list)
    # All surfaces of the group (canonical included) -> appearance chapters.
    aliases: dict[str, list[int]] = field(default_factory=dict)
    # C-2: reduced gender (current regime) + entry chapter of the regime.
    gender: str | None = None
    gender_from_chapter: int | None = None
    # D-8: reduced narrative role (priority heuristic of the bible core).
    role: str | None = None
    # D-4: homonym disambiguator and dated alias link (target form, revelation
    # chapter -- the target is resolved to an ID at persistence).
    disambiguator: str | None = None
    alias_of_form: str | None = None
    alias_of_chapter: int | None = None


@dataclass
class _Mention:
    form: str
    type: EntityType
    chapter: int
    role: str
    # C-1/D-4: observed gender (with evidence) and surface disambiguator.
    gender: str = "unknown"
    gender_evidence: str = ""
    disambiguator: str = ""


@dataclass
class _AliasLinkObs:
    """Observation of an `alias_of` link (D-4): (target form, revelation chapters)."""

    target_form: str
    chapters: list[int] = field(default_factory=list)


@dataclass
class _RelObs:
    """Observations of a relation (pair + label): chapters and dated evidence."""

    chapters: list[int] = field(default_factory=list)
    evidence: list[tuple[int, str]] = field(default_factory=list)  # (chapter, quote)


@dataclass
class VariantVerdicts:
    """Containment merge verdicts: confirmed, rejected, without verdict.

    `undecided` = the **leftover** (D-3, A-8): pairs never settled (failed batch,
    missing verdict) -- never merged, counted in the summary.
    """

    merges: dict[str, str] = field(default_factory=dict)  # short -> long
    rejected: set[tuple[str, str]] = field(default_factory=set)
    undecided: list[tuple[str, str]] = field(default_factory=list)


class ResolvedEntities(list[ResolvedEntity]):
    """Resolved entities + variant leftover summary (D-3).

    Simple list (historical calls consume it as-is) carrying `reliquat` = variant
    pairs without verdict, never merged (A-8), and `filtered_generic` = character
    mentions discarded as generic descriptive labels (w002, point 5).
    """

    reliquat: int = 0
    filtered_generic: int = 0


def entity_id(work_id: str, canonical_form: str) -> str:
    """Stable and bounded entity ID, derived from the canonical form (no raw text).

    Derived from the **compact key**: two spellings of the same surface
    ("Lin Daiyu" / "LIN DAIYU") share the same ID -- the displayed spelling can
    evolve without an invalidation cascade (invariant 6).
    """
    digest = hashlib.sha256(_compact(canonical_form).encode("utf-8")).hexdigest()[:16]
    return f"{work_id}.e{digest}"


def _compact(form: str) -> str:
    """Spelling variant key (D-2, `languages.compact_form_key`).

    Case insignificant everywhere; apostrophes and internal spaces insignificant
    **only in a script without spaces**: "Lin Daiyu" is not equivalent to
    "LinDaiyu", "Ma Ry" is not equivalent to "Mary", but "林 黛 玉" is equivalent
    to "林黛玉". The key derives the entity IDs: its stability is that of
    invariant 6.
    """
    return compact_form_key(form)


#: Segment identifier prefix in the map input: `[w001.c0002.p00012]`.
_SEGMENT_ID_PREFIX = re.compile(r"^\[[^\[\]\n]{1,120}\]\s*")

#: Paired decorative delimiters removed from an **entity form** (w002): work
#: titles (`《X》`) and quotations (`“X”`, `「X」`...) do not change the identity of
#: the surface. `《X》` and `X` are the same entity; the removal is deterministic
#: and only happens if both bounds are present.
_DECORATIVE_WRAPPERS: tuple[tuple[str, str], ...] = (
    ("《", "》"),
    ("〈", "〉"),
    ("「", "」"),
    ("『", "』"),
    ("“", "”"),
    ("‘", "’"),
)

#: Symmetric ASCII quotes removed when they surround the whole form.
_SYMMETRIC_WRAPPERS: tuple[str, ...] = ('"', "'")

#: Quantified prefix of a generic descriptive label (`一名阔少`, `两名阔少`,
#: `几个修士`...): a quantifier or demonstrative followed by a classifier.
_GENERIC_QUANTIFIER_RE = re.compile(
    r"^(?:[一二两俩三四五六七八九十几数十百千万半]|这|那|哪|每|各|某|几|数)\s*"
    r"(?:名|位|个|群|伙|帮|批|拨|干|员|众)"
)

#: Suffixes of common person nouns (`体操男`, `中年修真者`...): a label ending with
#: one of them and whose prefix is a generic descriptor is removed from the
#: characters (milestone w002, point 5).
_GENERIC_PERSON_SUFFIXES: tuple[str, ...] = (
    "修真者",
    "修炼者",
    "修行者",
    "武者",
    "修士",
    "强者",
    "高手",
    "少年",
    "少女",
    "老者",
    "老人",
    "汉子",
    "妇人",
    "女子",
    "男子",
    "青年",
    "阔少",
    "男",
    "女",
    "者",
)

#: Descriptors that, attached to a generic suffix, form a label (age,
#: appearance, role) -- never a proper name.
_GENERIC_DESCRIPTIVE_PREFIXES: frozenset[str] = frozenset(
    {
        "中年",
        "老年",
        "少年",
        "青年",
        "年轻",
        "年迈",
        "高大",
        "瘦小",
        "矮小",
        "魁梧",
        "肥胖",
        "陌生",
        "神秘",
        "黑衣",
        "白衣",
        "青衣",
        "灰衣",
        "红衣",
        "锦衣",
        "光头",
        "独眼",
        "独臂",
        "瘸腿",
        "英俊",
        "丑陋",
        "美丽",
        "漂亮",
        "体操",
        "练武",
        "习武",
        "修仙",
        "富家",
        "贫穷",
        "贵族",
        "平民",
        "强",
        "弱",
    }
)

#: Standalone generic labels (without prefix) removed from the characters.
_GENERIC_STANDALONE: frozenset[str] = frozenset(
    {
        "阔少",
        "少年",
        "少女",
        "老者",
        "老人",
        "汉子",
        "妇人",
        "女子",
        "男子",
        "青年",
        "修士",
        "武者",
    }
)


def strip_segment_id_prefix(form: str) -> str:
    """Remove the segment identifier prefix from an extracted form.

    The map input prefixes each segment with its identifier (so that the model
    can designate a risky segment); the model may return this prefix in an entity
    form. However, the form must be an **exact substring of the source text**:
    kept as-is, it would never be found by the Aho-Corasick index and the entity
    would disappear from the context.

    The removal is deterministic and bounded: a single prefix at the head, `[`
    ... `]` without bracket or newline inside.
    """
    return _SEGMENT_ID_PREFIX.sub("", form).strip()


def normalize_entity_form(form: str) -> str:
    """Normalized entity form: segment prefix and decorative delimiters.

    w002 (point 1): `《X》` and `X` are the **same** surface. The paired decorative
    bounds (work titles, quotations) are removed as long as some remain, then the
    symmetric ASCII quotes. The removal is only applied if both bounds are
    present (never a truncated form), and the resulting form remains a substring
    of the source text (invariant 3).
    """
    text = strip_segment_id_prefix(form)
    changed = True
    while changed and len(text) >= 2:
        changed = False
        for opener, closer in _DECORATIVE_WRAPPERS:
            if text.startswith(opener) and text.endswith(closer):
                text = text[len(opener) : -len(closer)].strip()
                changed = True
    while len(text) >= 2 and text[0] == text[-1] and text[0] in _SYMMETRIC_WRAPPERS:
        text = text[1:-1].strip()
    return text


def is_generic_descriptive_label(form: str, entity_type: EntityType) -> bool:
    """True if `form` is a generic descriptive label, never a character.

    w002 (point 5): over-extraction produces **descriptions** (`一名阔少`,
    `两名阔少`, `体操男`, `中年修真者`) that are not proper names. The filter is
    deterministic and bounded to characters: quantifier + classifier, common noun
    suffix preceded by a known descriptor, or standalone label (`阔少`). No
    plausible proper name is filtered (the rule only applies to characters and
    requires a structural marker).
    """
    if entity_type != EntityType.CHARACTER:
        return False
    text = normalize_entity_form(form)
    if not text:
        return False
    if _GENERIC_QUANTIFIER_RE.match(text):
        return True
    if text in _GENERIC_STANDALONE:
        return True
    for suffix in _GENERIC_PERSON_SUFFIXES:
        if not text.endswith(suffix) or len(text) <= len(suffix):
            continue
        if text[: -len(suffix)] in _GENERIC_DESCRIPTIVE_PREFIXES:
            return True
    return False


def _canonical_of(canonical_by_key: dict[str, str], form: str) -> str | None:
    """Canonical form of an extracted form (ID prefix and bounds removed).

    The map input prefixes each segment with its identifier; the model may return
    this prefix in an entity, fact, relation or address form. Without removal, the
    form would no longer be a substring of the source text and the Aho-Corasick
    index would never find it. The decorative bounds (`《X》`) are removed by the
    same normalization as the grouping (w002): a fact about `《X》` joins the
    entity `X`.
    """
    return canonical_by_key.get(_compact(normalize_entity_form(form)))


def _canonical_index(entities: list[ResolvedEntity]) -> dict[str, str]:
    """Compact variant -> canonical form; split homonyms -> majority (D-4).

    The two partitions of a split cover the same surfaces; a bare form (fact,
    relation, marker) joins the majority subgroup, like the bare mentions --
    deterministic (decreasing frequency, then canonical form).
    """
    index: dict[str, str] = {}
    for ent in sorted(entities, key=lambda e: (-e.frequency, e.canonical_form)):
        for form in ent.aliases:
            index.setdefault(_compact(form), ent.canonical_form)
    return index


def _collect_mentions(
    extractions: dict[int, ChapterExtraction],
    *,
    stats: dict[str, int] | None = None,
) -> list[_Mention]:
    mentions: list[_Mention] = []
    for chapter_index in sorted(extractions):
        for ent in extractions[chapter_index].entities:
            form = normalize_entity_form(ent.form)
            if not form:
                continue
            if is_generic_descriptive_label(form, ent.type):
                if stats is not None:
                    stats["generic_labels"] = stats.get("generic_labels", 0) + 1
                continue
            mentions.append(
                _Mention(
                    form=form,
                    type=ent.type,
                    chapter=chapter_index,
                    role=ent.role,
                    gender=ent.gender,
                    gender_evidence=ent.gender_evidence,
                    disambiguator=ent.disambiguator.strip(),
                )
            )
    return mentions


def group_by_form(mentions: list[_Mention]) -> dict[str, list[_Mention]]:
    """Grouping by spelling variant (compact key)."""
    groups: dict[str, list[_Mention]] = {}
    for m in mentions:
        groups.setdefault(_compact(m.form), []).append(m)
    return groups


def mention_groups(extractions: dict[int, ChapterExtraction]) -> dict[str, list[_Mention]]:
    """Grouping of the extracted mentions by variant (pure, without LLM).

    Same construction as the reduction: the variant cap measured here
    (`variant_pairs_dropped`) is exactly the one applied by
    `_validate_variants` (A-8, D-Q9).
    """
    return group_by_form(_collect_mentions(extractions))


def variant_candidates(
    groups: dict[str, list[_Mention]], *, min_len: int = _MIN_VARIANT_LEN
) -> list[tuple[str, str]]:
    """Pairs (short, long) in strict containment -- merge candidates.

    Uniqueness of the pair, deterministic sort by decreasing frequency then forms.
    Length threshold per script (D-3, `TermRules.variant_min_len`): too short
    forms are excluded (noise in all languages). Word boundaries (D-2): a form is
    a candidate only if it appears as a **whole word** in the long one ("Han" is
    a subset of "Hannah" is not even a candidate -- "Daiyu" is a subset of
    "Lin Daiyu" remains one); scripts without spaces keep raw containment.
    """
    keys = sorted(groups)
    pairs: set[tuple[str, str]] = set()
    for short in keys:
        if len(short) < min_len:
            continue
        for long in keys:
            if short == long or short not in long:
                continue
            # D-2: word boundaries for the forms of a spaced script ("Han" is a
            # subset of "Hannah" is not a candidate); raw substring for the
            # scripts without spaces ("黛玉" is a subset of "林黛玉").
            if alias_match_word_bounded(short) and not alias_form_word_bounded_anywhere(
                long, short
            ):
                continue
            pairs.add((short, long))

    def rank(pair: tuple[str, str]) -> tuple[int, str, str]:
        short, long = pair
        freq = min(len(groups[short]), len(groups[long]))
        return (-freq, short, long)

    return sorted(pairs, key=rank)


def variant_batch_plan(
    candidates: list[tuple[str, str]], *, batch_size: int = _VARIANT_BATCH_SIZE
) -> list[list[tuple[str, str]]]:
    """Deterministic partition of the candidates into validation batches (D-3).

    **Total** coverage: no pair is discarded by the batch plan (the leftover can
    only come from a batch without verdict, never from a cap).
    """
    return [candidates[i : i + batch_size] for i in range(0, len(candidates), batch_size)]


def unfound_forms(work: Work, extractions: dict[int, ChapterExtraction]) -> list[str]:
    """Extracted entity forms not found in the text of their chapter (A-8).

    The extraction prompt requires exact substrings of the text; a hallucinated
    form is never found by the alias index: the entity exists in the bible but
    remains invisible to the context and the QA. The segment ID prefix is removed
    (same cleanup as `_collect_mentions`). Returns the distinct forms, sorted
    (deterministic).
    """
    text_by_chapter = {
        chapter.index: "\n".join(seg.source_text for seg in chapter.segments)
        for chapter in work.chapters
    }
    unfound: set[str] = set()
    for chapter_index, extraction in extractions.items():
        text = text_by_chapter.get(chapter_index, "")
        for ent in extraction.entities:
            form = normalize_entity_form(ent.form)
            if form and form not in text:
                unfound.add(form)
    return sorted(unfound)


def is_ambiguous(group: list[_Mention]) -> bool:
    """Ambiguity: same form, but conflicting types between chapters."""
    return len({m.type for m in group}) > 1


def merge_groups(
    groups: dict[str, list[_Mention]],
    merge_map: dict[str, str],
    rejected: set[tuple[str, str]] | None = None,
) -> dict[str, list[_Mention]]:
    """Apply the validated merges (union by longest canonical form).

    A pair **rejected** by the LLM can never end up in the same group, even
    transitively: if `Han` is a subset of `Hannah` is rejected, accepting
    `(Han, Ha)` and `(Ha, Hannah)` does not merge `Han` with `Hannah` -- the
    union that would cross the rejected pair is ignored (deterministic order:
    sort of the accepted pairs).
    """
    rejected = rejected or set()
    root: dict[str, str] = {k: k for k in groups}
    members: dict[str, set[str]] = {k: {k} for k in groups}

    def _find(key: str) -> str:
        target = root.get(key, key)
        while target in root and root[target] != target:
            target = root[target]
        return target

    def _crosses_rejection(r1: str, r2: str) -> bool:
        for x in members.get(r1, {r1}):
            for y in members.get(r2, {r2}):
                if (x, y) in rejected or (y, x) in rejected:
                    return True
        return False

    for short, long in sorted(merge_map.items()):
        rs, rl = _find(short), _find(long)
        if rs == rl or rs not in root or rl not in root:
            continue
        if _crosses_rejection(rs, rl):
            continue
        root[rs] = rl
        members[rl] = members.get(rl, {rl}) | members.pop(rs, {rs})

    merged: dict[str, list[_Mention]] = {}
    for key, group in groups.items():
        merged.setdefault(_find(key), []).extend(group)
    return merged


def _canonical_surface(group: list[_Mention]) -> str:
    """Canonical surface of the group: the most complete (full name), then the most
    frequent -- deterministic, independent of the ingestion order.

    E.g. merge `黛玉`/`林黛玉`: the long form (`林黛玉`) is canonical, the short
    form becomes an alias -- the nomenclature romanizes the full name.
    """
    counts: dict[str, int] = {}
    for m in group:
        counts[m.form] = counts.get(m.form, 0) + 1
    return sorted(counts.items(), key=lambda kv: (-len(_compact(kv[0])), -kv[1], kv[0]))[0][0]


async def resolve_variants(
    gateway: LlmGateway,
    session: AsyncSession,
    work: Work,
    groups: dict[str, list[_Mention]],
    extractions: dict[int, ChapterExtraction],
    *,
    prompt_version: str,
    model: str,
    model_plain: str | None = None,
    progress: ReduceProgressFn | None = None,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
    concurrency: int = DEFAULT_PHASE_CONCURRENCY,
    excerpt_cache: dict[tuple[str, int], list[str]] | None = None,
) -> VariantVerdicts:
    """LLM-validated containment merge (role `analyst`), **in batches** (D-3).

    All candidates are covered by the batch plan -- no silent cap; the leftover
    (pairs without verdict) is counted, never merged. Each batch carries, per
    pair, 2-3 excerpts (`segment_id` + short text) and the relations/facts
    already extracted for these forms. Returns the verdicts:
    `{short form: long form}` for each confirmed merge (the **first** confirmed
    candidate wins -- deterministic frequency order) and the explicitly rejected
    pairs (which block any transitive merge in `merge_groups`). Each batch is a
    single and idempotent decision (`(work, batch, prompt_version, model)`) --
    never an automatic merge (`Han` is a subset of `Hannah` is not a variant).

    `model_plain`: spec of the role **without reasoning trace** -- the fallback
    for a truncation (the trace can loop: w009, 21/10). It is a *different call*,
    so it carries its own idempotency key (invariant 6).
    """
    verdicts = VariantVerdicts()
    min_len = get_profile(work.source_language).term_rules.variant_min_len
    candidates = variant_candidates(groups, min_len=min_len)
    batches = variant_batch_plan(candidates)
    await _reduce_report(progress, 0, len(batches), "validation des variantes")
    done = 0

    async def _one(batch: list[tuple[str, str]]) -> list[tuple[str, str, bool | None]]:
        nonlocal done
        digest = hashlib.sha256(
            "\n".join(f"{short}->{long}" for short, long in batch).encode("utf-8")
        ).hexdigest()[:16]
        messages = _alias_messages(work, extractions, groups, batch, excerpt_cache=excerpt_cache)
        key = idempotency_key("reduce-alias-batch", work.id, digest, prompt_version, model)
        replays = (
            [
                CallPlan(
                    role="analyst",
                    messages=messages,
                    key=idempotency_key(
                        "reduce-alias-batch", work.id, digest, prompt_version, model_plain
                    ),
                    thinking=False,
                )
            ]
            if model_plain and model_plain != model
            else []
        )
        async with unit_session(session_factory, session) as s:
            result, _call = await gateway.complete_resilient(
                session=s,
                plan=CallPlan(role="analyst", messages=messages, key=key),
                schema=AliasBatchResolution,
                prompt_version=prompt_version,
                replays=replays,
            )
            # Along the way: the validation (and its cache) survives a stop.
            await s.commit()
        done += 1
        await _reduce_report(progress, done, len(batches), f"lot de {len(batch)} paire(s)")
        answered: dict[tuple[str, str], bool] = {}
        for verdict in result.verdicts:
            pair = (verdict.short, verdict.long)
            answered.setdefault(pair, verdict.same_entity)
            answered.setdefault((pair[1], pair[0]), verdict.same_entity)
        return [(short, long, answered.get((short, long))) for short, long in batch]

    # Independent batches (key per batch): parallel validation, verdicts collected
    # in frequency order -- the **first** confirmed candidate wins, never the
    # first one returned by the network.
    resolved_batches = await fan_out(
        batches, _one, limit=unit_limit(session_factory, concurrency)
    )
    for batch in resolved_batches:
        for short, long, same_entity in batch:
            if same_entity is None:
                verdicts.undecided.append((short, long))
            elif same_entity:
                if short not in verdicts.merges:
                    verdicts.merges[short] = long
            else:
                verdicts.rejected.add((short, long))
    # Pairs never planned (leftovers of a resurrected cap, omitted batch): without
    # verdict, never merged -- counted in the leftover (D-3, A-8).
    scheduled = {pair for batch in batches for pair in batch}
    verdicts.undecided.extend(pair for pair in candidates if pair not in scheduled)
    return verdicts


def _form_excerpts(
    work: Work,
    form: str,
    limit: int = _FORM_EXCERPT_LIMIT,
    cache: dict[tuple[str, int], list[str]] | None = None,
) -> list[str]:
    """`[segment_id] ...text...` excerpts containing the form (D-3, deterministic).

    2-3 short excerpts around the first occurrence of each segment, in segment
    order: the LLM decides on dated context, not on bare surfaces. `cache` (key
    `(form, limit)`) avoids re-scanning the whole corpus at each call: the same
    surface is requested per pair, per batch and per phase (read-only -- the
    result is never mutated by the callers).
    """
    if not form:
        return []
    cache_key = (form, limit)
    if cache is not None and cache_key in cache:
        return cache[cache_key]
    excerpts: list[str] = []
    for chapter in work.chapters:
        for seg in chapter.segments:
            index = seg.source_text.find(form)
            if index < 0:
                continue
            start = max(0, index - _EXCERPT_RADIUS)
            end = min(len(seg.source_text), index + len(form) + _EXCERPT_RADIUS)
            fragment = seg.source_text[start:end].replace("\n", " ").strip()
            excerpts.append(f"[{seg.id}] …{fragment}…")
            if len(excerpts) >= limit:
                break
        if len(excerpts) >= limit:
            break
    if cache is not None:
        cache[cache_key] = excerpts
    return excerpts


def _form_extracted_context(
    extractions: dict[int, ChapterExtraction], surfaces: set[str], limit: int = 6
) -> list[str]:
    """Relations/facts already extracted mentioning the forms (D-3, bounded)."""
    lines: list[str] = []
    for chapter_index in sorted(extractions):
        extraction = extractions[chapter_index]
        for rel in extraction.relations:
            if rel.subject in surfaces or rel.object in surfaces:
                lines.append(
                    f"relation ch.{chapter_index} : {rel.subject} — {rel.relation} → "
                    f"{rel.object} ({rel.evidence})"
                )
        for fact in extraction.facts:
            if fact.entity in surfaces:
                suffix = ""
                if fact.statut:
                    suffix += f" [statut : {fact.statut}]"
                if fact.camp:
                    suffix += f" [camp : {fact.camp}]"
                lines.append(f"fait ch.{chapter_index} : {fact.fact}{suffix}")
        if len(lines) >= limit:
            break
    return lines[:limit]


def _alias_messages(
    work: Work,
    extractions: dict[int, ChapterExtraction],
    groups: dict[str, list[_Mention]],
    batch: list[tuple[str, str]],
    *,
    excerpt_cache: dict[tuple[str, int], list[str]] | None = None,
) -> list[dict[str, str]]:
    """Validation messages of a batch of pairs (D-3).

    Per pair: description of the two groups, 2-3 dated source excerpts
    (`segment_id`) and the relations/facts already extracted for these forms.
    """

    def describe(key: str) -> str:
        group = groups[key]
        types = sorted({m.type.value for m in group})
        chapters = sorted({m.chapter for m in group})
        surfaces = sorted({m.form for m in group})
        return (
            f"formes {surfaces}, types {types}, "
            f"{len(chapters)} chapitre(s) {chapters[:12]}"
        )

    def side_context(key: str) -> str:
        surfaces = sorted({m.form for m in groups[key]})
        excerpts: list[str] = []
        for surface in surfaces[:2]:
            excerpts.extend(_form_excerpts(work, surface, cache=excerpt_cache))
        rendered = " | ".join(excerpts) if excerpts else "(aucun)"
        lines = [f"extraits : {rendered}"]
        extracted = _form_extracted_context(extractions, set(surfaces))
        if extracted:
            lines.append("contexte extrait : " + " ; ".join(extracted))
        return "\n".join(lines)

    pairs_text = "\n\n".join(
        f"Paire {index + 1} —\n"
        f"Forme courte : {describe(short)}\n{side_context(short)}\n"
        f"Forme longue : {describe(long)}\n{side_context(long)}\n"
        f"→ même entité ?"
        for index, (short, long) in enumerate(batch)
    )
    verdicts_text = "\n".join(
        f'- short: "{short}", long: "{long}", same_entity: true|false'
        for short, long in batch
    )
    return [
        {
            "role": "system",
            "content": (
                "Tu résous des variantes de noms d'entités dans une œuvre narrative, "
                "quelle que soit la langue. Deux formes extraites peuvent désigner la "
                "même entité (surnom, forme abrégée, variante) ou deux entités "
                "distinctes (homonymes). Pour chaque paire, décide si les deux formes "
                "désignent la même entité, en t'appuyant sur les extraits et le "
                "contexte fournis. Réponds avec un verdict pour **chaque** paire, "
                "identifiée par ses formes exactes (short/long) :"
                f"\n{verdicts_text}"
            ),
        },
        {
            "role": "user",
            "content": pairs_text,
        },
    ]


async def resolve_entities(
    gateway: LlmGateway,
    session: AsyncSession,
    work: Work,
    extractions: dict[int, ChapterExtraction],
    *,
    prompt_version: str,
    model: str,
    model_plain: str | None = None,
    progress: ReduceProgressFn | None = None,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
    concurrency: int = DEFAULT_PHASE_CONCURRENCY,
) -> ResolvedEntities:
    stats: dict[str, int] = {}
    mentions = _collect_mentions(extractions, stats=stats)
    groups = group_by_form(mentions)
    # A single excerpt cache for the whole reduction: each surface is scanned
    # once in the corpus, shared between variants, splits and types.
    excerpt_cache: dict[tuple[str, int], list[str]] = {}
    verdicts = await resolve_variants(
        gateway,
        session,
        work,
        groups,
        extractions,
        prompt_version=prompt_version,
        model=model,
        model_plain=model_plain,
        progress=progress,
        session_factory=session_factory,
        concurrency=concurrency,
        excerpt_cache=excerpt_cache,
    )
    groups = merge_groups(groups, verdicts.merges, verdicts.rejected)
    groups = await _split_homonyms(
        gateway,
        session,
        work,
        extractions,
        groups,
        prompt_version=prompt_version,
        model=model,
        model_plain=model_plain,
        progress=progress,
        session_factory=session_factory,
        concurrency=concurrency,
        excerpt_cache=excerpt_cache,
    )
    ambiguous_groups = [
        (_key, group) for _key, group in groups.items() if len({m.type for m in group}) > 1
    ]
    await _reduce_report(progress, 0, len(ambiguous_groups), "validation des types")
    type_done = 0

    async def _one(item: tuple[str, list[_Mention]]) -> tuple[str, bool, EntityType]:
        nonlocal type_done
        _key, group = item
        # Type conflict in a compact group: the spelling merge is validated by
        # rule ONLY without conflict; otherwise the LLM settles (same entity? and
        # which of the types) -- never a silent overwrite (invariant 2).
        canonical = _canonical_surface(group)
        async with unit_session(session_factory, session) as s:
            same_entity, etype = await _validate_type(
                gateway,
                s,
                work,
                extractions,
                canonical,
                group,
                prompt_version,
                model,
                model_plain,
                excerpt_cache=excerpt_cache,
            )
            await s.commit()
        type_done += 1
        await _reduce_report(progress, type_done, len(ambiguous_groups), f"type : {canonical}")
        return _key, same_entity, etype

    # Independent groups: parallel validations, then resolution in group order
    # (never in arrival order).
    verdicts_by_key = {
        key: (same_entity, etype)
        for key, same_entity, etype in await fan_out(
            ambiguous_groups, _one, limit=unit_limit(session_factory, concurrency)
        )
    }
    resolved: list[ResolvedEntity] = []
    for _key, group in groups.items():
        # A compound key (`\0` separator, D-4) marks a homonym split partition:
        # the disambiguator must distinguish the identities.
        split = "\0" in _key
        types = {m.type for m in group}
        if len(types) == 1:
            resolved.append(_resolved_from_group(group, next(iter(types)), split=split))
            continue
        same_entity, etype = verdicts_by_key[_key]
        if same_entity:
            resolved.append(_resolved_from_group(group, etype, split=split))
        else:
            for t in sorted(types, key=lambda t: t.value):
                resolved.append(
                    _resolved_from_group([m for m in group if m.type == t], t, split=split)
                )
    resolved = deduplicate_resolved(resolved)
    _apply_alias_links(resolved, extractions)
    # Decreasing frequency order (stability: then canonical form).
    resolved.sort(key=lambda e: (-e.frequency, e.canonical_form))
    outcome = ResolvedEntities(resolved)
    outcome.reliquat = len(verdicts.undecided)
    outcome.filtered_generic = stats.get("generic_labels", 0)
    return outcome


def _resolved_from_group(
    group: list[_Mention], etype: EntityType, *, split: bool = False
) -> ResolvedEntity:
    chapters = sorted({m.chapter for m in group})
    aliases: dict[str, list[int]] = {}
    for m in group:
        aliases.setdefault(m.form, [])
        if m.chapter not in aliases[m.form]:
            aliases[m.form].append(m.chapter)
    for form in aliases:
        aliases[form].sort()
    gender, gender_from = reduce_gender(
        [(m.chapter, m.gender, 2 if m.gender_evidence else 1) for m in group]
    )
    role = _reduce_role(group)
    disambiguators = [m.disambiguator for m in group if m.disambiguator]
    disambiguator: str | None = None
    if disambiguators:
        distinct = sorted(set(disambiguators))
        disambiguator = max(distinct, key=lambda d: (disambiguators.count(d), d))
    canonical = _canonical_surface(group)
    # D-4: the partitions of a homonym split share the same surface -- the
    # disambiguator enters the canonical form (and therefore the derivation of
    # `entity_id`) so that the two entities remain **distinct** at persistence,
    # each with its aliases and its facts to date.
    if split and disambiguator:
        canonical = f"{canonical} {disambiguator}"
    return ResolvedEntity(
        canonical_form=canonical,
        type=etype,
        first_chapter=chapters[0],
        revealed_at_chapter=chapters[0],
        frequency=len(chapters),
        chapters=chapters,
        aliases=aliases,
        gender=gender,
        gender_from_chapter=gender_from,
        role=role,
        disambiguator=disambiguator,
    )


_ROLE_RANK = {"protagonist": 3, "antagonist": 2, "secondary": 1, "mention": 0}


def deduplicate_resolved(entities: list[ResolvedEntity]) -> list[ResolvedEntity]:
    """Deduplicate the resolved entities and merge their aliases (w002, point 2).

    Two entities of **same compact key and same type** are the same entity: they
    merge (aliases, chapters, frequency, gender, role) instead of deriving the
    same `entity_id` and overwriting each other at persistence. Entities of the
    same surface but of **distinct types** remain separate: the canonical form is
    never annotated with an internal marker, because it is rendered in the
    translation prompt and the export. The merging of homonyms of the same type
    is refused upstream by the split (`disambiguator` poured into the canonical
    form): two really distinct identities keep different canonical forms.

    The merge is deterministic (order `-frequency, form, type`): the survivor
    does not depend on the ingestion order.
    """
    ordered = sorted(
        entities, key=lambda e: (-e.frequency, e.canonical_form, e.type.value)
    )
    merged: dict[tuple[str, EntityType], ResolvedEntity] = {}
    out: list[ResolvedEntity] = []
    for ent in ordered:
        key = (_compact(ent.canonical_form), ent.type)
        survivor = merged.get(key)
        if survivor is None:
            merged[key] = ent
            out.append(ent)
            continue
        for form, chapters in ent.aliases.items():
            target = survivor.aliases.setdefault(form, [])
            for chapter in chapters:
                if chapter not in target:
                    target.append(chapter)
            target.sort()
        for chapter in ent.chapters:
            if chapter not in survivor.chapters:
                survivor.chapters.append(chapter)
        survivor.chapters.sort()
        survivor.frequency = len(survivor.chapters)
        survivor.first_chapter = min(survivor.first_chapter, ent.first_chapter)
        survivor.revealed_at_chapter = min(
            survivor.revealed_at_chapter, ent.revealed_at_chapter
        )
        if survivor.gender is None:
            survivor.gender = ent.gender
            survivor.gender_from_chapter = ent.gender_from_chapter
        if survivor.role is None:
            survivor.role = ent.role
        if survivor.disambiguator is None:
            survivor.disambiguator = ent.disambiguator
    return out


def _reduce_role(group: list[_Mention]) -> str | None:
    """Reduced narrative role (D-8): simple majority, tie -> highest rank.

    Prioritization heuristic of the bible core ("priority `role == protagonist`")
    -- never a terminology decision.
    """
    counts: dict[str, int] = {}
    for mention in group:
        counts[mention.role] = counts.get(mention.role, 0) + 1
    if not counts:
        return None
    return max(counts, key=lambda role: (counts[role], _ROLE_RANK.get(role, -1)))


async def _split_homonyms(
    gateway: LlmGateway,
    session: AsyncSession,
    work: Work,
    extractions: dict[int, ChapterExtraction],
    groups: dict[str, list[_Mention]],
    *,
    prompt_version: str,
    model: str,
    model_plain: str | None = None,
    progress: ReduceProgressFn | None = None,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
    concurrency: int = DEFAULT_PHASE_CONCURRENCY,
    excerpt_cache: dict[tuple[str, int], list[str]] | None = None,
) -> dict[str, list[_Mention]]:
    """Homonym separation (D-4): same form, divergent disambiguators.

    A compact group carrying several non-empty disambiguators is a homonymy
    candidate ("Han the beggar" != "Han the emperor"): the LLM validates the
    **separation** (`EntitySplit`, with excerpts and context) -- never an
    automatic split, never a silent merge (invariant 2). If `split`, the group is
    partitioned by disambiguator; the bare mentions (without discriminant) join
    the majority subgroup (deterministic).
    """
    candidates: list[tuple[str, list[str]]] = []
    for key, group in groups.items():
        distinct = sorted({m.disambiguator for m in group if m.disambiguator})
        if len(distinct) > 1:
            candidates.append((key, distinct))
    if not candidates:
        return groups
    await _reduce_report(progress, 0, len(candidates), "validation des homonymes")
    done = 0

    async def _one(item: tuple[str, list[str]]) -> tuple[str, bool]:
        nonlocal done
        key, distinct = item
        async with unit_session(session_factory, session) as s:
            split = await _validate_split(
                gateway,
                s,
                work,
                extractions,
                groups[key],
                distinct,
                prompt_version,
                model,
                model_plain,
                excerpt_cache=excerpt_cache,
            )
            await s.commit()
        done += 1
        await _reduce_report(progress, done, len(candidates), f"homonymes : {groups[key][0].form}")
        return key, split

    split_by_key = dict(
        await fan_out(candidates, _one, limit=unit_limit(session_factory, concurrency))
    )
    out = dict(groups)
    for key, distinct in candidates:
        if not split_by_key.get(key):
            continue
        group = out.pop(key)
        counts = {d: sum(1 for m in group if m.disambiguator == d) for d in distinct}
        home = max(sorted(counts), key=lambda d: (counts[d], d))
        for m in group:
            bucket = m.disambiguator if m.disambiguator in counts else home
            out.setdefault(f"{key}\u0000{bucket}", []).append(m)
    return out


async def _validate_split(
    gateway: LlmGateway,
    session: AsyncSession,
    work: Work,
    extractions: dict[int, ChapterExtraction],
    group: list[_Mention],
    disambiguators: list[str],
    prompt_version: str,
    model: str,
    model_plain: str | None = None,
    excerpt_cache: dict[tuple[str, int], list[str]] | None = None,
) -> bool:
    """LLM validation of a homonym split (D-4): `split` = two entities."""
    surfaces = sorted({m.form for m in group})
    excerpts: list[str] = []
    for surface in surfaces[:2]:
        excerpts.extend(_form_excerpts(work, surface, cache=excerpt_cache))
    context = _form_extracted_context(extractions, set(surfaces))
    content = (
        f"Form: {surfaces}. Observed disambiguators: {disambiguators}.\n"
        f"Extraits : {' | '.join(excerpts) if excerpts else '(aucun)'}\n"
        f"Contexte extrait : {' ; '.join(context) if context else '(aucun)'}\n"
        "Ces désambiguïsants désignent-ils deux entités distinctes (homonymes) ? "
        "Réponds split=true pour deux entités distinctes, split=false pour une seule."
    )
    messages = [
        {
            "role": "system",
            "content": (
                "Tu résous une ambiguïté d'entité dans une œuvre narrative : une même "
                "surface forme avec plusieurs désambiguïsants (« le mendiant » / "
                "« l'empereur ») peut désigner un homonyme (deux entités) ou une seule "
                "entité décrite de deux façons."
            ),
        },
        {"role": "user", "content": content},
    ]
    key = idempotency_key(
        "reduce-split", work.id, _compact(surfaces[0]), prompt_version, model
    )
    replays = (
        [
            CallPlan(
                role="analyst",
                messages=messages,
                key=idempotency_key(
                    "reduce-split", work.id, _compact(surfaces[0]), prompt_version, model_plain
                ),
                thinking=False,
            )
        ]
        if model_plain and model_plain != model
        else []
    )
    decision, _call = await gateway.complete_resilient(
        session=session,
        plan=CallPlan(role="analyst", messages=messages, key=key),
        schema=EntitySplit,
        prompt_version=prompt_version,
        replays=replays,
    )
    return decision.split


def _apply_alias_links(
    resolved: list[ResolvedEntity], extractions: dict[int, ChapterExtraction]
) -> None:
    """Dated alias links (D-4): `alias_of` = identity revelation, dated.

    An extraction "this form is an alias of form X" (chapter c) creates a **dated**
    link between the two resolved entities: the date of the link is the revelation
    chapter `c` (never the first occurrence of the surface). The link is not a
    merge: the two entities remain distinct (each keeps its aliases and its facts
    to date) -- the consumer of the link (dated rendering) decides to present them
    as one identity from `c` on. A link whose two forms end up on the **same**
    entity is ignored (already merged); an unresolved form is ignored
    (invariant 3).
    """
    canonical_by_key = _canonical_index(resolved)
    by_canonical = {ent.canonical_form: ent for ent in resolved}
    links: dict[str, _AliasLinkObs] = {}
    for chapter_index in sorted(extractions):
        for ent in extractions[chapter_index].entities:
            if not ent.alias_of:
                continue
            source = canonical_by_key.get(_compact(strip_segment_id_prefix(ent.form)))
            target = canonical_by_key.get(_compact(strip_segment_id_prefix(ent.alias_of)))
            if source is None or target is None or source == target:
                continue
            obs = links.setdefault(source, _AliasLinkObs(target_form=target))
            if chapter_index not in obs.chapters:
                obs.chapters.append(chapter_index)
    for source, obs in links.items():
        entity = by_canonical.get(source)
        if entity is None:
            continue
        entity.alias_of_form = obs.target_form
        entity.alias_of_chapter = min(obs.chapters)


async def _validate_type(
    gateway: LlmGateway,
    session: AsyncSession,
    work: Work,
    extractions: dict[int, ChapterExtraction],
    source: str,
    group: list[_Mention],
    prompt_version: str,
    model: str,
    model_plain: str | None = None,
    excerpt_cache: dict[tuple[str, int], list[str]] | None = None,
) -> tuple[bool, EntityType]:
    """Type conflict on a compact group: same entity? and which of the types?

    Returns `(same_entity, type)`; if `same_entity` is false, the group is split
    by type upstream (each subgroup keeps its observed type). D-3: the message
    carries the excerpts (`segment_id` + short text) and the relations/facts
    already extracted for these forms. `model_plain`: fallback without reasoning
    trace (truncation, invariant 6).
    """
    types = sorted({m.type.value for m in group})
    surfaces = sorted({m.form for m in group})
    excerpts: list[str] = []
    for surface in surfaces[:2]:
        excerpts.extend(_form_excerpts(work, surface, cache=excerpt_cache))
    context = _form_extracted_context(extractions, set(surfaces))
    messages = [
        {
            "role": "system",
            "content": (
                "Tu résous une entité ambiguë d'une œuvre narrative. Une même surface "
                "(variantes orthographiques) apparaît avec plusieurs types. Décide "
                "d'abord s'il s'agit de la même entité ; si oui, choisis le type le "
                "plus probable."
            ),
        },
        {
            "role": "user",
            "content": (
                f"Formes : {surfaces}. Types observés : {types}.\n"
                f"Extraits : {' | '.join(excerpts) if excerpts else '(aucun)'}\n"
                f"Contexte extrait : {' ; '.join(context) if context else '(aucun)'}"
            ),
        },
    ]
    key = idempotency_key("reduce-type", work.id, _compact(source), prompt_version, model)
    replays = (
        [
            CallPlan(
                role="analyst",
                messages=messages,
                key=idempotency_key(
                    "reduce-type", work.id, _compact(source), prompt_version, model_plain
                ),
                thinking=False,
            )
        ]
        if model_plain and model_plain != model
        else []
    )
    decision, _call = await gateway.complete_resilient(
        session=session,
        plan=CallPlan(role="analyst", messages=messages, key=key),
        schema=TypeResolution,
        prompt_version=prompt_version,
        replays=replays,
    )
    return decision.same_entity, decision.type


async def persist_entities(
    session: AsyncSession, work: Work, entities: list[ResolvedEntity]
) -> None:
    """Persist the entities and all their aliases (idempotent, rebuilt).

    Each surface of the group becomes an `aliases` row (the Aho-Corasick index
    then matches the variants). The aliases are re-derived at each execution; the
    **facts** are append-only (`persist_facts`) and the terminology decisions
    (append-only) are preserved.

    The entities absent from the derivative are **pruned** (with their aliases,
    facts, decisions, address rules, relations and segment occurrences): without
    this pruning, a change of ID derivation or a modified merge decision leaves
    ghost duplicates in `load_bible`. The freeze journal (`runs`) remains
    append-only (invariant 9).

    **Series inheritance**: the entities copied from a reference work
    (`origin_work_id`) are outside the pruning scope and are never re-written --
    the re-derivation of a volume neither deletes nor mangles the inherited
    lexicon (append-only, invariant 9); at worst it stops re-deriving it, it
    remains served as-is. Their `human`/`inherited` aliases survive the rebuild of
    the `prepass` projection, like the webui editions.

    **Delta discovery (D-9)**: same regime as inheritance -- the entities
    discovered between arc batches (`auteur="delta"`) are outside the pruning
    scope and their aliases survive any rebuild: the re-derivation never destroys
    a discovery (append-only, invariant 9).
    """
    derived_ids = {entity_id(work.id, ent.canonical_form) for ent in entities}
    existing_rows = (
        (
            await session.execute(
                select(Entity.id, Entity.origin_work_id).where(Entity.work_id == work.id)
            )
        )
        .all()
    )
    inherited_ids = {eid for eid, origin in existing_rows if origin is not None}
    existing_ids = [eid for eid, _origin in existing_rows]
    delta_ids = set(
        (
            await session.execute(
                select(Alias.entity_id).where(
                    Alias.entity_id.in_(existing_ids), Alias.auteur == "delta"
                )
            )
        ).scalars()
    ) if existing_ids else set()
    stale_ids = [
        eid
        for eid in existing_ids
        if eid not in derived_ids and eid not in inherited_ids and eid not in delta_ids
    ]
    if stale_ids:
        for model in (Alias, CharacterFact, PersonMarker, TermDecision, SegmentTerm):
            await session.execute(delete(model).where(model.entity_id.in_(stale_ids)))
        await session.execute(
            delete(AddressRule).where(
                or_(
                    AddressRule.entity_a.in_(stale_ids),
                    AddressRule.entity_b.in_(stale_ids),
                )
            )
        )
        await session.execute(
            delete(EntityRelation).where(
                or_(
                    EntityRelation.subject_id.in_(stale_ids),
                    EntityRelation.object_id.in_(stale_ids),
                )
            )
        )
        await session.execute(delete(Entity).where(Entity.id.in_(stale_ids)))
    if existing_ids:
        keep_ids = [eid for eid in existing_ids if eid in derived_ids]
        if keep_ids:
            # Aliases edited from the webui (`auteur="human"`), aliases inherited
            # from a series (`auteur="inherited"`) and aliases discovered by the
            # delta (`auteur="delta"`, D-9) are kept: only the projection derived
            # by the pre-pass is rebuilt (same regime as the `human` rows of the
            # address matrix).
            await session.execute(
                delete(Alias).where(Alias.entity_id.in_(keep_ids), Alias.auteur == "prepass")
            )
        await session.flush()

    eid_list = [entity_id(work.id, ent.canonical_form) for ent in entities]
    # A human edition of the gender (C-5, marker `auteur="human"`) is a
    # **decision** (invariant 2): never re-settled by a re-derivation of the
    # pre-pass -- the human regime is kept as-is.
    human_gender_ids = set(
        (
            await session.execute(
                select(PersonMarker.entity_id).where(
                    PersonMarker.entity_id.in_(eid_list),
                    PersonMarker.kind == "gender",
                    PersonMarker.auteur == "human",
                )
            )
        ).scalars()
    )
    protected_forms = {
        (a.entity_id, a.alias_form)
        for a in (
            (
                await session.execute(
                    select(Alias).where(
                        Alias.entity_id.in_(eid_list),
                        Alias.auteur.in_(("human", "inherited", "delta")),
                    )
                )
            )
            .scalars()
            .all()
        )
    }
    for ent in entities:
        eid = entity_id(work.id, ent.canonical_form)
        alias_of_id: str | None = None
        if ent.alias_of_form is not None:
            candidate = entity_id(work.id, ent.alias_of_form)
            if candidate in derived_ids and candidate != eid:
                alias_of_id = candidate
        existing = await session.get(Entity, eid)
        if existing is None:
            session.add(
                Entity(
                    id=eid,
                    work_id=work.id,
                    type=ent.type.value,
                    canonical_form=ent.canonical_form,
                    first_chapter=ent.first_chapter,
                    revealed_at_chapter=ent.revealed_at_chapter,
                    gender=ent.gender,
                    gender_from_chapter=ent.gender_from_chapter,
                    role=ent.role,
                    disambiguator=ent.disambiguator,
                    alias_of=alias_of_id,
                    alias_of_from_chapter=ent.alias_of_chapter if alias_of_id else None,
                )
            )
        elif existing.origin_work_id is None:
            existing.type = ent.type.value
            existing.canonical_form = ent.canonical_form
            existing.first_chapter = ent.first_chapter
            existing.revealed_at_chapter = ent.revealed_at_chapter
            if eid not in human_gender_ids:
                existing.gender = ent.gender
                existing.gender_from_chapter = ent.gender_from_chapter
            existing.role = ent.role
            existing.disambiguator = ent.disambiguator
            existing.alias_of = alias_of_id
            existing.alias_of_from_chapter = ent.alias_of_chapter if alias_of_id else None
        for form, chapters in ent.aliases.items():
            if (eid, form) in protected_forms:
                continue
            session.add(
                Alias(
                    entity_id=eid,
                    alias_form=form,
                    from_chapter=min(chapters),
                    to_chapter=max(chapters),
                    frequency=len(chapters),
                )
            )
    await session.flush()


async def persist_facts(
    session: AsyncSession,
    work: Work,
    extractions: dict[int, ChapterExtraction],
    entities: list[ResolvedEntity],
) -> None:
    """Persist the character facts (append-only, versions 1..n per entity).

    The form of the fact is attached to the entity by its (canonical) variant --
    a fact carrying a nickname joins the merged entity. An **unresolved** form is
    ignored (no fabricated orphan ID, invariant 3), like the relations and the
    risks. Idempotent: an already present fact is not rewritten; a new or revised
    fact is added in `max(version) + 1` -- the version feeds the `bible_version`
    and the refs of `context_hash` (invariant 6).
    """
    canonical_by_key = _canonical_index(entities)
    eid_by_canonical = {
        ent.canonical_form: entity_id(work.id, ent.canonical_form) for ent in entities
    }
    if not eid_by_canonical:
        return
    existing = (
        (
            await session.execute(
                select(CharacterFact).where(CharacterFact.entity_id.in_(tuple(eid_by_canonical.values())))
            )
        )
        .scalars()
        .all()
    )
    seen = {(f.entity_id, f.fact) for f in existing}
    next_version: dict[str, int] = {}
    for f in existing:
        next_version[f.entity_id] = max(next_version.get(f.entity_id, 0), f.version) + 1
    for chapter_index in sorted(extractions):
        for fact in extractions[chapter_index].facts:
            canonical = _canonical_of(canonical_by_key, fact.entity)
            if canonical is None or canonical not in eid_by_canonical:
                continue
            eid = eid_by_canonical[canonical]
            if (eid, fact.fact) in seen:
                continue
            version = next_version.get(eid, 1)
            next_version[eid] = version + 1
            session.add(
                CharacterFact(
                    entity_id=eid,
                    fact=fact.fact,
                    revealed_at_chapter=chapter_index,
                    version=version,
                    statut=fact.statut or None,
                    camp=fact.camp or None,
                )
            )
            seen.add((eid, fact.fact))
    await session.flush()

async def persist_person_markers(
    session: AsyncSession,
    work: Work,
    extractions: dict[int, ChapterExtraction],
    entities: list[ResolvedEntity],
) -> int:
    """Persist the person markers (C-2, append-only, `auteur="prepass"`).

    One row per dated observation: gender (`kind="gender"`, `gender`, `evidence` =
    source proof), self-designation (`kind="self_ref"`, `register`) and honorific
    (`kind="honorific"`, `peer_entity_id` = speaker, entity = addressee). The
    forms are attached to the entities by their (canonical) variant; an
    unresolved form is ignored (invariant 3). Idempotent: an already present
    observation is not rewritten (identity = entity, nature, form, chapter); the
    versions 1..n per observation make the ref of `context_hash` (marker,
    version) unique.
    """
    canonical_by_key = _canonical_index(entities)
    eid_by_canonical = {
        ent.canonical_form: entity_id(work.id, ent.canonical_form) for ent in entities
    }
    if not eid_by_canonical:
        return 0
    observations: list[tuple[str, str, str, int, str | None, str | None, str | None, str]] = []
    # (eid, kind, form, chapter, gender, register, peer, evidence)
    for chapter_index in sorted(extractions):
        extraction = extractions[chapter_index]
        for ent in extraction.entities:
            canonical = _canonical_of(canonical_by_key, ent.form)
            if canonical is None or ent.gender == "unknown":
                continue
            observations.append(
                (
                    eid_by_canonical[canonical],
                    "gender",
                    normalize_entity_form(ent.form),
                    chapter_index,
                    ent.gender,
                    None,
                    None,
                    ent.gender_evidence,
                )
            )
        for self_ref in extraction.self_refs:
            canonical = _canonical_of(canonical_by_key, self_ref.entity)
            if canonical is None or not self_ref.form:
                continue
            observations.append(
                (
                    eid_by_canonical[canonical],
                    "self_ref",
                    self_ref.form,
                    chapter_index,
                    None,
                    self_ref.register_info or None,
                    None,
                    "",
                )
            )
        for addr in extraction.address_forms:
            if not addr.honorific:
                continue
            addressee = _canonical_of(canonical_by_key, addr.object)
            speaker = _canonical_of(canonical_by_key, addr.subject)
            if addressee is None or speaker is None:
                continue
            observations.append(
                (
                    eid_by_canonical[addressee],
                    "honorific",
                    addr.honorific,
                    chapter_index,
                    None,
                    None,
                    eid_by_canonical[speaker],
                    addr.evidence,
                )
            )

    eid_list = tuple(eid_by_canonical.values())
    existing = (
        (
            await session.execute(
                select(PersonMarker).where(PersonMarker.entity_id.in_(eid_list))
            )
        )
        .scalars()
        .all()
    )
    seen = {
        (m.entity_id, m.kind, m.form, m.chapter, m.gender, m.register, m.peer_entity_id)
        for m in existing
    }
    next_version: dict[tuple[str, str, str], int] = {}
    for m in existing:
        key = (m.entity_id, m.kind, m.form)
        next_version[key] = max(next_version.get(key, 0), m.version) + 1

    written = 0
    for eid, kind, form, chapter, gender, register, peer, evidence in observations:
        identity = (eid, kind, form, chapter, gender, register, peer)
        if identity in seen:
            continue
        key = (eid, kind, form)
        version = next_version.get(key, 1)
        next_version[key] = version + 1
        session.add(
            PersonMarker(
                entity_id=eid,
                kind=kind,
                form=form,
                chapter=chapter,
                gender=gender,
                register=register,
                peer_entity_id=peer,
                evidence=evidence,
                version=version,
            )
        )
        seen.add(identity)
        written += 1
    await session.flush()
    return written


async def fold_facts(
    gateway: LlmGateway,
    session: AsyncSession,
    work: Work,
    entities: list[ResolvedEntity],
    *,
    prompt_version: str,
    model: str,
    model_plain: str | None = None,
    fact_limit: int = FACT_CARD_LIMIT,
    progress: ReduceProgressFn | None = None,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
    concurrency: int = DEFAULT_PHASE_CONCURRENCY,
) -> int:
    """Periodic fact sheet fold (D-5): `fact_limit` cap, contradictions.

    For each entity whose **current** facts exceed the cap, an `analyst` call
    (idempotent per (work, entity, content, prompt, model)) returns a bounded
    digest and the contradictions: the `replacement` fact survives as-is (dated
    as at the start), the `superseded` fact leaves the view. The digests replace
    the rest of the batch (`supersedes_ids` = the folded batch, append-only) and
    are dated from the **highest** chapter of their sources -- never earlier
    (invariant 3). An empty digest is a no-op (never a pure loss). Returns the
    number of writes.
    """
    eid_list = tuple(entity_id(work.id, ent.canonical_form) for ent in entities)
    if not eid_list:
        return 0
    rows = (
        (
            await session.execute(
                select(CharacterFact).where(CharacterFact.entity_id.in_(eid_list))
            )
        )
        .scalars()
        .all()
    )
    current_by_entity: dict[str, list[CharacterFact]] = {}
    for f in current_fact_rows(rows):
        current_by_entity.setdefault(f.entity_id, []).append(f)
    all_by_entity: dict[str, list[CharacterFact]] = {}
    for f in rows:
        all_by_entity.setdefault(f.entity_id, []).append(f)
    targets: list[tuple[str, list[CharacterFact], list[CharacterFact]]] = [
        (eid, sorted(facts, key=lambda f: (f.revealed_at_chapter, f.id or 0)), all_by_entity[eid])
        for eid, facts in sorted(current_by_entity.items())
        if len(facts) > fact_limit
    ]
    if not targets:
        return 0
    await _reduce_report(progress, 0, len(targets), "fold des fiches de faits")
    done = 0

    async def _one(item: tuple[str, list[CharacterFact], list[CharacterFact]]) -> int:
        nonlocal done
        eid, facts, all_rows = item
        digest = hashlib.sha256(
            "\n".join(f"{f.id}:{f.fact}" for f in facts).encode("utf-8")
        ).hexdigest()[:16]
        messages = _fact_fold_messages(facts, fact_limit)
        key = idempotency_key("reduce-fact-fold", work.id, eid, digest, prompt_version, model)
        replays = (
            [
                CallPlan(
                    role="analyst",
                    messages=messages,
                    key=idempotency_key(
                        "reduce-fact-fold", work.id, eid, digest, prompt_version, model_plain
                    ),
                    thinking=False,
                )
            ]
            if model_plain and model_plain != model
            else []
        )
        async with unit_session(session_factory, session) as s:
            fold, _call = await gateway.complete_resilient(
                session=s,
                plan=CallPlan(role="analyst", messages=messages, key=key),
                schema=FactFold,
                prompt_version=prompt_version,
                replays=replays,
            )
            written = _apply_fact_fold(s, eid, facts, fold, all_rows)
            await s.commit()
        done += 1
        await _reduce_report(progress, done, len(targets), f"fiche : {facts[0].fact[:24]}…")
        return written

    written = await fan_out(targets, _one, limit=unit_limit(session_factory, concurrency))
    return sum(written)


def _fact_fold_messages(
    facts: list[CharacterFact], fact_limit: int
) -> list[dict[str, str]]:
    listed = "\n".join(f"- ({f.revealed_at_chapter}) {f.fact}" for f in facts)
    return [
        {
            "role": "system",
            "content": (
                "Tu entretiens une fiche de personnage d'une œuvre narrative : une "
                "liste de faits datés. Tu condenses les faits anciens en un nombre "
                "borné de faits fidèles (same language as the facts), et tu repères "
                "les contradictions : quand deux faits se contredisent, seul le vrai "
                "survit (`replacement`), l'autre est remplacé (`superseded`)."
            ),
        },
        {
            "role": "user",
            "content": (
                f"Faits (chapitre) :\n{listed}\n\n"
                f"Condense en au plus {fact_limit} faits (`condensed`), couvrant "
                "l'information de la liste ; pour chaque condensé, "
                "`revealed_at_chapter` = le plus grand chapitre des faits qu'il "
                "condense. Liste `superseded` : les contradictions (le texte de "
                "`replacement` doit être un fait de la liste ou de `condensed`)."
            ),
        },
    ]


def _apply_fact_fold(
    session: AsyncSession,
    eid: str,
    facts: list[CharacterFact],
    fold: FactFold,
    all_rows: list[CharacterFact],
) -> int:
    """Application of a fact fold (D-5): survivors, digests, contradictions.

    The facts cited as `replacement` survive as-is (dated as at the start); the
    rest of the batch is folded by the digests, dated from the **highest** folded
    chapter -- never earlier (invariant 3). A contradiction outside the digest
    inserts a copy of the survivor that replaces the contradicted fact. An empty
    digest is a no-op (never a pure loss). Idempotent: an already present write
    (same text, same replaced rows) is not rewritten.
    """
    existing_identity = {
        (f.fact, tuple(sorted(f.supersedes_ids or ()))) for f in all_rows if f.supersedes_ids
    }
    next_version = max((f.version for f in all_rows), default=0) + 1
    survivors_text = {link.replacement for link in fold.superseded}
    survivor_rows = {f.fact: f for f in facts if f.fact in survivors_text}
    written = 0

    # Contradictions: the survivor is re-written to replace the contradicted fact.
    replaced_by_text: dict[str, list[int]] = {}
    for link in fold.superseded:
        for f in facts:
            if f.fact == link.superseded and f.id is not None:
                replaced_by_text.setdefault(link.replacement, []).append(f.id)
    contradicted_ids: set[int] = set()
    for replacement_text, replaced_ids in sorted(replaced_by_text.items()):
        survivor = survivor_rows.get(replacement_text)
        if survivor is None or survivor.id is None:
            continue
        target = sorted({*replaced_ids, survivor.id})
        contradicted_ids.update(replaced_ids)
        if (replacement_text, tuple(target)) in existing_identity:
            continue
        session.add(
            CharacterFact(
                entity_id=eid,
                fact=survivor.fact,
                revealed_at_chapter=survivor.revealed_at_chapter,
                version=next_version,
                statut=survivor.statut,
                camp=survivor.camp,
                supersedes_ids=target,
            )
        )
        existing_identity.add((replacement_text, tuple(target)))
        next_version += 1
        written += 1

    if not fold.condensed:
        return written
    folded = [
        f
        for f in facts
        if f.fact not in survivors_text and f.id not in contradicted_ids and f.id is not None
    ]
    if not folded:
        return written
    folded_ids = sorted(f.id for f in folded if f.id is not None)
    max_chapter = max(f.revealed_at_chapter for f in folded)
    for condensed in fold.condensed:
        if (condensed.fact, tuple(folded_ids)) in existing_identity:
            continue
        session.add(
            CharacterFact(
                entity_id=eid,
                fact=condensed.fact,
                # Invariant 3: never earlier than the highest folded chapter --
                # the bound is applied here, never entrusted to the prompt alone.
                revealed_at_chapter=max(condensed.revealed_at_chapter or 0, max_chapter),
                version=next_version,
                statut=condensed.statut or None,
                camp=condensed.camp or None,
                supersedes_ids=list(folded_ids),
            )
        )
        existing_identity.add((condensed.fact, tuple(folded_ids)))
        next_version += 1
        written += 1
    return written


async def persist_address_rules(
    session: AsyncSession,
    work: Work,
    extractions: dict[int, ChapterExtraction],
    entities: list[ResolvedEntity],
) -> int:
    """Persist the extracted address matrix (versions 1..n, `auteur="prepass"`).

    The extracted forms (`subject`/`object`) are attached to the entities by their
    (canonical) variant, like the facts. T-V distinction: `form` carries the
    canonical label (`tu` = informal, `vous` = formal); the surface markers belong
    to the target language profile.

    The ranges are computed **per chapter** (form in force = last observed at or
    before the chapter, tie -> last entry of the extraction) then compressed: a
    tu/vous/tu alternation produces three correct ranges, not a false assignment
    to `vous` forever. Idempotent: an unchanged matrix is not rewritten; a
    **changed** matrix replaces the `prepass` rows of the pair (derived
    projection, like the aliases) -- the `human` rows (webui) are kept.
    """
    canonical_by_key = _canonical_index(entities)
    eid_by_canonical = {
        ent.canonical_form: entity_id(work.id, ent.canonical_form) for ent in entities
    }
    # (pair) -> {chapter -> (form, level) in force at that chapter}.
    per_chapter: dict[tuple[str, str], dict[int, tuple[str, str]]] = {}
    for chapter_index in sorted(extractions):
        for addr in extractions[chapter_index].address_forms:
            a = _canonical_of(canonical_by_key, addr.subject)
            b = _canonical_of(canonical_by_key, addr.object)
            if a is None or b is None or a == b:
                continue
            key = (eid_by_canonical[a], eid_by_canonical[b])
            per_chapter.setdefault(key, {})[chapter_index] = (addr.form, addr.niveau)

    written = 0
    for (eid_a, eid_b), by_chapter in sorted(per_chapter.items()):
        ranges = _form_ranges(by_chapter)
        pair_rows = (
            (
                await session.execute(
                    select(AddressRule)
                    .where(AddressRule.entity_a == eid_a, AddressRule.entity_b == eid_b)
                    .order_by(AddressRule.version)
                )
            )
            .scalars()
            .all()
        )
        # Only the `prepass` projection is re-derived; the `human` and
        # `inherited` rows survive -- and their version numbers remain reserved
        # (unique constraint (entity_a, entity_b, version)).
        existing = [r for r in pair_rows if r.auteur == "prepass"]
        current = [(r.form, r.niveau, r.from_chapter, r.to_chapter) for r in existing]
        if current == ranges:
            continue
        if existing:
            await session.execute(
                delete(AddressRule).where(
                    AddressRule.entity_a == eid_a,
                    AddressRule.entity_b == eid_b,
                    AddressRule.auteur == "prepass",
                )
            )
        start = max((r.version for r in pair_rows), default=0) + 1
        for version, (form, niveau, from_chapter, to_chapter) in enumerate(
            ranges, start=start
        ):
            session.add(
                AddressRule(
                    entity_a=eid_a,
                    entity_b=eid_b,
                    form=form,
                    niveau=niveau,
                    from_chapter=from_chapter,
                    to_chapter=to_chapter,
                    version=version,
                    auteur="prepass",
                )
            )
            written += 1
    await session.flush()
    return written


def _form_ranges(
    by_chapter: dict[int, tuple[str, str]],
) -> list[tuple[str, str, int | None, int | None]]:
    """Compress {chapter: (form, level)} into contiguous ranges `(form, level, from, to)`.

    The form in force at a chapter without observation is that of the closest
    observed chapter upstream (forward carry); the last range remains open
    (`to = None`). Deterministic order: ascending by chapter. P9: the register
    level is part of the range identity -- a level alternation cuts the range like
    a form alternation.
    """
    if not by_chapter:
        return []
    chapters = sorted(by_chapter)
    ranges: list[tuple[str, str, int | None, int | None]] = []
    current_form, current_niveau = by_chapter[chapters[0]]
    current_start = chapters[0]
    for ch in chapters[1:]:
        form, niveau = by_chapter[ch]
        if (form, niveau) == (current_form, current_niveau):
            continue
        ranges.append((current_form, current_niveau, current_start, ch - 1))
        current_form, current_niveau = form, niveau
        current_start = ch
    ranges.append((current_form, current_niveau, current_start, None))
    return ranges


async def persist_relations(
    session: AsyncSession,
    work: Work,
    extractions: dict[int, ChapterExtraction],
    entities: list[ResolvedEntity],
) -> int:
    """Persist the relations between entities (append-only, `auteur="prepass"`).

    Like the facts and the address matrix, the extracted forms (`subject`/
    `object`) are attached to the entities by their (canonical) variant -- no
    orphan ID. Each pair carries its relations in versions 1..n (deterministic
    order: first appearance, then label), which makes the ref of `context_hash`
    (subject, object, version) unique.

    The evidence is stored **dated** (JSON `[{"c": chapter, "q": quote"}]`) --
    the assembly filters it by date (invariant 3: no future spoiler). Idempotent:
    an identical content is not rewritten; a different content (new label, new
    quotes, earlier appearance) is added in `max(version) + 1` -- never a loss on
    incremental re-execution.
    """
    canonical_by_key = _canonical_index(entities)
    eid_by_canonical = {
        ent.canonical_form: entity_id(work.id, ent.canonical_form) for ent in entities
    }
    if not eid_by_canonical:
        return 0
    observed: dict[tuple[str, str], dict[str, _RelObs]] = {}
    for chapter_index in sorted(extractions):
        for rel in extractions[chapter_index].relations:
            a = _canonical_of(canonical_by_key, rel.subject)
            b = _canonical_of(canonical_by_key, rel.object)
            if a is None or b is None or a == b:
                continue
            key = (eid_by_canonical[a], eid_by_canonical[b])
            obs = observed.setdefault(key, {}).setdefault(rel.relation, _RelObs())
            if chapter_index not in obs.chapters:
                obs.chapters.append(chapter_index)
            if rel.evidence and (chapter_index, rel.evidence) not in obs.evidence:
                obs.evidence.append((chapter_index, rel.evidence))

    work_ids = tuple(eid_by_canonical.values())
    existing_rows = (
        (
            await session.execute(
                select(EntityRelation).where(
                    EntityRelation.subject_id.in_(work_ids),
                    EntityRelation.object_id.in_(work_ids),
                )
            )
        )
        .scalars()
        .all()
    )
    seen: set[tuple[str, str, str, int | None, str]] = set()
    next_version: dict[tuple[str, str], int] = {}
    for r in existing_rows:
        pair = (r.subject_id, r.object_id)
        next_version[pair] = max(next_version.get(pair, 0), r.version) + 1
        seen.add((r.subject_id, r.object_id, r.relation, r.from_chapter, r.evidence or ""))

    written = 0
    for (eid_a, eid_b), by_rel in sorted(observed.items()):
        pair = (eid_a, eid_b)
        ordered = sorted(by_rel.items(), key=lambda kv: (min(kv[1].chapters), kv[0]))
        for relation, obs in ordered:
            evidence_json = (
                json.dumps(
                    [{"c": c, "q": q} for c, q in sorted(obs.evidence)],
                    ensure_ascii=False,
                    sort_keys=True,
                )
                if obs.evidence
                else None
            )
            identity = (eid_a, eid_b, relation, min(obs.chapters), evidence_json or "")
            if identity in seen:
                continue
            version = next_version.get(pair, 1)
            next_version[pair] = version + 1
            session.add(
                EntityRelation(
                    subject_id=eid_a,
                    object_id=eid_b,
                    relation=relation,
                    evidence=evidence_json,
                    from_chapter=min(obs.chapters),
                    version=version,
                    auteur="prepass",
                )
            )
            seen.add(identity)
            written += 1
    await session.flush()
    return written


async def persist_risks(
    session: AsyncSession, work: Work, extractions: dict[int, ChapterExtraction]
) -> int:
    """Persist the pre-pass risk notes (append-only, `auteur="prepass"`).

    The `segment_id` is already a stable ID (invariant 1): unknown IDs are ignored
    (hallucinated extraction), like the unresolved forms elsewhere.
    `chapter_index` is that of the **segment** (not that of the extraction that
    produced the note); the search for existing rows is bounded to the segments
    of the work. Idempotent: an identical content (segment, note) is not
    rewritten; a new note is added in `max(version) + 1` -- the versions 1..n per
    segment make the ref of `context_hash` (segment_id, version) unique and
    evolutive.
    """
    chapter_of: dict[str, int] = {}
    for chapter in work.chapters:
        for seg in chapter.segments:
            chapter_of[seg.id] = chapter.index
    if not chapter_of:
        return 0
    existing = (
        (
            await session.execute(
                select(SegmentRisk).where(SegmentRisk.segment_id.in_(tuple(chapter_of)))
            )
        )
        .scalars()
        .all()
    )
    seen = {(r.segment_id, r.note) for r in existing}
    next_version: dict[str, int] = {}
    for r in existing:
        next_version[r.segment_id] = max(next_version.get(r.segment_id, 0), r.version) + 1

    notes: dict[str, list[str]] = {}
    for chapter_index in sorted(extractions):
        for risk in extractions[chapter_index].risks:
            if risk.segment_id not in chapter_of:
                continue
            lst = notes.setdefault(risk.segment_id, [])
            if risk.note not in lst:
                lst.append(risk.note)

    written = 0
    for segment_id in sorted(notes):
        for note in notes[segment_id]:
            if (segment_id, note) in seen:
                continue
            version = next_version.get(segment_id, 1)
            next_version[segment_id] = version + 1
            session.add(
                SegmentRisk(
                    segment_id=segment_id,
                    note=note,
                    chapter_index=chapter_of[segment_id],
                    version=version,
                    auteur="prepass",
                )
            )
            seen.add((segment_id, note))
            written += 1
    await session.flush()
    return written

