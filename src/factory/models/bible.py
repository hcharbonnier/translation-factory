"""Bible : entités, alias, décisions de terminologie (versionnées, append-only).

Le genre est un **régime daté** (C-2) : la matière première est la table
append-only des marqueurs de personne (`PersonMarker`) ; `reduce_gender` (vote
majoritaire pondéré par les preuves) et `gender_at_date` (régime valide au
chapitre N) sont partagés par la pré-passe, le rendu du contexte et le QA
d'accord — jamais deux implémentations qui divergeraient.
"""

from __future__ import annotations

from collections.abc import Sequence
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field

from factory.models.relations import RelationKind

#: Plafond de faits rendus par fiche à date (D-5) — et déclencheur du fold de
#: faits de la pré-passe. Valeur de départ pré-enregistrée, à calibrer.
FACT_CARD_LIMIT = 8

#: Poids de type pour le critère composite du noyau de bible (D-8) :
#: « chapitres distincts × poids du type », priorité `role == protagonist`.
#: Valeurs de départ pré-enregistrées, à calibrer.
ENTITY_TYPE_WEIGHTS: dict[str, int] = {
    "character": 4,
    "faction": 3,
    "place": 3,
    "technique": 2,
    "item": 2,
    "title": 1,
}

#: Libellés de genre rendus (C-3 prompt, détails QA C-4) par étiquette
#: canonique de l'extraction. `unknown` et l'absence de régime n'y figurent
#: pas : ils ne rendent **aucune** information — jamais deviné.
GENDER_LABELS: dict[str, str] = {
    "masculine": "masculin",
    "feminine": "féminin",
    "neuter": "neutre",
    "plural": "pluriel",
}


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
    # --- D-8 : rôle narratif réduit (protagonist | antagonist | secondary |
    # mention) — heuristique de priorité du noyau de bible, jamais une décision
    # de terminologie.
    role: str | None = None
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
    auteur: str = "prepass"  # prepass (dérivation) | human (webui) | inherited | delta (D-9)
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
    # Confiance déclarée par le namer ou le conseil (colonne
    # `term_decisions.confidence`, migration 0020, plan nommage N5) : `None`
    # pour une décision mécanique ou une édition humaine. Une correction du
    # conseil déclare sa confiance comme le namer.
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


def reduce_gender(votes: list[tuple[int, str, int]]) -> tuple[str | None, int | None]:
    """Réduction du genre (C-2) : vote majoritaire pondéré par les preuves.

    `votes` = (chapitre, valeur, poids) hors `unknown` — le poids double quand
    une preuve source (`gender_evidence`) accompagne l'observation. Les votes
    sont agrégés par chapitre (majorité pondérée ; égalité → `unknown`), puis
    compressés en régimes contigus (report avant dans les trous) : une
    **transition explicite** (un régime plus récent non-`unknown`) l'emporte à
    date — le régime courant fait foi et son chapitre d'entrée est
    `gender_from_chapter`. Rien n'est inventé : sans vote, `(None, None)`.

    Fonction pure partagée : le reduce de la pré-passe (régime courant) et le
    rendu/QA à date (`gender_at_date` filtre les votes au chapitre demandé).
    """
    per_chapter: dict[int, dict[str, int]] = {}
    for chapter, value, weight in votes:
        if value == "unknown":
            continue
        counts = per_chapter.setdefault(chapter, {})
        counts[value] = counts.get(value, 0) + weight
    if not per_chapter:
        return None, None
    by_chapter: dict[int, str] = {}
    for chapter, counts in per_chapter.items():
        ranked = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))
        if len(ranked) > 1 and ranked[0][1] == ranked[1][1]:
            by_chapter[chapter] = "unknown"
        else:
            by_chapter[chapter] = ranked[0][0]
    chapters = sorted(by_chapter)
    current_value = by_chapter[chapters[0]]
    last_value: str | None = None
    last_start: int | None = None
    if current_value != "unknown":
        last_value, last_start = current_value, chapters[0]
    for chapter in chapters[1:]:
        value = by_chapter[chapter]
        if value == current_value:
            continue
        current_value = value
        if value != "unknown":
            last_value, last_start = value, chapter
    return last_value, last_start


def _regime_at_date(in_date: list[PersonMarker]) -> str | None:
    """Régime parmi les marqueurs **datés** d'une entité (C-2/C-3).

    Une décision humaine (`auteur="human"`) l'emporte sans vote, y compris
    quand elle efface le régime (`gender` NULL ou `unknown` → `unknown`,
    jamais re-tranchée) ; sinon le vote de `reduce_gender` tranche. Rien n'est
    inventé : sans observation, `None`.
    """
    human = [m for m in in_date if m.auteur == "human"]
    if human:
        last = max(human, key=lambda m: (m.chapter, m.version, m.id or 0))
        return last.gender or "unknown"
    value, _from = reduce_gender(
        [(m.chapter, m.gender or "unknown", 2 if m.evidence else 1) for m in in_date]
    )
    return value


def gender_at_date(
    markers: Sequence[PersonMarker], entity_id: str, chapter_index: int
) -> str | None:
    """Régime de genre valide au chapitre `chapter_index` (C-3, invariant 3).

    Matière : les marqueurs de personne `kind="gender"` datés au plus tard du
    chapitre demandé — jamais de fuite d'un régime ultérieur (anti-spoiler).
    Un marqueur `auteur="human"` est une **décision** (jamais re-tranchée,
    invariant 2) : le dernier en date l'emporte sans vote, y compris s'il
    efface le régime (`gender` NULL → `unknown`). Sinon le régime résulte de
    `reduce_gender` sur les votes restants. Rien n'est inventé : sans
    observation, `None`.
    """
    return _regime_at_date(
        [
            m
            for m in markers
            if m.kind == "gender"
            and m.entity_id == entity_id
            and m.chapter <= chapter_index
        ]
    )


def genders_at_date(
    markers: Sequence[PersonMarker], chapter_index: int
) -> dict[str, str | None]:
    """Régimes de genre par entité au chapitre demandé, en **un seul balayage**.

    Même sémantique que `gender_at_date` (décision humaine puis vote, `None`
    si rien n'est observé) pour les rendus en boucle (fiches, refs, QA) : le
    balayage des marqueurs ne se refait pas par entité.
    """
    in_date: dict[str, list[PersonMarker]] = {}
    for m in markers:
        if m.kind == "gender" and m.chapter <= chapter_index:
            in_date.setdefault(m.entity_id, []).append(m)
    return {eid: _regime_at_date(ms) for eid, ms in in_date.items()}


class AddressRule(BaseModel):
    """Matrice d'appel **dirigée** (P9) : forme employée par A vers B, par plage.

    Distinction T-V (étiquettes canoniques `tu` = informel, `vous` = formel) ;
    les marqueurs de surface viennent du profil de langue cible. `entity_a` est
    le **locuteur**, `entity_b` l'interlocuteur (`A → B : vous`) ; `niveau`
    affine le registre au-delà du T-V (`familier | neutre | respectueux |
    honorifique`). Append-only.
    """

    id: int | None = None
    entity_a: str
    entity_b: str
    form: str  # "tu" | "vous"
    # P9 : niveau de registre de l'appel (`None` = non observé, ancienne ligne).
    niveau: str | None = None  # familier | neutre | respectueux | honorifique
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
