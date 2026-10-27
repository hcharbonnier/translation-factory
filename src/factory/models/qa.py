"""Modèles QA : contrôles déterministes, grille MQM du juge, routage."""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, Field


class QaCategory(StrEnum):
    # Grille MQM (B-1) : les six axes du juge. Le **registre** (marques d'adresse,
    # ton, voix) vit dans `style` — plus jamais dans `terminology` (constat A1).
    ACCURACY = "accuracy"
    TERMINOLOGY = "terminology"
    FLUENCY = "fluency"
    STYLE = "style"
    LOCALE_CONVENTION = "locale_convention"
    AUDIENCE = "audience"


class QaSeverity(StrEnum):
    CRITICAL = "critical"
    MAJOR = "major"
    MINOR = "minor"
    COSMETIC = "cosmetic"


class CheckSeverity(StrEnum):
    """Gradation des contrôles déterministes (lot B-6).

    `blocking` : un échec déclenche la réparation ciblée.
    `warning` : signal visible (verdict `flagged`), **jamais** de réparation —
    un contrôle non calibré ne doit pas faire réécrire du texte.
    """

    BLOCKING = "blocking"
    WARNING = "warning"


class QaIssue(BaseModel):
    segment_id: str
    category: QaCategory
    severity: QaSeverity
    description: str
    # Extrait fautif cité par le juge (lot B-1) — `None` si non fourni.
    quote: str | None = None


class JudgeResult(BaseModel):
    issues: list[QaIssue] = Field(default_factory=list)
    confidence: float = 0.0
    notes: str | None = None


class DeterministicCheck(BaseModel):
    name: str
    passed: bool
    details: str | None = None
    # Segments suspects (IDs stables, invariant 1) — alimente la réparation ciblée.
    segment_ids: list[str] = Field(default_factory=list)
    # Gradation (lot B-6) : défaut `blocking` = comportement historique
    # (tout échec déterministe réparé) ; les contrôles non calibrés passent
    # en `warning` au fil du lot B.
    severity: CheckSeverity = CheckSeverity.BLOCKING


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
