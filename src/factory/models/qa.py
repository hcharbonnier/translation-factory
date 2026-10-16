"""Modèles QA : contrôles déterministes, grille MQM du juge, routage."""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, Field


class QaCategory(StrEnum):
    ACCURACY = "accuracy"
    TERMINOLOGY = "terminology"
    FLUENCY = "fluency"
    STYLE = "style"


class QaSeverity(StrEnum):
    CRITICAL = "critical"
    MAJOR = "major"
    MINOR = "minor"
    COSMETIC = "cosmetic"


class QaIssue(BaseModel):
    segment_id: str
    category: QaCategory
    severity: QaSeverity
    description: str


class JudgeResult(BaseModel):
    issues: list[QaIssue] = Field(default_factory=list)
    confidence: float = 0.0
    notes: str | None = None


class DeterministicCheck(BaseModel):
    name: str
    passed: bool
    details: str | None = None


class RoutingDecision(StrEnum):
    ACCEPTED = "accepted"
    FLAGGED = "flagged"
    REPAIR = "repair"


class QaVerdict(BaseModel):
    segment_id: str
    decision: RoutingDecision
    deterministic: list[DeterministicCheck] = Field(default_factory=list)
    judge: JudgeResult | None = None
    repair_attempts: int = 0
    confidence: float | None = None
