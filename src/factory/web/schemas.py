"""Webui : schémas pydantic de l'API (contrat OpenAPI)."""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class Role(StrEnum):
    """Rôles webui (§5 du plan) : croissance admin > editor > reader."""

    ADMIN = "admin"
    EDITOR = "editor"
    READER = "reader"


ROLE_RANK: dict[Role, int] = {Role.READER: 0, Role.EDITOR: 1, Role.ADMIN: 2}


class UserOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    username: str
    role: Role
    is_active: bool
    must_change_password: bool
    created_at: datetime
    last_login_at: datetime | None = None


class LoginRequest(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=256)


class LoginResponse(BaseModel):
    user: UserOut
    csrf_token: str


class PasswordChangeRequest(BaseModel):
    current_password: str = Field(min_length=1, max_length=256)
    new_password: str = Field(min_length=8, max_length=256)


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


class JobOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    work_id: str
    stage: str
    status: str
    params: dict[str, Any] | None = None
    result: dict[str, Any] | None = None
    triggered_by: str | None = None
    workflow_id: str | None = None
    error: str | None = None
    created_at: datetime
    started_at: datetime | None = None
    finished_at: datetime | None = None


class JobCreateRequest(BaseModel):
    stage: str = Field(min_length=1, max_length=32)
    params: dict[str, Any] | None = None


class RerunRequest(BaseModel):
    force: bool = False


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


class WorkDetailOut(WorkOut):
    jobs: list[JobOut]
    stages: dict[str, str]


class AliasOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    alias_form: str
    from_chapter: int | None = None
    to_chapter: int | None = None
    frequency: int = 0


class DecisionVersionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    version: int
    target_form: str
    strategie: str | None = None
    justification: str | None = None
    valid_from_chapter: int | None = None
    valid_to_chapter: int | None = None
    auteur: str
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
    aliases: list[AliasOut] = []
    current_decision: DecisionVersionOut | None = None


class EntityDetailOut(EntityOut):
    decision_history: list[DecisionVersionOut] = []
    diffs: list[DecisionDiffOut] = []
    facts: list[str] = []
    address_rules: list[dict[str, Any]] = []


class BibleOut(BaseModel):
    work_id: str
    version: int
    entities: list[EntityOut] = []
    style_guide: dict[str, Any] | None = None
    style_version: int | None = None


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


class QaOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    kind: str
    checks: Any = None
    score: float | None = None
    verdict: str | None = None
    judge_model: str | None = None


class SegmentOut(BaseModel):
    id: str
    index: int
    type: str
    source_text: str
    char_count: int
    translation: TranslationOut | None = None
    history: list[TranslationOut] = []
    qa: list[QaOut] = []


class ChapterOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    index: int
    title: str | None = None
    char_count: int
    segment_count: int
    status: str


class SegmentEditRequest(BaseModel):
    texte: str | None = Field(default=None, min_length=1)
    status: Literal["accepted", "flagged"] | None = None
    reason: str | None = Field(default=None, max_length=512)


class ChapterRetranslateRequest(BaseModel):
    force: bool = False


class AuditFindingOut(BaseModel):
    kind: str
    entity_id: str | None = None
    segment_id: str | None = None
    details: str = ""


class InvalidateOut(BaseModel):
    stale_chapters: list[int]
    segment_count: int


class ExportRequest(BaseModel):
    glossary: bool = True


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
    fallback: str | None = None
    thinking: bool | None = None
    reasoning_effort: str | None = None
    max_token: int | None = None


class LlmConfigOut(BaseModel):
    base_url: str
    timeout_s: float
    max_concurrency: int
    batch_enabled: bool
    prompts_version: str
    models_version: str | None = None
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
