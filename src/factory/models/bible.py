"""Bible : entités, alias, décisions de terminologie (versionnées, append-only)."""

from __future__ import annotations

from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field


class EntityType(StrEnum):
    CHARACTER = "character"
    PLACE = "place"
    FACTION = "faction"
    ITEM = "item"
    TECHNIQUE = "technique"
    TITLE = "title"


class Entity(BaseModel):
    id: str
    work_id: str
    type: EntityType
    canonical_form: str
    first_chapter: int | None = None
    revealed_at_chapter: int | None = None


class Alias(BaseModel):
    entity_id: str
    alias_form: str
    from_chapter: int | None = None
    to_chapter: int | None = None
    frequency: int = 0


class TermDecision(BaseModel):
    """Décision de terminologie. Append-only : une nouvelle version = une nouvelle ligne."""

    id: str
    entity_id: str
    target_form: str
    strategie: str | None = None
    justification: str | None = None
    valid_from_chapter: int | None = None
    valid_to_chapter: int | None = None
    version: int = 1
    auteur: str = "nomenclature"  # nomenclature | review | council | human


class CharacterFact(BaseModel):
    entity_id: str
    fact: str
    revealed_at_chapter: int
    version: int = 1


class AddressRule(BaseModel):
    """Matrice d'appel : tu/vous par couple, bornée par plage de chapitres."""

    entity_a: str
    entity_b: str
    form: str  # "tu" | "vous"
    from_chapter: int | None = None
    to_chapter: int | None = None
    version: int = 1


class StyleGuide(BaseModel):
    work_id: str
    version: int = 1
    content: dict[str, Any] = Field(default_factory=dict)


class Summary(BaseModel):
    work_id: str
    scope: str  # chapter | arc | work
    ref_id: str
    text: str
    version: int = 1


class Bible(BaseModel):
    """Vue agrégée de la bible pour l'assemblage de contexte."""

    work_id: str
    version: int
    entities: list[Entity] = Field(default_factory=list)
    aliases: list[Alias] = Field(default_factory=list)
    decisions: list[TermDecision] = Field(default_factory=list)
    facts: list[CharacterFact] = Field(default_factory=list)
    address_rules: list[AddressRule] = Field(default_factory=list)
    style_guide: StyleGuide | None = None
    summaries: list[Summary] = Field(default_factory=list)
