"""LLM output schemas of the pre-pass (M1).

These models validate the gateway's structured responses (per-chapter
extraction, style guide, cross review, ambiguous entity merge). They
mirror the versioned extraction schema (`prompts/{version}/extract.json`,
current: v4).
"""

from __future__ import annotations

import json
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from factory.models.bible import EntityType

EntityRole = Literal["protagonist", "antagonist", "secondary", "mention"]
RegisterKind = Literal["formal", "familiar", "martial", "supernatural", "humorous", "mixed"]

_ENTITY_ROLES: frozenset[str] = frozenset(
    ("protagonist", "antagonist", "secondary", "mention")
)


class ExtractedEntity(BaseModel):
    form: str
    type: EntityType
    role: EntityRole
    # C-1 (D-Q1): grammatical gender observed **with the source evidence** -
    # `unknown` by default, never guessed ("unknown rather than invent").
    # `plural` covers collectives (factions, crowds).
    gender: Literal["masculine", "feminine", "neuter", "plural", "unknown"] = "unknown"
    gender_evidence: str = ""
    # D-4: homonym discriminator ("the beggar" / "the emperor") - two
    # identical forms with divergent disambiguators are homonyms,
    # not a single entity.
    disambiguator: str = ""
    # D-4: dated alias link - "this form is an alias of form X",
    # observed in **this** chapter: the chapter of the identity reveal,
    # never the first occurrence of the surface form.
    alias_of: str | None = None

    @field_validator("role", mode="before")
    @classmethod
    def _tolerant_role(cls, value: object) -> object:
        """Normalization tolerance on the `role` field (heuristic hint).

        The model sometimes confuses `type` and `role` (e.g. `role: "place"`); an
        unknown value is normalized to `"mention"` (neutral role) rather than
        failing the whole output - `role` only feeds an ambiguity
        heuristic in the reduce, never a terminology decision. Valid
        values pass through unchanged.
        """
        if isinstance(value, str):
            normalized = value.strip().lower()
            if normalized in _ENTITY_ROLES:
                return normalized
            return "mention"
        return value


class ExtractedRelation(BaseModel):
    subject: str
    object: str
    relation: str
    evidence: str


class ExtractedFact(BaseModel):
    entity: str
    fact: str
    # D-5: structured facets of the card - when non-empty, the fact also
    # sets the status ("dead") or the camp ("Empire") of the entity at its date.
    statut: str = ""
    camp: str = ""


class ExtractedAddress(BaseModel):
    """Address form observed between two entities (T-V distinction, any language).

    `subject`/`object` are **extracted forms** (aliases); `form` is the canonical
    label of the T-V distinction (`tu` = informal, `vous` = formal) - a standard
    linguistics term, independent of the language. The target profile maps these
    labels to its markers (`PolitenessRules.markers`).
    """

    subject: str
    object: str
    form: Literal["tu", "vous"]
    evidence: str = ""
    # C-1: surface honorific used by `subject` toward `object`
    # (e.g. an honorific suffix, "Monsieur") - dated persisted person marker (C-2).
    honorific: str = ""
    # P9: register level of the address, beyond T-V. Observed in the text
    # (honorific, emphasis, distance); "neutre" when nothing emerges.
    niveau: Literal["familier", "neutre", "respectueux", "honorifique"] = "neutre"


class ExtractedSelfRef(BaseModel):
    """Self-designation (C-1): first-person pronoun forms, "je"/"moi" + register."""

    model_config = ConfigDict(populate_by_name=True)

    entity: str
    form: str
    register_info: str = Field(default="", alias="register")


class RegisterInfo(BaseModel):
    dominant: RegisterKind
    notes: str = ""


class RiskNote(BaseModel):
    segment_id: str
    note: str


class ChapterExtraction(BaseModel):
    """Structured output of the extraction of a chapter (role `extractor`)."""

    model_config = ConfigDict(populate_by_name=True)

    entities: list[ExtractedEntity] = Field(default_factory=list)
    relations: list[ExtractedRelation] = Field(default_factory=list)
    facts: list[ExtractedFact] = Field(default_factory=list)
    address_forms: list[ExtractedAddress] = Field(default_factory=list)
    self_refs: list[ExtractedSelfRef] = Field(default_factory=list)
    register_info: RegisterInfo = Field(
        default_factory=lambda: RegisterInfo(dominant="mixed"), alias="register"
    )
    summary: str = ""
    risks: list[RiskNote] = Field(default_factory=list)


class DeltaEntity(BaseModel):
    """Entity surface of the delta sweep (D-9): exact form + type."""

    form: str
    type: EntityType


class DeltaExtraction(BaseModel):
    """Structured output of the entity delta sweep (D-9, role `extractor`).

    Deliberately narrow (a single output): the delta looks for new **forms**,
    not decisions. The type accompanies the form for core
    prioritization (D-8); gender, role and alias links remain out of
    scope (never guessed, never decided here - invariant 2).
    """

    entities: list[DeltaEntity] = Field(default_factory=list)


class StyleGuideContent(BaseModel):
    """Style guide (role `analyst`): voice, tense, register, conventions.

    D-6: `idioms_fixed_expressions` replaces the old zh-specific label
    `chengyu` (tolerant reading of old guides); `address_and_names`
    carries names and address forms (tutoiement, honorifics,
    self-designations).
    """

    voice: str
    tense: str
    register_by_scene: dict[str, str] = Field(default_factory=dict)
    idioms_fixed_expressions: str = ""
    poetry: str = ""
    onomatopoeia: str = ""
    system_messages: str = ""
    address_and_names: str = ""

    @field_validator("register_by_scene", mode="before")
    @classmethod
    def _coerce_register_by_scene(cls, value: object) -> object:
        """Tolerate a dictionary serialized as a JSON string (model output).

        The model sometimes returns ``{"dialogue": "..."}`` as a **string** instead of
        an object; the output remains usable and the guide is stored without
        rejection. A non-JSON string is still rejected by the schema.
        """
        if isinstance(value, str):
            if not value.strip():
                return {}
            try:
                parsed = json.loads(value)
            except json.JSONDecodeError:
                return value
            if isinstance(parsed, dict):
                return parsed
        return value


class ReviewVerdict(BaseModel):
    """Verdict of the cross review (2nd family) on a terminology decision.

    `confirm_keep`: **explicit** confirmation of a keep (`keep`) on
    a common type (faction, technique, item, title, descriptive place) - without
    it, risk-based routing seizes the council even if the reviewer
    agrees (D-N6). Compatibility: responses prior to the field are worth
    `False` by default (no effect on existing verdicts).
    """

    entity_id: str
    agree: bool
    proposed_target_form: str | None = None
    reason: str | None = None
    confirm_keep: bool = False


class ReviewResult(BaseModel):
    verdicts: list[ReviewVerdict] = Field(default_factory=list)


NamingStrategy = Literal["keep", "translate", "transliterate", "hybrid"]


class CouncilDecision(BaseModel):
    """Council decision (role `council`) on a cross-review disagreement.

    Same traceability regime as the namer: the council declares its strategy
    (a value of `NamingStrategy`) and its confidence (0..1), in addition to the target
    form and the justification. A council decision without strategy or
    confidence is invalid at the schema (invariant 2: a decision exists only
    if it has been decided and traced).
    """

    target_form: str = Field(min_length=1)
    strategie: NamingStrategy
    confidence: float = Field(ge=0.0, le=1.0)
    justification: str | None = None


class CouncilVerdict(CouncilDecision):
    """Council arbitration for **one** disagreement, within a batch.

    The `entity_id` ties the decision to its disagreement (never by the order
    of appearance in the response).
    """

    entity_id: str


class CouncilBatchDecision(BaseModel):
    """Council arbitration on a **batch** of disagreements (role `council`).

    One call per disagreement cost 84% of the project's output tokens (225
    measured calls, ~1 900 output tokens for ~540 input): the council
    now arbitrates several disagreements per call. One entry per disagreement,
    identified by `entity_id` - the decision is tied to its disagreement by
    this identifier, never by the order of appearance.
    """

    decisions: list[CouncilVerdict] = Field(default_factory=list)


class TypeResolution(BaseModel):
    """Resolution of a type conflict on the same form (role `analyst`).

    `same_entity`: do the conflicting surfaces designate the same entity?
    A compact group with conflicting types is merged only if `same_entity`
    (validated by the LLM) - otherwise it is split by type. Default `True`: a
    type-only verdict (old format) remains a merge.
    """

    same_entity: bool = True
    type: EntityType
    reason: str | None = None


class AliasVerdict(BaseModel):
    """Unit verdict of a variant pair in a batch (D-3)."""

    short: str
    long: str
    same_entity: bool
    reason: str = ""


class AliasBatchResolution(BaseModel):
    """Batch of containment merge verdicts (D-3: batch processing).

    A batch answers for several pairs at once: the tail of candidates
    is no longer cut by a silent cap (100) - the remainder (pairs
    without verdict, failed batches) is counted and made visible (A-8).
    """

    verdicts: list[AliasVerdict] = Field(default_factory=list)


class EntitySplit(BaseModel):
    """Homonym split validation (D-4): `split` = two entities."""

    split: bool
    reason: str = ""


class CondensedFact(BaseModel):
    """Condensation of a fact fold (D-5): replaces a batch of facts.

    `revealed_at_chapter` = the **largest** chapter of the condensed facts (never
    earlier: a condensation reveals nothing before its sources are
    revealed - invariant 3).
    """

    fact: str
    statut: str = ""
    camp: str = ""
    revealed_at_chapter: int | None = None


class SupersedeLink(BaseModel):
    """Contradiction resolved by the fold (D-5): `replacement` replaces `superseded`."""

    superseded: str
    replacement: str


class FactFold(BaseModel):
    """Output of the per-entity fact fold (D-5): condensation + contradictions.

    `superseded`: the **contradictory** facts (`superseded`) are replaced by
    the surviving fact (`replacement`); the survivor is kept as is, dated
    as at the start.
    """

    condensed: list[CondensedFact] = Field(default_factory=list)
    superseded: list[SupersedeLink] = Field(default_factory=list)


class SummaryFold(BaseModel):
    """Summary reduction (role `analyst`): chapter -> arc -> work."""

    summary: str


class NamingDecision(BaseModel):
    """Editorial naming decision of an entity (role `namer`, D-N2).

    The namer decides the entities that no mechanical rule has decided
    (profiles outside zh/ja). Explicit strategy - never an implicit "identity"
    fallback (D-N1): an entity absent from the response remains **undecided**.
    """

    entity_id: str
    strategie: NamingStrategy
    target_form: str = Field(min_length=1)
    short_form: str | None = None
    confidence: float = Field(ge=0.0, le=1.0)
    justification: str = Field(min_length=1)


class NamingBatch(BaseModel):
    """Output of the namer on a batch of entities without a mechanical decision (role `namer`)."""

    decisions: list[NamingDecision] = Field(default_factory=list)
