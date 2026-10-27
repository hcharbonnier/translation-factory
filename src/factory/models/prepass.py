"""Schémas de sortie LLM du pré-passe (M1).

Ces modèles valident les réponses structurées de la passerelle (extraction par
chapitre, guide de style, revue croisée, fusion d'entités ambigües). Ils
reflètent le schéma d'extraction versionné (`prompts/{version}/extract.json`,
actuel : v4).
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from factory.models.bible import EntityType

EntityRole = Literal["protagonist", "antagonist", "secondary", "mention"]
RegisterKind = Literal["formal", "familiar", "martial", "supernatural", "humorous", "mixed"]

_ENTITY_ROLES: frozenset[str] = frozenset(
    ("protagonist", "antagonist", "secondary", "mention")
)


class ExtractedEntity(BaseModel):
    form: str
    type: EntityType
    role: EntityRole

    @field_validator("role", mode="before")
    @classmethod
    def _tolerant_role(cls, value: object) -> object:
        """Tolérance de normalisation sur le champ `role` (indice heuristique).

        Le modèle confond parfois `type` et `role` (ex. `role: "place"`) ; une
        valeur inconnue est normalisée en `"mention"` (rôle neutre) plutôt que de
        faire échouer toute la sortie — `role` n'alimente qu'une heuristique
        d'ambiguïté dans le reduce, jamais une décision de terminologie. Les
        valeurs valides passent inchangées.
        """
        if isinstance(value, str):
            normalized = value.strip().lower()
            if normalized in _ENTITY_ROLES:
                return normalized
            return "mention"
        return value


class ExtractedRelation(BaseModel):
    subject: str
    object: str
    relation: str
    evidence: str


class ExtractedFact(BaseModel):
    entity: str
    fact: str


class ExtractedAddress(BaseModel):
    """Forme d'appel observée entre deux entités (distinction T-V, toute langue).

    `subject`/`object` sont des **formes extraites** (alias) ; `form` est l'étiquette
    canonique de la distinction T-V (`tu` = informel, `vous` = formel) — terme de
    linguistique standard, indépendant de la langue. Le profil cible associe ces
    étiquettes à ses marqueurs (`PolitenessRules.markers`).
    """

    subject: str
    object: str
    form: Literal["tu", "vous"]
    evidence: str = ""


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
    address_forms: list[ExtractedAddress] = Field(default_factory=list)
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
    """Verdict de la revue croisée (2e famille) sur une décision de terminologie.

    `confirm_keep` : confirmation **explicite** d'une conservation (`keep`) sur
    un type commun (faction, technique, objet, titre, lieu descriptif) — sans
    elle, le routage par risque saisit le conseil même si le relecteur est
    d'accord (D-N6). Compatibilité : les réponses antérieures au champ valent
    `False` par défaut (aucun effet sur les verdicts existants).
    """

    entity_id: str
    agree: bool
    proposed_target_form: str | None = None
    reason: str | None = None
    confirm_keep: bool = False


class ReviewResult(BaseModel):
    verdicts: list[ReviewVerdict] = Field(default_factory=list)


class CouncilDecision(BaseModel):
    """Décision du conseil (rôle `council`) sur un désaccord de la revue croisée."""

    target_form: str
    justification: str | None = None


class CouncilVerdict(CouncilDecision):
    """Arbitrage du conseil pour **un** désaccord, dans un lot.

    L'`entity_id` rattache la décision à son désaccord (jamais par l'ordre
    d'apparition dans la réponse).
    """

    entity_id: str


class CouncilBatchDecision(BaseModel):
    """Arbitrage du conseil sur un **lot** de désaccords (rôle `council`).

    Un appel par désaccord coûtait 84 % des tokens de sortie du projet (225
    appels mesurés, ~1 900 tokens de sortie pour ~540 d'entrée) : le conseil
    arbitre désormais plusieurs désaccords par appel. Une entrée par désaccord,
    identifiée par `entity_id` — la décision est rattachée à son désaccord par
    cet identifiant, jamais par l'ordre d'apparition.
    """

    decisions: list[CouncilVerdict] = Field(default_factory=list)


class TypeResolution(BaseModel):
    """Résolution d'un conflit de type sur une même forme (rôle `analyst`).

    `same_entity` : les surfaces en conflit désignent-elles la même entité ?
    Un groupe compact à types conflictuels n'est fusionné que si `same_entity`
    (validé par le LLM) — sinon il est scindé par type. Défaut `True` : un
    verdict de type seul (ancien format) reste une fusion.
    """

    same_entity: bool = True
    type: EntityType
    reason: str | None = None


class AliasResolution(BaseModel):
    """Deux formes désignent-elles la même entité ? (rôle `analyst`).

    Fusion par contenance uniquement (`黛玉` ⊂ `林黛玉`) — jamais automatique :
    `Han` ⊂ `Hannah` n'est pas une variante. Toute paire de langues.
    """

    same_entity: bool
    reason: str | None = None


class SummaryFold(BaseModel):
    """Réduction de résumés (rôle `analyst`) : chapitre → arc → œuvre."""

    summary: str


NamingStrategy = Literal["keep", "translate", "transliterate", "hybrid"]


class NamingDecision(BaseModel):
    """Décision de nommage éditorial d'une entité (rôle `namer`, D-N2).

    Le namer tranche les entités qu'aucune règle mécanique n'a décidées
    (profils hors zh/ja). Stratégie explicite — jamais de repli « identité »
    implicite (D-N1) : une entité absente de la réponse reste **non décidée**.
    """

    entity_id: str
    strategie: NamingStrategy
    target_form: str = Field(min_length=1)
    short_form: str | None = None
    confidence: float = Field(ge=0.0, le=1.0)
    justification: str = Field(min_length=1)


class NamingBatch(BaseModel):
    """Sortie du namer sur un lot d'entités sans décision mécanique (rôle `namer`)."""

    decisions: list[NamingDecision] = Field(default_factory=list)
