"""Schémas de sortie LLM du pré-passe (M1).

Ces modèles valident les réponses structurées de la passerelle (extraction par
chapitre, guide de style, revue croisée, fusion d'entités ambigües). Ils
reflètent `prompts/v1/extract.json`.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from factory.models.bible import EntityType

EntityRole = Literal["protagonist", "antagonist", "secondary", "mention"]
RegisterKind = Literal["formal", "familiar", "martial", "supernatural", "humorous", "mixed"]


class ExtractedEntity(BaseModel):
    zh: str
    type: EntityType
    role: EntityRole


class ExtractedRelation(BaseModel):
    subject: str
    object: str
    relation: str
    evidence: str


class ExtractedFact(BaseModel):
    entity: str
    fact: str


class RegisterInfo(BaseModel):
    dominant: RegisterKind
    notes: str = ""


class RiskNote(BaseModel):
    segment_id: str
    note: str


class ChapterExtraction(BaseModel):
    """Sortie structurée de l'extraction d'un chapitre (rôle `extractor`)."""

    model_config = ConfigDict(populate_by_name=True)

    entities: list[ExtractedEntity] = Field(default_factory=list)
    relations: list[ExtractedRelation] = Field(default_factory=list)
    facts: list[ExtractedFact] = Field(default_factory=list)
    register_info: RegisterInfo = Field(
        default_factory=lambda: RegisterInfo(dominant="mixed"), alias="register"
    )
    summary: str = ""
    risks: list[RiskNote] = Field(default_factory=list)


class StyleGuideContent(BaseModel):
    """Guide de style (rôle `analyst`) : voix, temps, registre, conventions."""

    voice: str
    tense: str
    register_by_scene: dict[str, str] = Field(default_factory=dict)
    chengyu: str = ""
    poetry: str = ""
    onomatopoeia: str = ""
    system_messages: str = ""


class ReviewVerdict(BaseModel):
    """Verdict de la revue croisée (2e famille) sur une décision de terminologie."""

    entity_id: str
    agree: bool
    proposed_traduction_fr: str | None = None
    reason: str | None = None


class ReviewResult(BaseModel):
    verdicts: list[ReviewVerdict] = Field(default_factory=list)


class CouncilDecision(BaseModel):
    """Décision du conseil (rôle `council`) sur un désaccord de la revue croisée."""

    traduction_fr: str
    justification: str | None = None


class TypeResolution(BaseModel):
    """Résolution d'un conflit de type sur une même forme (rôle `analyst`)."""

    type: EntityType
    reason: str | None = None
