"""Bible: entities, aliases, terminology decisions (versioned, append-only).

Gender is a **dated regime** (C-2): the raw material is the append-only table
of person markers (`PersonMarker`); `reduce_gender` (evidence-weighted majority
vote) and `gender_at_date` (regime valid at chapter N) are shared by the
pre-pass, context rendering and agreement QA - never two implementations that
would diverge.
"""

from __future__ import annotations

from collections.abc import Sequence
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field

from factory.models.relations import RelationKind

#: Cap on facts rendered per dated card (D-5) - and trigger for the pre-pass
#: fact fold. Pre-registered starting value, to calibrate.
FACT_CARD_LIMIT = 8

#: Type weights for the composite bible-core criterion (D-8):
#: "distinct chapters x type weight", priority `role == protagonist`.
#: Pre-registered starting values, to calibrate.
ENTITY_TYPE_WEIGHTS: dict[str, int] = {
    "character": 4,
    "faction": 3,
    "place": 3,
    "technique": 2,
    "item": 2,
    "title": 1,
}

#: Gender labels rendered (C-3 prompt, QA details C-4) per canonical
#: extraction label. `unknown` and the absence of a regime do not appear
#: there: they render **no** information - never guessed.
GENDER_LABELS: dict[str, str] = {
    "masculine": "masculin",
    "feminine": "féminin",
    "neuter": "neutre",
    "plural": "pluriel",
}


class EntityType(StrEnum):
    CHARACTER = "character"
    PLACE = "place"
    FACTION = "faction"
    ITEM = "item"
    TECHNIQUE = "technique"
    TITLE = "title"


class Entity(BaseModel):
    id: str
    work_id: str
    type: EntityType
    canonical_form: str
    first_chapter: int | None = None
    revealed_at_chapter: int | None = None
    # --- C-2 (D-Q1): reduced gender (evidence-weighted majority vote) ---
    # `gender` = current regime; `gender_from_chapter` = entry chapter of this
    # regime (an explicit transition wins at date). `None` = undecided
    # (never guessed, invariant 2).
    gender: str | None = None
    gender_from_chapter: int | None = None
    # --- D-8: reduced narrative role (protagonist | antagonist | secondary |
    # mention) - bible-core priority heuristic, never a terminology decision.
    role: str | None = None
    # --- D-4: homonyms and identity reveal ---
    # `disambiguator`: homonym discriminator ("the beggar" vs "the emperor").
    # `alias_of`: target entity of which **this** entity is an alias, dated link
    # `alias_of_from_chapter` (reveal chapter, never the first
    # occurrence of the surface form).
    disambiguator: str | None = None
    alias_of: str | None = None
    alias_of_from_chapter: int | None = None
    # Cross-work inheritance (series): line copied from a previous work
    # (`auteur="inherited"`) - `origin_ref_id` = ID of the source line. Same
    # regime on all bible families.
    origin_work_id: str | None = None
    origin_ref_id: str | None = None


class Alias(BaseModel):
    # `id` = physical line (webui edit ref); `version`/`auteur` carry the
    # shared versioned regime (W6, invariants 2/6/9): an edit = new
    # line for (entity_id, alias_form), append-only.
    id: int | None = None
    entity_id: str
    alias_form: str
    from_chapter: int | None = None
    to_chapter: int | None = None
    frequency: int = 0
    version: int = 1
    auteur: str = "prepass"  # prepass (derivation) | human (webui) | inherited | delta (D-9)
    origin_work_id: str | None = None
    origin_ref_id: str | None = None


class TermDecision(BaseModel):
    """Terminology decision. Append-only: a new version = a new line."""

    id: str
    entity_id: str
    target_form: str
    strategie: str | None = None
    justification: str | None = None
    valid_from_chapter: int | None = None
    valid_to_chapter: int | None = None
    version: int = 1
    auteur: str = "nomenclature"  # nomenclature | namer | council | human | inherited
    # Confidence declared by the namer or the council (column
    # `term_decisions.confidence`, migration 0020, naming plan N5): `None`
    # for a mechanical decision or a human edit. A council
    # correction declares its confidence like the namer.
    confidence: float | None = None
    origin_work_id: str | None = None
    origin_ref_id: str | None = None


class CharacterFact(BaseModel):
    # `id` = physical line (webui edit ref); `supersedes_id` marks the fact
    # replaced by a human edit (append-only, never an overwrite).
    id: int | None = None
    entity_id: str
    fact: str
    revealed_at_chapter: int
    version: int = 1
    auteur: str = "prepass"  # prepass (extraction) | human (webui) | inherited
    supersedes_id: int | None = None
    # D-5: fact fold - `supersedes_ids` replaces a **batch** of facts
    # (pre-pass condensation); the structured facets `statut`/`camp`
    # set the entity's status and camp at the fact's date.
    supersedes_ids: list[int] = Field(default_factory=list)
    statut: str | None = None
    camp: str | None = None
    origin_work_id: str | None = None
    origin_ref_id: str | None = None


class PersonMarker(BaseModel):
    """Person marker (C-2, append-only): gender, self-designation, honorific.

    One line per dated observation: this is the material for the gender vote
    (`kind="gender"`), the self-designation (`kind="self_ref"`, `register`) and
    the honorific (`kind="honorific"`, `peer_entity_id` = speaker). The
    versions 1..n per observation make the `context_hash` ref unique.
    """

    id: int | None = None
    entity_id: str
    kind: str  # gender | self_ref | honorific
    form: str
    chapter: int
    gender: str | None = None
    register_info: str | None = None
    peer_entity_id: str | None = None
    evidence: str = ""
    version: int = 1
    auteur: str = "prepass"  # prepass (extraction) | human (webui) | inherited
    origin_work_id: str | None = None
    origin_ref_id: str | None = None


def reduce_gender(votes: list[tuple[int, str, int]]) -> tuple[str | None, int | None]:
    """Gender reduction (C-2): evidence-weighted majority vote.

    `votes` = (chapter, value, weight) excluding `unknown` - the weight doubles
    when a source evidence (`gender_evidence`) accompanies the observation. Votes
    are aggregated per chapter (weighted majority; tie -> `unknown`), then
    compressed into contiguous regimes (carry forward into gaps): an
    **explicit transition** (a more recent non-`unknown` regime) wins at
    date - the current regime prevails and its entry chapter is
    `gender_from_chapter`. Nothing is invented: without a vote, `(None, None)`.

    Shared pure function: the pre-pass reduce (current regime) and the
    dated rendering/QA (`gender_at_date` filters votes at the requested chapter).
    """
    per_chapter: dict[int, dict[str, int]] = {}
    for chapter, value, weight in votes:
        if value == "unknown":
            continue
        counts = per_chapter.setdefault(chapter, {})
        counts[value] = counts.get(value, 0) + weight
    if not per_chapter:
        return None, None
    by_chapter: dict[int, str] = {}
    for chapter, counts in per_chapter.items():
        ranked = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))
        if len(ranked) > 1 and ranked[0][1] == ranked[1][1]:
            by_chapter[chapter] = "unknown"
        else:
            by_chapter[chapter] = ranked[0][0]
    chapters = sorted(by_chapter)
    current_value = by_chapter[chapters[0]]
    last_value: str | None = None
    last_start: int | None = None
    if current_value != "unknown":
        last_value, last_start = current_value, chapters[0]
    for chapter in chapters[1:]:
        value = by_chapter[chapter]
        if value == current_value:
            continue
        current_value = value
        if value != "unknown":
            last_value, last_start = value, chapter
    return last_value, last_start


def _regime_at_date(in_date: list[PersonMarker]) -> str | None:
    """Regime among the **dated** markers of an entity (C-2/C-3).

    A human decision (`auteur="human"`) wins without a vote, including
    when it erases the regime (`gender` NULL or `unknown` -> `unknown`,
    never re-decided); otherwise the `reduce_gender` vote decides. Nothing is
    invented: without an observation, `None`.
    """
    human = [m for m in in_date if m.auteur == "human"]
    if human:
        last = max(human, key=lambda m: (m.chapter, m.version, m.id or 0))
        return last.gender or "unknown"
    value, _from = reduce_gender(
        [(m.chapter, m.gender or "unknown", 2 if m.evidence else 1) for m in in_date]
    )
    return value


def gender_at_date(
    markers: Sequence[PersonMarker], entity_id: str, chapter_index: int
) -> str | None:
    """Gender regime valid at chapter `chapter_index` (C-3, invariant 3).

    Material: the `kind="gender"` person markers dated no later than the
    requested chapter - never a leak of a later regime (anti-spoiler).
    An `auteur="human"` marker is a **decision** (never re-decided,
    invariant 2): the latest one wins without a vote, including if it
    erases the regime (`gender` NULL -> `unknown`). Otherwise the regime results from
    `reduce_gender` on the remaining votes. Nothing is invented: without an
    observation, `None`.
    """
    return _regime_at_date(
        [
            m
            for m in markers
            if m.kind == "gender"
            and m.entity_id == entity_id
            and m.chapter <= chapter_index
        ]
    )


def genders_at_date(
    markers: Sequence[PersonMarker], chapter_index: int
) -> dict[str, str | None]:
    """Gender regimes per entity at the requested chapter, in **a single sweep**.

    Same semantics as `gender_at_date` (human decision then vote, `None`
    if nothing is observed) for looped rendering (cards, refs, QA): the
    marker sweep is not redone per entity.
    """
    in_date: dict[str, list[PersonMarker]] = {}
    for m in markers:
        if m.kind == "gender" and m.chapter <= chapter_index:
            in_date.setdefault(m.entity_id, []).append(m)
    return {eid: _regime_at_date(ms) for eid, ms in in_date.items()}


class AddressRule(BaseModel):
    """**Directed** address matrix (P9): form used by A toward B, per range.

    T-V distinction (canonical labels `tu` = informal, `vous` = formal);
    the surface markers come from the target language profile. `entity_a` is
    the **speaker**, `entity_b` the addressee (`A -> B : vous`); `niveau`
    refines the register beyond T-V (`familier | neutre | respectueux |
    honorifique`). Append-only.
    """

    id: int | None = None
    entity_a: str
    entity_b: str
    form: str  # "tu" | "vous"
    # P9: register level of the address (`None` = not observed, old line).
    niveau: str | None = None  # familier | neutre | respectueux | honorifique
    from_chapter: int | None = None
    to_chapter: int | None = None
    version: int = 1
    auteur: str = "prepass"  # prepass (extraction) | human (webui) | inherited
    origin_work_id: str | None = None
    origin_ref_id: str | None = None


class RelationEvidence(BaseModel):
    """Evidence of a relation, dated (chapter where it is revealed, invariant 3).

    Quotes are filtered by date by the assembly: an excerpt from
    chapter 200 never enters the prompt of an earlier chapter.
    """

    chapter: int
    quote: str


class EntityRelation(BaseModel):
    """Relation between entities extracted by the pre-pass (append-only).

    The extracted forms (`subject`/`object`) are resolved to `entity_id` by the
    reduce's canonical map - never raw text in the references
    (invariant 1). Versioned per pair (version 1..n) like the address matrix.
    """

    id: int | None = None
    subject_id: str
    object_id: str
    relation: str
    evidence: list[RelationEvidence] = Field(default_factory=list)
    from_chapter: int | None = None
    version: int = 1
    auteur: str = "prepass"  # prepass (extraction) | human (webui) | inherited
    origin_work_id: str | None = None
    origin_ref_id: str | None = None


class SegmentRisk(BaseModel):
    """Translation risk note attached to a segment (append-only).

    Difficulty signal for the window (effort escalation, C2.2) and marker
    shown to the translator. Versioned per segment (version 1..n).
    """

    segment_id: str
    note: str
    chapter_index: int
    version: int = 1
    auteur: str = "prepass"  # prepass (extraction) | human (webui)


class StyleGuide(BaseModel):
    work_id: str
    version: int = 1
    content: dict[str, Any] = Field(default_factory=dict)
    auteur: str = "prepass"  # prepass (extraction) | human (webui) | inherited
    origin_work_id: str | None = None
    origin_ref_id: str | None = None


class Summary(BaseModel):
    work_id: str
    scope: str  # chapter | arc | work
    ref_id: str
    text: str
    version: int = 1


class Bible(BaseModel):
    """Aggregated bible view for context assembly."""

    work_id: str
    version: int
    entities: list[Entity] = Field(default_factory=list)
    aliases: list[Alias] = Field(default_factory=list)
    decisions: list[TermDecision] = Field(default_factory=list)
    facts: list[CharacterFact] = Field(default_factory=list)
    relations: list[EntityRelation] = Field(default_factory=list)
    address_rules: list[AddressRule] = Field(default_factory=list)
    risks: list[SegmentRisk] = Field(default_factory=list)
    person_markers: list[PersonMarker] = Field(default_factory=list)
    style_guide: StyleGuide | None = None
    summaries: list[Summary] = Field(default_factory=list)
    #: Literary series: work summary of the reading source (relation
    #: `sequel`/`same_universe`), **read through** by `load_bible` (never copied).
    #: `ref_id` = ID of the reference work; `prior_kind` carries the nature of the
    #: relation (the context block changes label: continuity vs universe).
    prior_summary: Summary | None = None
    prior_kind: RelationKind | None = None
