"""Webui : schémas pydantic de l'API (contrat OpenAPI)."""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Any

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
