"""Webui: pydantic schemas of the API (OpenAPI contract)."""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from factory.db.qa_payload import decode_qa_payload
from factory.translation_policy import PolicyValue


class Role(StrEnum):
    """Webui roles (section 5 of the plan): increasing admin > editor > reader."""

    ADMIN = "admin"
    EDITOR = "editor"
    READER = "reader"


ROLE_RANK: dict[Role, int] = {Role.READER: 0, Role.EDITOR: 1, Role.ADMIN: 2}


class MeasurementPolicyIn(BaseModel):
    """Measurement conventions of a PUT, one value per dimension.

    Each dimension is optional: a client that provides only part of them
    keeps the already stored values (backward compatibility). ``original``
    keeps the source unit without conversion (li, chi, cun, jin, liang, du...).
    """

    distance: Literal["metric", "imperial", "original"] | None = None
    weight: Literal["metric", "imperial", "original"] | None = None
    volume: Literal["metric", "imperial", "original"] | None = None
    area: Literal["metric", "imperial", "original"] | None = None
    speed: Literal["metric", "imperial", "original"] | None = None
    temperature: Literal["celsius", "fahrenheit", "original"] | None = None


class MeasurementPolicyOut(BaseModel):
    """Effective measurement conventions: all dimensions present."""

    distance: Literal["metric", "imperial", "original"] = "original"
    weight: Literal["metric", "imperial", "original"] = "original"
    volume: Literal["metric", "imperial", "original"] = "original"
    area: Literal["metric", "imperial", "original"] = "original"
    speed: Literal["metric", "imperial", "original"] = "original"
    temperature: Literal["celsius", "fahrenheit", "original"] = "original"


class TranslationPolicyIn(BaseModel):
    """Translation policy as input: optional sections, merged.

    An absent field (or ``null``) keeps the stored value. A legacy client
    that sends only the names therefore does not reset measurements to ``original``
    nor the time convention to ``auto``.
    """

    characters: PolicyValue | None = None
    organizations: PolicyValue | None = None
    places: PolicyValue | None = None
    measurements: MeasurementPolicyIn | None = None
    times: Literal["auto", "12h", "24h"] | None = None


class TranslationPolicyOut(BaseModel):
    """Effective policy + provenance of a possible series inheritance."""

    characters: PolicyValue = PolicyValue.AUTO
    organizations: PolicyValue = PolicyValue.AUTO
    places: PolicyValue = PolicyValue.AUTO
    measurements: MeasurementPolicyOut = Field(default_factory=MeasurementPolicyOut)
    #: Effective time convention (``auto`` = resolved by the target language).
    times: Literal["auto", "12h", "24h"] = "auto"
    origin: str | None = None
    origin_title: str | None = None
    #: UTC timestamp of the last explicit confirmation (successful PUT).
    #: ``None`` = never confirmed. Metadata, outside the policy JSON and
    #: any fingerprint: invalidates nothing.
    confirmed_at: datetime | None = None


def default_translation_policy_out() -> TranslationPolicyOut:
    """Default policy (``auto`` everywhere) for works without a column."""
    return TranslationPolicyOut()


class UserOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    username: str
    role: Role
    is_active: bool
    must_change_password: bool
    created_at: datetime
    last_login_at: datetime | None = None
    theme: str | None = None


class LoginRequest(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=256)


class LoginResponse(BaseModel):
    user: UserOut
    csrf_token: str


class PasswordChangeRequest(BaseModel):
    current_password: str = Field(min_length=1, max_length=256)
    new_password: str = Field(min_length=8, max_length=256)


class ThemeUpdateRequest(BaseModel):
    """Webui theme preference: `dark`/`light`, or `null` to follow the browser."""

    theme: Literal["dark", "light"] | None = None


class UserCreateRequest(BaseModel):
    username: str = Field(min_length=3, max_length=64, pattern=r"^[A-Za-z0-9_.-]+$")
    password: str = Field(min_length=8, max_length=256)
    role: Role = Role.READER


class UserUpdateRequest(BaseModel):
    role: Role | None = None
    is_active: bool | None = None
    password: str | None = Field(default=None, min_length=8, max_length=256)
    must_change_password: bool | None = None


class AuditLogOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    user_id: int | None
    action: str
    entity_type: str | None
    entity_id: str | None
    detail: dict[str, Any] | None
    created_at: datetime


class ConfigDriftOut(BaseModel):
    """Deprecated corpus of a work (D-M24): visual marking, optional rerun."""

    deprecated: bool
    stale_segments: int
    stale_chapters: int
    current_specs: list[str]
    stale_specs: list[dict[str, Any]]


class JobOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    work_id: str
    stage: str
    status: str
    params: dict[str, Any] | None = None
    progress: dict[str, Any] | None = None
    result: dict[str, Any] | None = None
    error: str | None = None
    triggered_by: str | None = None
    started_at: datetime | None = None
    finished_at: datetime | None = None


class JobCreateRequest(BaseModel):
    stage: str = Field(min_length=1, max_length=32)
    params: dict[str, Any] | None = None
    # Explicit stop of conflicting active jobs before launch (confirmed
    # by the interface) - refused if one of them runs in another process.
    stop_active: bool = False
    # Jobs **confirmed** by the operator (the set of displayed conflicts):
    # a conflict that appeared in the meantime is never stopped without confirmation.
    stop_job_ids: list[int] | None = Field(default=None, max_length=50)


class RerunRequest(BaseModel):
    force: bool = False
    stop_active: bool = False
    stop_job_ids: list[int] | None = Field(default=None, max_length=50)


class StopRequest(BaseModel):
    """Stop: `force` closes a `stopping` row without waiting for the executor."""

    force: bool = False


class JobConflictOut(BaseModel):
    """Active job that locks the launch of a stage ("stop and launch" dialog)."""

    id: int
    stage: str
    status: str
    triggered_by: str | None = None
    # False: executed by another process - cooperative stop, never a
    # forced resume behind (the lock is kept until it takes effect).
    hard_stoppable: bool


class WorkRelationOut(BaseModel):
    """Series relation declared by a work (sequel / same universe / prequel)."""

    model_config = ConfigDict(from_attributes=True)

    id: int | None = None
    work_id: str
    related_work_id: str
    kind: str  # sequel | same_universe | prequel
    related_title: str | None = None


class WorkRelationCreate(BaseModel):
    related_work_id: str = Field(min_length=1, max_length=32)
    kind: Literal["sequel", "same_universe", "prequel"]


class InheritanceReportOut(BaseModel):
    """Inheritance report of a relation (what is copied, skipped, diverged)."""

    related_work_id: str
    kind: str  # sequel | same_universe | prequel
    entities: int = 0
    aliases: int = 0
    decisions: int = 0
    facts: int = 0
    relations: int = 0
    address_rules: int = 0
    style_versions: int = 0
    skipped: int = 0
    diverged: int = 0
    summary_ref: str | None = None
    summary_version: int | None = None


class InheritanceRefreshOut(BaseModel):
    reports: list[InheritanceReportOut] = Field(default_factory=list)
    copied: int = 0
    stale_chapters: list[int] = Field(default_factory=list)


class TranslationStatsOut(BaseModel):
    """Published translation statistics per work (ablation, `docs/rapport.md` section 6).

    Scope: **current** published rows (`accepted`/`flagged`, one per
    segment). The producer of a row is classified by spec: `second_chance`
    (specs of the `second_chance_translator` role actually logged in
    `llm_calls` on the work's runs), `human` (manual edit), otherwise
    `translator` (repairs carry the translator spec: same role).
    "Flagged originals" (`flagged_original`) = translator rows still
    flagged + segments published by the second chance (it only runs on
    flagged windows); `second_chance_repair_pct` is the ratio
    `second_chance_repaired / flagged_original`, served as is so that
    consumers never redefine its denominator.
    """

    performed: int = 0
    flagged: int = 0
    flagged_pct: float = 0.0
    translator_performed: int = 0
    translator_flagged: int = 0
    translator_flagged_pct: float = 0.0
    second_chance_used: int = 0
    second_chance_repaired: int = 0
    flagged_original: int = 0
    second_chance_repair_pct: float = 0.0


class WorkOut(BaseModel):
    id: str
    title: str
    source_language: str
    target_language: str
    chapter_count: int
    chapter_status: dict[str, int]
    cost_usd: float
    bible_version: int | None = None
    active_jobs: int
    archived_at: datetime | None = None
    relations: list[WorkRelationOut] = Field(default_factory=list)
    translations: TranslationStatsOut = Field(default_factory=TranslationStatsOut)
    translation_policy: TranslationPolicyOut = Field(
        default_factory=default_translation_policy_out
    )


class WorkDetailOut(WorkOut):
    jobs: list[JobOut]
    stages: dict[str, str]


class AliasOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int | None = None
    alias_form: str
    from_chapter: int | None = None
    to_chapter: int | None = None
    frequency: int = 0
    version: int = 1
    auteur: str = "prepass"


class DecisionVersionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    version: int
    target_form: str
    strategie: str | None = None
    justification: str | None = None
    valid_from_chapter: int | None = None
    valid_to_chapter: int | None = None
    auteur: str
    #: Confidence declared by the namer (N5, migration `0020`): `None` for a
    #: mechanical decision, a council correction or a human edit.
    confidence: float | None = None
    created_at: datetime | None = None


class DecisionDiffOut(BaseModel):
    from_version: int | None
    to_version: int
    changes: dict[str, dict[str, Any]]


class EntityOut(BaseModel):
    id: str
    type: str
    canonical_form: str
    first_chapter: int | None = None
    revealed_at_chapter: int | None = None
    frequency: int = 0
    # C-5: editable gender (current regime) and narrative role (D-8).
    gender: str | None = None
    gender_from_chapter: int | None = None
    role: str | None = None
    aliases: list[AliasOut] = []
    current_decision: DecisionVersionOut | None = None


class EntityDetailOut(EntityOut):
    decision_history: list[DecisionVersionOut] = []
    diffs: list[DecisionDiffOut] = []
    facts: list[FactOut] = []
    address_rules: list[AddressRuleOut] = []


class EntityOccurrenceOut(BaseModel):
    """A source occurrence of an entity, anchored in an excerpt (read-only).

    `excerpt[match_start:match_end] == form`: the anchors are relative to
    the excerpt, not to the segment (narrative text stays bounded).
    """

    segment_id: str
    chapter_index: int
    chapter_title: str | None = None
    segment_index: int
    form: str
    excerpt: str
    match_start: int
    match_end: int
    translation_text: str | None = None
    translation_status: str | None = None


class EntityOccurrencesOut(BaseModel):
    """Page of source usage examples of an entity (W3/W6, read-only).

    `total` is capped (`truncated` signals the bound was reached); the results
    are paginated and capped per chapter.
    """

    entity_id: str
    canonical_form: str
    total: int
    truncated: bool = False
    limit: int
    offset: int
    items: list[EntityOccurrenceOut] = []


class BibleQualityIssueOut(BaseModel):
    """A bible data defect (read-only, warning).

    `sample_chapters` is a bounded sample of chapters (never a full
    list), `occurrence_count` a measure of the affected surface. No source
    text is transmitted: only the short `message` label is.
    """

    code: str
    severity: str
    entity_id: str
    canonical_form: str
    target_form: str | None = None
    alias_form: str | None = None
    chapter_from: int | None = None
    chapter_to: int | None = None
    occurrence_count: int = 0
    sample_chapters: list[int] = []
    message: str


class BibleQualityOut(BaseModel):
    """Bounded bible data quality report (read-only).

    `counts_by_code`/`counts_by_severity` apply to the rendered `issues` (the
    list is capped); `truncated` signals that a bound was reached.
    """

    work_id: str
    issues: list[BibleQualityIssueOut] = []
    counts_by_code: dict[str, int] = {}
    counts_by_severity: dict[str, int] = {}
    truncated: bool = False


class TermReviewRequest(BaseModel):
    """Modified decision to submit to the reviewer (preview, **without writing**).

    Each absent field keeps the value of the current decision. The reviewer
    (and the council) only produce an opinion: no decision is written
    (D-N8, a human edit is not re-decided by the machine). The validity
    dates are not re-read: the verdict bears on the form, the strategy
    and the justification.
    """

    target_form: str | None = Field(default=None, min_length=1, max_length=512)
    strategie: str | None = Field(default=None, max_length=256)
    justification: str | None = Field(default=None, max_length=4000)


class TermReviewOut(BaseModel):
    """Bounded verdict of the reviewer on a decision (report only, D-N8).

    `council_target_form`/`council_justification` are set only if the
    council was consulted and decided. `llm_call_id`/`reviewer_model` carry the
    provenance of the review (invariant 9).
    """

    entity_id: str
    agree: bool
    proposed_target_form: str | None = None
    reason: str | None = None
    confirm_keep: bool = False
    council_target_form: str | None = None
    council_justification: str | None = None
    reviewer_model: str
    llm_call_id: int | None = None


class BibleOut(BaseModel):
    work_id: str
    version: int
    entities: list[EntityOut] = []
    style_guide: dict[str, Any] | None = None
    style_version: int | None = None
    style_auteur: str | None = None
    address_rules: list[AddressRuleOut] = []
    relations: list[RelationOut] = []
    # C-5: entities without a decided gender (never guessed) - webui indicator.
    unknown_gender_count: int = 0


class SeriesBibleRelationOut(BaseModel):
    """A declared relation inside the series component (read-only)."""

    work_id: str
    related_work_id: str
    kind: str


class SeriesBibleWorkOut(BaseModel):
    """Progress and provenance counts of one work in a series (read-only)."""

    id: str
    title: str
    source_language: str
    target_language: str
    chapter_count: int = 0
    chapter_status: dict[str, int] = {}
    bible_version: int | None = None
    archived_at: datetime | None = None
    inherited_decisions: int = 0
    local_decisions: int = 0
    undecided_entities: int = 0


class SeriesBibleEntryOut(BaseModel):
    """One current entity decision in a series work, with its provenance.

    `inherited` is true only for `auteur="inherited"`; `origin_work_id` and
    `origin_ref_id` are the stable ids of the source work and source row.
    """

    work_id: str
    entity_id: str
    canonical_form: str
    type: str
    target_form: str | None = None
    strategie: str | None = None
    auteur: str | None = None
    inherited: bool = False
    origin_work_id: str | None = None
    origin_ref_id: str | None = None
    origin_work_title: str | None = None
    version: int | None = None


class SeriesBibleOut(BaseModel):
    """Grouped, read-only bible view of the series containing a work (S12.3)."""

    series_key: str
    focus_work_id: str
    works: list[SeriesBibleWorkOut] = []
    entries: list[SeriesBibleEntryOut] = []
    relations: list[SeriesBibleRelationOut] = []
    total_entries: int = 0
    limit: int = 500
    offset: int = 0
    truncated: bool = False


class DecisionEditRequest(BaseModel):
    expected_version: int = Field(ge=0)
    target_form: str = Field(min_length=1, max_length=512)
    strategie: str | None = Field(default=None, max_length=256)
    justification: str | None = Field(default=None, max_length=4000)
    valid_from_chapter: int | None = Field(default=None, ge=1)
    valid_to_chapter: int | None = Field(default=None, ge=1)
    invalidate: bool = True
    reason: str | None = Field(default=None, max_length=512)


class ImpactOut(BaseModel):
    stale_chapters: list[int]
    chapter_count: int
    segment_count: int


class RenameEntityOut(BaseModel):
    """Entity selected for renaming (N7 identity, N6 undecided)."""

    entity_id: str
    canonical_form: str
    #: Current target form (`identity`); `None`: the entity has no decision
    #: (`undecided`) - the future form is unknown before the namer.
    target_form: str | None = None
    version: int


class RenamePreviewOut(BaseModel):
    """Renaming preview (N7/N6): selection + impact, **without writing**.

    The upper bound of the simulated impact precedes any write; the renaming
    itself is the `rename` job (same queue as the other stages).
    """

    selected: int
    entities: list[RenameEntityOut] = Field(default_factory=list)
    chapter_count: int = 0
    segment_count: int = 0
    stale_chapters: list[int] = Field(default_factory=list)


class ProposalsApplyRequest(BaseModel):
    """Bulk ratification of the namer proposals (N6, Bible screen).

    `entity_ids`: restricts the scope; `None` = all current namer
    proposals of the work. `expected_versions`: versions **returned
    by the preview** (`GET /bible/proposals`) - a proposal absent from the
    card or whose version moved since the preview is discarded (`skipped`),
    never ratified without the reviewer's knowledge. An **empty** card (`{}`) discards
    everything; omitting it falls back to the lock of the current snapshot (programmatic
    call).
    """

    entity_ids: list[str] | None = Field(default=None, max_length=1000)
    expected_versions: dict[str, int] | None = Field(default=None)
    invalidate: bool = True
    reason: str | None = Field(default=None, max_length=512)


class ProposalsApplyOut(BaseModel):
    """Outcome of the ratification: ratified/discarded proposals + impact."""

    applied: int
    skipped: int
    impact: ImpactOut | None = None


class DecisionEditOut(BaseModel):
    decision: DecisionVersionOut
    impact: ImpactOut | None = None


class SynonymRequest(BaseModel):
    context: str = Field(default="", max_length=8000)


class SynonymCandidateOut(BaseModel):
    form: str
    justification: str


class SynonymsOut(BaseModel):
    candidates: list[SynonymCandidateOut]
    model: str | None = None


class SynonymMultiRequest(BaseModel):
    """Multi-model request: context + optional explicit selection.

    Without `model_ids`, every active model on an available backend is
    queried. An empty list is an explicit empty selection (refused) - it
    does not mean "all".
    """

    context: str = Field(default="", max_length=8000)
    model_ids: list[int] | None = Field(default=None, max_length=100)


class SynonymProposalOut(BaseModel):
    """Result of a model: candidates, provenance and cost, or isolated error."""

    model_id: int
    model_name: str
    backend_id: str
    backend_name: str
    candidates: list[SynonymCandidateOut]
    cost_usd: float | None = None
    latency_ms: int = 0
    cached: bool = False
    error: str | None = None


class SynonymsMultiOut(BaseModel):
    proposals: list[SynonymProposalOut]


class TranslationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    attempt: int
    texte: str
    model: str | None = None
    status: str
    context_hash: str
    prompt_version: str | None = None
    bible_version: int | None = None
    created_at: datetime
    # J4 (plan section 2.3): produced by an earlier version of the prompt -
    # content fingerprint outside the current effective fingerprints.
    prompt_outdated: bool = False


class QaOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    kind: str
    checks: Any = None
    score: float | None = None
    #: Score protocol version (`qa/routing.SCORE_VERSION`, migration
    #: `0021`): `None` = historical score. Comparisons (original vs
    #: proposal) are valid only at identical version - never a delta between
    #: two scoring protocols.
    score_version: str | None = None
    verdict: str | None = None
    judge_model: str | None = None

    @field_validator("checks", mode="before")
    @classmethod
    def _parse_checks(cls, value: Any) -> Any:
        """`qa_results.checks` native JSON, or historical text: return an object."""
        return decode_qa_payload(value)


class FlagReasonOut(BaseModel):
    """Readable reason for a `flagged` status (review).

    `code` is stable and ASCII: the interface translates it, `detail` carries
    only a control name, an MQM category or a threshold value. `expected`
    and `quote` carry **short review snippets** (expected bible form,
    stray token or judge quote): never a prompt, a secret
    nor the full source/target text. The `factory.web.flag_reasons` helper is the
    only source of these rows.
    """

    source: Literal["status", "deterministic", "judge", "confidence", "minor_count"]
    code: str
    severity: str | None = None
    segment_id: str | None = None
    confidence: float | None = None
    count: int | None = None
    detail: str | None = None
    expected: str | None = None
    quote: str | None = None


class SegmentOut(BaseModel):
    id: str
    index: int
    type: str
    source_text: str
    char_count: int
    translation: TranslationOut | None = None
    history: list[TranslationOut] = []
    qa: list[QaOut] = []
    #: QA of the translation **replaced** by a pending proposal (previous
    #: final row): used for comparing scores in review.
    original_qa: list[QaOut] = []
    #: Flag reasons, deterministic and bounded (empty outside `flagged` status).
    flag_reasons: list[FlagReasonOut] = []
    #: Derived flag level: `blocking` only if a blocking deterministic check
    #: failed (repair authorized); `warning` otherwise (advisory judge,
    #: uncalibrated checks). `None` outside `flagged` status:
    #: `translations.status` stays binary (compatibility).
    flag_severity: str | None = None


class ProposalStatusOut(BaseModel):
    """Status of a proposal (draft): evaluated or awaiting the judge.

    Lightweight probe for review - the bilingual view is not reloaded in a
    loop during out-of-request evaluation.
    """

    segment_id: str
    evaluated: bool


class AiProposalRequest(BaseModel):
    """Model chosen for an AI proposal of a segment (active instance)."""

    model: int = Field(gt=0)


class AiProposalOut(BaseModel):
    """Non-persisted AI proposal: alternative text and call provenance.

    `cached` signals a reuse of the idempotency cache (no LLM request
    emitted). `reasoning_fallback` signals that the reasoning levers of the
    translator role were not compatible with the published profile of the chosen
    model: the call went out **without** reasoning, never with an incompatible
    lever. No prompt or secret is exposed.
    """

    text: str
    model: str
    model_label: str
    latency_ms: int
    cost_usd: float
    thinking: bool | None = None
    cached: bool
    reasoning_fallback: bool = False
    reasoning_note: str | None = None


class ChapterOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    index: int
    title: str | None = None
    char_count: int
    segment_count: int
    status: str


class ExpressionOut(BaseModel):
    """Expression (bible entity) detected in a source segment (W9)."""

    entity_id: str | None = None
    canonical_form: str | None = None
    form: str
    occurrences: int = 1
    target_form: str | None = None
    decision_version: int | None = None
    auteur: str | None = None


class ExpressionUsageOut(BaseModel):
    """An occurrence of the expression in the work, with its final translation."""

    segment_id: str
    chapter_index: int
    segment_index: int
    source_text: str
    translation_text: str | None = None
    translation_status: str | None = None
    flagged: bool = False


class ExpressionUsagesOut(BaseModel):
    """Usage context of an expression in the work (review)."""

    expression: str
    entity: ExpressionOut | None = None
    total: int
    limit: int
    offset: int
    items: list[ExpressionUsageOut] = []


class SegmentEditRequest(BaseModel):
    texte: str | None = Field(default=None, min_length=1)
    #: `rejected` only discards a pending proposal (never text).
    status: Literal["accepted", "flagged", "rejected"] | None = None
    reason: str | None = Field(default=None, max_length=512)
    #: Two-step review: the proposal is created as `draft` and submitted
    #: to the judge (deterministic + MQM) before any definitive acceptance.
    evaluate: bool = False
    #: Optimistic lock (BF-12): identifier of the translation displayed by
    #: the user. When provided, it must be that of the current row - otherwise
    #: conflict (409) **before** any supersession: never a silent
    #: overwrite of a newer version (re-translation, concurrent edit).
    expected_translation_id: int | None = None


class ChapterRetranslateRequest(BaseModel):
    force: bool = False


class AuditFindingOut(BaseModel):
    kind: str
    #: Severity G-4: only localized `blocking` findings reopen a translation.
    severity: str = "warning"
    entity_id: str | None = None
    segment_id: str | None = None
    details: str = ""


class AuditFindingRecordOut(BaseModel):
    """Persisted audit round (G-1) - append-only, never rewritten."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    round: int
    kind: str
    severity: str
    entity_id: str | None = None
    segment_id: str | None = None
    details: str = ""
    status: str
    created_at: datetime


class InvalidateOut(BaseModel):
    stale_chapters: list[int]
    segment_count: int


class ExportRequest(BaseModel):
    glossary: bool = True
    # "Notes" appendix (E-5): paratext removed at ingestion, not translated.
    notes: bool = False
    # Relative to the artifact store (never an arbitrary path, W6.4).
    output_dir: str | None = Field(default=None, max_length=256)


class GlossaryEntryOut(BaseModel):
    source_form: str
    target_form: str
    entity_id: str
    entity_type: str
    strategie: str | None = None
    auteur: str
    inherited: bool
    origin_work_id: str | None = None
    origin_ref_id: str | None = None


class GlossaryExportOut(BaseModel):
    schema_version: int
    work_id: str
    source_language: str
    target_language: str
    label: str
    entry_count: int
    own_count: int
    inherited_count: int
    entries: list[GlossaryEntryOut]


class LlmRoleCostOut(BaseModel):
    role: str
    calls: int
    input_tokens: int
    output_tokens: int
    cost_usd: float


class LlmCallsOut(BaseModel):
    total_calls: int
    total_cost_usd: float
    by_role: list[LlmRoleCostOut]


class RoleConfigOut(BaseModel):
    role: str
    model: str
    spec: str
    thinking: bool | None = None
    reasoning_effort: str | None = None
    reasoning_budget: int | None = None
    max_token: int | None = None
    temperature: float | None = None


class LlmConfigOut(BaseModel):
    base_url: str
    timeout_s: float
    max_concurrency: int
    prompts_version: str
    models_version: str | None = None
    # Ready configuration: the 9 roles are assigned in the database (D-M29, no more
    # file fallback) - explicit banner in the UI otherwise.
    config_ready: bool = False
    # Dev/test mode active (`dev_override_model` set, D-M13) - "dev/test mode"
    # banner without exposing the settings (admin).
    dev_mode: bool = False
    roles: list[RoleConfigOut]


class LlmTestRequest(BaseModel):
    role: str = Field(min_length=1, max_length=32)


class LlmTestOut(BaseModel):
    ok: bool
    role: str
    model: str | None = None
    latency_ms: int | None = None
    cost_usd: float | None = None
    response: str | None = None
    error: str | None = None


# ------------------------------------------------- LLM admin area (M3, section 6)


class BackendOut(BaseModel):
    """LLM backend - **never** the key (D-M11): `key_set` + hint.

    `extra_headers` follows the same regime: `{name: hint}` - the values are
    credentials (D-M21), encrypted at rest and never returned.
    """

    id: str
    name: str
    provider: str
    protocol: str
    base_url: str
    key_set: bool
    key_hint: str | None = None
    extra_headers: dict[str, str] | None = None
    timeout_s: float
    max_concurrency: int
    # Backend rate (calls/s): `None` = inherit the global setting, 0 = unlimited.
    rate_limit_per_second: float | None = None
    enabled: bool
    created_at: datetime | None = None
    updated_at: datetime | None = None


class BackendCreateRequest(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    provider: str = Field(min_length=1, max_length=64)
    protocol: str = Field(default="openai_chat", max_length=32)
    base_url: str = Field(min_length=1, max_length=512)
    api_key: str | None = Field(default=None, max_length=512)
    extra_headers: dict[str, str] | None = None
    timeout_s: float = Field(default=600.0, gt=0)
    max_concurrency: int = Field(default=0, ge=0)
    rate_limit_per_second: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    enabled: bool = True


class BackendUpdateRequest(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    provider: str | None = Field(default=None, min_length=1, max_length=64)
    protocol: str | None = Field(default=None, max_length=32)
    base_url: str | None = Field(default=None, min_length=1, max_length=512)
    api_key: str | None = Field(default=None, max_length=512)
    clear_api_key: bool = False
    extra_headers: dict[str, str] | None = None
    timeout_s: float | None = Field(default=None, gt=0)
    max_concurrency: int | None = Field(default=None, ge=0)
    rate_limit_per_second: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    clear_rate_limit: bool = False
    enabled: bool | None = None


class BackendTestOut(BaseModel):
    ok: bool
    latency_ms: int | None = None
    models_listed: int | None = None
    error: str | None = None


class ProviderPresetOut(BaseModel):
    """Known backend offered by the "Backends" screen (D-M30)."""

    id: str
    label: str
    kind: str
    provider: str
    base_url: str
    protocols: list[str]
    key_required: bool
    endpoint_editable: bool


class ReasoningCompatibilityOut(BaseModel):
    """Compatibility of a model with the reasoning bound guard.

    `status`: `compatible` (hard bound or reliable toggle), `indicative`
    (effort only, soft bound) or `incompatible` (unknown profile or
    reasoning forced). `reason` is a stable key translated by the UI.

    `bound_kind` carries the common backend/UI vocabulary: `hard` (token budget,
    graduated bound), `indicative` (effort, soft bound), `on_off`
    (reliable toggle: reasoning enabled **unbounded**, never "bounded") or
    `none`. `can_bound_reasoning` is true only for a graduated bound (`hard`);
    `hard_bound` stays exposed for backward compatibility.
    """

    status: str
    profile: str | None = None
    hard_bound: bool = False
    can_disable: bool = False
    reason: str = ""
    bound_kind: str = "none"
    can_bound_reasoning: bool = False


class ModelOut(BaseModel):
    backend_id: str
    model_name: str
    source: str
    # Added to the instance (admin choice) vs candidate discovered at catalog
    # listing - only `active` models are offered to the roles.
    active: bool = True
    context_window: int | None = None
    supports_structured_output: bool | None = None
    # Thinking profile **published** by the provider: the active mode
    # (thinking / effort / budget) now lives on the role.
    reasoning_options: dict[str, Any] | None = None
    # Bound guard: can the model bound its reasoning?
    reasoning_compatibility: ReasoningCompatibilityOut | None = None
    fetched_at: datetime | None = None
    # SDK card (`model_cost` registry, D-M6): context and costs **read
    # only** - off-map / local: `None` and cost 0 $ (D-M22).
    sdk_card: dict[str, Any] | None = None
    # Metadata card **published** by the provider (listing): context and
    # indicative prices displayed as is. Displayed price != counted cost: the
    # budget stays on the SDK card (D-M22).
    published_card: dict[str, Any] | None = None


class ModelUpsertRequest(BaseModel):
    model_name: str = Field(min_length=1, max_length=256)
    source: str = Field(default="manual", max_length=16)
    # Present in the request = changed; absent = kept value (creation:
    # added to the instance, therefore active). `false` removes the model from the
    # role selection without deleting it.
    active: bool = True
    context_window: int | None = Field(default=None, gt=0)
    supports_structured_output: bool | None = None
    reasoning_options: dict[str, Any] | None = None


class ModelsRefreshOut(BaseModel):
    """Provider catalog listing - records **inactive candidates**.

    `discovered` counts the new recorded candidates; they only join
    the instance (and the role selection) after an explicit add.
    """

    backend_id: str
    models: list[str]
    discovered: int
    latency_ms: int


class ModelDeleteOut(BaseModel):
    """Deletion of a model - `unassigned_roles` lists the unassigned roles.

    Warning: deletion stays **allowed**; the assignments of the affected
    roles are removed with the model (they become "to assign" again) and are
    reported here, in the UI as well as in the audit.
    """

    model_name: str
    unassigned_roles: list[str]


class RoleAssignmentOut(BaseModel):
    """Assignment of a model to a role + guide card (appendix 2, section 6.2)."""

    role: str
    backend_id: str | None = None
    model: str | None = None
    spec: str | None = None
    thinking: bool | None = None
    reasoning_effort: str | None = None
    reasoning_budget: int | None = None
    max_token: int | None = None
    temperature: float | None = None
    effort_ladder: list[str] = []
    output_mode: str = "tool_call"
    guide_key: str = ""
    assigned: bool = False
    #: Optional role (`namer`): fallback displayed when the role is not assigned.
    fallback: str | None = None


class RoleSaveRequest(BaseModel):
    backend_id: str = Field(min_length=1, max_length=64)
    model: str = Field(min_length=1, max_length=256)
    max_token: int | None = Field(default=None, gt=0)
    temperature: float | None = Field(default=None, ge=0, le=2, allow_inf_nan=False, strict=True)
    # Reasoning levers of the **role** (migration 0030): `None` = no
    # explicit setting (provider default). Cross-validated with the published
    # profile of the model in `config_store.save_role` (explicit 400).
    thinking: bool | None = None
    reasoning_effort: str | None = Field(default=None, max_length=16)
    reasoning_budget: int | None = Field(default=None, gt=0)
    effort_ladder: list[str] | None = None
    output_mode: str = Field(default="tool_call", max_length=16)
    reason: str | None = Field(default=None, max_length=255)


class RoleImpactOut(BaseModel):
    role: str
    current_spec: str | None = None
    new_spec: str
    changed: bool
    segments: int
    chapters: int
    global_impact: bool
    message: str


class ModelPlanSelectionIn(BaseModel):
    """Model chosen for a plan slot (backend + provider identifier).

    `thinking` is tri-state: `null`/observed = inherit (do not change the role),
    `true` = force reasoning, `false` = cut it (the reasoning levers of the
    role are then cleared on application).
    """

    backend_id: str = Field(min_length=1, max_length=64)
    model: str = Field(min_length=1, max_length=256)
    thinking: bool | None = None


class ModelPlanSaveRequest(BaseModel):
    """Body of `PUT /api/llm/model-plan` - inert (no role written).

    The body is authoritative: an absent slot (or `null`) clears its selection,
    and omitted overrides are lifted. An unknown slot or role is refused
    (400), never silently ignored.
    """

    slots: dict[str, ModelPlanSelectionIn | None] = Field(default_factory=dict)
    overrides: dict[str, bool] = Field(default_factory=dict)


class ModelPlanSelectionOut(BaseModel):
    backend_id: str
    model: str
    #: Tri-state of the slot: `None` = inherit, `True` = on, `False` = off.
    thinking: bool | None = None
    family: str | None = None
    #: Is the model still recorded and added to the instance?
    available: bool = True
    reasoning_options: dict[str, Any] | None = None
    reasoning_compatibility: ReasoningCompatibilityOut | None = None
    #: **Graduated** bound of reasoning (budget_tokens only); false for
    #: `toggle` (on/off only) and `effort` (indicative) - the UI displays
    #: "on/off only" and never says "bound" for a toggle.
    can_bound_reasoning: bool = False


class ModelPlanSlotOut(BaseModel):
    id: str
    label_key: str
    qualities: list[str] = []
    roles: list[str] = []
    optional: bool = False
    #: Fallback slot (second chance not set -> `main`).
    fallback_slot: str | None = None
    selected: ModelPlanSelectionOut | None = None


class ModelPlanWarningOut(BaseModel):
    """Plan warning or error; `code` is stable and translated by the UI."""

    code: str
    severity: Literal["warning", "error"] = "warning"
    slot_id: str | None = None
    role: str | None = None
    message: str
    guidance: str | None = None


class ModelPlanRoleOut(BaseModel):
    """State of a role with respect to the plan (read-only)."""

    role: str
    slot_id: str
    overridden: bool = False
    backend_id: str | None = None
    model: str | None = None
    #: Thinking currently stored on the role (`None` = no setting).
    thinking: bool | None = None
    planned_backend_id: str | None = None
    planned_model: str | None = None
    #: Thinking projected by the plan slot (`None` = inherit/do not change).
    planned_thinking: bool | None = None
    planned_slot_id: str | None = None
    matches_plan: bool = False


class ModelPlanOut(BaseModel):
    slots: list[ModelPlanSlotOut] = []
    overrides: dict[str, bool] = {}
    roles: list[ModelPlanRoleOut] = []
    warnings: list[ModelPlanWarningOut] = []
    second_chance_guidance: str = ""


class ModelPlanApplyOut(BaseModel):
    applied_roles: list[str] = []
    skipped_roles: list[str] = []
    impacts: list[RoleImpactOut] = []
    warnings: list[ModelPlanWarningOut] = []


class SettingSchemaOut(BaseModel):
    """Metadata of a setting - the admin form is generated from this."""

    key: str
    kind: str
    default: Any
    value: Any
    minimum: float | None = None
    maximum: float | None = None
    choices: list[str] = []
    order: int = 0
    restart: bool = False
    label_key: str
    help_key: str


class SettingsOut(BaseModel):
    settings: list[SettingSchemaOut]


class SettingSaveRequest(BaseModel):
    value: Any


class CatalogModelOut(BaseModel):
    #: Stable key of the `llm_models` row - target of AI proposals.
    id: int
    model_name: str
    source: str
    backend_id: str
    known: bool
    # Effective availability of structured output (published, otherwise SDK
    # card) - the Roles page depends on it for its `json_schema` default (D-M16).
    supports_structured_output: bool | None = None
    # Published profile (type, effort values, budget bounds): the Roles page
    # bounds the role's reasoning levers on it (migration 0030).
    reasoning_options: dict[str, Any] | None = None
    # Bound guard: the Roles page disables saving a role that
    # would request unbounded reasoning.
    reasoning_compatibility: ReasoningCompatibilityOut | None = None


class CatalogOut(BaseModel):
    models: list[CatalogModelOut]


class ConfigExportOut(BaseModel):
    format: str
    exported_at: str
    config_version: int
    config: dict[str, Any]


class SecretsStatusOut(BaseModel):
    """Secrets state - the UI must distinguish "missing" from "invalid"."""

    master_key_set: bool
    #: `ok` / `missing` / `placeholder` (example value) / `too_short`.
    master_key_state: str
    #: Minimum required length of the master key (parameter of UI messages).
    master_key_min_len: int
    cipher_id: str | None = None


class SecretsRotateOut(BaseModel):
    rotated: list[str]
    needs_reentry: list[str]


class ConfigVersionOut(BaseModel):
    version: int
    changed_by: int | None = None
    reason: str | None = None
    created_at: datetime | None = None


class ConfigVersionsOut(BaseModel):
    current_version: int
    versions: list[ConfigVersionOut]


# ------------------------------------------------------------------ W6: import


class ParatextNoteOut(BaseModel):
    """Paratext removed at ingestion (E-5b): trace for human review."""

    chapter_index: int
    text: str
    cause: str


class AuthorNoteOut(BaseModel):
    """Persisted author note (E-5): displayed/edited by the webui (review)."""

    id: int
    chapter_index: int
    text: str
    cause: str


class AuthorNoteEditRequest(BaseModel):
    """Edit of an author note: correction of the text (the cause is immutable)."""

    text: str = Field(min_length=1)


class IngestionReportOut(BaseModel):
    work_id: str
    title: str | None = None
    chapter_count: int
    segment_count: int
    total_chars: int
    holes: list[int] = []
    duplicates: list[int] = []
    truncated: list[int] = []
    empty: list[int] = []
    fatal: bool = False
    summary: str = ""
    encoding: str | None = None
    fallback: str | None = None
    renumbered: bool = False
    chapter_regex: str | None = None
    warnings: list[str] = []
    paratext: list[ParatextNoteOut] = []


class ChapterCutOut(BaseModel):
    """Preview cut (E8): a matched title and the extent of the next chapter."""

    line: int
    number: int
    text: str
    position: float
    chars: int


class ChapterRuleSuggestionOut(BaseModel):
    """Title rule proposal (E8 assistant) - validated or typed rejection reason."""

    pattern: str | None = None
    examples: list[str] = []
    valid: bool = False
    reason: str | None = None
    reason_code: str | None = None
    match_count: int = 0
    encoding: str | None = None
    warnings: list[str] = []
    uncovered: list[str] = []
    holes: list[int] = []
    cuts: list[ChapterCutOut] = []
    long_chapters: list[int] = []
    provenance: dict[str, str] = {}


# ------------------------------------------------------- W6: bible families


class AliasCreateRequest(BaseModel):
    entity_id: str = Field(min_length=1, max_length=40)
    alias_form: str = Field(min_length=1, max_length=256)
    from_chapter: int | None = Field(default=None, ge=1)
    to_chapter: int | None = Field(default=None, ge=1)
    frequency: int = Field(default=0, ge=0)
    invalidate: bool = True
    reason: str | None = Field(default=None, max_length=512)


class AliasEditRequest(BaseModel):
    expected_version: int = Field(ge=1)
    # Immutable field: accepted to explicitly refuse a rename (400),
    # never silently ignored.
    alias_form: str | None = Field(default=None, max_length=256)
    from_chapter: int | None = Field(default=None, ge=1)
    to_chapter: int | None = Field(default=None, ge=1)
    frequency: int | None = Field(default=None, ge=0)
    invalidate: bool = True
    reason: str | None = Field(default=None, max_length=512)


class FactOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    fact: str
    revealed_at_chapter: int
    version: int
    auteur: str
    supersedes_id: int | None = None


class FactCreateRequest(BaseModel):
    entity_id: str = Field(min_length=1, max_length=40)
    fact: str = Field(min_length=1, max_length=4000)
    revealed_at_chapter: int = Field(ge=1)
    invalidate: bool = True
    reason: str | None = Field(default=None, max_length=512)


class FactEditRequest(BaseModel):
    expected_version: int = Field(ge=1)
    fact: str | None = Field(default=None, min_length=1, max_length=4000)
    revealed_at_chapter: int | None = Field(default=None, ge=1)
    invalidate: bool = True
    reason: str | None = Field(default=None, max_length=512)


class GenderEditRequest(BaseModel):
    """Edit of an entity's gender (C-5): human decision, never re-decided.

    `gender=None` clears the regime (undecided - never guessed); `from_chapter`
    dates the entry of the regime (default: first appearance of the entity).
    """

    gender: Literal["masculine", "feminine", "neuter", "plural"] | None = None
    from_chapter: int | None = Field(default=None, ge=1)
    invalidate: bool = True
    reason: str | None = Field(default=None, max_length=512)


class AddressRuleOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    entity_a: str
    entity_b: str
    form: str
    # P9: register level of the address (`None` = not observed).
    niveau: str | None = None
    from_chapter: int | None = None
    to_chapter: int | None = None
    version: int
    auteur: str


class AddressRuleCreateRequest(BaseModel):
    entity_a: str = Field(min_length=1, max_length=40)
    entity_b: str = Field(min_length=1, max_length=40)
    form: Literal["tu", "vous"]
    from_chapter: int | None = Field(default=None, ge=1)
    to_chapter: int | None = Field(default=None, ge=1)
    invalidate: bool = True
    reason: str | None = Field(default=None, max_length=512)


class AddressRuleEditRequest(BaseModel):
    expected_version: int = Field(ge=1)
    form: Literal["tu", "vous"] | None = None
    from_chapter: int | None = Field(default=None, ge=1)
    to_chapter: int | None = Field(default=None, ge=1)
    invalidate: bool = True
    reason: str | None = Field(default=None, max_length=512)


class RelationEvidenceIn(BaseModel):
    chapter: int = Field(ge=1)
    quote: str = Field(min_length=1, max_length=4000)


class RelationOut(BaseModel):
    id: int
    subject_id: str
    object_id: str
    relation: str
    evidence: list[dict[str, Any]] = []
    from_chapter: int | None = None
    version: int
    auteur: str


class RelationCreateRequest(BaseModel):
    subject_id: str = Field(min_length=1, max_length=40)
    object_id: str = Field(min_length=1, max_length=40)
    relation: str = Field(min_length=1, max_length=256)
    evidence: list[RelationEvidenceIn] = []
    from_chapter: int | None = Field(default=None, ge=1)
    invalidate: bool = True
    reason: str | None = Field(default=None, max_length=512)


class RelationEditRequest(BaseModel):
    expected_version: int = Field(ge=1)
    # Immutable label on a revision: accepted to explicitly refuse a
    # change (400) - a new label is an evolution (POST).
    relation: str | None = Field(default=None, max_length=256)
    evidence: list[RelationEvidenceIn] | None = None
    from_chapter: int | None = Field(default=None, ge=1)
    invalidate: bool = True
    reason: str | None = Field(default=None, max_length=512)


class StyleEditRequest(BaseModel):
    expected_version: int = Field(ge=0)
    content: dict[str, Any]
    invalidate: bool = True
    reason: str | None = Field(default=None, max_length=512)


class BibleEditOut(BaseModel):
    """New row of a family + invalidation impact (invariant 6)."""

    family: str
    row: dict[str, Any]
    impact: ImpactOut | None = None


# ------------------------------------------------------------ W6: evaluation


class BenchRequest(BaseModel):
    sample_size: int = Field(default=10, ge=1, le=200)
    is_witness: bool = False
    probe_size: int = Field(default=5, ge=0, le=50)


class BenchContaminationOut(BaseModel):
    segments_probed: int
    substitution_drop: float
    reconstruction_score: float
    reconstructed_names: list[str] = []
    is_witness: bool
    warnings: list[str] = []


class BenchResultOut(BaseModel):
    work_id: str
    chapters_tested: int
    total_chapters: int
    segments_tested: int
    accepted: int
    flagged: int
    repairs: int
    llm_calls: int
    input_tokens: int
    output_tokens: int
    cost_usd: float
    duration_s: float
    type_distribution: dict[str, int] = {}
    strata: dict[str, int] = {}
    est_cost_usd: float
    est_duration_s: float
    est_llm_calls: int
    contamination: BenchContaminationOut | None = None
    is_witness: bool = False
    probe_llm_calls: int = 0
    probe_cost_usd: float = 0.0
    warnings: list[str] = []
    job_id: int | None = None
    finished_at: datetime | None = None


class CalibrationRequest(BaseModel):
    annotations: str = Field(min_length=1, max_length=8_000_000)


class AgreementOut(BaseModel):
    n: int
    accuracy: float
    kappa: float | None
    confusion: dict[str, dict[str, int]]


class CalibrationOut(BaseModel):
    suggested_threshold: float
    operational_threshold: float
    agreement: AgreementOut
    report: str


class ProbeReportOut(BaseModel):
    """Probe report (V-10a) as written on disk + its file date.

    The ``report`` document is the stable contract of the CLI (schema, versions,
    verdict, result): the webui displays it without redefining its fields.
    """

    date: str
    report: dict[str, Any]


class ProbeReportsOut(BaseModel):
    """Probe reports of a work, from most recent to oldest."""

    items: list[ProbeReportOut] = Field(default_factory=list)


# --------------------------------------------------------- W6: provenance


class LlmCallDetailOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    run_id: str | None = None
    role: str
    model: str
    prompt_version: str | None = None
    bible_version: int | None = None
    input_tokens: int
    output_tokens: int
    cached_tokens: int
    reasoning_tokens: int
    latency_ms: int
    cost_usd: float
    idempotency_key: str | None = None
    status: str
    payload_ref: str | None = None
    created_at: datetime


class LlmCallPageOut(BaseModel):
    items: list[LlmCallDetailOut]
    total: int
    limit: int
    offset: int


class RunOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    started_at: datetime
    finished_at: datetime | None = None
    models: dict[str, Any] | None = None
    prompts_version: str | None = None
    bible_version: int | None = None
    config: dict[str, Any] | None = None
    git_commit: str | None = None
    status: str


# ----------------------------------------------------------- W6: budget / life


class BudgetOut(BaseModel):
    limit_usd: float
    spent_usd: float
    ratio: float
    auto_status: str  # ok | pause | stop (thresholds 90 % / 100 %)
    operator_state: str  # running | paused | stopped (operator commands)
    updated_at: datetime | None = None


class WorkArchiveOut(BaseModel):
    work_id: str
    archived: bool
    active_jobs: int
    archive_dir: str | None = None
    consequences: list[str] = []


class WorkPurgeOut(BaseModel):
    """Permanent deletion of an **archived** work - volumes deleted per table."""

    work_id: str
    purged: bool
    deleted: dict[str, int] = {}
    kept: list[str] = []


# -------------------------------------------------------------- W6: system


class BackendHealthOut(BaseModel):
    """Reachability of an LLM backend (id/name, state, HTTP, latency, short error)."""

    id: str
    name: str
    ok: bool
    status_code: int | None = None
    latency_ms: int | None = None
    detail: str | None = None


class ServiceHealthOut(BaseModel):
    name: str
    ok: bool
    status: Literal["ok", "down", "not_configured"] = "ok"
    detail: str | None = None
    backends: list[BackendHealthOut] = Field(default_factory=list)


class HealthOut(BaseModel):
    status: str
    services: list[ServiceHealthOut]
    checked_at: datetime


class SessionOut(BaseModel):
    id: int
    created_at: datetime
    expires_at: datetime
    ip: str | None = None
    user_agent: str | None = None
    current: bool = False


# --------------------------------------------------------------- real-time HUD


class LiveLlmCallOut(BaseModel):
    """LLM request in flight in the web process (never a prompt or secret)."""

    id: str
    role: str
    model: str
    run_id: str | None = None
    backend_id: str | None = None
    started_at: datetime
    elapsed_ms: int
    thinking: bool | None = None
    # Phase in flight (`queued`, `rate_limited`, `running`) or terminal status.
    status: str
    #: Persisted identifier `llm_calls.id` when known (finished, or linked
    #: after `set_call`). Allows reopening the detail via the persisted table once
    #: the entry is evicted from the process-local cache.
    llm_call_id: int | None = None


class LiveLlmOut(BaseModel):
    #: Requests in flight only: the counter never counts finished ones.
    count: int
    calls: list[LiveLlmCallOut]
    #: Recently finished calls (bounded cache of the registry, final status frozen).
    completed: list[LiveLlmCallOut] = Field(default_factory=list)


class LiveLlmCallDetailOut(BaseModel):
    """Read-only debug view of an LLM call (actual request and response).

    available=False (with reason) signals that the body was not captured:
    debug disabled (llm_debug_payloads), request not yet attached, or
    call unknown to the process-local registry and to the llm_calls table.
    truncated=True signals that the payload exceeds the API bound.
    """

    id: str
    role: str
    model: str
    model_label: str | None = None
    run_id: str | None = None
    backend_id: str | None = None
    thinking: bool | None = None
    status: str
    started_at: datetime | None = None
    elapsed_ms: int | None = None
    cost_usd: float | None = None
    request_payload: Any | None = None
    request_bytes: int | None = None
    response_payload: Any | None = None
    response_bytes: int | None = None
    cached: bool | None = None
    reasoning_note: str | None = None
    available: bool = False
    reason: str | None = None
    truncated: bool = False


class LiveJobOut(BaseModel):
    """Active job, joined to its work, with its current progress."""

    id: int
    work_id: str
    work_title: str | None = None
    stage: str
    status: str
    started_at: datetime | None = None
    progress: dict[str, Any] | None = None


class LiveJobsOut(BaseModel):
    count: int
    jobs: list[LiveJobOut]


class LocaleJobOut(BaseModel):
    """Interface language translation in progress, projected from its state.

    These rows are not `jobs`: `POST /api/locales` writes no
    row in the `jobs` table and visibility is limited to the lifetime of the
    web process (an orphan `running` state after restart is ignored).
    """

    code: str
    label: str = ""
    status: str
    done: int = 0
    total: int = 0
    started_at: datetime | None = None
    model: str = ""
    cost_usd: float = 0.0


class LiveOut(BaseModel):
    llm: LiveLlmOut
    jobs: LiveJobsOut
    #: Active interface language translations (process-local registry).
    locale_jobs: list[LocaleJobOut] = Field(default_factory=list)


# ------------------------------------------------------------- W7: analytics


class AnalyticsWindowOut(BaseModel):
    """Time window applied to timestamped tables (`days=0` = all)."""

    days: int = 0
    all_time: bool = True
    since: datetime | None = None
    until: datetime


class AnalyticsWorkVolumesOut(BaseModel):
    total: int = 0
    archived: int = 0
    active: int = 0


class AnalyticsChapterVolumesOut(BaseModel):
    total: int = 0
    ingested: int = 0
    translated: int = 0
    finalized: int = 0
    flagged: int = 0
    stale: int = 0
    translated_pct: float = 0.0
    finalized_pct: float = 0.0


class AnalyticsSegmentVolumesOut(BaseModel):
    total: int = 0
    translated: int = 0
    finalized: int = 0
    flagged: int = 0
    draft: int = 0
    coverage_pct: float = 0.0
    finalized_pct: float = 0.0


class AnalyticsEntityVolumesOut(BaseModel):
    total: int = 0
    aliases: int = 0
    decisions: int = 0
    unknown_gender: int = 0


class AnalyticsVolumesOut(BaseModel):
    """**All-time** volumes: never filtered by the `days` window."""

    scope: Literal["all-time"] = "all-time"
    works: AnalyticsWorkVolumesOut = Field(default_factory=AnalyticsWorkVolumesOut)
    chapters: AnalyticsChapterVolumesOut = Field(default_factory=AnalyticsChapterVolumesOut)
    segments: AnalyticsSegmentVolumesOut = Field(default_factory=AnalyticsSegmentVolumesOut)
    entities: AnalyticsEntityVolumesOut = Field(default_factory=AnalyticsEntityVolumesOut)


class AnalyticsTranslationQualityOut(BaseModel):
    total: int = 0
    accepted: int = 0
    flagged: int = 0
    draft: int = 0
    rejected: int = 0
    superseded: int = 0
    performed: int = 0


class AnalyticsQaQualityOut(BaseModel):
    total: int = 0
    by_verdict: dict[str, int] = Field(default_factory=dict)
    by_kind: dict[str, int] = Field(default_factory=dict)


class AnalyticsSecondChanceOut(BaseModel):
    attempted: int = 0
    repaired: int = 0
    flagged_original: int = 0
    repair_pct: float = 0.0


class AnalyticsQualityOut(BaseModel):
    """Translation quality and QA results in the time window."""

    scope: Literal["window"] = "window"
    translations: AnalyticsTranslationQualityOut = Field(
        default_factory=AnalyticsTranslationQualityOut
    )
    flagged_pct: float = 0.0
    qa: AnalyticsQaQualityOut = Field(default_factory=AnalyticsQaQualityOut)
    second_chance: AnalyticsSecondChanceOut = Field(
        default_factory=AnalyticsSecondChanceOut
    )


class AnalyticsCostTotalsOut(BaseModel):
    calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cached_tokens: int = 0
    reasoning_tokens: int = 0
    cost_usd: float = 0.0
    avg_latency_ms: float = 0.0
    max_latency_ms: int = 0


class AnalyticsCostBreakdownOut(BaseModel):
    """LLM usage aggregate for a key (role, model or backend)."""

    key: str
    calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cached_tokens: int = 0
    reasoning_tokens: int = 0
    cost_usd: float = 0.0
    avg_latency_ms: float = 0.0
    max_latency_ms: int = 0


class AnalyticsCostOut(BaseModel):
    window: AnalyticsWindowOut
    totals: AnalyticsCostTotalsOut = Field(default_factory=AnalyticsCostTotalsOut)
    by_role: list[AnalyticsCostBreakdownOut] = Field(default_factory=list)
    by_model: list[AnalyticsCostBreakdownOut] = Field(default_factory=list)
    by_backend: list[AnalyticsCostBreakdownOut] = Field(default_factory=list)
    budget: BudgetOut


class AnalyticsJobsOut(BaseModel):
    total: int = 0
    by_status: dict[str, int] = Field(default_factory=dict)
    succeeded: int = 0
    failed: int = 0
    canceled: int = 0
    avg_duration_s: float = 0.0


class AnalyticsModelSwitchOut(BaseModel):
    """One effective model change observed during a run (provenance only)."""

    role: str
    from_model: str
    to_model: str
    call_id: int | None = None
    run_id: str | None = None
    phase: str | None = None
    timestamp: datetime | None = None


class AnalyticsRunOut(BaseModel):
    """Run manifest (metadata only, no prompt or text)."""

    id: str
    started_at: datetime
    finished_at: datetime | None = None
    status: str
    prompts_version: str | None = None
    bible_version: int | None = None
    git_commit: str | None = None
    # Call-level effective model changes, distinct from the config-drift
    # `ModelDriftGuard` count carried by job results.
    effective_model_switches: int = 0
    model_switch_by_phase: dict[str, int] = Field(default_factory=dict)
    model_switch_events: list[AnalyticsModelSwitchOut] = Field(default_factory=list)


class AnalyticsRunsOut(BaseModel):
    count: int = 0
    latest: AnalyticsRunOut | None = None
    items: list[AnalyticsRunOut] = Field(default_factory=list)


class AnalyticsFailedJobOut(BaseModel):
    """Recent failed job: bounded message, never a prompt or secret."""

    id: int
    work_id: str
    work_title: str | None = None
    stage: str
    status: str
    error: str | None = None
    finished_at: datetime | None = None


class AnalyticsThroughputOut(BaseModel):
    scope: Literal["window"] = "window"
    jobs: AnalyticsJobsOut = Field(default_factory=AnalyticsJobsOut)
    runs: AnalyticsRunsOut = Field(default_factory=AnalyticsRunsOut)
    failed_jobs: list[AnalyticsFailedJobOut] = Field(default_factory=list)


class AnalyticsWorkRefOut(BaseModel):
    id: str
    title: str


class AnalyticsResetIn(BaseModel):
    work_id: str | None = Field(default=None, max_length=32)


class AnalyticsResetOut(BaseModel):
    deleted: int
    work_id: str | None = None


class AnalyticsOut(BaseModel):
    generated_at: datetime
    window: AnalyticsWindowOut
    work: AnalyticsWorkRefOut | None = None
    volumes: AnalyticsVolumesOut = Field(default_factory=AnalyticsVolumesOut)
    quality: AnalyticsQualityOut = Field(default_factory=AnalyticsQualityOut)
    cost: AnalyticsCostOut
    throughput: AnalyticsThroughputOut = Field(default_factory=AnalyticsThroughputOut)
