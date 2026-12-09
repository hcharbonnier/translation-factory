"""D-9 -- delta discovery of entities (between two arc batches and at the end of a run).

The bible is "continuously enriched" (invariant 2) without contradicting the
freeze of a batch (invariant 8): the delta runs **between** two arc batches and
at the end of the run, never while a batch reads the bible. Two discovery
channels:

1. **Scene speakers**: the `speakers[].entity` of the scene analysis that do
   not attach to any known alias (F-2: the scene prompt returns the surface
   form of unattached speakers -- these surfaces become candidates).
2. **Delta extraction sweep**: a lightweight `extractor` call per chapter of the
   batch (`prompts/{version}/delta-extract.md`, structured outputs
   `DeltaExtraction`), diffed against the known forms of the bible.

Write semantics (append-only, invariant 9):

- Each new form becomes an entity (`Entity`) + an alias row `auteur="delta"`,
  **dated by scanning the source text** (first/last real occurrence, same
  matching as presence detection -- the anti-spoiler is exact, never
  approximate).
- No terminology decision is written: a `delta` entity remains **undecided**
  until the `namer` (never an "identity" fallback).
- No existing decision is modified; the `delta` rows survive any re-derivation
  of the pre-pass (like the `inherited` rows).
- `invalidate_stale` marks only the windows whose text contains the new form:
  the `context_hash` only carries the `present` entities (already true by
  construction) and the `delta` rows are written in `version` 1, without
  advancing the aggregate `bible_version`.

Assumed gaps: an arbitrary variant merge is not attempted (`Han` is a subset of
`Hannah` is not a variant). Only a bare form linked to a more specific form by a
**purely quantified** edge (`野马GT` is a subset of `11款野马GT`, w003) is merged
as an alias; any other containment (`福特野马GT`, `野马GT赛车`) remains two
entities that the namer settles. Decorated surfaces (`《X》`) are normalized on
input, as in the pre-pass.
"""

from __future__ import annotations

import logging
import re
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from factory.audit.invalidation import invalidate_stale
from factory.bible.quality import foreign_script_chars
from factory.config import Settings
from factory.context.alias_index import AliasIndex
from factory.db import persist
from factory.db.orm import Alias, Entity, TermDecision
from factory.languages import (
    alias_form_word_bounded_anywhere,
    alias_match_word_bounded,
    compact_form_key,
    form_uses_spaces,
    get_profile,
)
from factory.llm.budget import BudgetExceeded
from factory.llm.client import CallPlan, LlmGateway, idempotency_key, prompt_fingerprint
from factory.llm.parallel import fan_out, unit_limit, unit_session
from factory.llm.roles import ModelsConfig
from factory.models.bible import EntityType
from factory.models.ir import Chapter, Work, chapter_hash
from factory.models.prepass import DeltaExtraction
from factory.models.translation import SceneAnalysis
from factory.orchestration.errors import JobCanceled
from factory.prepass.map import MAP_INPUT_VERSION, ProgressFn, _chapter_text
from factory.prepass.reduce import entity_id, normalize_entity_form

logger = logging.getLogger(__name__)

#: Provenance of the rows discovered by the delta (append-only, invariant 9).
DELTA_AUTHOR = "delta"

DELTA_EXTRACT_PROMPT_FILE = "delta-extract.md"

#: Fallback forms of `Speaker.entity`: no known attachment, no usable surface --
#: never a delta candidate.
_NON_FORMS = frozenset({"unknown", "inconnu", "inconnue", "inconnus", "inconnues"})

#: Pronouns and common grammatical words: never an entity form (F-2). A
#: pronominal surface -- a substring for scripts without spaces -- would match
#: almost the whole corpus, create a parasitic entity and invalidate the whole
#: corpus (`new_entity_chapters`). Compact keys.
_NON_NAME_FORMS = frozenset(
    {
        "我", "你", "您", "他", "她", "它", "牠", "祂", "咱", "俺",
        "我们", "你们", "他们", "她们", "它们", "咱们",
        "私", "僕", "彼", "彼女", "あなた",
        "i", "me", "we", "us", "you", "he", "him", "she", "her", "it",
        "they", "them",
        "je", "tu", "il", "elle", "on", "nous", "vous", "ils", "elles",
        "ich", "du", "er", "sie", "es", "wir", "ihr",
    }
)

#: Maximum length of a candidate surface (anti-noise safeguard).
_MAX_FORM_LEN = 120

#: Quantified edge of a more specific form (w003): vintage, edition, model
#: number (`11款野马GT`, `2011款野马GT`, `三代野马GT`). Only an edge made
#: exclusively of a number and, possibly, a bounded classifier links a bare form
#: to a more specific form; any other addition (`福特野马GT`, `野马GT赛车`) is a
#: real surface disagreement that the namer settles.
_QUANTIFIED_EDGE_RE = re.compile(
    r"^\s*(?:第\s*)?(?:[0-9０-９]+|[一二两俩三四五六七八九十百千万几数]+)\s*"
    r"(?:款|年|式|代|型|届|号|期|版|季|批)?\s*$"
)


@dataclass(frozen=True)
class DeltaObservation:
    """A dated form observation: a scene speaker or a sweep surface."""

    form: str
    chapter: int
    source: str = "scene"  # scene | sweep
    type: str = EntityType.CHARACTER.value


@dataclass
class _Candidate:
    """Group of surfaces by compact key: the future delta entity."""

    canonical_form: str
    type: str
    forms: list[str]
    first_chapter: int


@dataclass
class DeltaPersistResult:
    new_entity_ids: list[str] = field(default_factory=list)
    new_forms: list[str] = field(default_factory=list)
    #: Chapters whose text contains a form of a **new** entity: only those can
    #: change `context_hash` (targeted invalidation).
    new_entity_chapters: list[int] = field(default_factory=list)
    #: An exact variant was attached to a known entity: every window where this
    #: entity is present changes its alias ref (broad invalidation).
    added_aliases: bool = False
    #: Candidate forms rejected for lack of occurrence in the source text
    #: (target surface, transliteration or periphrasis). Never persisted.
    dropped_forms: list[str] = field(default_factory=list)

    @property
    def dropped_count(self) -> int:
        """Number of rejected candidate forms (observability)."""
        return len(self.dropped_forms)


@dataclass
class DeltaPhaseResult:
    """Summary of the delta phase (never silent -- A-8)."""

    work_id: str
    new_entity_ids: list[str] = field(default_factory=list)
    new_forms: list[str] = field(default_factory=list)
    invalidated_chapters: list[int] = field(default_factory=list)
    #: Per-chapter sweep failures (`(index, cause)`) -- never blocking.
    sweep_failures: list[tuple[int, str]] = field(default_factory=list)
    #: Sweep skipped (prompt absent from `prompts/{version}/`): channel 2 inactive.
    sweep_skipped: bool = False
    #: Candidate forms rejected for lack of occurrence in the source text.
    dropped_forms: list[str] = field(default_factory=list)

    @property
    def dropped_count(self) -> int:
        """Number of rejected candidate forms (observability)."""
        return len(self.dropped_forms)


def clean_form(raw: str) -> str | None:
    """Normalize a candidate surface: `None` if not usable.

    Same surface normalization as the pre-pass (`normalize_entity_form`):
    segment identifier prefix and decorative delimiters (`《X》`, `「X」`,
    quotes) removed. Without it, the delta created a canonical form
    `《修真40000年》` distinct from the mention `修真40000年` (w003): two
    entities for a single surface, then a collision at naming.
    """
    form = normalize_entity_form(raw or "").strip()
    if not form or form.casefold() in _NON_FORMS:
        return None
    if "\n" in form or len(form) > _MAX_FORM_LEN:
        return None
    key = compact_form_key(form)
    if not key or key in _NON_NAME_FORMS:
        return None
    # Scripts without spaces: an isolated character (他, kana) is a pronoun or a
    # particle, never a name -- two characters is the credible minimum, same
    # threshold as `TermRules.variant_min_len` (D-3).
    if not form_uses_spaces(form) and len(key) < 2:
        return None
    return form


def is_quantified_variant(short_key: str, long_key: str) -> bool:
    """True if `short_key` is a bare form of a more specific form (w003).

    `long_key` must be `short_key` preceded or followed by a **purely
    quantified** edge (`_QUANTIFIED_EDGE_RE`): `野马GT` is a subset of
    `11款野马GT` is a surface variant (vintage), while `福特野马GT` (brand) or
    `野马GT赛车` (distinct model) remain two entities that the namer settles.

    Safety guards: the bare form carries at least one letter (a bare number is
    never merged), its compact key has at least two characters, and a form of a
    spaced script must be a **whole word** of the long form (`GT` is a subset of
    `GTX` is not a variant).
    """
    if not short_key or short_key == long_key or len(short_key) < 2:
        return False
    if not any(char.isalpha() for char in short_key):
        return False
    if len(long_key) <= len(short_key) or short_key not in long_key:
        return False
    if long_key.endswith(short_key):
        extra = long_key[: len(long_key) - len(short_key)]
    elif long_key.startswith(short_key):
        extra = long_key[len(short_key) :]
    else:
        return False
    if not extra or _QUANTIFIED_EDGE_RE.match(extra) is None:
        return False
    if not alias_match_word_bounded(short_key):
        return True
    return alias_form_word_bounded_anywhere(long_key, short_key)


def _merge_quantified_groups(
    groups: dict[str, list[DeltaObservation]],
) -> dict[str, list[DeltaObservation]]:
    """Merge the groups linked by a quantified edge (deterministic union)."""
    keys = sorted(groups)
    parent = {key: key for key in keys}

    def find(key: str) -> str:
        while parent[key] != key:
            parent[key] = parent[parent[key]]
            key = parent[key]
        return key

    for index, first in enumerate(keys):
        for second in keys[index + 1 :]:
            if not (
                is_quantified_variant(first, second)
                or is_quantified_variant(second, first)
            ):
                continue
            root_first, root_second = find(first), find(second)
            if root_first != root_second:
                parent[root_first] = root_second
    merged: dict[str, list[DeltaObservation]] = {}
    for key in keys:
        merged.setdefault(find(key), []).extend(groups[key])
    return merged


def _is_foreign_surface(form: str, source_language: str | None) -> bool:
    """True if all the letters of the form are outside the source scripts.

    Conservative: a mixed form (source script + foreign letters) is not
    "clearly" a target surface and remains a candidate. A profile without a
    declared script makes the check inert (no invented rule).
    """
    if not source_language:
        return False
    expected = get_profile(source_language).expected_scripts
    if not expected:
        return False
    foreign = foreign_script_chars(form, expected)
    if not foreign:
        return False
    letters = [char for char in form if char.isalpha()]
    return bool(letters) and all(char in foreign for char in letters)


def speaker_observations(
    scene: SceneAnalysis,
    chapter_index: int,
    *,
    source_text: str,
    source_language: str | None = None,
) -> list[DeltaObservation]:
    """Channel 1: non-trivial speaker forms of the scene analysis.

    F-2: `Speaker.entity` carries the surface form of unattached speakers.
    Defense in depth: the form must be a verbatim substring of the chapter
    source text and cannot be entirely in a script foreign to the source
    profile; a target answer (translation, romanization, periphrasis) is
    rejected before becoming a candidate. This check is a substring of the
    chapter; the persistence scan remains `form_usage` (whole work, same
    boundaries as `from_chapter`). The diff against the known forms is still
    done by `persist_delta_entities` (the bible may have changed between the
    translation and the batch boundary).
    """
    observations: list[DeltaObservation] = []
    seen: set[str] = set()
    for speaker in scene.speakers:
        form = clean_form(speaker.entity)
        if form is None or form in seen:
            continue
        if form not in source_text:
            continue
        if _is_foreign_surface(form, source_language):
            continue
        seen.add(form)
        observations.append(
            DeltaObservation(form=form, chapter=chapter_index, source="scene")
        )
    return observations


def sweep_observations(
    extraction: DeltaExtraction, chapter_index: int
) -> list[DeltaObservation]:
    """Channel 2: surfaces of the delta extraction sweep, dated from the swept chapter."""
    observations: list[DeltaObservation] = []
    seen: set[str] = set()
    for ent in extraction.entities:
        form = clean_form(ent.form)
        if form is None or form in seen:
            continue
        seen.add(form)
        observations.append(
            DeltaObservation(
                form=form, chapter=chapter_index, source="sweep", type=ent.type.value
            )
        )
    return observations


def candidate_entities(
    observations: list[DeltaObservation], known_forms: set[str]
) -> list[_Candidate]:
    """Deterministic diff: groups by compact key, known forms discarded.

    Canonical surface rule identical to the pre-pass (`_canonical_surface`):
    the most complete form, then the most frequent, lexicographic tie-break.
    The type is chosen by majority, tie-break by enum value -- deterministic,
    independent of the channel order.
    """
    groups: dict[str, list[DeltaObservation]] = {}
    for obs in observations:
        key = compact_form_key(obs.form)
        if not key or key in known_forms:
            continue
        groups.setdefault(key, []).append(obs)
    # Generic/specific near-duplicates (w003): a bare form linked to a more
    # specific form by a quantified edge joins the same candidate. The groups
    # remain sorted by key, so the result is independent of the channel order.
    groups = _merge_quantified_groups(groups)
    candidates: list[_Candidate] = []
    for key in sorted(groups):
        obs_group = groups[key]
        counts = Counter(o.form for o in obs_group)
        canonical = sorted(
            counts.items(),
            key=lambda kv: (-len(compact_form_key(kv[0])), -kv[1], kv[0]),
        )[0][0]
        type_counts = Counter(o.type for o in obs_group)
        entity_type = sorted(type_counts.items(), key=lambda kv: (-kv[1], kv[0]))[0][0]
        candidates.append(
            _Candidate(
                canonical_form=canonical,
                type=entity_type,
                forms=sorted(counts),
                first_chapter=min(o.chapter for o in obs_group),
            )
        )
    return candidates


def form_usage(work: Work, forms: list[str]) -> dict[str, list[int]]:
    """Occurrences of each form in the source text, by ascending chapter.

    Deterministic scan with **the same matching** as presence detection
    (`AliasIndex`, word boundaries by source profile): alias dates are exact,
    the anti-spoiler never guesses.
    """
    unique = [f for f in dict.fromkeys(forms) if f]
    usage: dict[str, list[int]] = {f: [] for f in unique}
    if not unique:
        return usage
    index = AliasIndex(
        [(f, f) for f in unique], source_language=work.source_language
    )
    for chapter in sorted(work.chapters, key=lambda c: c.index):
        found: set[str] = set()
        for seg in chapter.segments:
            for match in index.detect(seg.source_text):
                found.add(match.form)
        for form in found:
            usage[form].append(chapter.index)
    return usage


async def known_form_targets(session: AsyncSession, work_id: str) -> dict[str, list[str]]:
    """Compact key -> IDs of the known entities, aliases and canonical forms.

    A key shared by several entities signals a split homonym (D-4): the delta
    never attaches a variant to an ambiguous group.
    """
    alias_rows = (
        await session.execute(
            select(Alias.alias_form, Alias.entity_id)
            .join(Entity, Alias.entity_id == Entity.id)
            .where(Entity.work_id == work_id)
        )
    ).all()
    canonical_rows = (
        await session.execute(
            select(Entity.canonical_form, Entity.id).where(Entity.work_id == work_id)
        )
    ).all()
    targets: dict[str, set[str]] = {}
    for form, eid in (*alias_rows, *canonical_rows):
        # Same normalization as `clean_form`: a decorated historical surface
        # (`《X》`) and its bare mention share the key -- a replay on a bible
        # created before the fix does not add a duplicate (w003).
        key = compact_form_key(normalize_entity_form(form))
        if key:
            targets.setdefault(key, set()).add(eid)
    return {key: sorted(ids) for key, ids in targets.items()}


async def known_entity_forms(session: AsyncSession, work_id: str) -> set[str]:
    """Compact keys of all the already known forms (aliases + canonical forms)."""
    return set(await known_form_targets(session, work_id))


def known_quantified_target(
    candidate: _Candidate, targets: dict[str, list[str]]
) -> str | None:
    """Known entity of which the candidate is a quantified variant (w003).

    Returns the unique ID if exactly one known entity is linked to the candidate
    by `is_quantified_variant` (bare form vs vintage form). A shared homonym
    (several IDs) remains ambiguous: no attachment, the namer settles.
    """
    candidate_key = compact_form_key(candidate.canonical_form)
    matches: set[str] = set()
    for key, ids in targets.items():
        if len(ids) != 1:
            continue
        if is_quantified_variant(candidate_key, key) or is_quantified_variant(
            key, candidate_key
        ):
            matches.add(ids[0])
    return matches.pop() if len(matches) == 1 else None


async def delta_undecided_entity_ids(
    session: AsyncSession, work_id: str
) -> list[str]:
    """Entities **created by the delta** still without a current decision.

    An entity "comes from the delta" as soon as at least one of its aliases
    carries `auteur="delta"` (append-only provenance, invariant 9). It enters
    automatic routing only if it has **no** current decision (`load_bible`
    exposes only the latest version): an inherited, human, namer, council or
    mechanical decision is never re-settled (invariant 2). Stable sort by ID
    (invariant 1).
    """
    decided = select(TermDecision.entity_id)
    rows = (
        await session.execute(
            select(Entity.id)
            .join(Alias, Alias.entity_id == Entity.id)
            .where(
                Entity.work_id == work_id,
                Alias.auteur == DELTA_AUTHOR,
                Entity.id.not_in(decided),
            )
            .distinct()
            .order_by(Entity.id)
        )
    ).scalars().all()
    return list(rows)


async def _known_alias_forms(session: AsyncSession, work_id: str) -> set[str]:
    """Exact forms already present in the alias table (Aho-Corasick detection)."""
    return set(
        (
            await session.execute(
                select(Alias.alias_form)
                .join(Entity, Alias.entity_id == Entity.id)
                .where(Entity.work_id == work_id)
            )
        )
        .scalars()
        .all()
    )


async def persist_delta_entities(
    session: AsyncSession, work: Work, observations: list[DeltaObservation]
) -> DeltaPersistResult:
    """Persist the discovered entities (append-only, idempotent, undecided).

    One entity per compact key; the aliases are dated by scanning the text
    (`form_usage`), `auteur="delta"` in `version` 1 (never a jump of the
    aggregate `bible_version` -> no phantom stale). An entity already present is
    never modified.

    A new **exact** surface whose compact key designates only one known entity
    (e.g. `WANG LIN` for `Wang Lin`) is attached to that entity as a `delta`
    alias: without this row, exact detection would not see the spelling and the
    sheet would be missing in these windows. A bare form linked to a known
    entity by a quantified edge (`野马GT` for `11款野马GT`, w003) follows the
    same path: alias, never a duplicate entity. The known keys are normalized
    (`《X》` is equivalent to `X`), so a replay on a bible created before the fix
    does not recreate the decorated form.

    Source guard (defense in depth): a candidate form without any occurrence in
    the source text (target surface, transliteration, periphrasis) is rejected
    before any write. The presence scan is that of `form_usage` (the whole work,
    matching of `from_chapter`); the scene channel filters upstream on the
    chapter text. The rejection is logged (work/chapter/forms) and exposed in
    `dropped_forms`.
    """
    targets = await known_form_targets(session, work.id)
    known = set(targets)
    alias_forms = await _known_alias_forms(session, work.id)
    # Defense in depth: normalization is already done by the channels, but
    # `persist_delta_entities` is also called with directly built observations
    # (tests, resumes). Without it, `《X》` and `X` would remain two candidates
    # (w003).
    normalized: list[DeltaObservation] = []
    for obs in observations:
        form = clean_form(obs.form)
        if form is None:
            continue
        normalized.append(
            DeltaObservation(
                form=form, chapter=obs.chapter, source=obs.source, type=obs.type
            )
        )
    observations = normalized
    candidates = candidate_entities(observations, known)
    variants: dict[str, list[str]] = {}
    for obs in observations:
        if not obs.form or obs.form in alias_forms:
            continue
        ids = targets.get(compact_form_key(obs.form))
        if not ids or len(ids) != 1:
            continue
        forms = variants.setdefault(ids[0], [])
        if obs.form not in forms:
            forms.append(obs.form)
    # Near-duplicate of a **known** entity (w003): the discovered form joins the
    # existing entity as a dated alias instead of creating a duplicate. The
    # attachment is refused if the known key is ambiguous (homonyms).
    unlinked: list[_Candidate] = []
    for cand in candidates:
        linked = known_quantified_target(cand, targets)
        if linked is None:
            unlinked.append(cand)
            continue
        forms = variants.setdefault(linked, [])
        for form in cand.forms:
            if form not in alias_forms and form not in forms:
                forms.append(form)
    candidates = unlinked
    if not candidates and not variants:
        return DeltaPersistResult()
    usage = form_usage(
        work,
        [
            *(form for cand in candidates for form in cand.forms),
            *(form for forms in variants.values() for form in forms),
        ],
    )
    result = DeltaPersistResult()
    for cand in candidates:
        eid = entity_id(work.id, cand.canonical_form)
        if await session.get(Entity, eid) is not None:
            continue
        firsts = [usage[f][0] for f in cand.forms if usage.get(f)]
        if not firsts:
            # No form of the candidate exists in the source: target surface
            # (translation, romanization, periphrasis). Never an entity for a
            # fully absent candidate; a kept candidate keeps the unchanged alias
            # semantics (absent form -> from_chapter=None).
            result.dropped_forms.extend(cand.forms)
            logger.warning(
                "delta: candidat sans occurrence dans le texte source rejete",
                extra={
                    "work_id": work.id,
                    "chapter": cand.first_chapter,
                    "forms": cand.forms,
                },
            )
            continue
        session.add(
            Entity(
                id=eid,
                work_id=work.id,
                type=cand.type,
                canonical_form=cand.canonical_form,
                first_chapter=min(firsts),
                # Never guessed: gender, role and links remain undecided
                # (invariant 2) -- the namer and the editions settle them.
                gender=None,
                gender_from_chapter=None,
                role=None,
                disambiguator=None,
                alias_of=None,
                alias_of_from_chapter=None,
            )
        )
        for form in cand.forms:
            chapters = usage.get(form) or []
            session.add(
                Alias(
                    entity_id=eid,
                    alias_form=form,
                    from_chapter=min(chapters) if chapters else None,
                    to_chapter=max(chapters) if chapters else None,
                    frequency=max(len(chapters), 1),
                    version=1,
                    auteur=DELTA_AUTHOR,
                )
            )
            result.new_entity_chapters.extend(chapters)
        result.new_entity_ids.append(eid)
        result.new_forms.append(cand.canonical_form)
    for eid in sorted(variants):
        for form in sorted(variants[eid]):
            chapters = usage.get(form) or []
            if not chapters:
                # Surface observed but absent from the scanned text: no
                # detection link possible, no phantom alias is written.
                continue
            session.add(
                Alias(
                    entity_id=eid,
                    alias_form=form,
                    from_chapter=min(chapters),
                    to_chapter=max(chapters),
                    frequency=max(len(chapters), 1),
                    version=1,
                    auteur=DELTA_AUTHOR,
                )
            )
            result.added_aliases = True
            result.new_forms.append(form)
    result.new_entity_chapters = sorted(set(result.new_entity_chapters))
    await session.flush()
    return result


def load_delta_extract_prompt(prompts_dir: str | Path, version: str) -> str | None:
    """System prompt of the delta sweep from `prompts/{version}/delta-extract.md`."""
    path = Path(prompts_dir) / version / DELTA_EXTRACT_PROMPT_FILE
    return path.read_text(encoding="utf-8") if path.is_file() else None


def format_delta_prompt(
    prompt_text: str, source_language: str = "zh-s", target_language: str = "fr"
) -> str:
    """Format the sweep prompt: source and target languages."""
    return (
        prompt_text.replace("__SOURCE_LANGUAGE__", get_profile(source_language).name)
        .replace("__TARGET_LANGUAGE__", get_profile(target_language).name)
    )


def build_delta_messages(
    chapter: Chapter,
    *,
    system_prompt: str,
) -> list[dict[str, str]]:
    """Sweep messages: same segmented input as the map, delta prompt."""
    return [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": f"Chapter {chapter.index}:\n{_chapter_text(chapter)}"},
    ]


def _delta_key(
    work: Work, chapter: Chapter, prompt_version: str, model: str, *, system_prompt: str
) -> str:
    """Idempotency key of the sweep of a chapter, on IDs/versions (invariant 1)."""
    return idempotency_key(
        "delta-sweep",
        work.id,
        f"c{chapter.index:04d}",
        chapter_hash(chapter),
        f"in{MAP_INPUT_VERSION}",
        prompt_version,
        model,
        prompt_fingerprint(system_prompt),
    )


async def sweep_chapter(
    gateway: LlmGateway,
    session: AsyncSession,
    work: Work,
    chapter: Chapter,
    *,
    prompt_version: str,
    model: str,
    system_prompt: str,
) -> DeltaExtraction:
    """Delta sweep of a chapter (role `extractor`, idempotent, temperature 0)."""
    messages = build_delta_messages(chapter, system_prompt=system_prompt)
    key = _delta_key(work, chapter, prompt_version, model, system_prompt=system_prompt)
    plan = CallPlan(role="extractor", messages=messages, key=key)
    repair_messages = [dict(message) for message in messages]
    repair_messages[-1]["content"] += (
        "\n\nTa réponse précédente était inutilisable (JSON absent ou mal formé). "
        "Réponds UNIQUEMENT avec le JSON du schéma demandé, sans commentaire. "
        "Les champs d'énumération prennent leurs valeurs exactement comme elles "
        "figurent dans le schéma (en anglais) — ne les traduis jamais."
    )
    repair = CallPlan(
        role="extractor",
        messages=repair_messages,
        key=idempotency_key(key, "repair"),
    )
    extraction, _call = await gateway.complete_resilient(
        session=session,
        plan=plan,
        schema=DeltaExtraction,
        prompt_version=prompt_version,
        replays=[repair],
    )
    return extraction


async def run_delta_phase(
    session: AsyncSession,
    session_factory: async_sessionmaker[AsyncSession],
    work: Work,
    chapters: list[Chapter],
    *,
    speaker_observations: list[DeltaObservation],
    gateway: LlmGateway,
    settings: Settings,
    models: ModelsConfig,
    progress: ProgressFn | None = None,
) -> DeltaPhaseResult:
    """Full delta phase: sweep + diff + persistence + targeted invalidation.

    Run at each batch boundary and at the end of the run (the sweep of each
    batch runs at its boundary, the last included -- "between two batches and at
    the end of the run"). Idempotent: a replay discovers nothing new (sweep
    cached by key, persistence filtered on the known forms).
    """
    result = DeltaPhaseResult(work_id=work.id)
    prompt_version = settings.prompts_version
    system_prompt_text = load_delta_extract_prompt(settings.prompts_dir, prompt_version)
    observations = list(speaker_observations)
    if system_prompt_text is None:
        # Channel 2 inactive (deployment without the prompt): never blocking,
        # announced in the summary -- channel 1 remains served.
        result.sweep_skipped = True
    else:
        system_prompt = format_delta_prompt(
            system_prompt_text, work.source_language, work.target_language
        )
        model = models.get("extractor").spec
        sweep_total = len(chapters)
        sweep_done = 0
        # Step boundary: the sweep opens parallel sessions -- the calling
        # session must not hold any open transaction (shared SQLite lock =
        # deadlock, pipeline commit discipline).
        await session.commit()

        async def _one(chapter: Chapter) -> tuple[int, DeltaExtraction | str]:
            nonlocal sweep_done
            async with unit_session(session_factory, session) as unit:
                try:
                    extraction = await sweep_chapter(
                        gateway,
                        unit,
                        work,
                        chapter,
                        prompt_version=prompt_version,
                        model=model,
                        system_prompt=system_prompt,
                    )
                    await unit.commit()
                    outcome: DeltaExtraction | str = extraction
                except (BudgetExceeded, JobCanceled):
                    # Budget cap / cancellation: never a best-effort "chapter
                    # failure" -- the run must stop.
                    await unit.rollback()
                    raise
                except Exception as exc:
                    # Best-effort sweep: a chapter failure is announced in the
                    # summary (`sweep_failures`), never blocking.
                    await unit.rollback()
                    outcome = f"{type(exc).__name__}: {exc}"
            sweep_done += 1
            if progress is not None:
                await progress(
                    {
                        "phase": "delta",
                        "current": sweep_done,
                        "total": sweep_total,
                        "message": f"chapitre {chapter.index}",
                    }
                )
            return chapter.index, outcome

        for index, outcome in await fan_out(
            sorted(chapters, key=lambda c: c.index),
            _one,
            limit=unit_limit(session_factory, settings.llm_phase_concurrency),
        ):
            if isinstance(outcome, str):
                result.sweep_failures.append((index, outcome))
                continue
            observations.extend(sweep_observations(outcome, index))

    persisted = await persist_delta_entities(session, work, observations)
    result.new_entity_ids = persisted.new_entity_ids
    result.new_forms = persisted.new_forms
    result.dropped_forms = persisted.dropped_forms

    # Persistence and invalidation in the **same transaction**: if the activity
    # is replayed (timeout, restart), the retry cannot find the already known
    # forms and silently skip the invalidation.
    if persisted.new_entity_ids or persisted.added_aliases:
        bible = await persist.load_bible(session, work.id)
        if bible is not None:
            alias_index = AliasIndex([(a.alias_form, a.entity_id) for a in bible.aliases])
            # New entities: only the windows whose text contains one of their
            # forms can change. Variant added to a known entity: the alias ref
            # of the entity changes in **all** windows where it is present --
            # unbounded invalidation.
            scope = None if persisted.added_aliases else persisted.new_entity_chapters
            if scope is None or scope:
                result.invalidated_chapters = await invalidate_stale(
                    session,
                    work.id,
                    bible,
                    alias_index,
                    models.get("translator"),
                    prompt_version,
                    chapter_indices=scope,
                )
    await session.commit()
    return result
