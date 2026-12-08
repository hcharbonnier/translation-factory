"""Webui : schémas pydantic de l'API (contrat OpenAPI)."""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from factory.db.qa_payload import decode_qa_payload
from factory.translation_policy import PolicyValue


class Role(StrEnum):
    """Rôles webui (§5 du plan) : croissance admin > editor > reader."""

    ADMIN = "admin"
    EDITOR = "editor"
    READER = "reader"


ROLE_RANK: dict[Role, int] = {Role.READER: 0, Role.EDITOR: 1, Role.ADMIN: 2}


class MeasurementPolicyIn(BaseModel):
    """Conventions de mesures d'un PUT, une valeur par dimension.

    Chaque dimension est optionnelle : un client qui n'en fournit qu'une partie
    conserve les valeurs deja stockees (compatibilite ascendante). ``original``
    conserve l'unite source sans conversion (li, chi, cun, jin, liang, du...).
    """

    distance: Literal["metric", "imperial", "original"] | None = None
    weight: Literal["metric", "imperial", "original"] | None = None
    volume: Literal["metric", "imperial", "original"] | None = None
    area: Literal["metric", "imperial", "original"] | None = None
    speed: Literal["metric", "imperial", "original"] | None = None
    temperature: Literal["celsius", "fahrenheit", "original"] | None = None


class MeasurementPolicyOut(BaseModel):
    """Conventions de mesures effectives : toutes les dimensions presentes."""

    distance: Literal["metric", "imperial", "original"] = "original"
    weight: Literal["metric", "imperial", "original"] = "original"
    volume: Literal["metric", "imperial", "original"] = "original"
    area: Literal["metric", "imperial", "original"] = "original"
    speed: Literal["metric", "imperial", "original"] = "original"
    temperature: Literal["celsius", "fahrenheit", "original"] = "original"


class TranslationPolicyIn(BaseModel):
    """Politique de traduction en entree : sections optionnelles, fusionnees.

    Un champ absent (ou ``null``) conserve la valeur stockee. Un client legacy
    qui n'envoie que les noms ne remet donc pas les mesures a ``original`` ni la
    convention horaire a ``auto``.
    """

    characters: PolicyValue | None = None
    organizations: PolicyValue | None = None
    places: PolicyValue | None = None
    measurements: MeasurementPolicyIn | None = None
    times: Literal["auto", "12h", "24h"] | None = None


class TranslationPolicyOut(BaseModel):
    """Politique effective + provenance d'un eventuel heritage de serie."""

    characters: PolicyValue = PolicyValue.AUTO
    organizations: PolicyValue = PolicyValue.AUTO
    places: PolicyValue = PolicyValue.AUTO
    measurements: MeasurementPolicyOut = Field(default_factory=MeasurementPolicyOut)
    #: Convention horaire effective (``auto`` = resolue par la langue cible).
    times: Literal["auto", "12h", "24h"] = "auto"
    origin: str | None = None
    origin_title: str | None = None
    #: Horodatage UTC de la derniere confirmation explicite (PUT reussi).
    #: ``None`` = jamais confirmee. Metadonnee, hors du JSON de politique et
    #: de toute empreinte : n'invalide rien.
    confirmed_at: datetime | None = None


def default_translation_policy_out() -> TranslationPolicyOut:
    """Politique par defaut (``auto`` partout) pour les oeuvres sans colonne."""
    return TranslationPolicyOut()


class UserOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    username: str
    role: Role
    is_active: bool
    must_change_password: bool
    created_at: datetime
    last_login_at: datetime | None = None
    theme: str | None = None


class LoginRequest(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=256)


class LoginResponse(BaseModel):
    user: UserOut
    csrf_token: str


class PasswordChangeRequest(BaseModel):
    current_password: str = Field(min_length=1, max_length=256)
    new_password: str = Field(min_length=8, max_length=256)


class ThemeUpdateRequest(BaseModel):
    """Préférence de thème webui : `dark`/`light`, ou `null` pour suivre le navigateur."""

    theme: Literal["dark", "light"] | None = None


class UserCreateRequest(BaseModel):
    username: str = Field(min_length=3, max_length=64, pattern=r"^[A-Za-z0-9_.-]+$")
    password: str = Field(min_length=8, max_length=256)
    role: Role = Role.READER


class UserUpdateRequest(BaseModel):
    role: Role | None = None
    is_active: bool | None = None
    password: str | None = Field(default=None, min_length=8, max_length=256)
    must_change_password: bool | None = None


class AuditLogOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    user_id: int | None
    action: str
    entity_type: str | None
    entity_id: str | None
    detail: dict[str, Any] | None
    created_at: datetime


class ConfigDriftOut(BaseModel):
    """Corpus déprécié d'une œuvre (D-M24) : marquage visuel, relance facultative."""

    deprecated: bool
    stale_segments: int
    stale_chapters: int
    current_specs: list[str]
    stale_specs: list[dict[str, Any]]


class JobOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    work_id: str
    stage: str
    status: str
    params: dict[str, Any] | None = None
    progress: dict[str, Any] | None = None
    result: dict[str, Any] | None = None
    error: str | None = None
    triggered_by: str | None = None
    started_at: datetime | None = None
    finished_at: datetime | None = None


class JobCreateRequest(BaseModel):
    stage: str = Field(min_length=1, max_length=32)
    params: dict[str, Any] | None = None
    # Arrêt explicite des jobs actifs conflictuels avant le lancement (confirmé
    # par l'interface) — refus si l'un d'eux tourne dans un autre processus.
    stop_active: bool = False
    # Jobs **confirmés** par l'opérateur (l'ensemble des conflits affichés) :
    # un conflit apparu entre-temps n'est jamais arrêté sans confirmation.
    stop_job_ids: list[int] | None = Field(default=None, max_length=50)


class RerunRequest(BaseModel):
    force: bool = False
    stop_active: bool = False
    stop_job_ids: list[int] | None = Field(default=None, max_length=50)


class StopRequest(BaseModel):
    """Arrêt : `force` ferme une ligne `stopping` sans attendre l'exécutant."""

    force: bool = False


class JobConflictOut(BaseModel):
    """Job actif qui verrouille le lancement d'une étape (dialogue « arrêter et lancer »)."""

    id: int
    stage: str
    status: str
    triggered_by: str | None = None
    # Faux : exécuté par un autre processus — arrêt coopératif, jamais de
    # reprise en force derrière (le verrou est conservé jusqu'à prise d'effet).
    hard_stoppable: bool


class WorkRelationOut(BaseModel):
    """Relation de série déclarée par une œuvre (suite / même univers / préquelle)."""

    model_config = ConfigDict(from_attributes=True)

    id: int | None = None
    work_id: str
    related_work_id: str
    kind: str  # sequel | same_universe | prequel
    related_title: str | None = None


class WorkRelationCreate(BaseModel):
    related_work_id: str = Field(min_length=1, max_length=32)
    kind: Literal["sequel", "same_universe", "prequel"]


class InheritanceReportOut(BaseModel):
    """Rapport d'héritage d'une relation (ce qui est copié, sauté, divergé)."""

    related_work_id: str
    kind: str  # sequel | same_universe | prequel
    entities: int = 0
    aliases: int = 0
    decisions: int = 0
    facts: int = 0
    relations: int = 0
    address_rules: int = 0
    style_versions: int = 0
    skipped: int = 0
    diverged: int = 0
    summary_ref: str | None = None
    summary_version: int | None = None


class InheritanceRefreshOut(BaseModel):
    reports: list[InheritanceReportOut] = Field(default_factory=list)
    copied: int = 0
    stale_chapters: list[int] = Field(default_factory=list)


class TranslationStatsOut(BaseModel):
    """Statistiques de traduction publiée par œuvre (ablation, `docs/rapport.md` §6).

    Périmètre : lignes **courantes** publiées (`accepted`/`flagged`, une par
    segment). Le producteur d'une ligne est classé par spec : `second_chance`
    (specs du rôle `second_chance_translator` réellement journalisées dans
    `llm_calls` sur les runs de l'œuvre), `human` (édition manuelle), sinon
    `translator` (les réparations portent la spec du traducteur : même rôle).
    « Flaggés originaux » (`flagged_original`) = lignes traducteur encore
    flaggées + segments publiés par la seconde chance (elle ne tourne que sur
    des fenêtres flaggées) ; `second_chance_repair_pct` est le rapport
    `second_chance_repaired / flagged_original`, servi tel quel pour que les
    consommateurs n'en redéfinissent jamais le dénominateur.
    """

    performed: int = 0
    flagged: int = 0
    flagged_pct: float = 0.0
    translator_performed: int = 0
    translator_flagged: int = 0
    translator_flagged_pct: float = 0.0
    second_chance_used: int = 0
    second_chance_repaired: int = 0
    flagged_original: int = 0
    second_chance_repair_pct: float = 0.0


class WorkOut(BaseModel):
    id: str
    title: str
    source_language: str
    target_language: str
    chapter_count: int
    chapter_status: dict[str, int]
    cost_usd: float
    bible_version: int | None = None
    active_jobs: int
    archived_at: datetime | None = None
    relations: list[WorkRelationOut] = Field(default_factory=list)
    translations: TranslationStatsOut = Field(default_factory=TranslationStatsOut)
    translation_policy: TranslationPolicyOut = Field(
        default_factory=default_translation_policy_out
    )


class WorkDetailOut(WorkOut):
    jobs: list[JobOut]
    stages: dict[str, str]


class AliasOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int | None = None
    alias_form: str
    from_chapter: int | None = None
    to_chapter: int | None = None
    frequency: int = 0
    version: int = 1
    auteur: str = "prepass"


class DecisionVersionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    version: int
    target_form: str
    strategie: str | None = None
    justification: str | None = None
    valid_from_chapter: int | None = None
    valid_to_chapter: int | None = None
    auteur: str
    #: Confiance déclarée par le namer (N5, migration `0020`) : `None` pour une
    #: décision mécanique, une correction du conseil ou une édition humaine.
    confidence: float | None = None
    created_at: datetime | None = None


class DecisionDiffOut(BaseModel):
    from_version: int | None
    to_version: int
    changes: dict[str, dict[str, Any]]


class EntityOut(BaseModel):
    id: str
    type: str
    canonical_form: str
    first_chapter: int | None = None
    revealed_at_chapter: int | None = None
    frequency: int = 0
    # C-5 : genre éditable (régime courant) et rôle narratif (D-8).
    gender: str | None = None
    gender_from_chapter: int | None = None
    role: str | None = None
    aliases: list[AliasOut] = []
    current_decision: DecisionVersionOut | None = None


class EntityDetailOut(EntityOut):
    decision_history: list[DecisionVersionOut] = []
    diffs: list[DecisionDiffOut] = []
    facts: list[FactOut] = []
    address_rules: list[AddressRuleOut] = []


class EntityOccurrenceOut(BaseModel):
    """Une occurrence source d'une entité, ancrée dans un extrait (lecture seule).

    `excerpt[match_start:match_end] == form` : les ancres sont relatives à
    l'extrait, pas au segment (le texte narratif reste borné).
    """

    segment_id: str
    chapter_index: int
    chapter_title: str | None = None
    segment_index: int
    form: str
    excerpt: str
    match_start: int
    match_end: int
    translation_text: str | None = None
    translation_status: str | None = None


class EntityOccurrencesOut(BaseModel):
    """Page d'exemples d'usage source d'une entité (W3/W6, lecture seule).

    `total` est plafonné (`truncated` signale la borne atteinte) ; les résultats
    sont paginés et plafonnés par chapitre.
    """

    entity_id: str
    canonical_form: str
    total: int
    truncated: bool = False
    limit: int
    offset: int
    items: list[EntityOccurrenceOut] = []


class BibleQualityIssueOut(BaseModel):
    """Un défaut de donnée de bible (lecture seule, avertissement).

    `sample_chapters` est un échantillon borné de chapitres (jamais une liste
    complète), `occurrence_count` une mesure de la surface concernée. Aucun texte
    source n'est transmis : seul le libellé court `message` l'est.
    """

    code: str
    severity: str
    entity_id: str
    canonical_form: str
    target_form: str | None = None
    alias_form: str | None = None
    chapter_from: int | None = None
    chapter_to: int | None = None
    occurrence_count: int = 0
    sample_chapters: list[int] = []
    message: str


class BibleQualityOut(BaseModel):
    """Rapport borné de qualité des données de bible (lecture seule).

    `counts_by_code`/`counts_by_severity` portent sur les `issues` rendues (la
    liste est plafonnée) ; `truncated` signale qu'une borne a été atteinte.
    """

    work_id: str
    issues: list[BibleQualityIssueOut] = []
    counts_by_code: dict[str, int] = {}
    counts_by_severity: dict[str, int] = {}
    truncated: bool = False


class TermReviewRequest(BaseModel):
    """Décision modifiée à soumettre au relecteur (aperçu, **sans écriture**).

    Chaque champ absent garde la valeur de la décision courante. Le relecteur
    (et le conseil) ne produisent qu'un avis : aucune décision n'est écrite
    (D-N8, une édition humaine n'est pas re-décidée par la machine). Les dates
    de validité ne sont pas relues : le verdict porte sur la forme, la stratégie
    et la justification.
    """

    target_form: str | None = Field(default=None, min_length=1, max_length=512)
    strategie: str | None = Field(default=None, max_length=256)
    justification: str | None = Field(default=None, max_length=4000)


class TermReviewOut(BaseModel):
    """Verdict borné du relecteur sur une décision (rapport seul, D-N8).

    `council_target_form`/`council_justification` ne sont renseignés que si le
    conseil a été saisi et a tranché. `llm_call_id`/`reviewer_model` portent la
    provenance de la relecture (invariant 9).
    """

    entity_id: str
    agree: bool
    proposed_target_form: str | None = None
    reason: str | None = None
    confirm_keep: bool = False
    council_target_form: str | None = None
    council_justification: str | None = None
    reviewer_model: str
    llm_call_id: int | None = None


class BibleOut(BaseModel):
    work_id: str
    version: int
    entities: list[EntityOut] = []
    style_guide: dict[str, Any] | None = None
    style_version: int | None = None
    style_auteur: str | None = None
    address_rules: list[AddressRuleOut] = []
    relations: list[RelationOut] = []
    # C-5 : entités sans genre décidé (jamais deviné) — indicateur webui.
    unknown_gender_count: int = 0


class SeriesBibleRelationOut(BaseModel):
    """A declared relation inside the series component (read-only)."""

    work_id: str
    related_work_id: str
    kind: str


class SeriesBibleWorkOut(BaseModel):
    """Progress and provenance counts of one work in a series (read-only)."""

    id: str
    title: str
    source_language: str
    target_language: str
    chapter_count: int = 0
    chapter_status: dict[str, int] = {}
    bible_version: int | None = None
    archived_at: datetime | None = None
    inherited_decisions: int = 0
    local_decisions: int = 0
    undecided_entities: int = 0


class SeriesBibleEntryOut(BaseModel):
    """One current entity decision in a series work, with its provenance.

    `inherited` is true only for `auteur="inherited"`; `origin_work_id` and
    `origin_ref_id` are the stable ids of the source work and source row.
    """

    work_id: str
    entity_id: str
    canonical_form: str
    type: str
    target_form: str | None = None
    strategie: str | None = None
    auteur: str | None = None
    inherited: bool = False
    origin_work_id: str | None = None
    origin_ref_id: str | None = None
    origin_work_title: str | None = None
    version: int | None = None


class SeriesBibleOut(BaseModel):
    """Grouped, read-only bible view of the series containing a work (S12.3)."""

    series_key: str
    focus_work_id: str
    works: list[SeriesBibleWorkOut] = []
    entries: list[SeriesBibleEntryOut] = []
    relations: list[SeriesBibleRelationOut] = []
    total_entries: int = 0
    limit: int = 500
    offset: int = 0
    truncated: bool = False


class DecisionEditRequest(BaseModel):
    expected_version: int = Field(ge=0)
    target_form: str = Field(min_length=1, max_length=512)
    strategie: str | None = Field(default=None, max_length=256)
    justification: str | None = Field(default=None, max_length=4000)
    valid_from_chapter: int | None = Field(default=None, ge=1)
    valid_to_chapter: int | None = Field(default=None, ge=1)
    invalidate: bool = True
    reason: str | None = Field(default=None, max_length=512)


class ImpactOut(BaseModel):
    stale_chapters: list[int]
    chapter_count: int
    segment_count: int


class RenameEntityOut(BaseModel):
    """Entité sélectionnée pour un re-nommage (N7 identité, N6 non décidées)."""

    entity_id: str
    canonical_form: str
    #: Forme cible courante (`identity`) ; `None` : l'entité n'a pas de décision
    #: (`undecided`) — la future forme est inconnue avant le namer.
    target_form: str | None = None
    version: int


class RenamePreviewOut(BaseModel):
    """Aperçu du re-nommage (N7/N6) : sélection + impact, **sans écriture**.

    La borne haute de l'impact simulé précède toute écriture ; le re-nommage
    lui-même est le job `rename` (même file que les autres étapes).
    """

    selected: int
    entities: list[RenameEntityOut] = Field(default_factory=list)
    chapter_count: int = 0
    segment_count: int = 0
    stale_chapters: list[int] = Field(default_factory=list)


class ProposalsApplyRequest(BaseModel):
    """Ratification en masse des propositions du namer (N6, écran Bible).

    `entity_ids` : restreint le périmètre ; `None` = toutes les propositions
    namer courantes de l'œuvre. `expected_versions` : versions **renvoyées
    par l'aperçu** (`GET /bible/proposals`) — une proposition absente de la
    carte ou dont la version a bougé depuis l'aperçu est écartée (`skipped`),
    jamais ratifiée à l'insu du relecteur. Une carte **vide** (`{}`) écarte
    tout ; l'omettre retombe sur le verrou du snapshot courant (appel
    programmatique).
    """

    entity_ids: list[str] | None = Field(default=None, max_length=1000)
    expected_versions: dict[str, int] | None = Field(default=None)
    invalidate: bool = True
    reason: str | None = Field(default=None, max_length=512)


class ProposalsApplyOut(BaseModel):
    """Bilan de la ratification : propositions ratifiées/écartées + impact."""

    applied: int
    skipped: int
    impact: ImpactOut | None = None


class DecisionEditOut(BaseModel):
    decision: DecisionVersionOut
    impact: ImpactOut | None = None


class SynonymRequest(BaseModel):
    context: str = Field(default="", max_length=8000)


class SynonymCandidateOut(BaseModel):
    form: str
    justification: str


class SynonymsOut(BaseModel):
    candidates: list[SynonymCandidateOut]
    model: str | None = None


class SynonymMultiRequest(BaseModel):
    """Demande multi-modèles : contexte + sélection explicite optionnelle.

    Sans `model_ids`, chaque modèle actif sur un backend disponible est
    interrogé. Une liste vide est une sélection explicite vide (refusée) — elle
    ne vaut pas « tous ».
    """

    context: str = Field(default="", max_length=8000)
    model_ids: list[int] | None = Field(default=None, max_length=100)


class SynonymProposalOut(BaseModel):
    """Résultat d'un modèle : candidats, provenance et coût, ou erreur isolée."""

    model_id: int
    model_name: str
    backend_id: str
    backend_name: str
    candidates: list[SynonymCandidateOut]
    cost_usd: float | None = None
    latency_ms: int = 0
    cached: bool = False
    error: str | None = None


class SynonymsMultiOut(BaseModel):
    proposals: list[SynonymProposalOut]


class TranslationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    attempt: int
    texte: str
    model: str | None = None
    status: str
    context_hash: str
    prompt_version: str | None = None
    bible_version: int | None = None
    created_at: datetime
    # J4 (plan §2.3) : produite par une version antérieure du prompt —
    # empreinte de contenu hors des empreintes effectives courantes.
    prompt_outdated: bool = False


class QaOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    kind: str
    checks: Any = None
    score: float | None = None
    #: Version du protocole de score (`qa/routing.SCORE_VERSION`, migration
    #: `0021`) : `None` = score historique. Les comparaisons (original vs
    #: proposition) ne valent qu'à version identique — jamais de delta entre
    #: deux protocoles de notation.
    score_version: str | None = None
    verdict: str | None = None
    judge_model: str | None = None

    @field_validator("checks", mode="before")
    @classmethod
    def _parse_checks(cls, value: Any) -> Any:
        """`qa_results.checks` native JSON, ou texte historique : on renvoie objet."""
        return decode_qa_payload(value)


class FlagReasonOut(BaseModel):
    """Raison lisible d'un statut `flagged` (relecture).

    `code` est stable et ASCII : l'interface le traduit, `detail` ne porte
    qu'un nom de controle, une categorie MQM ou une valeur de seuil. `expected`
    et `quote` portent de **courts extraits** de relecture (forme de bible
    attendue, jeton parasite ou citation du juge) : jamais un prompt, un secret
    ni le texte source/cible complet. Le helper `factory.web.flag_reasons` est la
    seule source de ces lignes.
    """

    source: Literal["status", "deterministic", "judge", "confidence", "minor_count"]
    code: str
    severity: str | None = None
    segment_id: str | None = None
    confidence: float | None = None
    count: int | None = None
    detail: str | None = None
    expected: str | None = None
    quote: str | None = None


class SegmentOut(BaseModel):
    id: str
    index: int
    type: str
    source_text: str
    char_count: int
    translation: TranslationOut | None = None
    history: list[TranslationOut] = []
    qa: list[QaOut] = []
    #: QA de la traduction **remplacée** par une proposition en attente (ligne
    #: finale précédente) : sert à la comparaison des scores en relecture.
    original_qa: list[QaOut] = []
    #: Raisons du flag, deterministes et bornees (vide hors statut `flagged`).
    flag_reasons: list[FlagReasonOut] = []
    #: Niveau derive du flag : `blocking` seulement si un controle deterministe
    #: bloquant a echoue (reparation autorisee) ; `warning` sinon (juge
    #: consultatif, controles non calibres). `None` hors statut `flagged` :
    #: `translations.status` reste binaire (compatibilite).
    flag_severity: str | None = None


class ProposalStatusOut(BaseModel):
    """État d'une proposition (brouillon) : évaluée ou en attente du juge.

    Sonde légère pour la relecture — la vue bilingue n'est pas rechargée en
    boucle pendant l'évaluation hors requête.
    """

    segment_id: str
    evaluated: bool


class AiProposalRequest(BaseModel):
    """Modèle choisi pour une proposition IA d'un segment (instance active)."""

    model: int = Field(gt=0)


class AiProposalOut(BaseModel):
    """Proposition IA non persistée : texte alternatif et provenance de l'appel.

    `cached` signale une reprise du cache d'idempotence (aucune requête LLM
    émise). `reasoning_fallback` signale que les leviers de raisonnement du
    rôle traducteur n'étaient pas compatibles avec le profil publié du modèle
    choisi : l'appel est parti **sans** raisonnement, jamais avec un levier
    incompatible. Aucun prompt ni secret n'est exposé.
    """

    text: str
    model: str
    model_label: str
    latency_ms: int
    cost_usd: float
    thinking: bool | None = None
    cached: bool
    reasoning_fallback: bool = False
    reasoning_note: str | None = None


class ChapterOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    index: int
    title: str | None = None
    char_count: int
    segment_count: int
    status: str


class ExpressionOut(BaseModel):
    """Expression (entité de la bible) détectée dans un segment source (W9)."""

    entity_id: str | None = None
    canonical_form: str | None = None
    form: str
    occurrences: int = 1
    target_form: str | None = None
    decision_version: int | None = None
    auteur: str | None = None


class ExpressionUsageOut(BaseModel):
    """Une occurrence de l'expression dans l'œuvre, avec sa traduction finale."""

    segment_id: str
    chapter_index: int
    segment_index: int
    source_text: str
    translation_text: str | None = None
    translation_status: str | None = None
    flagged: bool = False


class ExpressionUsagesOut(BaseModel):
    """Contexte d'utilisation d'une expression dans l'œuvre (relecture)."""

    expression: str
    entity: ExpressionOut | None = None
    total: int
    limit: int
    offset: int
    items: list[ExpressionUsageOut] = []


class SegmentEditRequest(BaseModel):
    texte: str | None = Field(default=None, min_length=1)
    #: `rejected` n'écarte qu'une proposition en attente (jamais de texte).
    status: Literal["accepted", "flagged", "rejected"] | None = None
    reason: str | None = Field(default=None, max_length=512)
    #: Relecture en deux temps : la proposition est créée en `draft` et soumise
    #: au juge (déterministe + MQM) avant toute acceptation définitive.
    evaluate: bool = False
    #: Verrou optimiste (BF-12) : identifiant de la traduction affichée par
    #: l'utilisateur. Fourni, il doit être celui de la ligne courante — sinon
    #: conflit (409) **avant** toute supersession : jamais d'écrasement
    #: silencieux d'une version plus récente (re-traduction, édition concurrente).
    expected_translation_id: int | None = None


class ChapterRetranslateRequest(BaseModel):
    force: bool = False


class AuditFindingOut(BaseModel):
    kind: str
    #: Gravité G-4 : seuls les `blocking` localisés rouvrent une traduction.
    severity: str = "warning"
    entity_id: str | None = None
    segment_id: str | None = None
    details: str = ""


class AuditFindingRecordOut(BaseModel):
    """Ronde d'audit persistée (G-1) — append-only, jamais réécrite."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    round: int
    kind: str
    severity: str
    entity_id: str | None = None
    segment_id: str | None = None
    details: str = ""
    status: str
    created_at: datetime


class InvalidateOut(BaseModel):
    stale_chapters: list[int]
    segment_count: int


class ExportRequest(BaseModel):
    glossary: bool = True
    # Annexe « Notes » (E-5) : paratexte retiré à l'ingestion, non traduit.
    notes: bool = False
    # Relatif au dépôt d'artefacts (jamais de chemin arbitraire, W6.4).
    output_dir: str | None = Field(default=None, max_length=256)


class GlossaryEntryOut(BaseModel):
    source_form: str
    target_form: str
    entity_id: str
    entity_type: str
    strategie: str | None = None
    auteur: str
    inherited: bool
    origin_work_id: str | None = None
    origin_ref_id: str | None = None


class GlossaryExportOut(BaseModel):
    schema_version: int
    work_id: str
    source_language: str
    target_language: str
    label: str
    entry_count: int
    own_count: int
    inherited_count: int
    entries: list[GlossaryEntryOut]


class LlmRoleCostOut(BaseModel):
    role: str
    calls: int
    input_tokens: int
    output_tokens: int
    cost_usd: float


class LlmCallsOut(BaseModel):
    total_calls: int
    total_cost_usd: float
    by_role: list[LlmRoleCostOut]


class RoleConfigOut(BaseModel):
    role: str
    model: str
    spec: str
    thinking: bool | None = None
    reasoning_effort: str | None = None
    reasoning_budget: int | None = None
    max_token: int | None = None
    temperature: float | None = None


class LlmConfigOut(BaseModel):
    base_url: str
    timeout_s: float
    max_concurrency: int
    prompts_version: str
    models_version: str | None = None
    # Configuration prête : les 9 rôles sont assignés en base (D-M29, plus de
    # repli fichier) — bannière explicite côté UI sinon.
    config_ready: bool = False
    # Mode dev/test actif (`dev_override_model` renseigné, D-M13) — bandeau
    # « mode dev/test » sans exposer les réglages (admin).
    dev_mode: bool = False
    roles: list[RoleConfigOut]


class LlmTestRequest(BaseModel):
    role: str = Field(min_length=1, max_length=32)


class LlmTestOut(BaseModel):
    ok: bool
    role: str
    model: str | None = None
    latency_ms: int | None = None
    cost_usd: float | None = None
    response: str | None = None
    error: str | None = None


# ------------------------------------------------- espace admin LLM (M3, §6)


class BackendOut(BaseModel):
    """Backend LLM — **jamais** la clé (D-M11) : `key_set` + indice.

    `extra_headers` suit le même régime : `{nom: indice}` — les valeurs sont
    des credentials (D-M21), chiffrés au repos et jamais rendues.
    """

    id: str
    name: str
    provider: str
    protocol: str
    base_url: str
    key_set: bool
    key_hint: str | None = None
    extra_headers: dict[str, str] | None = None
    timeout_s: float
    max_concurrency: int
    # Debit du backend (appels/s) : `None` = herite du reglage global, 0 = illimite.
    rate_limit_per_second: float | None = None
    enabled: bool
    created_at: datetime | None = None
    updated_at: datetime | None = None


class BackendCreateRequest(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    provider: str = Field(min_length=1, max_length=64)
    protocol: str = Field(default="openai_chat", max_length=32)
    base_url: str = Field(min_length=1, max_length=512)
    api_key: str | None = Field(default=None, max_length=512)
    extra_headers: dict[str, str] | None = None
    timeout_s: float = Field(default=600.0, gt=0)
    max_concurrency: int = Field(default=0, ge=0)
    rate_limit_per_second: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    enabled: bool = True


class BackendUpdateRequest(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    provider: str | None = Field(default=None, min_length=1, max_length=64)
    protocol: str | None = Field(default=None, max_length=32)
    base_url: str | None = Field(default=None, min_length=1, max_length=512)
    api_key: str | None = Field(default=None, max_length=512)
    clear_api_key: bool = False
    extra_headers: dict[str, str] | None = None
    timeout_s: float | None = Field(default=None, gt=0)
    max_concurrency: int | None = Field(default=None, ge=0)
    rate_limit_per_second: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    clear_rate_limit: bool = False
    enabled: bool | None = None


class BackendTestOut(BaseModel):
    ok: bool
    latency_ms: int | None = None
    models_listed: int | None = None
    error: str | None = None


class ProviderPresetOut(BaseModel):
    """Backend connu proposé par l'écran « Backends » (D-M30)."""

    id: str
    label: str
    kind: str
    provider: str
    base_url: str
    protocols: list[str]
    key_required: bool
    endpoint_editable: bool


class ReasoningCompatibilityOut(BaseModel):
    """Compatibilite d'un modele avec la garde de borne du raisonnement.

    `status` : `compatible` (borne dure ou bascule fiable), `indicative`
    (effort seulement, borne douce) ou `incompatible` (profil inconnu ou
    raisonnement impose). `reason` est une cle stable traduite par l'UI.

    `bound_kind` porte le vocabulaire commun backend/UI : `hard` (budget de
    tokens, borne graduee), `indicative` (effort, borne douce), `on_off`
    (bascule fiable : pensee activee **non plafonnee**, jamais « bornee ») ou
    `none`. `can_bound_reasoning` n'est vrai que pour une borne graduee (`hard`) ;
    `hard_bound` reste expose pour la retro-compatibilite.
    """

    status: str
    profile: str | None = None
    hard_bound: bool = False
    can_disable: bool = False
    reason: str = ""
    bound_kind: str = "none"
    can_bound_reasoning: bool = False


class ModelOut(BaseModel):
    backend_id: str
    model_name: str
    source: str
    # Ajouté à l'instance (choix de l'admin) vs candidat découvert au relevé de
    # catalogue — seuls les modèles `active` sont proposés aux rôles.
    active: bool = True
    context_window: int | None = None
    supports_structured_output: bool | None = None
    # Profil de thinking **publié** par le provider : le mode actif
    # (thinking / effort / budget) vit désormais sur le rôle.
    reasoning_options: dict[str, Any] | None = None
    # Garde de borne : le modèle peut-il borner son raisonnement ?
    reasoning_compatibility: ReasoningCompatibilityOut | None = None
    fetched_at: datetime | None = None
    # Carte du SDK (registre `model_cost`, D-M6) : contexte et coûts **en lecture
    # seule** — hors carte / local : `None` et coût 0 $ (D-M22).
    sdk_card: dict[str, Any] | None = None
    # Carte des métadonnées **publiées** par le provider (listing) : contexte et
    # prix indicatifs affichés tels quels. Prix affiché ≠ coût compté : le
    # budget reste sur la carte du SDK (D-M22).
    published_card: dict[str, Any] | None = None


class ModelUpsertRequest(BaseModel):
    model_name: str = Field(min_length=1, max_length=256)
    source: str = Field(default="manual", max_length=16)
    # Présent dans la requête = changé ; absent = valeur conservée (création :
    # ajout à l'instance, donc actif). `false` retire le modèle de la sélection
    # des rôles sans l'effacer.
    active: bool = True
    context_window: int | None = Field(default=None, gt=0)
    supports_structured_output: bool | None = None
    reasoning_options: dict[str, Any] | None = None


class ModelsRefreshOut(BaseModel):
    """Relevé du catalogue fournisseur — enregistre des **candidats** inactifs.

    `discovered` compte les nouveaux candidats enregistrés ; ils ne rejoignent
    l'instance (et la sélection des rôles) qu'après un ajout explicite.
    """

    backend_id: str
    models: list[str]
    discovered: int
    latency_ms: int


class ModelDeleteOut(BaseModel):
    """Suppression d'un modèle — `unassigned_roles` liste les rôles désassignés.

    Avertissement : la suppression reste **autorisée** ; les affectations des
    rôles concernés sont retirées avec le modèle (ils redeviennent « à
    assigner ») et sont signalées ici, côté UI comme côté audit.
    """

    model_name: str
    unassigned_roles: list[str]


class RoleAssignmentOut(BaseModel):
    """Affectation d'un modèle à un rôle + carte-guide (annexe 2, §6.2)."""

    role: str
    backend_id: str | None = None
    model: str | None = None
    spec: str | None = None
    thinking: bool | None = None
    reasoning_effort: str | None = None
    reasoning_budget: int | None = None
    max_token: int | None = None
    temperature: float | None = None
    effort_ladder: list[str] = []
    output_mode: str = "tool_call"
    guide_key: str = ""
    assigned: bool = False
    #: Rôle optionnel (`namer`) : repli affiché quand le rôle n'est pas affecté.
    fallback: str | None = None


class RoleSaveRequest(BaseModel):
    backend_id: str = Field(min_length=1, max_length=64)
    model: str = Field(min_length=1, max_length=256)
    max_token: int | None = Field(default=None, gt=0)
    temperature: float | None = Field(default=None, ge=0, le=2, allow_inf_nan=False, strict=True)
    # Leviers de raisonnement du **rôle** (migration 0030) : `None` = aucun
    # réglage explicite (défaut du provider). Validation croisée avec le profil
    # publié du modèle dans `config_store.save_role` (400 explicite).
    thinking: bool | None = None
    reasoning_effort: str | None = Field(default=None, max_length=16)
    reasoning_budget: int | None = Field(default=None, gt=0)
    effort_ladder: list[str] | None = None
    output_mode: str = Field(default="tool_call", max_length=16)
    reason: str | None = Field(default=None, max_length=255)


class RoleImpactOut(BaseModel):
    role: str
    current_spec: str | None = None
    new_spec: str
    changed: bool
    segments: int
    chapters: int
    global_impact: bool
    message: str


class ModelPlanSelectionIn(BaseModel):
    """Modele choisi pour un slot du plan (backend + identifiant fournisseur).

    `thinking` est tri-etat : `null`/observe = heriter (ne rien changer au role),
    `true` = forcer la pensee, `false` = la couper (les leviers de raisonnement
    du role sont alors effaces a l'application).
    """

    backend_id: str = Field(min_length=1, max_length=64)
    model: str = Field(min_length=1, max_length=256)
    thinking: bool | None = None


class ModelPlanSaveRequest(BaseModel):
    """Corps de `PUT /api/llm/model-plan` — inerte (aucun role ecrit).

    Le corps est autoritaire : un slot absent (ou `null`) efface sa selection,
    et les surcharges omises sont levees. Un slot ou un role inconnu est refuse
    (400), jamais ignore silencieusement.
    """

    slots: dict[str, ModelPlanSelectionIn | None] = Field(default_factory=dict)
    overrides: dict[str, bool] = Field(default_factory=dict)


class ModelPlanSelectionOut(BaseModel):
    backend_id: str
    model: str
    #: Tri-etat du slot : `None` = heriter, `True` = on, `False` = off.
    thinking: bool | None = None
    family: str | None = None
    #: Le modele est-il encore enregistre et ajoute a l'instance ?
    available: bool = True
    reasoning_options: dict[str, Any] | None = None
    reasoning_compatibility: ReasoningCompatibilityOut | None = None
    #: Borne **graduee** du raisonnement (budget_tokens uniquement) ; faux pour
    #: `toggle` (on/off seulement) et `effort` (indicative) — l'UI affiche
    #: « on/off only » et ne dit jamais « borne » pour un toggle.
    can_bound_reasoning: bool = False


class ModelPlanSlotOut(BaseModel):
    id: str
    label_key: str
    qualities: list[str] = []
    roles: list[str] = []
    optional: bool = False
    #: Slot de repli (seconde chance non renseignee -> `main`).
    fallback_slot: str | None = None
    selected: ModelPlanSelectionOut | None = None


class ModelPlanWarningOut(BaseModel):
    """Avertissement ou erreur de plan ; `code` est stable et traduit par l'UI."""

    code: str
    severity: Literal["warning", "error"] = "warning"
    slot_id: str | None = None
    role: str | None = None
    message: str
    guidance: str | None = None


class ModelPlanRoleOut(BaseModel):
    """Etat d'un role vis-a-vis du plan (lecture seule)."""

    role: str
    slot_id: str
    overridden: bool = False
    backend_id: str | None = None
    model: str | None = None
    #: Thinking actuellement stocke sur le role (`None` = aucun reglage).
    thinking: bool | None = None
    planned_backend_id: str | None = None
    planned_model: str | None = None
    #: Thinking projete par le slot du plan (`None` = heriter/ne pas changer).
    planned_thinking: bool | None = None
    planned_slot_id: str | None = None
    matches_plan: bool = False


class ModelPlanOut(BaseModel):
    slots: list[ModelPlanSlotOut] = []
    overrides: dict[str, bool] = {}
    roles: list[ModelPlanRoleOut] = []
    warnings: list[ModelPlanWarningOut] = []
    second_chance_guidance: str = ""


class ModelPlanApplyOut(BaseModel):
    applied_roles: list[str] = []
    skipped_roles: list[str] = []
    impacts: list[RoleImpactOut] = []
    warnings: list[ModelPlanWarningOut] = []


class SettingSchemaOut(BaseModel):
    """Métadonnées d'un réglage — le formulaire admin est généré depuis ça."""

    key: str
    kind: str
    default: Any
    value: Any
    minimum: float | None = None
    maximum: float | None = None
    choices: list[str] = []
    order: int = 0
    restart: bool = False
    label_key: str
    help_key: str


class SettingsOut(BaseModel):
    settings: list[SettingSchemaOut]


class SettingSaveRequest(BaseModel):
    value: Any


class CatalogModelOut(BaseModel):
    #: Clé stable de la ligne `llm_models` — cible des propositions IA.
    id: int
    model_name: str
    source: str
    backend_id: str
    known: bool
    # Disponibilité effective de la sortie structurée (publiée, sinon carte du
    # SDK) — la page Rôles en dépend pour son défaut `json_schema` (D-M16).
    supports_structured_output: bool | None = None
    # Profil publié (type, valeurs d'effort, bornes de budget) : la page Rôles
    # y borne les leviers de raisonnement du rôle (migration 0030).
    reasoning_options: dict[str, Any] | None = None
    # Garde de borne : la page Rôles désactive la sauvegarde d'un rôle qui
    # demanderait un raisonnement non bornable.
    reasoning_compatibility: ReasoningCompatibilityOut | None = None


class CatalogOut(BaseModel):
    models: list[CatalogModelOut]


class ConfigExportOut(BaseModel):
    format: str
    exported_at: str
    config_version: int
    config: dict[str, Any]


class SecretsStatusOut(BaseModel):
    """État des secrets — l'UI doit distinguer « absente » de « invalide »."""

    master_key_set: bool
    #: `ok` · `missing` · `placeholder` (valeur d'exemple) · `too_short`.
    master_key_state: str
    #: Longueur minimale exigée de la clé maîtresse (paramètre des messages UI).
    master_key_min_len: int
    cipher_id: str | None = None


class SecretsRotateOut(BaseModel):
    rotated: list[str]
    needs_reentry: list[str]


class ConfigVersionOut(BaseModel):
    version: int
    changed_by: int | None = None
    reason: str | None = None
    created_at: datetime | None = None


class ConfigVersionsOut(BaseModel):
    current_version: int
    versions: list[ConfigVersionOut]


# ------------------------------------------------------------------ W6 : import


class ParatextNoteOut(BaseModel):
    """Paratexte retiré à l'ingestion (E-5b) : trace pour la revue humaine."""

    chapter_index: int
    text: str
    cause: str


class AuthorNoteOut(BaseModel):
    """Note d'auteur persistée (E-5) : affichée/éditée par la webui (relecture)."""

    id: int
    chapter_index: int
    text: str
    cause: str


class AuthorNoteEditRequest(BaseModel):
    """Édition d'une note d'auteur : correction du texte (la cause est immuable)."""

    text: str = Field(min_length=1)


class IngestionReportOut(BaseModel):
    work_id: str
    title: str | None = None
    chapter_count: int
    segment_count: int
    total_chars: int
    holes: list[int] = []
    duplicates: list[int] = []
    truncated: list[int] = []
    empty: list[int] = []
    fatal: bool = False
    summary: str = ""
    encoding: str | None = None
    fallback: str | None = None
    renumbered: bool = False
    chapter_regex: str | None = None
    warnings: list[str] = []
    paratext: list[ParatextNoteOut] = []


class ChapterCutOut(BaseModel):
    """Coupure de l'aperçu (E8) : un titre matché et l'étendue du chapitre suivant."""

    line: int
    number: int
    text: str
    position: float
    chars: int


class ChapterRuleSuggestionOut(BaseModel):
    """Proposition de règle de titres (assistant E8) — validée ou motif de rejet typé."""

    pattern: str | None = None
    examples: list[str] = []
    valid: bool = False
    reason: str | None = None
    reason_code: str | None = None
    match_count: int = 0
    encoding: str | None = None
    warnings: list[str] = []
    uncovered: list[str] = []
    holes: list[int] = []
    cuts: list[ChapterCutOut] = []
    long_chapters: list[int] = []
    provenance: dict[str, str] = {}


# ------------------------------------------------------- W6 : familles de bible


class AliasCreateRequest(BaseModel):
    entity_id: str = Field(min_length=1, max_length=40)
    alias_form: str = Field(min_length=1, max_length=256)
    from_chapter: int | None = Field(default=None, ge=1)
    to_chapter: int | None = Field(default=None, ge=1)
    frequency: int = Field(default=0, ge=0)
    invalidate: bool = True
    reason: str | None = Field(default=None, max_length=512)


class AliasEditRequest(BaseModel):
    expected_version: int = Field(ge=1)
    # Champ immuable : accepté pour refuser explicitement un renommage (400),
    # jamais ignoré silencieusement.
    alias_form: str | None = Field(default=None, max_length=256)
    from_chapter: int | None = Field(default=None, ge=1)
    to_chapter: int | None = Field(default=None, ge=1)
    frequency: int | None = Field(default=None, ge=0)
    invalidate: bool = True
    reason: str | None = Field(default=None, max_length=512)


class FactOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    fact: str
    revealed_at_chapter: int
    version: int
    auteur: str
    supersedes_id: int | None = None


class FactCreateRequest(BaseModel):
    entity_id: str = Field(min_length=1, max_length=40)
    fact: str = Field(min_length=1, max_length=4000)
    revealed_at_chapter: int = Field(ge=1)
    invalidate: bool = True
    reason: str | None = Field(default=None, max_length=512)


class FactEditRequest(BaseModel):
    expected_version: int = Field(ge=1)
    fact: str | None = Field(default=None, min_length=1, max_length=4000)
    revealed_at_chapter: int | None = Field(default=None, ge=1)
    invalidate: bool = True
    reason: str | None = Field(default=None, max_length=512)


class GenderEditRequest(BaseModel):
    """Édition du genre d'une entité (C-5) : décision humaine, jamais re-tranchée.

    `gender=None` efface le régime (non décidé — jamais deviné) ; `from_chapter`
    date l'entrée du régime (défaut : première apparition de l'entité).
    """

    gender: Literal["masculine", "feminine", "neuter", "plural"] | None = None
    from_chapter: int | None = Field(default=None, ge=1)
    invalidate: bool = True
    reason: str | None = Field(default=None, max_length=512)


class AddressRuleOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    entity_a: str
    entity_b: str
    form: str
    # P9 : niveau de registre de l'appel (`None` = non observé).
    niveau: str | None = None
    from_chapter: int | None = None
    to_chapter: int | None = None
    version: int
    auteur: str


class AddressRuleCreateRequest(BaseModel):
    entity_a: str = Field(min_length=1, max_length=40)
    entity_b: str = Field(min_length=1, max_length=40)
    form: Literal["tu", "vous"]
    from_chapter: int | None = Field(default=None, ge=1)
    to_chapter: int | None = Field(default=None, ge=1)
    invalidate: bool = True
    reason: str | None = Field(default=None, max_length=512)


class AddressRuleEditRequest(BaseModel):
    expected_version: int = Field(ge=1)
    form: Literal["tu", "vous"] | None = None
    from_chapter: int | None = Field(default=None, ge=1)
    to_chapter: int | None = Field(default=None, ge=1)
    invalidate: bool = True
    reason: str | None = Field(default=None, max_length=512)


class RelationEvidenceIn(BaseModel):
    chapter: int = Field(ge=1)
    quote: str = Field(min_length=1, max_length=4000)


class RelationOut(BaseModel):
    id: int
    subject_id: str
    object_id: str
    relation: str
    evidence: list[dict[str, Any]] = []
    from_chapter: int | None = None
    version: int
    auteur: str


class RelationCreateRequest(BaseModel):
    subject_id: str = Field(min_length=1, max_length=40)
    object_id: str = Field(min_length=1, max_length=40)
    relation: str = Field(min_length=1, max_length=256)
    evidence: list[RelationEvidenceIn] = []
    from_chapter: int | None = Field(default=None, ge=1)
    invalidate: bool = True
    reason: str | None = Field(default=None, max_length=512)


class RelationEditRequest(BaseModel):
    expected_version: int = Field(ge=1)
    # Libellé immuable sur une révision : accepté pour refuser explicitement un
    # changement (400) — un libellé nouveau est une évolution (POST).
    relation: str | None = Field(default=None, max_length=256)
    evidence: list[RelationEvidenceIn] | None = None
    from_chapter: int | None = Field(default=None, ge=1)
    invalidate: bool = True
    reason: str | None = Field(default=None, max_length=512)


class StyleEditRequest(BaseModel):
    expected_version: int = Field(ge=0)
    content: dict[str, Any]
    invalidate: bool = True
    reason: str | None = Field(default=None, max_length=512)


class BibleEditOut(BaseModel):
    """Nouvelle ligne d'une famille + impact d'invalidation (invariant 6)."""

    family: str
    row: dict[str, Any]
    impact: ImpactOut | None = None


# ------------------------------------------------------------ W6 : évaluation


class BenchRequest(BaseModel):
    sample_size: int = Field(default=10, ge=1, le=200)
    is_witness: bool = False
    probe_size: int = Field(default=5, ge=0, le=50)


class BenchContaminationOut(BaseModel):
    segments_probed: int
    substitution_drop: float
    reconstruction_score: float
    reconstructed_names: list[str] = []
    is_witness: bool
    warnings: list[str] = []


class BenchResultOut(BaseModel):
    work_id: str
    chapters_tested: int
    total_chapters: int
    segments_tested: int
    accepted: int
    flagged: int
    repairs: int
    llm_calls: int
    input_tokens: int
    output_tokens: int
    cost_usd: float
    duration_s: float
    type_distribution: dict[str, int] = {}
    strata: dict[str, int] = {}
    est_cost_usd: float
    est_duration_s: float
    est_llm_calls: int
    contamination: BenchContaminationOut | None = None
    is_witness: bool = False
    probe_llm_calls: int = 0
    probe_cost_usd: float = 0.0
    warnings: list[str] = []
    job_id: int | None = None
    finished_at: datetime | None = None


class CalibrationRequest(BaseModel):
    annotations: str = Field(min_length=1, max_length=8_000_000)


class AgreementOut(BaseModel):
    n: int
    accuracy: float
    kappa: float | None
    confusion: dict[str, dict[str, int]]


class CalibrationOut(BaseModel):
    suggested_threshold: float
    operational_threshold: float
    agreement: AgreementOut
    report: str


class ProbeReportOut(BaseModel):
    """Rapport de sonde (V-10a) tel qu'ecrit sur disque + sa date de fichier.

    Le document ``report`` est le contrat stable du CLI (schema, versions,
    verdict, resultat) : la webui l'affiche sans en redefinir les champs.
    """

    date: str
    report: dict[str, Any]


class ProbeReportsOut(BaseModel):
    """Rapports de sondes d'une oeuvre, du plus recent au plus ancien."""

    items: list[ProbeReportOut] = Field(default_factory=list)


# --------------------------------------------------------- W6 : provenance


class LlmCallDetailOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    run_id: str | None = None
    role: str
    model: str
    prompt_version: str | None = None
    bible_version: int | None = None
    input_tokens: int
    output_tokens: int
    cached_tokens: int
    reasoning_tokens: int
    latency_ms: int
    cost_usd: float
    idempotency_key: str | None = None
    status: str
    payload_ref: str | None = None
    created_at: datetime


class LlmCallPageOut(BaseModel):
    items: list[LlmCallDetailOut]
    total: int
    limit: int
    offset: int


class RunOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    started_at: datetime
    finished_at: datetime | None = None
    models: dict[str, Any] | None = None
    prompts_version: str | None = None
    bible_version: int | None = None
    config: dict[str, Any] | None = None
    git_commit: str | None = None
    status: str


# ----------------------------------------------------------- W6 : budget / vie


class BudgetOut(BaseModel):
    limit_usd: float
    spent_usd: float
    ratio: float
    auto_status: str  # ok | pause | stop (seuils 90 % / 100 %)
    operator_state: str  # running | paused | stopped (commandes de l'opérateur)
    updated_at: datetime | None = None


class WorkArchiveOut(BaseModel):
    work_id: str
    archived: bool
    active_jobs: int
    archive_dir: str | None = None
    consequences: list[str] = []


class WorkPurgeOut(BaseModel):
    """Suppression définitive d'une œuvre **archivée** — volumes supprimés par table."""

    work_id: str
    purged: bool
    deleted: dict[str, int] = {}
    kept: list[str] = []


# -------------------------------------------------------------- W6 : système


class BackendHealthOut(BaseModel):
    """Joignabilité d'un backend LLM (id/nom, état, HTTP, latence, erreur courte)."""

    id: str
    name: str
    ok: bool
    status_code: int | None = None
    latency_ms: int | None = None
    detail: str | None = None


class ServiceHealthOut(BaseModel):
    name: str
    ok: bool
    status: Literal["ok", "down", "not_configured"] = "ok"
    detail: str | None = None
    backends: list[BackendHealthOut] = Field(default_factory=list)


class HealthOut(BaseModel):
    status: str
    services: list[ServiceHealthOut]
    checked_at: datetime


class SessionOut(BaseModel):
    id: int
    created_at: datetime
    expires_at: datetime
    ip: str | None = None
    user_agent: str | None = None
    current: bool = False


# --------------------------------------------------------------- HUD temps reel


class LiveLlmCallOut(BaseModel):
    """Requete LLM en vol dans le processus web (jamais de prompt ni secret)."""

    id: str
    role: str
    model: str
    run_id: str | None = None
    backend_id: str | None = None
    started_at: datetime
    elapsed_ms: int
    thinking: bool | None = None
    # Phase en vol (`queued`, `rate_limited`, `running`) ou statut terminal.
    status: str
    #: Identifiant persiste `llm_calls.id` quand il est connu (termine, ou lie
    #: apres `set_call`). Permet de rouvrir le detail via la table persistee une
    #: fois l'entree evincee du cache process-local.
    llm_call_id: int | None = None


class LiveLlmOut(BaseModel):
    #: Requetes en vol uniquement : le compteur ne compte jamais les terminees.
    count: int
    calls: list[LiveLlmCallOut]
    #: Appels recemment termines (cache borne du registre, statut final fige).
    completed: list[LiveLlmCallOut] = Field(default_factory=list)


class LiveLlmCallDetailOut(BaseModel):
    """Vue de debug en lecture seule d'un appel LLM (requete et reponse reelles).

    available=False (avec reason) signale que le corps n'a pas ete capture :
    debug desactive (llm_debug_payloads), requete pas encore attachee, ou
    appel inconnu du registre process-local et de la table llm_calls.
    truncated=True signale que le payload depasse la borne de l'API.
    """

    id: str
    role: str
    model: str
    model_label: str | None = None
    run_id: str | None = None
    backend_id: str | None = None
    thinking: bool | None = None
    status: str
    started_at: datetime | None = None
    elapsed_ms: int | None = None
    cost_usd: float | None = None
    request_payload: Any | None = None
    request_bytes: int | None = None
    response_payload: Any | None = None
    response_bytes: int | None = None
    cached: bool | None = None
    reasoning_note: str | None = None
    available: bool = False
    reason: str | None = None
    truncated: bool = False


class LiveJobOut(BaseModel):
    """Job actif, joint a son oeuvre, avec sa progression courante."""

    id: int
    work_id: str
    work_title: str | None = None
    stage: str
    status: str
    started_at: datetime | None = None
    progress: dict[str, Any] | None = None


class LiveJobsOut(BaseModel):
    count: int
    jobs: list[LiveJobOut]


class LocaleJobOut(BaseModel):
    """Traduction de langue d'interface en cours, projetee depuis son etat.

    Ces lignes ne sont pas des `jobs` : `POST /api/locales` n'ecrit aucune
    ligne dans la table `jobs` et la visibilite est limitee a la duree de vie du
    processus web (un etat `running` orphelin apres redemarrage est ignore).
    """

    code: str
    label: str = ""
    status: str
    done: int = 0
    total: int = 0
    started_at: datetime | None = None
    model: str = ""
    cost_usd: float = 0.0


class LiveOut(BaseModel):
    llm: LiveLlmOut
    jobs: LiveJobsOut
    #: Traductions de langues d'interface actives (registre process-local).
    locale_jobs: list[LocaleJobOut] = Field(default_factory=list)


# ------------------------------------------------------------- W7 : analytics


class AnalyticsWindowOut(BaseModel):
    """Fenetre temporelle appliquee aux tables horodatees (`days=0` = tout)."""

    days: int = 0
    all_time: bool = True
    since: datetime | None = None
    until: datetime


class AnalyticsWorkVolumesOut(BaseModel):
    total: int = 0
    archived: int = 0
    active: int = 0


class AnalyticsChapterVolumesOut(BaseModel):
    total: int = 0
    ingested: int = 0
    translated: int = 0
    finalized: int = 0
    flagged: int = 0
    stale: int = 0
    translated_pct: float = 0.0
    finalized_pct: float = 0.0


class AnalyticsSegmentVolumesOut(BaseModel):
    total: int = 0
    translated: int = 0
    finalized: int = 0
    flagged: int = 0
    draft: int = 0
    coverage_pct: float = 0.0
    finalized_pct: float = 0.0


class AnalyticsEntityVolumesOut(BaseModel):
    total: int = 0
    aliases: int = 0
    decisions: int = 0
    unknown_gender: int = 0


class AnalyticsVolumesOut(BaseModel):
    """Volumes **all-time** : jamais filtres par la fenetre `days`."""

    scope: Literal["all-time"] = "all-time"
    works: AnalyticsWorkVolumesOut = Field(default_factory=AnalyticsWorkVolumesOut)
    chapters: AnalyticsChapterVolumesOut = Field(default_factory=AnalyticsChapterVolumesOut)
    segments: AnalyticsSegmentVolumesOut = Field(default_factory=AnalyticsSegmentVolumesOut)
    entities: AnalyticsEntityVolumesOut = Field(default_factory=AnalyticsEntityVolumesOut)


class AnalyticsTranslationQualityOut(BaseModel):
    total: int = 0
    accepted: int = 0
    flagged: int = 0
    draft: int = 0
    rejected: int = 0
    superseded: int = 0
    performed: int = 0


class AnalyticsQaQualityOut(BaseModel):
    total: int = 0
    by_verdict: dict[str, int] = Field(default_factory=dict)
    by_kind: dict[str, int] = Field(default_factory=dict)


class AnalyticsSecondChanceOut(BaseModel):
    attempted: int = 0
    repaired: int = 0
    flagged_original: int = 0
    repair_pct: float = 0.0


class AnalyticsQualityOut(BaseModel):
    """Qualite des traductions et resultats QA dans la fenetre temporelle."""

    scope: Literal["window"] = "window"
    translations: AnalyticsTranslationQualityOut = Field(
        default_factory=AnalyticsTranslationQualityOut
    )
    flagged_pct: float = 0.0
    qa: AnalyticsQaQualityOut = Field(default_factory=AnalyticsQaQualityOut)
    second_chance: AnalyticsSecondChanceOut = Field(
        default_factory=AnalyticsSecondChanceOut
    )


class AnalyticsCostTotalsOut(BaseModel):
    calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cached_tokens: int = 0
    reasoning_tokens: int = 0
    cost_usd: float = 0.0
    avg_latency_ms: float = 0.0
    max_latency_ms: int = 0


class AnalyticsCostBreakdownOut(BaseModel):
    """Agregat d'usage LLM pour une cle (role, modele ou backend)."""

    key: str
    calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cached_tokens: int = 0
    reasoning_tokens: int = 0
    cost_usd: float = 0.0
    avg_latency_ms: float = 0.0
    max_latency_ms: int = 0


class AnalyticsCostOut(BaseModel):
    window: AnalyticsWindowOut
    totals: AnalyticsCostTotalsOut = Field(default_factory=AnalyticsCostTotalsOut)
    by_role: list[AnalyticsCostBreakdownOut] = Field(default_factory=list)
    by_model: list[AnalyticsCostBreakdownOut] = Field(default_factory=list)
    by_backend: list[AnalyticsCostBreakdownOut] = Field(default_factory=list)
    budget: BudgetOut


class AnalyticsJobsOut(BaseModel):
    total: int = 0
    by_status: dict[str, int] = Field(default_factory=dict)
    succeeded: int = 0
    failed: int = 0
    canceled: int = 0
    avg_duration_s: float = 0.0


class AnalyticsModelSwitchOut(BaseModel):
    """One effective model change observed during a run (provenance only)."""

    role: str
    from_model: str
    to_model: str
    call_id: int | None = None
    run_id: str | None = None
    phase: str | None = None
    timestamp: datetime | None = None


class AnalyticsRunOut(BaseModel):
    """Manifeste de run (metadonnees seulement, aucun prompt ni texte)."""

    id: str
    started_at: datetime
    finished_at: datetime | None = None
    status: str
    prompts_version: str | None = None
    bible_version: int | None = None
    git_commit: str | None = None
    # Call-level effective model changes, distinct from the config-drift
    # `ModelDriftGuard` count carried by job results.
    effective_model_switches: int = 0
    model_switch_by_phase: dict[str, int] = Field(default_factory=dict)
    model_switch_events: list[AnalyticsModelSwitchOut] = Field(default_factory=list)


class AnalyticsRunsOut(BaseModel):
    count: int = 0
    latest: AnalyticsRunOut | None = None
    items: list[AnalyticsRunOut] = Field(default_factory=list)


class AnalyticsFailedJobOut(BaseModel):
    """Job en echec recent : message borne, jamais de prompt ni de secret."""

    id: int
    work_id: str
    work_title: str | None = None
    stage: str
    status: str
    error: str | None = None
    finished_at: datetime | None = None


class AnalyticsThroughputOut(BaseModel):
    scope: Literal["window"] = "window"
    jobs: AnalyticsJobsOut = Field(default_factory=AnalyticsJobsOut)
    runs: AnalyticsRunsOut = Field(default_factory=AnalyticsRunsOut)
    failed_jobs: list[AnalyticsFailedJobOut] = Field(default_factory=list)


class AnalyticsWorkRefOut(BaseModel):
    id: str
    title: str


class AnalyticsResetIn(BaseModel):
    work_id: str | None = Field(default=None, max_length=32)


class AnalyticsResetOut(BaseModel):
    deleted: int
    work_id: str | None = None


class AnalyticsOut(BaseModel):
    generated_at: datetime
    window: AnalyticsWindowOut
    work: AnalyticsWorkRefOut | None = None
    volumes: AnalyticsVolumesOut = Field(default_factory=AnalyticsVolumesOut)
    quality: AnalyticsQualityOut = Field(default_factory=AnalyticsQualityOut)
    cost: AnalyticsCostOut
    throughput: AnalyticsThroughputOut = Field(default_factory=AnalyticsThroughputOut)
