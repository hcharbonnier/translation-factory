"""LLM configuration in the database: backends, models, roles, settings (D-M1).

The database is the **single source of truth** (D-M1/D-M29): the webui is its
only editor, there is no longer any model configuration outside the database
(`models.yaml` removed - file, startup fallback and import, D-M29).
Content:

- `llm_backends` - provider + address + encrypted secret (D-M3);
- `llm_models` - registered models and thinking profile published by the
  provider (D-M6/D-M16); the legacy active-mode columns are no longer read;
- `llm_roles` - assignment of a model to a role + reasoning levers
  (thinking / effort / budget) carried by the role, **structural** validation
  only (D-M9);
- `app_settings` - ex-`.env` settings, typed schema `SETTING_SCHEMAS`
  (D-M23/D-M26);
- `llm_config_versions` - config log (audit + run pinning, D-M12),
  consultable, **without restore** (D-M19).

The role `spec` loads `backend:<stable id>` (D-M8): two backends serving
the same model name are two different requests (invariant 6); renaming
a backend invalidates nothing.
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

#: Pipeline roles (appendix 2 of the plan: one guide card per role).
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
    # Editorial naming (naming plan N2/D-N2): settles entities without a
    # mechanical rule. Optional: without an assignment, naming falls back to
    # `analyst` - it does **not** enter the required roles (D-N6).
    "namer",
)

#: Roles required to declare the configuration "ready": all `KNOWN_ROLES`
#: except the `namer`, optional (`analyst` fallback - its absence blocks nothing).
REQUIRED_ROLES: frozenset[str] = frozenset(KNOWN_ROLES) - {"namer"}

#: Call protocols supported via the LiteLLM SDK (section 0.6).
PROTOCOLS: tuple[str, ...] = ("openai_chat", "openai_responses")

#: Origin of a registered model (section 7.2: free entry always possible).
MODEL_SOURCES: tuple[str, ...] = ("provider", "manual", "catalog")

#: Thinking profile types published by providers (D-M16).
REASONING_PROFILE_TYPES: tuple[str, ...] = ("effort", "toggle", "budget_tokens")


class ConfigError(ValueError):
    """Invalid configuration (structural contract, section 6.4)."""


class SettingValidationError(ConfigError):
    """Setting refused by `SETTING_SCHEMAS` (D-M26: 400 on write)."""


class ConflictError(ConfigError):
    """Resource still in use or already existing (409)."""


class NotFoundError(ConfigError):
    """Missing resource (404)."""


class ReasoningCompatibilityError(ConfigError):
    """Model unable to bound the reasoning requested by the role (400).

    Typed error: the webui can distinguish it from a structural error and
    display the profile-aware explanation (hard budget, indicative effort, or
    disabling of reasoning).
    """


# ---------------------------------------------------------------------------
# Typed schema of the application settings (D-M26)
# ---------------------------------------------------------------------------

SettingKind = Literal["bool", "int", "float", "str", "enum", "path", "str|null", "int|null", "date"]


@dataclass(frozen=True)
class SettingSpec:
    """Description of a setting: type, default, constraints, presentation.

    The "Settings" screen form is **generated from this registry** -
    no double type/UI declaration. The help labels are i18n keys
    (`settings.<key>.label` / `settings.<key>.help`).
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
        """Validate a value against the schema -> typed value.

        Strict type (never a silent coercion of a `str` to `int`);
        `bool` is never accepted as a number; `int` is as a `float`
        (native JSON rounding); `path` = **relative** path, refused if it leaves the
        perimeter (`..`, absolute) except `allow_absolute` (root directories, whose
        platform anchoring is legitimate: Docker mounts `/data/artifacts`);
        `str|null` normalizes `""` to `None`.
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
            # A setting is never NaN/infinite: `NaN` would escape the bounds
            # (`NaN < minimum` is false) and `inf` would produce zero intervals.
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


#: Admin setting -> `Settings` field mapping (ex-`.env`, D-M23): the database
#: always takes precedence over `.env` (section 6.3) - a value present in `app_settings`
#: replaces the environment value.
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
    """Default of a setting = default of the corresponding `Settings` field.

    Single source: never restated in the registry (a copied default ends up
    diverging from `Settings` and depending on which layer reads which one).
    Keys without a field (`dev_override_model`, D-M13) carry their default
    explicitly in `_specs()`.
    """
    from factory.config import Settings

    value = Settings.model_fields[SETTINGS_FIELDS[key]].default
    return str(value) if isinstance(value, Path) else value


def _specs() -> tuple[SettingSpec, ...]:
    """`SETTING_SCHEMAS` registry - complete inventory of the ex-`.env` (section 6.3).

    Defaults from `Settings` (`_default`); judge pass cap from
    `qa.judge` (`JUDGE_PASSES_MAX`, distinct seeds) - two divergent
    sources would let the "Settings" screen accept a value that
    `judge_window` would refuse at execution.
    """
    from factory.qa.judge import JUDGE_PASSES_MAX

    return (
        SettingSpec("budget_usd", "float", _default("budget_usd"), minimum=0.0, order=10),
        # Optional token cap (input + output) per run: `None` = disabled.
        # Covers models absent from the SDK cost map (counted at 0 $), where
        # `budget_usd` can never trip.
        SettingSpec(
            "budget_token_cap",
            "int|null",
            _default("budget_token_cap"),
            minimum=1,
            order=11,
        ),
        # OpenRouter collection policy per request: `deny` (default, operator
        # decision of 02/12/2026) or `allow`; `null` = no field sent. The
        # value adds `provider.data_collection` to OpenRouter backends only.
        # Kind `str|null` + `choices`: null is a legitimate value, any other
        # string is refused.
        SettingSpec(
            "llm_data_collection",
            "str|null",
            _default("llm_data_collection"),
            choices=("deny", "allow"),
            order=12,
        ),
        # OpenRouter zero data retention per request: `true` (default, operator
        # decision of 02/12/2026) adds `provider.zdr` to OpenRouter backends
        # only; `false` sends nothing.
        SettingSpec(
            "llm_zdr",
            "bool",
            _default("llm_zdr"),
            order=13,
        ),
        # Opt-in debug of the LLM log (request/response payloads). Off by
        # default; the value is read when building the gateway, so
        # applied to the next job/activity without restart.
        SettingSpec(
            "llm_debug_payloads",
            "bool",
            _default("llm_debug_payloads"),
            order=14,
        ),
        SettingSpec("llm_timeout_s", "float", _default("llm_timeout_s"), minimum=0.001, order=20),
        SettingSpec("llm_max_concurrency", "int", _default("llm_max_concurrency"), minimum=0, order=21),
        # Maximum LLM emission rate per second and per backend (0 = unlimited).
        # Strict minimum interval, shared by the process gateways;
        # a backend can override this default (`llm_backends.rate_limit_per_second`).
        SettingSpec(
            "llm_rate_limit_per_second",
            "float",
            _default("llm_rate_limit_per_second"),
            minimum=0.0,
            order=22,
        ),
        # Application-level retries (D-M25 revised): the SDK no longer replays, the
        # gateway alone retries transient failures. Each attempt
        # passes through the rate gate above.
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
        # QA routing and score thresholds (plan section 2.1): values
        # pre-registered on 27/10/2026, editable here like the other
        # quality thresholds. An existing encoding in the database remains
        # authoritative (`effective_settings`), never overwritten by these defaults.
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
        # Closed audit loop (G-1) and stylistic drift (G-2): settings
        # executed by the `audit` stage, hence editable where the other
        # thresholds live (the webui displays them without dedicated code).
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
        # Judge capacity guard (B-8, D-J5): minimum kappa per pair - below
        # it, the `judge` role is not eligible to carry routing alone.
        # Configurable and changeable by the admin (30/10: lowered to 0.35).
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
        # Repeated paratext (E-5b, plan section 6.3): share of chapters carrying a
        # same short header line for it to be paratext (structural
        # fallback). Set by probe V-14 (20/20 detected, 2/20 not).
        SettingSpec(
            "paratext_repeat_ratio",
            "float",
            _default("paratext_repeat_ratio"),
            minimum=0.0,
            maximum=1.0,
            order=51,
        ),
        # Deployment root directories: absolute accepted (Docker mounts
        # `/data/artifacts`), `..` remains refused. The sub-paths provided by
        # the user (artifact, export `output_dir`) keep their own
        # confinement guard, never weakened by this permissiveness.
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


#: Typed registry of settings: key -> type, default, constraints (D-M26).
SETTING_SCHEMAS: dict[str, SettingSpec] = {spec.key: spec for spec in _specs()}


def validate_setting(key: str, value: Any) -> Any:
    """Validate a setting against the registry -> typed value.

    Any unknown key is refused (no `extra`); any violation is an
    entry error (`SettingValidationError`, 400 on the API side), never discovered
    at execution.
    """
    spec = SETTING_SCHEMAS.get(key)
    if spec is None:
        raise SettingValidationError(f"réglage inconnu : {key}")
    return spec.validate(value)


# ---------------------------------------------------------------------------
# Application settings (`app_settings`)
# ---------------------------------------------------------------------------


async def get_setting(session: AsyncSession, key: str) -> Any:
    """Typed value of a setting (schema default if unset)."""
    spec = SETTING_SCHEMAS.get(key)
    if spec is None:
        raise SettingValidationError(f"réglage inconnu : {key}")
    row = await session.get(AppSetting, key)
    if row is None:
        return spec.validate(spec.default)
    return spec.validate(row.value)


async def all_settings(session: AsyncSession) -> dict[str, Any]:
    """All settings, typed, defaults filled (admin read / manifest).

    A key absent from `app_settings` takes its **effective** default (resolved
    from `Settings`, hence `.env` included), never the class default: otherwise
    the admin displays a value the pipeline does not use, and a simple blur
    would persist it in the database, overwriting the execution configuration.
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
    """Write a validated setting (D-M26); bump of `config_version`."""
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
    """Seeding: write the schema defaults absent from the table (idempotent)."""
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
    """Value storable in JSON (`Path` values are kept as `str`)."""
    return str(value) if isinstance(value, Path) else value


# ---------------------------------------------------------------------------
# Backends (`llm_backends`)
# ---------------------------------------------------------------------------


def new_backend_id() -> str:
    """Stable id of a backend (`bk_` + 12 hex) - carried by the `spec` (D-M8)."""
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
        # Back to inheriting the global setting (NULL), like `clear_api_key`.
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
    """Deletion - **refused as long as added models are registered on it** (409).

    The guard covers the **added** models (`active`, not the roles):
    catalogue candidates (provider survey, never added) are only a cache
    and leave **with** the backend (FK `llm_models.backend_id`);
    orphan assignments (model never registered) are also removed
    - never an assignment without a backend - and returned for the warning.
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
    # Catalogue candidates = survey cache: they die with the backend.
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
# Models (`llm_models`)
# ---------------------------------------------------------------------------


async def list_models(
    session: AsyncSession, backend_id: str | None = None, *, active: bool | None = None
) -> list[LlmModel]:
    """Registered models - `active=True` returns only the models **added**
    to the instance (admin choice), never the mere catalogue candidates."""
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


#: Field absent from a partial update: keep the current value.
#: An explicit `None` clears the value; `_UNSET` does not touch the column
#: (contract section 0.2 - including `raw`/`fetched_at`, provenance of the provider fetch,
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
    """Add or configure a model (D-M6/D-M16).

    The model no longer carries a reasoning choice: `thinking`,
    `reasoning_effort` and `reasoning_budget` are **role** settings
    (migration `0030`). Only the published profile (`reasoning_options`) is stored
    here: it is the source of the allowed values and of the bounds.

    **Partial** update: an absent field keeps its current value,
    the validation applies to the **effective** values (after merge). The
    provenance (`raw`, `fetched_at`) and the discovered metadata are never
    cleared by an update that does not mention them. `active`
    marks the addition to the instance: absent on creation, the model is added
    (active); a catalogue survey creates inactive candidates.
    """
    await get_backend(session, backend_id)
    _check_non_empty("model_name", model_name, max_len=256)
    row = await get_model(session, backend_id, model_name)
    if row is None:
        # Creation via the API = addition **to the instance**: the model is active
        # (admin choice). Only a catalogue survey creates candidates.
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
    """Deletion - **allowed even if assigned to roles**, with a warning.

    The assignments of the affected roles are **removed with the model** (the
    role becomes "to assign" again, never a phantom assignment) and their
    names are returned so that the warning is emitted at each layer (UI,
    audit). The deletion remains an admin choice: it is never
    refused, it is reported.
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
    """Published profile type, validated against the known types (D-M16)."""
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
    """The published profile must be of a known type (the model no longer carries a choice)."""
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
    """Reasoning choice of the role among the published options (D-M7/D-M16).

    Single source of the validation, shared by the role save and the
    impact preview. Published profile (`reasoning_options`) -> the choice must
    conform to it; unknown profile -> structural check **and** bound guard
    (no published profile can guarantee the bound). Absolute rule:
    `thinking: false` + a reasoning lever is refused.

    Bound guard: a model whose reasoning cannot be bounded
    (unknown profile, or imposed reasoning) refuses the save when the role
    requests reasoning. A `toggle` model that honors `thinking: false`
    remains usable as soon as the role cuts thinking; an `effort` model remains
    allowed but is reported `indicative` by `reasoning_compatibility`.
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
            # Values not enumerated by the provider (published profile without a list):
            # the entry stays sent as is (section 7.2) - only a published list
            # restricts the choices (D-M7/D-M16).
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
    """Profile-aware message: why the model is refused, what to choose."""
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
# Roles (`llm_roles`)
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
    """Assignment of a model to a role - **structural** validation (D-M9).

    Blocking contracts (section 6.4): `max_token` integer > 0; `temperature`
    number in [0, 2] (provider range, never an invented value);
    `output_mode in {tool_call, json_schema, auto}`; `effort_ladder` list
    of at least 2 distinct tiers, increasing according to the published options of the
    model when they exist.

    The reasoning levers (`thinking` / `reasoning_effort` /
    `reasoning_budget`) are **carried by the role** (migration `0030`): they
    are validated against the published profile of the chosen model, with the same rule
    as the impact preview and the former model setting.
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
    """`temperature`: number in [0, 2], `bool` excluded (F-9, T11).

    `None` = no explicit setting: the role default applies on
    load. The constraint of reasoning models (temperature forced to 1
    when thinking is active) is applied at request time, not here: it
    depends on the model actually called.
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
    """`effort_ladder`: escalation of hard windows (section 5.4/D-M20).

    List of at least 2 **distinct** tiers; when the model publishes an
    effort profile, the tiers must be part of it and be
    increasing. A `toggle` or `budget_tokens` profile does not escalate (D-M20):
    any ladder is refused there.
    """
    if effort_ladder is None:
        return None
    if not isinstance(effort_ladder, list) or not all(isinstance(item, str) for item in effort_ladder):
        raise ConfigError(f"rôle `{role}` : `effort_ladder` doit être une liste de chaînes")
    if len(effort_ladder) < 2:
        raise ConfigError(f"rôle `{role}` : `effort_ladder` doit compter au moins 2 paliers")
    if len(set(effort_ladder)) != len(effort_ladder):
        raise ConfigError(f"rôle `{role}` : `effort_ladder` doit être sans doublon")
    # **Single** order rule, shared with escalation
    # (`roles.ensure_effort_ladder_ordered`): a ladder accepted here is
    # always valid for `escalate_effort`.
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
    """Validate a backend/model projection for a role - **single** source.

    Shared by the impact preview (`role_impact`), the plan read
    (`model_plan.plan_view`) and its application (`model_plan.apply_plan`): the
    published profile (`_check_reasoning_choice`, D-J35 guard included) and the ladder
    (`_check_effort_ladder`) are therefore checked in exactly the same way
    everywhere. A projection accepted by the view cannot be refused by the
    application, and vice versa - no silently ignored role.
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
    """Remove role assignments - sorted names, for the warning.

    An assignment never survives the disappearance of its model or its
    backend: the role becomes **to assign** again (visible, D-M29), never a
    phantom assignment pointing to the void. The deletion is immediate
    (FK constraint `llm_roles.backend_id`) before that of the parent backend.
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
    """Effective configuration in memory: roles from the database (D-M1).

    Thinking (`thinking` / `reasoning_effort` / `reasoning_budget`) comes from the
    **role** (migration `0030`): two roles sharing the model can think
    differently. The published profile (`llm_models.reasoning_options`) is used to
    filter the escalation ladder (D-M20) and to resolve the effective reasoning
    (`_resolve_role_config`): a `toggle`/`budget_tokens` profile does not escalate,
    and a missing bound receives its default on the model before the `spec`.
    The legacy model columns are no longer read here.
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
    """Resolve a model card without a network request or secret."""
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
    """Resolve the limits outside `ModelsConfig` (dev override and tests).

    Normal loading uses `_model_window_limits` on the already-read rows
    and pins the result in `ModelsConfig.window_limits`. Outside the database and
    off the map, the values remain unknown: never an unlimited capacity.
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
    """Filter the ladder on the tiers published by the model (D-M20).

    Without a published profile (free entry), the ladder is kept as is.
    """
    if not isinstance(published, list):
        return ladder
    return tuple(item for item in ladder if item in published)


def _resolve_role_config(
    row: LlmRole, model_row: LlmModel | None, *, model_override: str | None = None
) -> tuple[RoleConfig, ModelWindowLimits]:
    """Effective config of a role: resolution then effective reasoning.

    The effective reasoning (default budget/effort) is applied **before**
    the `spec` computation: the provenance and the idempotency key carry what
    actually leaves (`resolve_effective_reasoning`). `model_override` is used for the
    dev/test override: the limits and the profile are those of the override
    model, not those of the stored model.
    """
    cfg = _role_config(row, model_row)
    if model_override is not None:
        cfg = replace(cfg, model=model_override)
    limits = _model_window_limits(cfg, model_row)
    options = model_row.reasoning_options if model_row is not None else None
    return resolve_effective_reasoning(cfg, limits, options), limits


async def effective_settings(session: AsyncSession, base: Any = None) -> Any:
    """Effective settings: the database takes precedence over `.env` (D-M23, section 6.3).

    The values present in `app_settings` replace those of the
    environment; the absent ones keep the base value (`Settings`). The
    dev override (`dev_override_model`) is not a `Settings` field: it is
    applied by `effective_models`.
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
    """Active dev/test model (D-M13) - **single read point** of the override.

    The database (`dev_override_model`) takes precedence; the environment (`OPENAI_MODEL`)
    is only read as a dev/test convenience outside the database. A second
    independent source would call a different model from the one displayed
    (dev banner included).
    """
    override = await get_setting(session, "dev_override_model")
    if override:
        return str(override)
    import os

    return os.environ.get("OPENAI_MODEL") or None


async def effective_models(session: AsyncSession) -> ModelsConfig:
    """Role config to use: the database (D-M1/D-M29), after dev/test override
    (`dev_override_model`, D-M13).

    Single entry point of the read sites (M2): the database is the only
    source - no file, no fallback. An unassigned role is missing from the call
    and fails with an explicit message (`ModelsConfig.get`).

    Under override, the config is **rebuilt** from the stored rows
    with the override model: the effective reasoning (default budget/effort)
    is resolved against the profile and the limits of that model, as
    `load_models_config` would do on a real assignment. The defaults derived
    from the old model therefore never leak.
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
# Resolution: the database, single source (D-M29)
# ---------------------------------------------------------------------------


async def assigned_roles(session: AsyncSession) -> set[str]:
    return set((await load_roles(session)).keys())


async def config_ready(session: AsyncSession) -> bool:
    """`True` when the required roles are assigned in the database.

    The `namer` is optional (`analyst` fallback, naming plan D-N6): the
    configuration remains "ready" without it. Without a file fallback (D-M29), a
    partial config is **visible** (the UI lists the unassigned roles) but
    each missing role fails at call time with an explicit message: nothing
    is served by another path.
    """
    return await assigned_roles(session) >= REQUIRED_ROLES


# ---------------------------------------------------------------------------
# Configuration log (`llm_config_versions`, D-M4/D-M12)
# ---------------------------------------------------------------------------


async def current_config_version(session: AsyncSession) -> int:
    """Last configuration version (application counter, D-M4)."""
    return int(await session.scalar(select(func.max(LlmConfigVersion.version))) or 0)


async def bump_config_version(
    session: AsyncSession, *, changed_by: int | None = None, reason: str | None = None
) -> int:
    """Record a config snapshot (without secret) and increment the version."""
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
    """Snapshot of the effective config - **never** a secret (D-M11)."""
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
                # Hints only (`...abcd`): the header values are
                # credentials and never appear in a snapshot (D-M11).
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
    """Configuration history - consultation only, **no restore** (D-M19)."""
    return list(
        await session.scalars(
            select(LlmConfigVersion).order_by(LlmConfigVersion.version.desc()).limit(limit)
        )
    )


# ---------------------------------------------------------------------------
# Structural contracts (section 6.4)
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
    """Additional headers sealed at rest (D-M3/D-M11).

    The values (`Authorization`, `X-API-Key`, ...) are credentials like the
    API key: encrypted at rest, never in clear in the database, in a snapshot nor in an
    export. Same regime as `_seal_key`: no master key => refusal.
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
            # An empty header silently overrides the value computed by the
            # SDK: an empty `Authorization: ` replaces the API key and the request
            # leaves **unauthenticated** (the endpoint answers 401, without saying
            # why) - never a phantom header.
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
    """Backend rate: `None` (inherit), `0` (unlimited) or finite number > 0."""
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
# Export (section 6.4) and secret rotation (section 4.4)
# ---------------------------------------------------------------------------


async def export_config(session: AsyncSession) -> dict[str, Any]:
    """JSON export of the configuration - **never** a secret (D-M11, section 6.4)."""
    from factory.db.orm import utcnow

    return {
        "format": "translation-factory.llm-config/1",
        "exported_at": utcnow().isoformat(),
        "config_version": await current_config_version(session),
        "config": await config_snapshot(session),
    }


async def rotate_stored_secrets(session: AsyncSession, user_id: int | None = None) -> dict[str, Any]:
    """Re-encrypt the stored keys with the current master key (section 4.4).

    A row encrypted with an **other** master key is unreadable (the lost
    key cannot be reconstructed): reported `needs_reentry` for re-entry.
    The rotation **does not change** the `config_version` (D-M4): no translation
    invalidated.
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
                # Headers re-sealed with the current key (D-M3); an unreadable
                # value (lost key) reports the re-entry, like the API key.
                backend.extra_headers = _sec.seal_headers(_sec.open_headers(backend.extra_headers))
        except _sec.SecretError:
            needs_reentry.append(backend.name)
            continue
        rotated.append(backend.name)
    await session.flush()
    del user_id
    return {"rotated": rotated, "needs_reentry": needs_reentry}


# ---------------------------------------------------------------------------
# Invalidation scope of a role change (section 7.4, D-M24)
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
    """Invalidation scope of the projected change for a role.

    Identical `spec` -> "no effect"; different -> volume of segments /
    chapters whose published translation was produced with the old `spec`
    (invariant 6: they would be reprocessed, as in a build). For
    `translator`, the impact is **global** -> explicit confirmation on the UI side.

    Absent parameter = keep the current value; the `clear_*` flags
    explicitly project the **removal** of the setting (like
    `save_role` with the value `None`) - the removal changes the `spec` and
    invalidates, or falls back to the role default.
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
    # Reference = the config that produced the published translations: the same
    # resolution as `get_config_drift` (section 7.4) - dev override included.
    current = (await effective_models(session)).roles.get(role)
    current_spec = current.spec if current is not None else None
    # "Kept" values of the projection: the **stored** assignment (what
    # the modification changes), `save_role` defaults in the absence of a row.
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
    # Single projected validation: same helper as the plan read
    # (`plan_view`) and its application (`apply_plan`), so no divergence.
    validate_role_projection(
        role,
        target_model,
        model_row,
        thinking=projected_thinking,
        reasoning_effort=projected_effort,
        reasoning_budget=projected_budget,
        effort_ladder=projected_ladder,
    )
    # Projection = **exactly** what `load_models_config` will produce after
    # `save_role`: same `_resolve_role_config` constructor (role reasoning,
    # filtered ladder D-M20, effective reasoning resolved). Any parallel rule
    # would display a `new_spec` that will never exist.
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
        # Never an exact count here: for `translator`, the `spec` targets
        # the entire published corpus (the largest table) - the
        # scan would require a full traversal for a number already
        # announced as global (section 7.4). The explicit confirmation carries the impact.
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
