"""Modèles QA : contrôles déterministes, grille MQM du juge, routage."""

from __future__ import annotations

import json
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, Field, field_validator, model_validator
from pydantic.json_schema import SkipJsonSchema


class QaCategory(StrEnum):
    # Grille MQM (B-1) : les six axes du juge. Le **registre** (marques d'adresse,
    # ton, voix) vit dans `style` — plus jamais dans `terminology` (constat A1).
    ACCURACY = "accuracy"
    TERMINOLOGY = "terminology"
    FLUENCY = "fluency"
    STYLE = "style"
    LOCALE_CONVENTION = "locale_convention"
    AUDIENCE = "audience"


class QaSeverity(StrEnum):
    CRITICAL = "critical"
    MAJOR = "major"
    MINOR = "minor"
    COSMETIC = "cosmetic"


class CheckSeverity(StrEnum):
    """Gradation des contrôles déterministes (lot B-6).

    `blocking` : un échec déclenche la réparation ciblée.
    `warning` : signal visible (verdict `flagged`), **jamais** de réparation —
    un contrôle non calibré ne doit pas faire réécrire du texte.
    """

    BLOCKING = "blocking"
    WARNING = "warning"


class QaIssue(BaseModel):
    segment_id: str
    category: QaCategory
    severity: QaSeverity
    description: str
    # Marque **structurelle** de défaut (hygiène de sortie du juge) : `True` par
    # défaut pour rester compatible avec les charges antérieures qui ne portent
    # pas le champ. Le juge ne doit émettre que des défauts (`is_defect: true`) ;
    # une entrée `false` (« pas de défaut », point conforme) est retirée au
    # parsing (`JudgeResult`, validateur ci-dessous) — jamais par correspondance
    # de phrases naturelles dans une langue donnée.
    is_defect: bool = True
    # Extrait fautif cité par le juge (lot B-1) — `None` si non fourni.
    quote: str | None = None
    # B-4 : plancher de conservation `critical` — un défaut signalé par une
    # minorité de passes est conservé et marqué pour la passe de confirmation
    # dédiée (jamais perdu, jamais réparé sans arbitrage). La confirmation
    # tranche avant réparation : confirmé → conservé, la marque reste ;
    # infirmé → repli sur `fallback_severity` ou écarté (voir ci-dessous).
    # Champ interne hors schéma du juge : le modèle ne le remplit pas.
    needs_confirmation: SkipJsonSchema[bool] = False
    # Repli de niveau (revue locale) : sévérité la plus haute soutenue par une
    # **majorité** de passes, quand la sévérité retenue (max) ne l'est pas.
    # Si la confirmation infirme l'escalade, le défaut **reste** à ce niveau —
    # jamais de perte d'un défaut que la majorité a vu (« agrégation sans
    # perte »). `None` = aucune majorité de niveau (survie par le plancher
    # seul : l'infirmation écarte alors le défaut).
    fallback_severity: SkipJsonSchema[QaSeverity | None] = None


class ConfirmationResult(BaseModel):
    """Sortie structurée de la passe de confirmation (B-4).

    Verdict binaire sur un défaut précis signalé par une passe de juge :
    `confirmed` si le défaut est vérifiable dans les textes, sinon `false`.
    `quote` cite l'extrait qui prouve le verdict ; `rationale` explique.
    """

    confirmed: bool
    quote: str | None = None
    rationale: str | None = None


class JudgeResult(BaseModel):
    issues: list[QaIssue] = Field(default_factory=list)
    confidence: float = 0.0
    notes: str | None = None

    @field_validator("issues", mode="before")
    @classmethod
    def _coerce_stringified_list(cls, value: object) -> object:
        """Tolérance de **structure** (D-J15) : `issues` renvoyé sérialisé en
        chaîne (habitude observée sur `qwen3.8-omni-flash`, pensée on ou off)
        est re-parsé en liste. Coercition de structure uniquement — le contenu
        des issues n'est jamais transformé (invariant 4 : sortie structurée,
        pas de reconstruction de texte) ; une chaîne non exploitable (JSON
        invalide ou trop imbriqué — `RecursionError`, hors contrat `ValueError`
        de pydantic) reste une erreur de validation (→ retry du juge)."""
        if isinstance(value, str):
            try:
                return json.loads(value)
            except (json.JSONDecodeError, RecursionError) as exc:
                raise ValueError(f"issues non exploitable : {exc}") from exc
        return value

    @model_validator(mode="after")
    def _drop_non_defects(self) -> JudgeResult:
        """Retire défensivement les entrées `is_defect=false` (hygiène du juge).

        Le prompt impose de n'émettre que des défauts, mais un modèle peut
        renvoyer un constat « conforme » explicite. La marque est
        **structurelle** (booléen), jamais déduite d'une phrase comme « pas de
        défaut » : la même règle vaut pour toutes les langues de sortie. Les
        charges antérieures sans le champ restent valides (`True` par défaut).
        """
        if any(not issue.is_defect for issue in self.issues):
            return self.model_copy(
                update={"issues": [issue for issue in self.issues if issue.is_defect]}
            )
        return self


class RatioCalibration(BaseModel):
    """Provenance de la borne de ratio effective (B-9, politique à trois niveaux).

    - ``pair`` : bornes mesurées de la paire (``RATIO_BOUNDS``) ;
    - ``online`` : bornes robustes dérivées de la médiane de la fenêtre courante,
      seuil de ``RATIO_ONLINE_MIN_SAMPLES`` segments mesurés atteint ;
    - ``default`` : bornes génériques de la famille de scripts du source,
      paire **non calibrée** (signal consultatif, jamais bloquant).

    ``bounds`` : liste ``[lo, hi]`` pour ``online``/``default`` ; dictionnaire
    ``type -> [lo, hi]`` pour ``pair`` (bornes par type de segment). Aucun
    texte source n'est porté ici : uniquement des mesures et des versions.
    """

    state: Literal["pair", "online", "default"]
    samples: int
    median: float | None = None
    bounds: list[float] | dict[str, list[float]]
    source_family: str


class CheckEvidence(BaseModel):
    """Preuve courte et localisée d'un échec déterministe (relecture).

    `segment_id` localise la preuve, `kind` distingue une forme cible manquante
    (`missing`) d'une variante parasite (`stray`). `expected` porte la forme
    décidée par la bible, `found` le jeton parasite réellement trouvé. Les textes
    sont **courts** (forme cible ou jeton), jamais le segment entier ; les
    charges historiques sans `evidence` restent valides.
    """

    segment_id: str
    kind: Literal["missing", "stray"]
    expected: str | None = None
    found: str | None = None


class DeterministicCheck(BaseModel):
    name: str
    passed: bool
    details: str | None = None
    # Segments suspects (IDs stables, invariant 1) — alimente la réparation ciblée.
    segment_ids: list[str] = Field(default_factory=list)
    # Preuves par segment (relecture) : formes courtes uniquement, jamais le
    # texte narratif. Vide pour les charges historiques.
    evidence: list[CheckEvidence] = Field(default_factory=list)
    # Gradation (lot B-6) : défaut `blocking` = comportement historique
    # (tout échec déterministe réparé) ; les contrôles non calibrés passent
    # en `warning` au fil du lot B.
    severity: CheckSeverity = CheckSeverity.BLOCKING
    # B-9 : provenance de la borne de ratio (consultatif, jamais du texte brut).
    calibration: RatioCalibration | None = None


class RoutingDecision(StrEnum):
    ACCEPTED = "accepted"
    FLAGGED = "flagged"
    REPAIR = "repair"


class QaVerdict(BaseModel):
    segment_id: str
    decision: RoutingDecision
    deterministic: list[DeterministicCheck] = Field(default_factory=list)
    judge: JudgeResult | None = None
    repair_attempts: int = 0
    confidence: float | None = None
