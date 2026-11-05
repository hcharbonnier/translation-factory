"""Bible : entités, alias, décisions de terminologie (versionnées, append-only)."""

from __future__ import annotations

from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field

from factory.models.relations import RelationKind

#: Plafond de faits rendus par fiche à date (D-5) — et déclencheur du fold de
#: faits de la pré-passe. Valeur de départ pré-enregistrée, à calibrer.
FACT_CARD_LIMIT = 8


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
    # --- C-2 (D-Q1) : genre réduit (vote majoritaire pondéré par les preuves) ---
    # `gender` = régime courant ; `gender_from_chapter` = chapitre d'entrée de ce
    # régime (une transition explicite l'emporte à date). `None` = non décidé
    # (jamais deviné, invariant 2).
    gender: str | None = None
    gender_from_chapter: int | None = None
    # --- D-4 : homonymes et révélation d'identité ---
    # `disambiguator` : discriminant d'homonyme (« le mendiant » vs « l'empereur »).
    # `alias_of` : entité cible dont **cette** entité est un alias, lien daté
    # `alias_of_from_chapter` (chapitre de révélation, jamais la première
    # occurrence de la surface).
    disambiguator: str | None = None
    alias_of: str | None = None
    alias_of_from_chapter: int | None = None
    # Héritage inter-œuvres (série) : ligne copiée depuis une œuvre antérieure
    # (`auteur="inherited"`) — `origin_ref_id` = ID de la ligne source. Même
    # régime sur toutes les familles de la bible.
    origin_work_id: str | None = None
    origin_ref_id: str | None = None


class Alias(BaseModel):
    # `id` = ligne physique (réf d'édition webui) ; `version`/`auteur` portent le
    # régime versionné partagé (W6, invariants 2/6/9) : une édition = nouvelle
    # ligne pour (entity_id, alias_form), append-only.
    id: int | None = None
    entity_id: str
    alias_form: str
    from_chapter: int | None = None
    to_chapter: int | None = None
    frequency: int = 0
    version: int = 1
    auteur: str = "prepass"  # prepass (dérivation) | human (webui) | inherited
    origin_work_id: str | None = None
    origin_ref_id: str | None = None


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
    auteur: str = "nomenclature"  # nomenclature | namer | council | human | inherited
    # Confiance déclarée par le namer (colonne `term_decisions.confidence`,
    # migration 0020, plan nommage N5) : `None` pour une décision mécanique, une
    # correction du conseil ou une édition humaine.
    confidence: float | None = None
    origin_work_id: str | None = None
    origin_ref_id: str | None = None


class CharacterFact(BaseModel):
    # `id` = ligne physique (réf d'édition webui) ; `supersedes_id` marque le fait
    # remplacé par une édition humaine (append-only, jamais d'écrasement).
    id: int | None = None
    entity_id: str
    fact: str
    revealed_at_chapter: int
    version: int = 1
    auteur: str = "prepass"  # prepass (extraction) | human (webui) | inherited
    supersedes_id: int | None = None
    # D-5 : fold de faits — `supersedes_ids` remplace un **lot** de faits
    # (condensé de la pré-passe) ; les facettes structurées `statut`/`camp`
    # posent le statut et le camp de l'entité à la date du fait.
    supersedes_ids: list[int] = Field(default_factory=list)
    statut: str | None = None
    camp: str | None = None
    origin_work_id: str | None = None
    origin_ref_id: str | None = None


class PersonMarker(BaseModel):
    """Marqueur de personne (C-2, append-only) : genre, auto-désignation, honorifique.

    Une ligne par observation datée : c'est la matière du vote de genre
    (`kind="gender"`), de l'auto-désignation (`kind="self_ref"`, `register`) et
    de l'honorifique (`kind="honorific"`, `peer_entity_id` = locuteur). Les
    versions 1..n par observation rendent la ref de `context_hash` unique.
    """

    id: int | None = None
    entity_id: str
    kind: str  # gender | self_ref | honorific
    form: str
    chapter: int
    gender: str | None = None
    register_info: str | None = None
    peer_entity_id: str | None = None
    evidence: str = ""
    version: int = 1
    auteur: str = "prepass"  # prepass (extraction) | human (webui) | inherited
    origin_work_id: str | None = None
    origin_ref_id: str | None = None


class AddressRule(BaseModel):
    """Matrice d'appel : tu/vous par couple, bornée par plage de chapitres.

    Distinction T-V (étiquettes canoniques `tu` = informel, `vous` = formel) ;
    les marqueurs de surface viennent du profil de langue cible. Append-only.
    """

    id: int | None = None
    entity_a: str
    entity_b: str
    form: str  # "tu" | "vous"
    from_chapter: int | None = None
    to_chapter: int | None = None
    version: int = 1
    auteur: str = "prepass"  # prepass (extraction) | human (webui) | inherited
    origin_work_id: str | None = None
    origin_ref_id: str | None = None


class RelationEvidence(BaseModel):
    """Preuve d'une relation, datée (chapitre où elle est révélée, invariant 3).

    Les citations sont filtrées à date par l'assemblage : un extrait du
    chapitre 200 n'entre jamais dans le prompt d'un chapitre antérieur.
    """

    chapter: int
    quote: str


class EntityRelation(BaseModel):
    """Relation entre entités extraite par le pré-passe (append-only).

    Les formes extraites (`subject`/`object`) sont résolues en `entity_id` par la
    carte canonique du reduce — jamais de texte brut dans les références
    (invariant 1). Versionnée par couple (version 1..n) comme la matrice d'appel.
    """

    id: int | None = None
    subject_id: str
    object_id: str
    relation: str
    evidence: list[RelationEvidence] = Field(default_factory=list)
    from_chapter: int | None = None
    version: int = 1
    auteur: str = "prepass"  # prepass (extraction) | human (webui) | inherited
    origin_work_id: str | None = None
    origin_ref_id: str | None = None


class SegmentRisk(BaseModel):
    """Note de risque de traduction attachée à un segment (append-only).

    Signal de difficulté pour la fenêtre (escalade d'effort, C2.2) et repère
    affiché au traducteur. Versionnée par segment (version 1..n).
    """

    segment_id: str
    note: str
    chapter_index: int
    version: int = 1
    auteur: str = "prepass"  # prepass (extraction) | human (webui)


class StyleGuide(BaseModel):
    work_id: str
    version: int = 1
    content: dict[str, Any] = Field(default_factory=dict)
    auteur: str = "prepass"  # prepass (extraction) | human (webui) | inherited
    origin_work_id: str | None = None
    origin_ref_id: str | None = None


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
    relations: list[EntityRelation] = Field(default_factory=list)
    address_rules: list[AddressRule] = Field(default_factory=list)
    risks: list[SegmentRisk] = Field(default_factory=list)
    person_markers: list[PersonMarker] = Field(default_factory=list)
    style_guide: StyleGuide | None = None
    summaries: list[Summary] = Field(default_factory=list)
    #: Série littéraire : résumé d'œuvre de la source de lecture (relation
    #: `sequel`/`same_universe`), **lu à travers** par `load_bible` (jamais copié).
    #: `ref_id` = ID de l'œuvre de référence ; `prior_kind` porte la nature de la
    #: relation (le bloc de contexte change de libellé : continuité vs univers).
    prior_summary: Summary | None = None
    prior_kind: RelationKind | None = None
