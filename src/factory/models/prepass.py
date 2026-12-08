"""Schémas de sortie LLM du pré-passe (M1).

Ces modèles valident les réponses structurées de la passerelle (extraction par
chapitre, guide de style, revue croisée, fusion d'entités ambigües). Ils
reflètent le schéma d'extraction versionné (`prompts/{version}/extract.json`,
actuel : v4).
"""

from __future__ import annotations

import json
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
    # C-1 (D-Q1) : genre grammatical observé **avec la preuve source** —
    # `unknown` par défaut, jamais deviné (« unknown plutôt qu'inventer »).
    # `plural` couvre les collectifs (factions, foules).
    gender: Literal["masculine", "feminine", "neuter", "plural", "unknown"] = "unknown"
    gender_evidence: str = ""
    # D-4 : discriminant d'homonyme (« le mendiant » / « l'empereur ») — deux
    # formes identiques avec des désambiguïsants divergents sont des homonymes,
    # pas une seule entité.
    disambiguator: str = ""
    # D-4 : lien d'alias daté — « cette forme est un alias de la forme X »,
    # observé dans **ce** chapitre : le chapitre de révélation de l'identité,
    # jamais la première occurrence de la surface.
    alias_of: str | None = None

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
    # D-5 : facettes structurées de la fiche — quand non vides, le fait pose
    # aussi le statut (« mort ») ou le camp (« Empire ») de l'entité à sa date.
    statut: str = ""
    camp: str = ""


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
    # C-1 : honorifique de surface employé par `subject` vers `object`
    # (« 様 », « Monsieur ») — marqueur de personne persisté daté (C-2).
    honorific: str = ""
    # P9 : niveau de registre de l'appel, au-delà du T-V. Observé dans le texte
    # (honorifique, emphase, distance) ; « neutre » quand rien ne se dégage.
    niveau: Literal["familier", "neutre", "respectueux", "honorifique"] = "neutre"


class ExtractedSelfRef(BaseModel):
    """Auto-désignation (C-1) : « 俺 »/« 僕 »/« 私 », « je »/« moi » + registre."""

    model_config = ConfigDict(populate_by_name=True)

    entity: str
    form: str
    register_info: str = Field(default="", alias="register")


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
    self_refs: list[ExtractedSelfRef] = Field(default_factory=list)
    register_info: RegisterInfo = Field(
        default_factory=lambda: RegisterInfo(dominant="mixed"), alias="register"
    )
    summary: str = ""
    risks: list[RiskNote] = Field(default_factory=list)


class DeltaEntity(BaseModel):
    """Surface d'entité du balayage delta (D-9) : forme exacte + type."""

    form: str
    type: EntityType


class DeltaExtraction(BaseModel):
    """Sortie structurée du balayage delta d'entités (D-9, rôle `extractor`).

    Volontairement étroite (une seule sortie) : le delta cherche des **formes**
    nouvelles, pas des décisions. Le type accompagne la forme pour la
    priorisation du noyau (D-8) ; genre, rôle et liens d'alias restent hors
    périmètre (jamais devinés, jamais tranchés ici — invariant 2).
    """

    entities: list[DeltaEntity] = Field(default_factory=list)


class StyleGuideContent(BaseModel):
    """Guide de style (rôle `analyst`) : voix, temps, registre, conventions.

    D-6 : `idioms_fixed_expressions` remplace l'ancien libellé zh-specific
    `chengyu` (lecture tolérante des anciens guides) ; `address_and_names`
    porte les noms et formes d'appel (tutoiement, honorifiques,
    auto-désignations).
    """

    voice: str
    tense: str
    register_by_scene: dict[str, str] = Field(default_factory=dict)
    idioms_fixed_expressions: str = ""
    poetry: str = ""
    onomatopoeia: str = ""
    system_messages: str = ""
    address_and_names: str = ""

    @field_validator("register_by_scene", mode="before")
    @classmethod
    def _coerce_register_by_scene(cls, value: object) -> object:
        """Tolere un dictionnaire serialise en chaine JSON (sortie de modele).

        Le modele rend parfois ``{"dialogue": "..."}`` comme **chaine** au lieu
        d'un objet ; la sortie reste exploitable et le guide est stocke sans
        rejet. Une chaine non JSON reste refusee par le schema.
        """
        if isinstance(value, str):
            if not value.strip():
                return {}
            try:
                parsed = json.loads(value)
            except json.JSONDecodeError:
                return value
            if isinstance(parsed, dict):
                return parsed
        return value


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


NamingStrategy = Literal["keep", "translate", "transliterate", "hybrid"]


class CouncilDecision(BaseModel):
    """Décision du conseil (rôle `council`) sur un désaccord de la revue croisée.

    Même régime de traçabilité que le namer : le conseil déclare sa stratégie
    (une valeur de `NamingStrategy`) et sa confiance (0..1), en plus de la forme
    cible et de la justification. Une décision du conseil sans stratégie ni
    confiance est invalide au schéma (invariant 2 : une décision n'existe que
    si elle a été tranchée et tracée).
    """

    target_form: str = Field(min_length=1)
    strategie: NamingStrategy
    confidence: float = Field(ge=0.0, le=1.0)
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


class AliasVerdict(BaseModel):
    """Verdict unitaire d'une paire de variantes dans un lot (D-3)."""

    short: str
    long: str
    same_entity: bool
    reason: str = ""


class AliasBatchResolution(BaseModel):
    """Lot de verdicts de fusion par contenance (D-3 : traitement par lots).

    Un lot répond pour plusieurs paires d'un coup : la traîne des candidats
    n'est plus coupée par un plafond silencieux (100) — le reliquat (paires
    sans verdict, lots échoués) est compté et rendu visible (A-8).
    """

    verdicts: list[AliasVerdict] = Field(default_factory=list)


class EntitySplit(BaseModel):
    """Validation de séparation d'homonymes (D-4) : `split` = deux entités."""

    split: bool
    reason: str = ""


class CondensedFact(BaseModel):
    """Condensé d'un fold de faits (D-5) : remplace un lot de faits.

    `revealed_at_chapter` = le **plus grand** chapitre des faits condensés (jamais
    antérieur : un condensé ne divulgue rien avant que ses sources soient
    révélées — invariant 3).
    """

    fact: str
    statut: str = ""
    camp: str = ""
    revealed_at_chapter: int | None = None


class SupersedeLink(BaseModel):
    """Contradiction résolue par le fold (D-5) : `replacement` remplace `superseded`."""

    superseded: str
    replacement: str


class FactFold(BaseModel):
    """Sortie du fold de faits par entité (D-5) : condensé + contradictions.

    `superseded` : les faits **contradictoires** (`superseded`) sont remplacés par
    le fait survivant (`replacement`) ; le survivant est conservé tel quel, daté
    comme au départ.
    """

    condensed: list[CondensedFact] = Field(default_factory=list)
    superseded: list[SupersedeLink] = Field(default_factory=list)


class SummaryFold(BaseModel):
    """Réduction de résumés (rôle `analyst`) : chapitre → arc → œuvre."""

    summary: str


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
