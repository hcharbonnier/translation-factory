"""Configuration LLM en base : backends, modèles, rôles, réglages (D-M1).

La base est la **seule source de vérité** (D-M1/D-M29) : la webui est son
seul éditeur, il n'existe plus aucune configuration de modèles hors base
(`models.yaml` supprimé — fichier, repli de démarrage et import, D-M29).
Contenu :

- `llm_backends` — provider + adresse + secret chiffré (D-M3) ;
- `llm_models` — modèles enregistrés et profil de thinking publié par le
  provider (D-M6/D-M16) ; les colonnes legacy de mode actif ne sont plus lues ;
- `llm_roles` — affectation d'un modèle à un rôle + leviers de raisonnement
  (thinking / effort / budget) portés par le rôle, validation **structurelle**
  seulement (D-M9) ;
- `app_settings` — réglages ex-`.env`, schéma typé `SETTING_SCHEMAS`
  (D-M23/D-M26) ;
- `llm_config_versions` — journal de config (audit + épinglage de run, D-M12),
  consultable, **sans restore** (D-M19).

Le `spec` du rôle charge `backend:<id stable>` (D-M8) : deux backends servant
le même nom de modèle sont deux requêtes différentes (invariant 6) ; renommer
un backend n'invalide rien.
"""

from __future__ import annotations

import math
import secrets as _secrets
from dataclasses import dataclass, replace
from datetime import date
from pathlib import Path
from typing import Any, Literal

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from factory.db.orm import (
    AppSetting,
    LlmBackend,
    LlmConfigVersion,
    LlmModel,
    LlmRole,
)
from factory.llm import secrets as _sec
from factory.llm.roles import (
    DEFAULT_EFFORT_LADDER,
    DEFAULT_OUTPUT_MODE,
    DEFAULT_ROLE_TEMPERATURES,
    OUTPUT_MODES,
    REASONING_REASON_MANDATORY,
    ModelsConfig,
    ModelWindowLimits,
    ReasoningCompatibility,
    RoleConfig,
    RoleConfigError,
    ensure_effort_ladder_ordered,
    positive_int,
    reasoning_compatibility,
    reasoning_guard_blocks,
    resolve_effective_reasoning,
)

#: Rôles du pipeline (annexe 2 du plan : une carte-guide par rôle).
KNOWN_ROLES: tuple[str, ...] = (
    "extractor",
    "analyst",
    "summarizer",
    "translator",
    "second_chance_translator",
    "judge",
    "reviewer",
    "council",
    "chapter_rule_generator",
    # Nommage éditorial (plan nommage N2/D-N2) : tranche les entités sans
    # règle mécanique. Optionnel : sans affectation, le nommage retombe sur
    # `analyst` — il n'entre **pas** dans les rôles requis (D-N6).
    "namer",
)

#: Rôles requis pour déclarer la configuration « prête » : tout `KNOWN_ROLES`
#: sauf le `namer`, optionnel (repli `analyst` — son absence ne bloque rien).
REQUIRED_ROLES: frozenset[str] = frozenset(KNOWN_ROLES) - {"namer"}

#: Protocoles d'appel supportés via le SDK LiteLLM (§0.6).
PROTOCOLS: tuple[str, ...] = ("openai_chat", "openai_responses")

#: Origine d'un modèle enregistré (§7.2 : saisie libre toujours possible).
MODEL_SOURCES: tuple[str, ...] = ("provider", "manual", "catalog")

#: Types de profil de thinking publiés par les providers (D-M16).
REASONING_PROFILE_TYPES: tuple[str, ...] = ("effort", "toggle", "budget_tokens")


class ConfigError(ValueError):
    """Configuration invalide (contrat structurel, §6.4)."""


class SettingValidationError(ConfigError):
    """Réglage refusé par `SETTING_SCHEMAS` (D-M26 : 400 à l'écriture)."""


class ConflictError(ConfigError):
    """Ressource encore utilisée ou déjà existante (409)."""


class NotFoundError(ConfigError):
    """Ressource absente (404)."""


class ReasoningCompatibilityError(ConfigError):
    """Modele incapable de borner le raisonnement demande par le role (400).

    Erreur typee : la webui peut la distinguer d'une erreur structurelle et
    afficher l'explication profile-aware (budget dur, effort indicatif, ou
    desactivation du raisonnement).
    """


# ---------------------------------------------------------------------------
# Schéma typé des réglages d'application (D-M26)
# ---------------------------------------------------------------------------

SettingKind = Literal["bool", "int", "float", "str", "enum", "path", "str|null", "int|null", "date"]


@dataclass(frozen=True)
class SettingSpec:
    """Description d'un réglage : type, défaut, contraintes, présentation.

    Le formulaire de l'écran « Réglages » est **généré depuis ce registre** —
    pas de double déclaration type/UI. Les libellés d'aide sont des clés i18n
    (`settings.<clé>.label` / `settings.<clé>.help`).
    """

    key: str
    kind: SettingKind
    default: Any
    minimum: float | None = None
    maximum: float | None = None
    choices: tuple[str, ...] = ()
    order: int = 0
    restart: bool = False
    allow_absolute: bool = False

    @property
    def label_key(self) -> str:
        return f"settings.{self.key}.label"

    @property
    def help_key(self) -> str:
        return f"settings.{self.key}.help"

    def validate(self, value: Any) -> Any:
        """Valide une valeur contre le schéma → valeur typée.

        Type strict (jamais de coercion silencieuse d'un `str` vers `int`) ;
        `bool` n'est jamais accepté comme nombre ; `int` l'est comme `float`
        (arrondi natif JSON) ; `path` = chemin **relatif**, refuse s'il sort du
        perimetre (`..`, absolu) sauf `allow_absolute` (repertoires racine, dont
        l'ancrage plateforme est legitime : Docker monte `/data/artifacts`) ;
        `str|null` normalise `""` en `None`.
        """
        if self.kind == "bool":
            if not isinstance(value, bool):
                raise SettingValidationError(f"{self.key} : booléen attendu (reçu {type(value).__name__})")
            return value
        if self.kind == "int":
            if isinstance(value, bool) or not isinstance(value, int):
                raise SettingValidationError(f"{self.key} : entier attendu (reçu {type(value).__name__})")
            return self._check_bounds(value)
        if self.kind == "float":
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise SettingValidationError(f"{self.key} : nombre attendu (reçu {type(value).__name__})")
            number = float(value)
            # Un réglage n'est jamais NaN/infini : `NaN` échapperait aux bornes
            # (`NaN < minimum` est faux) et `inf` produirait des intervalles nuls.
            if not math.isfinite(number):
                raise SettingValidationError(f"{self.key} : nombre fini attendu (reçu {value})")
            return self._check_bounds(number)
        if self.kind == "enum":
            if not isinstance(value, str) or value not in self.choices:
                raise SettingValidationError(
                    f"{self.key} : valeur hors liste (attendu : {', '.join(self.choices)})"
                )
            return value
        if self.kind == "path":
            return self._check_path(value)
        if self.kind == "date":
            if not isinstance(value, str):
                raise SettingValidationError(f"{self.key} : chaîne attendue (reçu {type(value).__name__})")
            try:
                date.fromisoformat(value)
            except ValueError:
                raise SettingValidationError(
                    f"{self.key} : date ISO attendue (AAAA-MM-JJ, reçu {value})"
                ) from None
            return value
        if self.kind == "str|null":
            if value is None or value == "":
                return None
            if not isinstance(value, str):
                raise SettingValidationError(f"{self.key} : chaîne attendue (reçu {type(value).__name__})")
            if self.choices and value not in self.choices:
                raise SettingValidationError(
                    f"{self.key} : valeur hors liste (attendu : {', '.join(self.choices)})"
                )
            return self._check_bounds_str(value)
        if self.kind == "int|null":
            if value is None or value == "":
                return None
            if isinstance(value, bool) or not isinstance(value, int):
                raise SettingValidationError(f"{self.key} : entier attendu (reçu {type(value).__name__})")
            return self._check_bounds(value)
        # kind == "str"
        if not isinstance(value, str):
            raise SettingValidationError(f"{self.key} : chaîne attendue (reçu {type(value).__name__})")
        return self._check_bounds_str(value)

    def _check_bounds(self, value: float | int) -> Any:
        if self.minimum is not None and value < self.minimum:
            raise SettingValidationError(f"{self.key} : valeur {value} < minimum {self.minimum}")
        if self.maximum is not None and value > self.maximum:
            raise SettingValidationError(f"{self.key} : valeur {value} > maximum {self.maximum}")
        return value

    def _check_bounds_str(self, value: str) -> str:
        if self.minimum is not None and len(value) < self.minimum:
            raise SettingValidationError(f"{self.key} : chaîne trop courte")
        if self.maximum is not None and len(value) > self.maximum:
            raise SettingValidationError(f"{self.key} : chaîne trop longue")
        return value

    def _check_path(self, value: Any) -> Path:
        if not isinstance(value, (str, Path)):
            raise SettingValidationError(f"{self.key} : chemin attendu (reçu {type(value).__name__})")
        path = Path(value)
        if not path.parts or ".." in path.parts or (path.anchor and not self.allow_absolute):
            raise SettingValidationError(
                f"{self.key} : chemin relatif attendu, sans sortie du périmètre (reçu {value})"
            )
        return path


#: Correspondance réglage admin → champ `Settings` (ex-`.env`, D-M23) : la base
#: prime toujours sur `.env` (§6.3) — une valeur présente dans `app_settings`
#: remplace la valeur d'environnement.
SETTINGS_FIELDS: dict[str, str] = {
    "budget_usd": "budget_usd",
    "budget_token_cap": "budget_token_cap",
    "llm_timeout_s": "llm_timeout",
    "llm_max_concurrency": "llm_max_concurrency",
    "llm_rate_limit_per_second": "llm_rate_limit_per_second",
    "llm_max_attempts": "llm_max_attempts",
    "llm_retry_base_delay_s": "llm_retry_base_delay_s",
    "llm_retry_max_delay_s": "llm_retry_max_delay_s",
    "llm_phase_concurrency": "llm_phase_concurrency",
    "llm_data_collection": "llm_data_collection",
    "llm_zdr": "llm_zdr",
    "llm_debug_payloads": "llm_debug_payloads",
    "arc_concurrency": "arc_concurrency",
    "review_max_decisions": "review_max_decisions",
    "mqm_weight_critical": "mqm_weight_critical",
    "mqm_weight_major": "mqm_weight_major",
    "mqm_weight_minor": "mqm_weight_minor",
    "mqm_weight_cosmetic": "mqm_weight_cosmetic",
    "mqm_fail_threshold": "mqm_fail_threshold",
    "confidence_threshold": "confidence_threshold",
    "minor_issue_threshold": "minor_issue_threshold",
    "second_chance_enabled": "second_chance",
    "second_chance_min_gain": "second_chance_min_gain",
    "naming_confidence_threshold": "naming_confidence_threshold",
    "audit_max_rounds": "audit_max_rounds",
    "style_drift_z": "style_drift_z",
    "style_drift_min_arcs": "style_drift_min_arcs",
    "style_audit_enabled": "style_audit_enabled",
    "style_audit_max_pairs": "style_audit_max_pairs",
    "style_audit_segments": "style_audit_segments",
    "style_audit_min_chars": "style_audit_min_chars",
    "judge_passes": "judge_passes",
    "judge_passes_reinforced": "judge_passes_reinforced",
    "judge_disagreement_rejudge": "judge_disagreement_rejudge",
    "judge_kappa_min": "judge_kappa_min",
    "thresholds_fixed_at": "thresholds_fixed_at",
    "generic_copy_of_source_ratio": "generic_copy_of_source_ratio",
    "generic_ngram_min_repeats": "generic_ngram_min_repeats",
    "generic_lingua_enabled": "generic_lingua_enabled",
    "generic_lingua_min_confidence": "generic_lingua_min_confidence",
    "paratext_repeat_ratio": "paratext_repeat_ratio",
    "artifacts_dir": "artifacts_dir",
    "prompts_dir": "prompts_dir",
    "archive_dir": "archive_dir",
    "locales_dir": "locales_dir",
    "log_level": "log_level",
    "default_target_language": "default_target_language",
    "temporal_address": "temporal_address",
    "web_cookie_secure": "web_cookie_secure",
    "web_session_ttl_hours": "web_session_ttl_hours",
}


def _default(key: str) -> Any:
    """Défaut d'un réglage = défaut du champ `Settings` correspondant.

    Source unique : jamais restaté dans le registre (un défaut recopié finit
    par diverger de `Settings` et selon la couche qui lit l'une ou l'autre).
    Les clés sans champ (`dev_override_model`, D-M13) portent leur défaut
    explicitement dans `_specs()`.
    """
    from factory.config import Settings

    value = Settings.model_fields[SETTINGS_FIELDS[key]].default
    return str(value) if isinstance(value, Path) else value


def _specs() -> tuple[SettingSpec, ...]:
    """Registre `SETTING_SCHEMAS` — inventaire complet de l'ex-`.env` (§6.3).

    Défauts issus de `Settings` (`_default`) ; plafond des passes du juge issu
    de `qa.judge` (`JUDGE_PASSES_MAX`, amorces distinctes) — deux sources
    divergentes laisseraient l'écran « Réglages » accepter une valeur que
    `judge_window` refuserait à l'exécution.
    """
    from factory.qa.judge import JUDGE_PASSES_MAX

    return (
        SettingSpec("budget_usd", "float", _default("budget_usd"), minimum=0.0, order=10),
        # Plafond optionnel en tokens (entree + sortie) par run : `None` = desactive.
        # Couvre les modeles hors carte de cout du SDK (comptes a 0 $), ou
        # `budget_usd` ne peut jamais se declencher.
        SettingSpec(
            "budget_token_cap",
            "int|null",
            _default("budget_token_cap"),
            minimum=1,
            order=11,
        ),
        # Politique de collecte OpenRouter par requete : `deny` (defaut, decision
        # operateur du 02/12/2026) ou `allow` ; `null` = aucun champ envoye. La
        # valeur ajoute `provider.data_collection` aux seuls backends OpenRouter.
        # Kind `str|null` + `choices` : null est une valeur legitime, toute autre
        # chaine est refusee.
        SettingSpec(
            "llm_data_collection",
            "str|null",
            _default("llm_data_collection"),
            choices=("deny", "allow"),
            order=12,
        ),
        # Zero data retention OpenRouter par requete : `true` (defaut, decision
        # operateur du 02/12/2026) ajoute `provider.zdr` aux seuls backends
        # OpenRouter ; `false` n'envoie rien.
        SettingSpec(
            "llm_zdr",
            "bool",
            _default("llm_zdr"),
            order=13,
        ),
        # Debug opt-in du journal LLM (payloads de requete/reponse). Off par
        # defaut ; la valeur est lue a la construction de la passerelle, donc
        # appliquee au prochain job/activite sans redemarrage.
        SettingSpec(
            "llm_debug_payloads",
            "bool",
            _default("llm_debug_payloads"),
            order=14,
        ),
        SettingSpec("llm_timeout_s", "float", _default("llm_timeout_s"), minimum=0.001, order=20),
        SettingSpec("llm_max_concurrency", "int", _default("llm_max_concurrency"), minimum=0, order=21),
        # Debit maximal d'emissions LLM par seconde et par backend (0 = illimite).
        # Intervalle minimal strict, partage par les passerelles du processus ;
        # un backend peut surcharger ce defaut (`llm_backends.rate_limit_per_second`).
        SettingSpec(
            "llm_rate_limit_per_second",
            "float",
            _default("llm_rate_limit_per_second"),
            minimum=0.0,
            order=22,
        ),
        # Retries applicatifs (D-M25 revise) : le SDK ne rejoue plus, la
        # passerelle seule reessaie les pannes transitoires. Chaque tentative
        # franchit la porte de debit ci-dessus.
        SettingSpec(
            "llm_max_attempts",
            "int",
            _default("llm_max_attempts"),
            minimum=1,
            maximum=15,
            order=15,
        ),
        SettingSpec(
            "llm_retry_base_delay_s",
            "float",
            _default("llm_retry_base_delay_s"),
            minimum=0.0,
            order=16,
        ),
        SettingSpec(
            "llm_retry_max_delay_s",
            "float",
            _default("llm_retry_max_delay_s"),
            minimum=0.0,
            order=17,
        ),
        SettingSpec("llm_phase_concurrency", "int", _default("llm_phase_concurrency"), minimum=0, order=23),
        SettingSpec("arc_concurrency", "int", _default("arc_concurrency"), minimum=1, order=24),
        SettingSpec(
            "review_max_decisions",
            "int|null",
            _default("review_max_decisions"),
            minimum=1,
            order=25,
        ),
        # Seuils de routage et de score QA (plan §2.1) : valeurs
        # pre-enregistrees le 27/10/2026, editables ici comme les autres
        # seuils de qualite. Un encodage existant en base reste prioritaire
        # (`effective_settings`), jamais ecrase par ces defauts.
        SettingSpec(
            "mqm_weight_critical",
            "float",
            _default("mqm_weight_critical"),
            minimum=0.0,
            order=26,
        ),
        SettingSpec(
            "mqm_weight_major",
            "float",
            _default("mqm_weight_major"),
            minimum=0.0,
            order=27,
        ),
        SettingSpec(
            "mqm_weight_minor",
            "float",
            _default("mqm_weight_minor"),
            minimum=0.0,
            order=28,
        ),
        SettingSpec(
            "mqm_weight_cosmetic",
            "float",
            _default("mqm_weight_cosmetic"),
            minimum=0.0,
            order=29,
        ),
        SettingSpec(
            "mqm_fail_threshold",
            "float",
            _default("mqm_fail_threshold"),
            minimum=0.000001,
            order=30,
        ),
        SettingSpec(
            "confidence_threshold",
            "float",
            _default("confidence_threshold"),
            minimum=0.0,
            maximum=1.0,
            order=31,
        ),
        SettingSpec(
            "minor_issue_threshold",
            "int",
            _default("minor_issue_threshold"),
            minimum=0,
            order=56,
        ),
        SettingSpec("second_chance_enabled", "bool", _default("second_chance_enabled"), order=32),
        SettingSpec(
            "second_chance_min_gain",
            "float",
            _default("second_chance_min_gain"),
            minimum=0.0,
            maximum=1.0,
            order=33,
        ),
        SettingSpec(
            "naming_confidence_threshold",
            "float",
            _default("naming_confidence_threshold"),
            minimum=0.0,
            maximum=1.0,
            order=34,
        ),
        # Boucle d'audit fermée (G-1) et dérive stylistique (G-2) : réglages
        # exécutés par le stage `audit`, donc éditables là où vivent les autres
        # seuils (la webui les affiche sans code dédié).
        SettingSpec(
            "audit_max_rounds",
            "int",
            _default("audit_max_rounds"),
            minimum=0,
            maximum=10,
            order=35,
        ),
        SettingSpec(
            "style_drift_z",
            "float",
            _default("style_drift_z"),
            minimum=1.0,
            maximum=6.0,
            order=36,
        ),
        SettingSpec(
            "style_drift_min_arcs",
            "int",
            _default("style_drift_min_arcs"),
            minimum=2,
            maximum=20,
            order=37,
        ),
        SettingSpec("style_audit_enabled", "bool", _default("style_audit_enabled"), order=38),
        SettingSpec(
            "style_audit_max_pairs",
            "int",
            _default("style_audit_max_pairs"),
            minimum=0,
            maximum=50,
            order=39,
        ),
        SettingSpec(
            "style_audit_segments",
            "int",
            _default("style_audit_segments"),
            minimum=1,
            maximum=10,
            order=40,
        ),
        SettingSpec(
            "style_audit_min_chars",
            "int",
            _default("style_audit_min_chars"),
            minimum=0,
            maximum=5000,
            order=41,
        ),
        SettingSpec(
            "judge_passes",
            "int",
            _default("judge_passes"),
            minimum=1,
            maximum=JUDGE_PASSES_MAX,
            order=42,
        ),
        SettingSpec(
            "judge_passes_reinforced",
            "int",
            _default("judge_passes_reinforced"),
            minimum=1,
            maximum=JUDGE_PASSES_MAX,
            order=43,
        ),
        SettingSpec(
            "judge_disagreement_rejudge",
            "float",
            _default("judge_disagreement_rejudge"),
            minimum=0.0,
            maximum=0.5,
            order=44,
        ),
        # Garde de capacité du juge (B-8, D-J5) : κ minimal par paire — en
        # dessous, le rôle `judge` n'est pas éligible à porter le routage seul.
        # Configurable et modifiable par l'admin (30/10 : abaissé à 0,35).
        SettingSpec(
            "judge_kappa_min",
            "float",
            _default("judge_kappa_min"),
            minimum=0.0,
            maximum=1.0,
            order=45,
        ),
        SettingSpec(
            "thresholds_fixed_at",
            "date",
            _default("thresholds_fixed_at"),
            order=46,
        ),
        SettingSpec(
            "generic_copy_of_source_ratio",
            "float",
            _default("generic_copy_of_source_ratio"),
            minimum=50.0,
            maximum=100.0,
            order=47,
        ),
        SettingSpec(
            "generic_ngram_min_repeats",
            "int",
            _default("generic_ngram_min_repeats"),
            minimum=2,
            maximum=10,
            order=48,
        ),
        SettingSpec("generic_lingua_enabled", "bool", _default("generic_lingua_enabled"), order=49),
        SettingSpec(
            "generic_lingua_min_confidence",
            "float",
            _default("generic_lingua_min_confidence"),
            minimum=0.0,
            maximum=1.0,
            order=50,
        ),
        # Paratexte répété (E-5b, plan §6.3) : part des chapitres porteuse d'une
        # même ligne de tête courte pour qu'elle soit du paratexte (repli
        # structurel). Fixée par la sonde V-14 (20/20 détecté, 2/20 non).
        SettingSpec(
            "paratext_repeat_ratio",
            "float",
            _default("paratext_repeat_ratio"),
            minimum=0.0,
            maximum=1.0,
            order=51,
        ),
        # Repertoires racine du deploiement : absolu accepte (Docker monte
        # `/data/artifacts`), le `..` reste refuse. Les sous-chemins fournis par
        # l'utilisateur (artefact, `output_dir` d'export) gardent leur propre
        # garde de confinement, jamais affaiblie par cette permissivite.
        SettingSpec("artifacts_dir", "path", _default("artifacts_dir"), order=52, allow_absolute=True),
        SettingSpec("prompts_dir", "path", _default("prompts_dir"), order=53, allow_absolute=True),
        SettingSpec("archive_dir", "path", _default("archive_dir"), order=54, allow_absolute=True),
        SettingSpec("locales_dir", "path", _default("locales_dir"), order=55, allow_absolute=True),
        SettingSpec(
            "log_level",
            "enum",
            _default("log_level"),
            choices=("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"),
            order=61,
        ),
        SettingSpec(
            "default_target_language",
            "str",
            _default("default_target_language"),
            minimum=1,
            maximum=16,
            order=62,
        ),
        SettingSpec(
            "temporal_address",
            "str",
            _default("temporal_address"),
            minimum=1,
            restart=True,
            order=71,
        ),
        SettingSpec("web_cookie_secure", "bool", _default("web_cookie_secure"), order=81),
        SettingSpec("web_session_ttl_hours", "int", _default("web_session_ttl_hours"), minimum=1, order=82),
        SettingSpec("dev_override_model", "str|null", None, maximum=256, order=91),
    )


#: Registre typé des réglages : clé → type, défaut, contraintes (D-M26).
SETTING_SCHEMAS: dict[str, SettingSpec] = {spec.key: spec for spec in _specs()}


def validate_setting(key: str, value: Any) -> Any:
    """Valide un réglage contre le registre → valeur typée.

    Toute clé inconnue est refusée (pas de `extra`) ; toute violation est une
    erreur de saisie (`SettingValidationError`, 400 côté API), jamais découverte
    à l'exécution.
    """
    spec = SETTING_SCHEMAS.get(key)
    if spec is None:
        raise SettingValidationError(f"réglage inconnu : {key}")
    return spec.validate(value)


# ---------------------------------------------------------------------------
# Réglages d'application (`app_settings`)
# ---------------------------------------------------------------------------


async def get_setting(session: AsyncSession, key: str) -> Any:
    """Valeur typée d'un réglage (défaut du schéma si non renseigné)."""
    spec = SETTING_SCHEMAS.get(key)
    if spec is None:
        raise SettingValidationError(f"réglage inconnu : {key}")
    row = await session.get(AppSetting, key)
    if row is None:
        return spec.validate(spec.default)
    return spec.validate(row.value)


async def all_settings(session: AsyncSession) -> dict[str, Any]:
    """Tous les réglages, typés, défauts remplis (lecture admin / manifeste).

    Une clé absente de `app_settings` prend son défaut **effectif** (résolu
    depuis `Settings`, donc `.env` compris), jamais le défaut de classe : sinon
    l'admin affiche une valeur que le pipeline n'utilise pas, et un simple blur
    la persisterait en base, écrasant la configuration d'exécution.
    """
    from factory.config import get_settings

    resolved = get_settings()
    rows = {row.key: row.value for row in await session.scalars(select(AppSetting))}
    values: dict[str, Any] = {}
    for key, spec in SETTING_SCHEMAS.items():
        if key in rows:
            values[key] = spec.validate(rows[key])
            continue
        field = SETTINGS_FIELDS.get(key)
        fallback = getattr(resolved, field, None) if field else None
        values[key] = spec.validate(fallback if fallback is not None else spec.default)
    return values


async def set_setting(session: AsyncSession, key: str, value: Any, user_id: int | None = None) -> Any:
    """Écrit un réglage validé (D-M26) ; bump de `config_version`."""
    typed = validate_setting(key, value)
    row = await session.get(AppSetting, key)
    if row is None:
        row = AppSetting(key=key, value=_jsonable(typed), updated_by=user_id)
        session.add(row)
    else:
        row.value = _jsonable(typed)
        row.updated_by = user_id
    await session.flush()
    await bump_config_version(session, changed_by=user_id, reason=f"setting:{key}")
    return typed


async def seed_default_settings(session: AsyncSession, user_id: int | None = None) -> int:
    """Amorçage : écrit les défauts du schéma absents de la table (idempotent)."""
    created = 0
    for key, spec in SETTING_SCHEMAS.items():
        if await session.get(AppSetting, key) is None:
            session.add(AppSetting(key=key, value=_jsonable(spec.validate(spec.default)), updated_by=user_id))
            created += 1
    if created:
        await session.flush()
        await bump_config_version(session, changed_by=user_id, reason="settings:seed")
    return created


def _jsonable(value: Any) -> Any:
    """Valeur stockable en JSON (les `Path` sont conservés en `str`)."""
    return str(value) if isinstance(value, Path) else value


# ---------------------------------------------------------------------------
# Backends (`llm_backends`)
# ---------------------------------------------------------------------------


def new_backend_id() -> str:
    """Id stable d'un backend (`bk_` + 12 hex) — porté par le `spec` (D-M8)."""
    return f"bk_{_secrets.token_hex(6)}"


async def get_backend(session: AsyncSession, backend_id: str) -> LlmBackend:
    backend = await session.get(LlmBackend, backend_id)
    if backend is None:
        raise NotFoundError(f"backend inconnu : {backend_id}")
    return backend


async def list_backends(session: AsyncSession) -> list[LlmBackend]:
    return list(await session.scalars(select(LlmBackend).order_by(LlmBackend.name)))


async def create_backend(
    session: AsyncSession,
    *,
    name: str,
    provider: str,
    base_url: str,
    protocol: str = "openai_chat",
    api_key: str | None = None,
    extra_headers: dict[str, str] | None = None,
    timeout_s: float = 600.0,
    max_concurrency: int = 0,
    rate_limit_per_second: float | None = None,
    enabled: bool = True,
    created_by: int | None = None,
    bump: bool = True,
) -> LlmBackend:
    _check_backend_fields(name, provider, base_url, protocol, extra_headers, timeout_s, max_concurrency)
    _check_rate_limit(rate_limit_per_second)
    if await _backend_by_name(session, name) is not None:
        raise ConflictError(f"nom de backend déjà utilisé : {name}")
    key_enc, key_hint, key_cipher_id = _seal_key(api_key)
    backend = LlmBackend(
        id=new_backend_id(),
        name=name,
        provider=provider,
        base_url=base_url,
        protocol=protocol,
        api_key_enc=key_enc,
        key_hint=key_hint,
        key_cipher_id=key_cipher_id,
        extra_headers=_seal_headers(extra_headers),
        timeout_s=timeout_s,
        max_concurrency=max_concurrency,
        rate_limit_per_second=rate_limit_per_second,
        enabled=enabled,
        created_by=created_by,
    )
    session.add(backend)
    await session.flush()
    if bump:
        await bump_config_version(session, changed_by=created_by, reason=f"backend:created:{backend.id}")
    return backend


async def update_backend(
    session: AsyncSession,
    backend_id: str,
    *,
    user_id: int | None = None,
    name: str | None = None,
    provider: str | None = None,
    base_url: str | None = None,
    protocol: str | None = None,
    api_key: str | None = None,
    clear_api_key: bool = False,
    extra_headers: dict[str, str] | None = None,
    timeout_s: float | None = None,
    max_concurrency: int | None = None,
    rate_limit_per_second: float | None = None,
    clear_rate_limit: bool = False,
    enabled: bool | None = None,
    bump: bool = True,
) -> LlmBackend:
    backend = await get_backend(session, backend_id)
    if name is not None:
        other = await _backend_by_name(session, name)
        if other is not None and other.id != backend_id:
            raise ConflictError(f"nom de backend déjà utilisé : {name}")
        _check_name(name)
        backend.name = name
    if provider is not None:
        _check_non_empty("provider", provider)
        backend.provider = provider
    if base_url is not None:
        _check_non_empty("base_url", base_url)
        backend.base_url = base_url
    if protocol is not None:
        if protocol not in PROTOCOLS:
            raise ConfigError(f"protocole inconnu : {protocol} (attendu : {', '.join(PROTOCOLS)})")
        backend.protocol = protocol
    if clear_api_key:
        backend.api_key_enc = None
        backend.key_hint = None
        backend.key_cipher_id = None
    elif api_key is not None:
        key_enc, key_hint, key_cipher_id = _seal_key(api_key)
        backend.api_key_enc = key_enc
        backend.key_hint = key_hint
        backend.key_cipher_id = key_cipher_id
    if extra_headers is not None:
        _check_headers(extra_headers)
        backend.extra_headers = _seal_headers(extra_headers)
    if timeout_s is not None:
        _check_timeout(timeout_s)
        backend.timeout_s = timeout_s
    if max_concurrency is not None:
        _check_concurrency(max_concurrency)
        backend.max_concurrency = max_concurrency
    if clear_rate_limit:
        # Retour a l'heritage du reglage global (NULL), comme `clear_api_key`.
        backend.rate_limit_per_second = None
    elif rate_limit_per_second is not None:
        _check_rate_limit(rate_limit_per_second)
        backend.rate_limit_per_second = rate_limit_per_second
    if enabled is not None:
        backend.enabled = enabled
    await session.flush()
    if bump:
        await bump_config_version(session, changed_by=user_id, reason=f"backend:updated:{backend.id}")
    return backend


async def delete_backend(
    session: AsyncSession, backend_id: str, user_id: int | None = None, bump: bool = True
) -> list[str]:
    """Suppression — **refusée tant que des modèles ajoutés y sont enregistrés** (409).

    La garde porte sur les modèles **ajoutés** (`active`, pas sur les rôles) :
    les candidats de catalogue (relevé fournisseur, jamais ajoutés) ne sont
    qu'un cache et partent **avec** le backend (FK `llm_models.backend_id`) ;
    les affectations orphelines (modèle jamais enregistré) sont retirées aussi
    — jamais d'affectation sans backend — et retournées pour l'avertissement.
    """
    backend = await get_backend(session, backend_id)
    models = await list_models(session, backend_id, active=True)
    if models:
        shown = ", ".join(model.model_name for model in models[:5])
        if len(models) > 5:
            shown += ", …"
        raise ConflictError(
            f"backend {backend.name} encore utilisé par {len(models)} modèle(s) ajouté(s) : "
            f"{shown} (supprimer ces modèles d'abord)"
        )
    # Candidats de catalogue = cache de relevé : ils meurent avec le backend.
    await session.execute(delete(LlmModel).where(LlmModel.backend_id == backend_id))
    users = await _drop_role_assignments(session, backend_id=backend_id)
    await session.delete(backend)
    await session.flush()
    if bump:
        await bump_config_version(session, changed_by=user_id, reason=f"backend:deleted:{backend_id}")
    return users


async def _backend_by_name(session: AsyncSession, name: str) -> LlmBackend | None:
    return await session.scalar(select(LlmBackend).where(LlmBackend.name == name))


# ---------------------------------------------------------------------------
# Modèles (`llm_models`)
# ---------------------------------------------------------------------------


async def list_models(
    session: AsyncSession, backend_id: str | None = None, *, active: bool | None = None
) -> list[LlmModel]:
    """Modèles enregistrés — `active=True` ne renvoie que les modèles **ajoutés**
    à l'instance (choix de l'admin), jamais les simples candidats de catalogue."""
    stmt = select(LlmModel).order_by(LlmModel.model_name)
    if backend_id is not None:
        stmt = stmt.where(LlmModel.backend_id == backend_id)
    if active is not None:
        stmt = stmt.where(LlmModel.active == active)
    return list(await session.scalars(stmt))


async def get_model(session: AsyncSession, backend_id: str, model_name: str) -> LlmModel | None:
    return await session.scalar(
        select(LlmModel).where(LlmModel.backend_id == backend_id, LlmModel.model_name == model_name)
    )


#: Champ absent d'une mise à jour partielle : conserver la valeur courante.
#: `None` explicite efface la valeur ; `_UNSET` ne touche pas la colonne
#: (contrat §0.2 — y compris `raw`/`fetched_at`, provenance du fetch provider,
#: invariant 9).
_UNSET: Any = object()


async def upsert_model(
    session: AsyncSession,
    backend_id: str,
    *,
    model_name: str,
    source: Any = _UNSET,
    active: Any = _UNSET,
    context_window: Any = _UNSET,
    supports_structured_output: Any = _UNSET,
    reasoning_options: Any = _UNSET,
    raw: Any = _UNSET,
    fetched_at: Any = _UNSET,
    user_id: int | None = None,
    reason: str | None = None,
    bump: bool = True,
) -> LlmModel:
    """Ajoute ou configure un modele (D-M6/D-M16).

    Le modele ne porte plus de choix de raisonnement : `thinking`,
    `reasoning_effort` et `reasoning_budget` sont des reglages du **role**
    (migration `0030`). Seul le profil publie (`reasoning_options`) est stocke
    ici : c'est la source des valeurs autorisees et des bornes.

    Mise a jour **partielle** : un champ absent conserve sa valeur courante,
    la validation porte sur les valeurs **effectives** (apres fusion). La
    provenance (`raw`, `fetched_at`) et les metadonnees decouvertes ne sont
    jamais effacees par une mise a jour qui ne les mentionne pas. `active`
    marque l'ajout a l'instance : absent a la creation, le modele est ajoute
    (actif) ; un releve de catalogue cree lui des candidats inactifs.
    """
    await get_backend(session, backend_id)
    _check_non_empty("model_name", model_name, max_len=256)
    row = await get_model(session, backend_id, model_name)
    if row is None:
        # Création via l'API = ajout **à l'instance** : le modèle est actif
        # (choix de l'admin). Seul un relevé de catalogue crée des candidats.
        row = LlmModel(backend_id=backend_id, model_name=model_name, source="manual", active=True)
        session.add(row)

    def effective(field: str, provided: Any) -> Any:
        return getattr(row, field) if provided is _UNSET else provided

    eff_source = effective("source", source)
    eff_active = effective("active", active)
    eff_context_window = effective("context_window", context_window)
    eff_structured = effective("supports_structured_output", supports_structured_output)
    eff_options = effective("reasoning_options", reasoning_options)
    if eff_source not in MODEL_SOURCES:
        raise ConfigError(f"source inconnue : {eff_source} (attendu : {', '.join(MODEL_SOURCES)})")
    if not isinstance(eff_active, bool):
        raise ConfigError("active : booléen attendu")
    if eff_context_window is not None and (isinstance(eff_context_window, bool) or eff_context_window <= 0):
        raise ConfigError("context_window : entier > 0 attendu")
    _check_reasoning_options(eff_options)
    row.source = eff_source
    row.active = eff_active
    row.context_window = eff_context_window
    row.supports_structured_output = eff_structured
    row.reasoning_options = eff_options
    if raw is not _UNSET:
        row.raw = raw
    if fetched_at is not _UNSET:
        row.fetched_at = fetched_at
    await session.flush()
    if bump:
        await bump_config_version(
            session,
            changed_by=user_id,
            reason=reason or f"model:{backend_id}:{model_name}",
        )
    return row


async def delete_model(
    session: AsyncSession,
    backend_id: str,
    model_name: str,
    user_id: int | None = None,
    bump: bool = True,
) -> list[str]:
    """Suppression — **autorisée même assignée à des rôles**, avec avertissement.

    Les affectations des rôles concernés sont **retirées avec le modèle** (le
    rôle redevient « à assigner », jamais une assignation fantôme) et leurs
    noms sont retournés pour que l'avertissement parte à chaque couche (UI,
    audit). La suppression reste un choix de l'admin : elle n'est jamais
    refusée, elle est signalée.
    """
    row = await get_model(session, backend_id, model_name)
    if row is None:
        raise NotFoundError(f"modèle inconnu : {model_name}")
    users = await _drop_role_assignments(session, backend_id=backend_id, model=model_name)
    await session.delete(row)
    await session.flush()
    if bump:
        await bump_config_version(
            session, changed_by=user_id, reason=f"model:deleted:{backend_id}:{model_name}"
        )
    return users


def _profile_type(reasoning_options: dict[str, Any] | None) -> str | None:
    """Type de profil publie, valide contre les types connus (D-M16)."""
    if reasoning_options is None:
        return None
    if not isinstance(reasoning_options, dict):
        raise ConfigError("reasoning_options : objet attendu")
    profile_type = reasoning_options.get("type")
    if not isinstance(profile_type, str) or profile_type not in REASONING_PROFILE_TYPES:
        raise ConfigError(
            f"reasoning_options.type inconnu : {profile_type!r} "
            f"(attendu : {', '.join(REASONING_PROFILE_TYPES)})"
        )
    return profile_type


def _check_reasoning_options(reasoning_options: dict[str, Any] | None) -> None:
    """Le profil publie doit etre d'un type connu (le modele ne porte plus de choix)."""
    _profile_type(reasoning_options)


def _check_reasoning_choice(
    reasoning_options: dict[str, Any] | None,
    thinking: bool | None,
    reasoning_effort: str | None,
    reasoning_budget: int | None,
    *,
    role: str,
    model: str,
) -> None:
    """Choix de raisonnement du role parmi les options publiees (D-M7/D-M16).

    Source unique de la validation, partagee par la sauvegarde de role et
    l'apercu d'impact. Profil publie (`reasoning_options`) -> le choix doit y
    etre conforme ; profil inconnu -> controle structurel **et** garde de
    borne (aucun profil publie ne permet de garantir la borne). Regle absolue :
    `thinking: false` + un levier de raisonnement est refuse.

    Garde de borne : un modele dont le raisonnement ne peut pas etre borne
    (profil inconnu, ou raisonnement impose) refuse la sauvegarde quand le role
    demande du raisonnement. Un modele `toggle` qui honore `thinking: false`
    reste utilisable des que le role coupe la pensee ; un modele `effort` reste
    autorise mais est signale `indicative` par `reasoning_compatibility`.
    """
    if thinking is not None and not isinstance(thinking, bool):
        raise ConfigError("thinking : booléen attendu")
    if thinking is False and (reasoning_effort is not None or reasoning_budget is not None):
        raise ConfigError("thinking: false + reasoning_effort/reasoning_budget : combinaison refusée")
    if reasoning_effort is not None and not isinstance(reasoning_effort, str):
        raise ConfigError("reasoning_effort : chaîne attendue")
    if reasoning_budget is not None and (
        isinstance(reasoning_budget, bool) or not isinstance(reasoning_budget, int) or reasoning_budget <= 0
    ):
        raise ConfigError("reasoning_budget : entier > 0 attendu")
    profile_type = _profile_type(reasoning_options)
    if profile_type is not None:
        if profile_type == "effort":
            if reasoning_budget is not None:
                raise ConfigError("profil `effort` : reasoning_budget non applicable")
            values = reasoning_options.get("values") if isinstance(reasoning_options, dict) else None
            # Valeurs non énumérées par le provider (profil publié sans liste) :
            # la saisie reste envoyée telle quelle (§7.2) — seule une liste publiée
            # restreint les choix (D-M7/D-M16).
            if (
                reasoning_effort is not None
                and isinstance(values, list)
                and values
                and reasoning_effort not in values
            ):
                raise ConfigError(
                    f"reasoning_effort {reasoning_effort!r} hors options publiées par le provider"
                )
        elif profile_type == "toggle":
            if reasoning_effort is not None or reasoning_budget is not None:
                raise ConfigError("profil `toggle` : seul `thinking` (on/off) est publié")
        else:  # budget_tokens
            if reasoning_effort is not None:
                raise ConfigError("profil `budget_tokens` : reasoning_effort non applicable")
            if reasoning_budget is not None:
                low = reasoning_options.get("min") if isinstance(reasoning_options, dict) else None
                high = reasoning_options.get("max") if isinstance(reasoning_options, dict) else None
                if isinstance(low, int) and reasoning_budget < low:
                    raise ConfigError(f"reasoning_budget {reasoning_budget} < minimum publié ({low})")
                if isinstance(high, int) and reasoning_budget > high:
                    raise ConfigError(f"reasoning_budget {reasoning_budget} > maximum publié ({high})")

    compat = reasoning_compatibility(reasoning_options)
    if reasoning_guard_blocks(
        compat,
        thinking=thinking,
        reasoning_effort=reasoning_effort,
        reasoning_budget=reasoning_budget,
    ):
        raise ReasoningCompatibilityError(_reasoning_guard_message(role, model, compat))


def _reasoning_guard_message(
    role: str, model: str, compat: ReasoningCompatibility
) -> str:
    """Message profile-aware : pourquoi le modele est refuse, quoi choisir."""
    if compat.reason == REASONING_REASON_MANDATORY:
        return (
            f"role `{role}` : le modele `{model}` impose le raisonnement et ignore "
            "`thinking: false` ; choisissez un modele `budget_tokens` (borne dure) "
            "ou `effort` (borne indicative)."
        )
    return (
        f"role `{role}` : le modele `{model}` ne publie aucun profil de raisonnement "
        "borne ; le raisonnement demande ne peut pas etre borne. Choisissez un modele "
        "`budget_tokens` (borne dure) ou `effort` (borne indicative), ou desactivez "
        "le raisonnement (`thinking: false`)."
    )


# ---------------------------------------------------------------------------
# Rôles (`llm_roles`)
# ---------------------------------------------------------------------------


async def save_role(
    session: AsyncSession,
    role: str,
    *,
    backend_id: str,
    model: str,
    max_token: int | None = None,
    temperature: float | None = None,
    thinking: bool | None = None,
    reasoning_effort: str | None = None,
    reasoning_budget: int | None = None,
    effort_ladder: list[str] | None = None,
    output_mode: str = DEFAULT_OUTPUT_MODE,
    updated_by: int | None = None,
    reason: str | None = None,
    bump: bool = True,
) -> LlmRole:
    """Affectation d'un modèle à un rôle — validation **structurelle** (D-M9).

    Les contrats bloquants (§6.4) : `max_token` entier > 0 ; `temperature`
    nombre dans [0, 2] (plage des providers, jamais une valeur inventée) ;
    `output_mode ∈ {tool_call, json_schema, auto}` ; `effort_ladder` liste
    d'au moins 2 paliers distincts, croissante selon les options publiées du
    modèle quand elles existent.

    Les leviers de raisonnement (`thinking` / `reasoning_effort` /
    `reasoning_budget`) sont **portés par le rôle** (migration `0030`) : ils
    sont validés contre le profil publié du modèle choisi, avec la même règle
    que l'aperçu d'impact et l'ancien réglage de modèle.
    """
    if role not in KNOWN_ROLES:
        raise ConfigError(f"rôle inconnu : {role} (attendu : {', '.join(KNOWN_ROLES)})")
    await get_backend(session, backend_id)
    _check_non_empty("model", model, max_len=256)
    if max_token is not None and (
        isinstance(max_token, bool) or not isinstance(max_token, int) or max_token <= 0
    ):
        raise ConfigError(f"rôle `{role}` : `max_token` doit être un entier > 0")
    _check_temperature(role, temperature)
    if output_mode not in OUTPUT_MODES:
        raise ConfigError(
            f"rôle `{role}` : `output_mode` invalide : {output_mode!r} "
            f"(attendu : {', '.join(OUTPUT_MODES)})"
        )
    model_row = await get_model(session, backend_id, model)
    _check_reasoning_choice(
        model_row.reasoning_options if model_row is not None else None,
        thinking,
        reasoning_effort,
        reasoning_budget,
        role=role,
        model=model,
    )
    ladder = _check_effort_ladder(role, effort_ladder, model_row)
    row = await session.get(LlmRole, role)
    if row is None:
        row = LlmRole(role=role, backend_id=backend_id, model=model)
        session.add(row)
    row.backend_id = backend_id
    row.model = model
    row.max_token = max_token
    row.temperature = temperature
    row.thinking = thinking
    row.reasoning_effort = reasoning_effort
    row.reasoning_budget = reasoning_budget
    row.effort_ladder = ladder
    row.output_mode = output_mode
    row.updated_by = updated_by
    await session.flush()
    if bump:
        await bump_config_version(session, changed_by=updated_by, reason=reason or f"role:{role}")
    return row


def _check_temperature(role: str, temperature: float | None) -> None:
    """`temperature` : nombre dans [0, 2], `bool` exclu (F-9, T11).

    `None` = pas de réglage explicite : le défaut du rôle s'applique au
    chargement. La contrainte des modèles raisonnants (température forcée à 1
    quand la pensée est active) est appliquée à la requête, pas ici : elle
    dépend du modèle réellement appelé.
    """
    if temperature is None:
        return
    if isinstance(temperature, bool) or not isinstance(temperature, (int, float)):
        raise ConfigError(f"rôle `{role}` : `temperature` doit être un nombre")
    if not 0.0 <= float(temperature) <= 2.0:
        raise ConfigError(f"rôle `{role}` : `temperature` doit être dans [0, 2]")


def _check_effort_ladder(
    role: str, effort_ladder: list[str] | None, model_row: LlmModel | None
) -> list[str] | None:
    """`effort_ladder` : escalade des fenêtres difficiles (§5.4/D-M20).

    Liste d'au moins 2 paliers **distincts** ; quand le modèle publie une
    profil à efforts, les paliers doivent en faire partie et y être
    croissants. Un profil `toggle` ou `budget_tokens` n'escalade pas (D-M20) :
    toute échelle y est refusée.
    """
    if effort_ladder is None:
        return None
    if not isinstance(effort_ladder, list) or not all(isinstance(item, str) for item in effort_ladder):
        raise ConfigError(f"rôle `{role}` : `effort_ladder` doit être une liste de chaînes")
    if len(effort_ladder) < 2:
        raise ConfigError(f"rôle `{role}` : `effort_ladder` doit compter au moins 2 paliers")
    if len(set(effort_ladder)) != len(effort_ladder):
        raise ConfigError(f"rôle `{role}` : `effort_ladder` doit être sans doublon")
    # Règle d'ordre **unique**, partagée avec l'escalade
    # (`roles.ensure_effort_ladder_ordered`) : une échelle acceptée ici est
    # toujours valide pour `escalate_effort`.
    try:
        ensure_effort_ladder_ordered(role, effort_ladder)
    except RoleConfigError as exc:
        raise ConfigError(str(exc)) from exc
    options = model_row.reasoning_options if model_row is not None else None
    profile_type = options.get("type") if isinstance(options, dict) else None
    if profile_type in ("toggle", "budget_tokens"):
        raise ConfigError(
            f"rôle `{role}` : profil `{profile_type}` : pas d'escalade d'effort (D-M20)"
        )
    if profile_type == "effort" and isinstance(options, dict):
        values = options.get("values")
        if isinstance(values, list):
            unknown = [item for item in effort_ladder if item not in values]
            if unknown:
                raise ConfigError(
                    f"rôle `{role}` : paliers hors options publiées : {', '.join(unknown)}"
                )
            ranks = [values.index(item) for item in effort_ladder]
            if ranks != sorted(set(ranks)):
                raise ConfigError(f"rôle `{role}` : `effort_ladder` doit être croissante")
    return list(effort_ladder)


def validate_role_projection(
    role: str,
    model: str,
    model_row: LlmModel | None,
    *,
    thinking: bool | None,
    reasoning_effort: str | None,
    reasoning_budget: int | None,
    effort_ladder: list[str] | None,
) -> None:
    """Valide une projection backend/modèle pour un rôle — source **unique**.

    Partagée par l'aperçu d'impact (`role_impact`), la lecture du plan
    (`model_plan.plan_view`) et son application (`model_plan.apply_plan`) : le
    profil publié (`_check_reasoning_choice`, garde D-J35 comprise) et l'échelle
    (`_check_effort_ladder`) sont donc vérifiés exactement de la même façon
    partout. Une projection acceptée par la vue ne peut pas être refusée par
    l'application, et inversement — pas de rôle ignoré silencieusement.
    """
    options = model_row.reasoning_options if model_row is not None else None
    _check_reasoning_choice(
        options,
        thinking,
        reasoning_effort,
        reasoning_budget,
        role=role,
        model=model,
    )
    _check_effort_ladder(role, effort_ladder, model_row)


async def load_roles(session: AsyncSession) -> dict[str, LlmRole]:
    rows = await session.scalars(select(LlmRole).order_by(LlmRole.role))
    return {row.role: row for row in rows}


async def _drop_role_assignments(
    session: AsyncSession, *, backend_id: str, model: str | None = None
) -> list[str]:
    """Retire les affectations de rôles — noms triés, pour l'avertissement.

    Une affectation ne survit jamais à la disparition de son modèle ou de son
    backend : le rôle redevient **à assigner** (visible, D-M29), jamais une
    assignation fantôme pointant vers du vide. La suppression est immédiate
    (contrainte FK `llm_roles.backend_id`) avant celle du backend parent.
    """
    criteria = [LlmRole.backend_id == backend_id]
    if model is not None:
        criteria.append(LlmRole.model == model)
    rows = list(
        await session.scalars(select(LlmRole).where(*criteria).order_by(LlmRole.role))
    )
    if rows:
        await session.execute(delete(LlmRole).where(*criteria))
    return [row.role for row in rows]


async def load_models_config(session: AsyncSession) -> ModelsConfig:
    """Configuration effective en mémoire : rôles depuis la base (D-M1).

    Le thinking (`thinking` / `reasoning_effort` / `reasoning_budget`) vient du
    **rôle** (migration `0030`) : deux rôles partageant le modèle peuvent penser
    différemment. Le profil publié (`llm_models.reasoning_options`) sert à
    filtrer l'échelle d'escalade (D-M20) et à résoudre le raisonnement effectif
    (`_resolve_role_config`) : un profil `toggle`/`budget_tokens` n'escalade
    pas, et une borne absente reçoit son défaut sur le modèle avant le `spec`.
    Les colonnes legacy du modèle ne sont plus lues ici.
    """
    role_rows = await load_roles(session)
    model_rows = {
        (row.backend_id, row.model_name): row for row in await list_models(session)
    }
    roles: dict[str, RoleConfig] = {}
    window_limits: dict[str, ModelWindowLimits] = {}
    for name, row in role_rows.items():
        model_row = model_rows.get((row.backend_id, row.model))
        role_cfg, limits = _resolve_role_config(row, model_row)
        roles[name] = role_cfg
        window_limits[name] = limits
    return ModelsConfig(
        version=await current_config_version(session),
        roles=roles,
        window_limits=window_limits,
    )


def _model_window_limits(role: RoleConfig, row: LlmModel | None) -> ModelWindowLimits:
    """Résout une carte de modèle sans requête réseau ni secret."""
    from factory.llm.catalog import model_card, published_card

    published = published_card(row.raw) if row is not None else None
    sdk = model_card(role.model) or {}
    published = published or {}
    context_window = (
        positive_int(row.context_window) if row is not None else None
    ) or positive_int(published.get("context_window")) or positive_int(sdk.get("context_window"))
    max_output_tokens = positive_int(published.get("max_output_tokens")) or positive_int(
        sdk.get("max_output_tokens")
    )
    default_effort = sdk.get("default_reasoning_effort")
    return ModelWindowLimits(
        context_window=context_window,
        max_output_tokens=max_output_tokens,
        default_reasoning_effort=(
            default_effort if isinstance(default_effort, str) and default_effort else None
        ),
    )


async def resolve_model_window_limits(
    session: AsyncSession, role: RoleConfig
) -> ModelWindowLimits:
    """Résout les limites hors `ModelsConfig` (surcharge dev et tests).

    Le chargement normal utilise `_model_window_limits` sur les lignes déjà lues
    et épingle le résultat dans `ModelsConfig.window_limits`. Hors base et hors
    carte, les valeurs restent inconnues : jamais une capacité illimitée.
    """

    row: LlmModel | None = None
    if role.backend_id is not None:
        row = (
            await session.execute(
                select(LlmModel).where(
                    LlmModel.backend_id == role.backend_id,
                    LlmModel.model_name == role.model,
                )
            )
        ).scalars().first()
    return _model_window_limits(role, row)


def _role_config(row: LlmRole, model_row: LlmModel | None) -> RoleConfig:
    options = model_row.reasoning_options if model_row is not None else None
    profile_type = options.get("type") if isinstance(options, dict) else None
    if profile_type in ("toggle", "budget_tokens"):
        ladder: tuple[str, ...] = ()
    else:
        raw_ladder = tuple(row.effort_ladder) if row.effort_ladder else DEFAULT_EFFORT_LADDER
        published = (
            options.get("values")
            if profile_type == "effort" and isinstance(options, dict)
            else None
        )
        ladder = _filter_ladder(raw_ladder, published)
    return RoleConfig(
        model=row.model,
        thinking=row.thinking,
        reasoning_effort=row.reasoning_effort,
        reasoning_budget=row.reasoning_budget,
        max_token=row.max_token,
        temperature=(
            row.temperature
            if row.temperature is not None
            else DEFAULT_ROLE_TEMPERATURES.get(row.role)
        ),
        effort_ladder=ladder,
        output_mode=row.output_mode,
        backend_id=row.backend_id,
    )


def _filter_ladder(ladder: tuple[str, ...], published: Any) -> tuple[str, ...]:
    """Filtre l'échelle sur les paliers publiés par le modèle (D-M20).

    Sans profil publié (saisie libre), l'échelle est conservée telle quelle.
    """
    if not isinstance(published, list):
        return ladder
    return tuple(item for item in ladder if item in published)


def _resolve_role_config(
    row: LlmRole, model_row: LlmModel | None, *, model_override: str | None = None
) -> tuple[RoleConfig, ModelWindowLimits]:
    """Config effective d'un rôle : résolution puis raisonnement effectif.

    Le raisonnement effectif (budget/effort par défaut) est appliqué **avant**
    le calcul du `spec` : la provenance et la clé d'idempotence portent ce qui
    part réellement (`resolve_effective_reasoning`). `model_override` sert à la
    surcharge dev/test : les limites et le profil sont ceux du modèle de
    surcharge, pas ceux du modèle stocké.
    """
    cfg = _role_config(row, model_row)
    if model_override is not None:
        cfg = replace(cfg, model=model_override)
    limits = _model_window_limits(cfg, model_row)
    options = model_row.reasoning_options if model_row is not None else None
    return resolve_effective_reasoning(cfg, limits, options), limits


async def effective_settings(session: AsyncSession, base: Any = None) -> Any:
    """Réglages effectifs : la base prime sur `.env` (D-M23, §6.3).

    Les valeurs présentes dans `app_settings` remplacent celles de
    l'environnement ; les absentes gardent la valeur de base (`Settings`). Le
    dev override (`dev_override_model`) n'est pas un champ `Settings` : il est
    appliqué par `effective_models`.
    """
    from factory.config import get_settings

    resolved = base if base is not None else get_settings()
    rows = {row.key: row.value for row in await session.scalars(select(AppSetting))}
    updates: dict[str, Any] = {}
    for key, field in SETTINGS_FIELDS.items():
        if key not in rows:
            continue
        value = validate_setting(key, rows[key])
        if isinstance(value, Path):
            value = Path(str(value))
        updates[field] = value
    return resolved.model_copy(update=updates) if updates else resolved


async def dev_override_model(session: AsyncSession) -> str | None:
    """Modèle dev/test actif (D-M13) — **point de lecture unique** de la surcharge.

    La base (`dev_override_model`) prime ; l'environnement (`OPENAI_MODEL`)
    n'est plus lu que comme commodité de dev/test hors base. Une seconde
    source indépendante ferait appeler un modèle différent de celui affiché
    (bannière dev comprise).
    """
    override = await get_setting(session, "dev_override_model")
    if override:
        return str(override)
    import os

    return os.environ.get("OPENAI_MODEL") or None


async def effective_models(session: AsyncSession) -> ModelsConfig:
    """Config de rôles à utiliser : la base (D-M1/D-M29), après surcharge dev/test
    (`dev_override_model`, D-M13).

    Point d'entrée unique des sites de lecture (M2) : la base est la seule
    source — aucun fichier, aucun repli. Un rôle non assigné manque à l'appel
    et échoue avec un message explicite (`ModelsConfig.get`).

    Sous surcharge, la config est **reconstruite** depuis les lignes stockées
    avec le modèle de surcharge : le raisonnement effectif (budget/effort par
    défaut) est résolu contre le profil et les limites de ce modèle, comme le
    ferait `load_models_config` sur une affectation réelle. Les défauts dérivés
    de l'ancien modèle ne fuient donc jamais.
    """
    config = await load_models_config(session)
    override = await dev_override_model(session)
    if not override:
        return config
    role_rows = await load_roles(session)
    roles: dict[str, RoleConfig] = {}
    window_limits: dict[str, ModelWindowLimits] = {}
    for name, row in role_rows.items():
        override_row = await get_model(session, row.backend_id, override)
        role_cfg, limits = _resolve_role_config(row, override_row, model_override=override)
        roles[name] = role_cfg
        window_limits[name] = limits
    return ModelsConfig(
        version=config.version,
        roles=roles,
        dev_override=True,
        window_limits=window_limits,
    )


# ---------------------------------------------------------------------------
# Résolution : la base, seule source (D-M29)
# ---------------------------------------------------------------------------


async def assigned_roles(session: AsyncSession) -> set[str]:
    return set((await load_roles(session)).keys())


async def config_ready(session: AsyncSession) -> bool:
    """`True` quand les rôles requis sont assignés en base.

    Le `namer` est optionnel (repli `analyst`, plan nommage D-N6) : la
    configuration reste « prête » sans lui. Sans repli fichier (D-M29), une
    config partielle est **visible** (l'UI liste les rôles non assignés) mais
    chaque rôle manquant échoue à l'appel avec un message explicite : rien
    n'est servi par un autre chemin.
    """
    return await assigned_roles(session) >= REQUIRED_ROLES


# ---------------------------------------------------------------------------
# Journal de configuration (`llm_config_versions`, D-M4/D-M12)
# ---------------------------------------------------------------------------


async def current_config_version(session: AsyncSession) -> int:
    """Dernière version de configuration (compteur applicatif, D-M4)."""
    return int(await session.scalar(select(func.max(LlmConfigVersion.version))) or 0)


async def bump_config_version(
    session: AsyncSession, *, changed_by: int | None = None, reason: str | None = None
) -> int:
    """Enregistre un instantané de config (sans secret) et incrémente la version."""
    version = await current_config_version(session) + 1
    session.add(
        LlmConfigVersion(
            version=version,
            snapshot=await config_snapshot(session),
            changed_by=changed_by,
            reason=reason,
        )
    )
    await session.flush()
    return version


async def config_snapshot(session: AsyncSession) -> dict[str, Any]:
    """Instantané de la config effective — **jamais** de secret (D-M11)."""
    backends = []
    for backend in await list_backends(session):
        backends.append(
            {
                "id": backend.id,
                "name": backend.name,
                "provider": backend.provider,
                "base_url": backend.base_url,
                "protocol": backend.protocol,
                "key_set": backend.api_key_enc is not None,
                "key_hint": backend.key_hint,
                # Indices seuls (`…abcd`) : les valeurs d'en-têtes sont des
                # credentials et ne figurent jamais dans un instantané (D-M11).
                "extra_headers": _sec.header_hints(backend.extra_headers),
                "timeout_s": backend.timeout_s,
                "max_concurrency": backend.max_concurrency,
                "rate_limit_per_second": backend.rate_limit_per_second,
                "enabled": backend.enabled,
            }
        )
    models = [
        {
            "backend_id": row.backend_id,
            "model_name": row.model_name,
            "source": row.source,
            "active": row.active,
            "context_window": row.context_window,
            "supports_structured_output": row.supports_structured_output,
            "reasoning_options": row.reasoning_options,
            "thinking": row.thinking,
            "reasoning_effort": row.reasoning_effort,
            "reasoning_budget": row.reasoning_budget,
        }
        for row in await list_models(session)
    ]
    config = await load_models_config(session)
    roles = {
        name: {
            "backend_id": cfg.backend_id,
            "model": cfg.model,
            "spec": cfg.spec,
            "thinking": cfg.thinking,
            "reasoning_effort": cfg.reasoning_effort,
            "reasoning_budget": cfg.reasoning_budget,
            "max_token": cfg.max_token,
            "temperature": cfg.temperature,
            "effort_ladder": list(cfg.effort_ladder),
            "output_mode": cfg.output_mode,
            "window_limits": config.window_limits.get(name, ModelWindowLimits()).to_dict(),
        }
        for name, cfg in config.roles.items()
    }
    return {
        "backends": backends,
        "models": models,
        "roles": roles,
        "settings": {
            key: _jsonable(value) for key, value in (await all_settings(session)).items()
        },
    }


async def list_config_versions(session: AsyncSession, limit: int = 50) -> list[LlmConfigVersion]:
    """Historique de configuration — consultation seule, **pas de restore** (D-M19)."""
    return list(
        await session.scalars(
            select(LlmConfigVersion).order_by(LlmConfigVersion.version.desc()).limit(limit)
        )
    )


# ---------------------------------------------------------------------------
# Contrats structurels (§6.4)
# ---------------------------------------------------------------------------


def _seal_key(api_key: str | None) -> tuple[str | None, str | None, str | None]:
    if api_key is None:
        return None, None, None
    if not isinstance(api_key, str) or not api_key:
        raise ConfigError("clé API : chaîne non vide attendue")
    state = _sec.master_key_state()
    if state != _sec.MASTER_KEY_OK:
        raise ConfigError(
            _sec.master_key_problem(state, refused="impossible d'enregistrer une clé API")
        )
    token, cipher = _sec.encrypt(api_key)
    return token, _sec.hint(api_key), cipher


def _seal_headers(extra_headers: dict[str, str] | None) -> dict[str, Any] | None:
    """En-têtes additionnels scellés au repos (D-M3/D-M11).

    Les valeurs (`Authorization`, `X-API-Key`, …) sont des credentials comme la
    clé API : chiffrées au repos, jamais en clair en base, en snapshot ni en
    export. Même régime que `_seal_key` : pas de clé maîtresse ⇒ refus.
    """
    if not extra_headers:
        return None
    state = _sec.master_key_state()
    if state != _sec.MASTER_KEY_OK:
        raise ConfigError(
            _sec.master_key_problem(state, refused="impossible d'enregistrer des en-têtes")
        )
    return _sec.seal_headers(extra_headers)


def _check_backend_fields(
    name: str,
    provider: str,
    base_url: str,
    protocol: str,
    extra_headers: dict[str, str] | None,
    timeout_s: float,
    max_concurrency: int,
) -> None:
    _check_name(name)
    _check_non_empty("provider", provider, max_len=64)
    _check_non_empty("base_url", base_url, max_len=512)
    if protocol not in PROTOCOLS:
        raise ConfigError(f"protocole inconnu : {protocol} (attendu : {', '.join(PROTOCOLS)})")
    _check_headers(extra_headers)
    _check_timeout(timeout_s)
    _check_concurrency(max_concurrency)


def _check_name(name: str) -> None:
    _check_non_empty("name", name, max_len=120)


def _check_non_empty(field: str, value: Any, max_len: int = 64) -> None:
    if not isinstance(value, str) or not value.strip():
        raise ConfigError(f"{field} : chaîne non vide attendue")
    if len(value) > max_len:
        raise ConfigError(f"{field} : chaîne de {max_len} caractères maximum")


def _check_headers(extra_headers: dict[str, str] | None) -> None:
    if extra_headers is None:
        return
    if not isinstance(extra_headers, dict):
        raise ConfigError("extra_headers : table clé/valeur attendue")
    for key, value in extra_headers.items():
        if not isinstance(key, str) or not key.strip() or not isinstance(value, str):
            raise ConfigError("extra_headers : paires chaîne/chaîne non vides attendues")
        if not value.strip():
            # Un en-tête vide écrase silencieusement la valeur calculée par le
            # SDK : `Authorization: ` vide remplace la clé API et la requête
            # part **non authentifiée** (le endpoint répond 401, sans dire
            # pourquoi) — jamais d'en-tête fantôme.
            hint = (
                " (il écrase la clé API du backend : l'appel partirait non authentifié)"
                if key.strip().lower() == "authorization"
                else ""
            )
            raise ConfigError(f"extra_headers : « {key} » sans valeur{hint}")


def _check_timeout(timeout_s: float) -> None:
    if isinstance(timeout_s, bool) or not isinstance(timeout_s, (int, float)) or timeout_s <= 0:
        raise ConfigError("timeout_s : nombre > 0 attendu")


def _check_concurrency(max_concurrency: int) -> None:
    if (
        isinstance(max_concurrency, bool)
        or not isinstance(max_concurrency, int)
        or max_concurrency < 0
    ):
        raise ConfigError("max_concurrency : entier >= 0 attendu (0 = illimité)")


def _check_rate_limit(rate: float | None) -> None:
    """Debit du backend : `None` (heritage), `0` (illimite) ou nombre fini > 0."""
    if rate is None:
        return
    if isinstance(rate, bool) or not isinstance(rate, (int, float)):
        raise ConfigError(
            "rate_limit_per_second : nombre >= 0 attendu (NULL = hérite, 0 = illimité)"
        )
    number = float(rate)
    if not math.isfinite(number) or number < 0:
        raise ConfigError(
            "rate_limit_per_second : nombre fini >= 0 attendu "
            "(NULL = hérite, 0 = illimité)"
        )


# ---------------------------------------------------------------------------
# Export (§6.4) et rotation des secrets (§4.4)
# ---------------------------------------------------------------------------


async def export_config(session: AsyncSession) -> dict[str, Any]:
    """Export JSON de la configuration — **jamais** de secret (D-M11, §6.4)."""
    from factory.db.orm import utcnow

    return {
        "format": "translation-factory.llm-config/1",
        "exported_at": utcnow().isoformat(),
        "config_version": await current_config_version(session),
        "config": await config_snapshot(session),
    }


async def rotate_stored_secrets(session: AsyncSession, user_id: int | None = None) -> dict[str, Any]:
    """Rechiffre les clés stockées avec la clé maîtresse courante (§4.4).

    Une ligne chiffrée avec une **autre** clé maîtresse est illisible (la clé
    perdue ne se reconstruit pas) : signalée `needs_reentry` pour ressaisie.
    La rotation **ne change pas** la `config_version` (D-M4) : aucune traduction
    invalidée.
    """
    rotated: list[str] = []
    needs_reentry: list[str] = []
    for backend in await list_backends(session):
        if backend.api_key_enc is None and not backend.extra_headers:
            continue
        if backend.api_key_enc is not None and _sec.needs_rotation(backend.key_cipher_id):
            needs_reentry.append(backend.name)
            continue
        try:
            if backend.api_key_enc is not None:
                plain = _sec.decrypt(backend.api_key_enc, key_cipher_id=backend.key_cipher_id)
                token, cipher = _sec.encrypt(plain)
                backend.api_key_enc = token
                backend.key_cipher_id = cipher
            if backend.extra_headers:
                # En-têtes re-scellés avec la clé courante (D-M3) ; une valeur
                # illisible (clé perdue) signale la ressaisie, comme la clé API.
                backend.extra_headers = _sec.seal_headers(_sec.open_headers(backend.extra_headers))
        except _sec.SecretError:
            needs_reentry.append(backend.name)
            continue
        rotated.append(backend.name)
    await session.flush()
    del user_id
    return {"rotated": rotated, "needs_reentry": needs_reentry}


# ---------------------------------------------------------------------------
# Rayon d'invalidation d'un changement de rôle (§7.4, D-M24)
# ---------------------------------------------------------------------------


async def role_impact(
    session: AsyncSession,
    role: str,
    *,
    backend_id: str | None = None,
    model: str | None = None,
    max_token: int | None = None,
    clear_max_token: bool = False,
    temperature: float | None = None,
    clear_temperature: bool = False,
    thinking: bool | None = None,
    clear_thinking: bool = False,
    reasoning_effort: str | None = None,
    clear_reasoning_effort: bool = False,
    reasoning_budget: int | None = None,
    clear_reasoning_budget: bool = False,
    effort_ladder: list[str] | None = None,
    output_mode: str | None = None,
) -> dict[str, Any]:
    """Rayon d'invalidation du changement projeté pour un rôle.

    `spec` identique → « aucun effet » ; différent → volume de segments /
    chapitres dont la traduction publiée a été produite avec l'ancien `spec`
    (invariant 6 : ils seraient re-traités, comme dans un build). Pour
    `translator`, l'impact est **global** → confirmation explicite côté UI.

    Absence de paramètre = conserver la valeur courante ; les drapeaux
    `clear_*` projettent explicitement le **retrait** du réglage (comme
    `save_role` avec la valeur `None`) — le retrait change le `spec` et
    invalide, ou retombe sur le défaut du rôle.
    """
    if role not in KNOWN_ROLES:
        raise NotFoundError(f"rôle inconnu : {role}")
    if clear_max_token and max_token is not None:
        raise ConfigError("clear_max_token et max_token sont exclusifs")
    if clear_temperature and temperature is not None:
        raise ConfigError("clear_temperature et temperature sont exclusifs")
    if clear_thinking and thinking is not None:
        raise ConfigError("clear_thinking et thinking sont exclusifs")
    if clear_reasoning_effort and reasoning_effort is not None:
        raise ConfigError("clear_reasoning_effort et reasoning_effort sont exclusifs")
    if clear_reasoning_budget and reasoning_budget is not None:
        raise ConfigError("clear_reasoning_budget et reasoning_budget sont exclusifs")
    _check_temperature(role, temperature)
    # Référence = la config qui a produit les traductions publiées : la même
    # résolution que `get_config_drift` (§7.4) — surcharge dev comprise.
    current = (await effective_models(session)).roles.get(role)
    current_spec = current.spec if current is not None else None
    # Valeurs « conservées » de la projection : l'affectation **stockée** (ce
    # que la modification change), défauts de `save_role` à défaut de ligne.
    stored = (await load_roles(session)).get(role)
    target_backend = (
        backend_id
        if backend_id is not None
        else (stored.backend_id if stored is not None else (current.backend_id if current else None))
    )
    target_model = (
        model
        if model is not None
        else (stored.model if stored is not None else (current.model if current else None))
    )
    if target_model is None:
        raise ConfigError(f"rôle `{role}` : aucun modèle projeté")
    if clear_max_token:
        projected_max_token: int | None = None
    elif max_token is not None:
        projected_max_token = max_token
    else:
        projected_max_token = stored.max_token if stored is not None else None
    projected_ladder = (
        list(effort_ladder)
        if effort_ladder is not None
        else (list(stored.effort_ladder) if stored is not None and stored.effort_ladder else None)
    )
    projected_output_mode = (
        output_mode
        if output_mode is not None
        else (stored.output_mode if stored is not None else DEFAULT_OUTPUT_MODE)
    )
    if clear_temperature:
        projected_temperature: float | None = None
    elif temperature is not None:
        projected_temperature = float(temperature)
    else:
        projected_temperature = stored.temperature if stored is not None else None
    if clear_thinking:
        projected_thinking: bool | None = None
    elif thinking is not None:
        projected_thinking = bool(thinking)
    else:
        projected_thinking = stored.thinking if stored is not None else None
    if clear_reasoning_effort:
        projected_effort: str | None = None
    elif reasoning_effort is not None:
        projected_effort = reasoning_effort
    else:
        projected_effort = stored.reasoning_effort if stored is not None else None
    if clear_reasoning_budget:
        projected_budget: int | None = None
    elif reasoning_budget is not None:
        projected_budget = reasoning_budget
    else:
        projected_budget = stored.reasoning_budget if stored is not None else None
    model_row = (
        await get_model(session, target_backend, target_model) if target_backend is not None else None
    )
    # Validation projetée unique : même helper que la lecture du plan
    # (`plan_view`) et son application (`apply_plan`), donc aucune divergence.
    validate_role_projection(
        role,
        target_model,
        model_row,
        thinking=projected_thinking,
        reasoning_effort=projected_effort,
        reasoning_budget=projected_budget,
        effort_ladder=projected_ladder,
    )
    # Projection = **exactement** ce que `load_models_config` produira après
    # `save_role` : même constructeur `_resolve_role_config` (reasoning du rôle,
    # échelle filtrée D-M20, raisonnement effectif résolu). Toute règle
    # parallèle afficherait un `new_spec` qui n'existera jamais.
    saved_row = LlmRole(
        role=role,
        backend_id=target_backend,
        model=target_model,
        max_token=projected_max_token,
        temperature=projected_temperature,
        thinking=projected_thinking,
        reasoning_effort=projected_effort,
        reasoning_budget=projected_budget,
        effort_ladder=projected_ladder,
        output_mode=projected_output_mode,
    )
    projected, _ = _resolve_role_config(saved_row, model_row)
    result: dict[str, Any] = {
        "role": role,
        "current_spec": current_spec,
        "new_spec": projected.spec,
        "changed": projected.spec != current_spec,
        "segments": 0,
        "chapters": 0,
        "global_impact": role == "translator",
    }
    if not result["changed"]:
        result["message"] = "aucun effet : le spec du rôle est inchangé"
        return result
    if result["global_impact"]:
        # Jamais de compte exact ici : pour `translator`, le `spec` vise
        # l'intégralité du corpus publié (la plus grosse table) — le
        # balayage demanderait un parcours complet pour un nombre déjà
        # annoncé global (§7.4). La confirmation explicite porte l'impact.
        result["message"] = (
            "ce changement re-traite le rôle, comme dans un build "
            "(impact global sur les traductions publiées)"
        )
        return result
    if current_spec is not None:
        from factory.db.orm import Segment, Translation
        from factory.db.persist import FINAL_STATUSES as _STATUSES

        row = (
            await session.execute(
                select(
                    func.count(func.distinct(Translation.segment_id)),
                    func.count(func.distinct(Segment.chapter_id)),
                )
                .join(Segment, Translation.segment_id == Segment.id)
                .where(Translation.model == current_spec, Translation.status.in_(_STATUSES))
            )
        ).one()
        result["segments"] = int(row[0])
        result["chapters"] = int(row[1])
    result["message"] = (
        "ce changement re-traite le rôle, comme dans un build "
        f"({result['segments']} segments sur {result['chapters']} chapitres)"
    )
    return result
