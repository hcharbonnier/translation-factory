"""Schémas de sortie LLM de la phase de traduction (M2).

Ces modèles valident les réponses structurées de la passerelle : analyse de scène
(rôle `analyst`), passe de traduction et réparation (rôle `translator`). Ils
reflètent `prompts/v1/scene.md`, `translate.md` et `repair.md`.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

Politeness = Literal["tu", "vous", "unknown"]


class Speaker(BaseModel):
    """Locuteur d'un segment de dialogue (analyse de scène)."""

    segment_id: str
    entity: str  # alias exact de la bible, ou "unknown"
    addressed_to: str | None = None
    politeness: Politeness = "unknown"


class SceneReference(BaseModel):
    """Référence culturelle / chengyu / poésie, avec l'intention de traitement."""

    segment_id: str
    reference: str
    intent: Literal["preserve", "adapt", "gloss"] = "preserve"
    note: str | None = None


class SceneAnalysis(BaseModel):
    """Sortie structurée de l'analyse de scène (rôle `analyst`)."""

    model_config = ConfigDict(populate_by_name=True)

    speakers: list[Speaker] = Field(default_factory=list)
    register_info: str = Field(default="", alias="register")
    implicits: list[str] = Field(default_factory=list)
    references: list[SceneReference] = Field(default_factory=list)
    risk_segments: list[str] = Field(default_factory=list)


class TranslationItem(BaseModel):
    """Un segment traduit : ID stable + texte français."""

    id: str
    fr: str


class TranslationOutput(BaseModel):
    """Sortie de la passe de traduction / réparation (rôle `translator`).

    Un objet par segment de la fenêtre, même ordre, aucun segment omis.
    """

    translations: list[TranslationItem] = Field(default_factory=list)
