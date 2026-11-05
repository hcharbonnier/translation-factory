"""Schémas de sortie LLM de la phase de traduction (M2).

Ces modèles valident les réponses structurées de la passerelle : analyse de scène
(rôle `analyst`), passe de traduction et réparation (rôle `translator`). Ils
reflètent `prompts/v1/scene.md`, `translate.md` et `repair.md`.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class Speaker(BaseModel):
    """Locuteur d'un segment de dialogue (analyse de scène).

    `entity` : alias exact de la bible si le locuteur s'y rattache ; sinon la
    **forme de surface** lue dans la source (F-2 : les locuteurs non rattachés
    alimentent la découverte delta, D-9) ; `unknown` seulement si aucune forme
    n'est lisible.

    `politeness` (F-2, énuméré) : vocabulaire de la matrice d'appel — forme T-V
    canonique (`tu` = informel, `vous` = formel) ou niveau de registre
    (`familier`/`neutre`/`respectueux`/`honorifique`) ; `unknown` quand rien ne
    se dégue.
    """

    segment_id: str
    entity: str  # alias exact de la bible, forme de surface si non rattaché, ou "unknown"
    addressed_to: str | None = None
    politeness: Literal[
        "unknown", "tu", "vous", "familier", "neutre", "respectueux", "honorifique"
    ] = "unknown"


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
    """Un segment traduit : ID stable + texte cible."""

    id: str
    target: str


class TranslationOutput(BaseModel):
    """Sortie de la passe de traduction / réparation (rôle `translator`).

    Un objet par segment de la fenêtre, même ordre, aucun segment omis.
    """

    translations: list[TranslationItem] = Field(default_factory=list)
