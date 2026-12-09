"""LLM output schemas of the translation phase (M2).

These models validate the gateway's structured responses: scene analysis
(role `analyst`), translation and repair pass (role `translator`). They
mirror `prompts/v1/scene.md`, `translate.md` and `repair.md`.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class Speaker(BaseModel):
    """Speaker of a dialogue segment (scene analysis).

    `entity`: exact bible alias if the speaker is attached to it; otherwise the
    **surface form** read from the source (F-2: unattached speakers
    feed the delta discovery, D-9); `unknown` only if no form
    is readable.

    `politeness` (F-2, enumerated): vocabulary of the address matrix - canonical
    T-V form (`tu` = informal, `vous` = formal) or register level
    (`familier`/`neutre`/`respectueux`/`honorifique`); `unknown` when nothing
    emerges.
    """

    segment_id: str
    entity: str  # exact bible alias, surface form if unattached, or "unknown"
    addressed_to: str | None = None
    politeness: Literal[
        "unknown", "tu", "vous", "familier", "neutre", "respectueux", "honorifique"
    ] = "unknown"


class SceneReference(BaseModel):
    """Cultural reference / chengyu / poetry, with the treatment intent."""

    segment_id: str
    reference: str
    intent: Literal["preserve", "adapt", "gloss"] = "preserve"
    note: str | None = None


class SceneAnalysis(BaseModel):
    """Structured output of the scene analysis (role `analyst`)."""

    model_config = ConfigDict(populate_by_name=True)

    speakers: list[Speaker] = Field(default_factory=list)
    register_info: str = Field(default="", alias="register")
    implicits: list[str] = Field(default_factory=list)
    references: list[SceneReference] = Field(default_factory=list)
    risk_segments: list[str] = Field(default_factory=list)


class TranslationItem(BaseModel):
    """One translated segment: stable ID + target text."""

    id: str
    target: str


class TranslationOutput(BaseModel):
    """Output of the translation / repair pass (role `translator`).

    One object per segment of the window, same order, no segment omitted.
    """

    translations: list[TranslationItem] = Field(default_factory=list)
