"""Application configuration (pydantic-settings, FACTORY_ prefix)."""

from functools import lru_cache
from pathlib import Path
from typing import Annotated, Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

from factory.ingestion.cleaner import PARATEXT_REPEAT_RATIO_DEFAULT
from factory.qa.judge import (
    JUDGE_DISAGREEMENT_REJUDGE_DEFAULT,
    JUDGE_PASSES_DEFAULT,
    JUDGE_PASSES_MAX,
    JUDGE_PASSES_REINFORCED,
)


class Settings(BaseSettings):
    # `populate_by_name`: fields with a `validation_alias` remain constructible
    # by field name in addition to their documented environment variable.
    # `env_ignore_empty`: an empty variable (`VAR=`) counts as an absent variable --
    # transition blocks that propagate optional variables must not
    # break parsing (e.g. `FACTORY_BUDGET_USD=`).
    model_config = SettingsConfigDict(
        env_prefix="FACTORY_",
        env_file=".env",
        extra="ignore",
        populate_by_name=True,
        env_ignore_empty=True,
    )

    db_url: str = "postgresql+psycopg://factory:factory@localhost:5432/factory"
    # Master encryption key for API keys (`llm/secrets.py`, D-M3):
    # accepted exception to the `.env` -> admin move (D-M23) -- the encryption
    # key cannot live in the database it protects. Outside the repository.
    secret_key: str = ""
    temporal_address: str = "localhost:7233"

    llm_base_url: str = "http://localhost:4000/v1"
    llm_api_key: str = ""
    # Cap on concurrent requests to the LLM backend: 0 = unlimited.
    # Excess calls wait in a queue (FIFO semaphore) before emission.
    llm_max_concurrency: Annotated[int, Field(ge=0)] = 0
    # Maximum LLM emission rate per second and per backend: 0 = unlimited.
    # **Strict** minimum interval between two emissions from the same bucket (no
    # burst), shared by all gateways of a process (Temporal worker,
    # job manager). A backend can override this default
    # (`llm_backends.rate_limit_per_second`). Each application-level retry
    # attempt goes through this gate (D-M25 revised).
    llm_rate_limit_per_second: Annotated[
        float, Field(ge=0, allow_inf_nan=False)
    ] = 1.0
    # Parallelism of the independent LLM units of a phase (internal fan-out:
    # review batches, judge passes, variant validations, arc
    # folds). Cap PER phase: each unit opens its own DB session -- peak ~
    # `arc_concurrency x (1 + value)` on the translation side for a positive value
    # (pool: `db.engine`); the global cap on in-flight requests to the
    # backend remains `llm_max_concurrency`. 0 = unlimited: all
    # independent units start, bounded by the number of items,
    # `llm_max_concurrency` and the rate. Distinct from `llm_max_concurrency`:
    # one caps, the other launches (see `factory.llm.parallel`).
    llm_phase_concurrency: Annotated[int, Field(ge=0)] = 4
    # Maximum timeout of an LLM call in seconds: bounds the read/write/pool of the
    # HTTP client (the connection stays bounded at 10 s, see `httpx.Timeout` in the gateway).
    # Transport lever, outside call identity (invariant 6): changing it
    # invalidates no translation. 600 s by default: aligned with the `request_timeout`
    # of common OpenAI-compatible proxies; in non-streaming the response arrives
    # only at the end of
    # generation, so the bound must cover the slowest windows.
    llm_timeout: Annotated[float, Field(gt=0)] = 600.0
    # Application retries (revision D-M25, 05/12/2026): the SDK is emitted with
    # `num_retries=0` and the gateway carries the single retry layer. Each
    # attempt acquires the rate gate just before its emission.
    # `llm_max_attempts` bounds the attempts of a logical call (1 = no retry).
    llm_max_attempts: Annotated[int, Field(ge=1, le=15)] = 3
    # Base delay of the exponential backoff between two attempts (seconds).
    llm_retry_base_delay_s: Annotated[
        float, Field(ge=0.0, allow_inf_nan=False)
    ] = 1.0
    # Backoff cap (seconds), including jitter and `Retry-After`.
    llm_retry_max_delay_s: Annotated[
        float, Field(ge=0.0, allow_inf_nan=False)
    ] = 30.0

    # OpenRouter data collection policy, per request: `deny`
    # (default, operator decision of 02/12/2026) or `allow`; `None` sends
    # nothing. Adds `provider.data_collection` to the body, only for a
    # backend whose host is OpenRouter. The setting is in the database (D-M26).
    llm_data_collection: Literal["deny", "allow"] | None = "deny"
    # OpenRouter zero data retention, per request: `True` (default, operator
    # decision of 02/12/2026) adds `provider.zdr: true` to the body, only
    # for a backend whose host is OpenRouter. `False` sends nothing.
    llm_zdr: bool = True
    # LLM call debug log: off by default. When enabled, each call
    # persists in `llm_calls` the request sent, the response (or the error
    # text), their UTF-8 sizes and the reasoning levers used.
    # Debug only: storage growth and retention of potentially sensitive
    # content (prompts, generated text). The value is read at
    # gateway construction (next job/activity), without restart.
    llm_debug_payloads: bool = False

    budget_usd: float = 100.0
    # Optional token cap (input + output) per run: `None` = disabled
    # (historical behavior). Useful when a model off the SDK cost map
    # is counted at $0 and `budget_usd` can therefore never trigger.
    budget_token_cap: int | None = Field(default=None, ge=1)
    arc_concurrency: int = 2

    # Second chance on flagged segments (design decision,
    # `docs/rapport.md` section 6): A/B gate, **off by default**. The mechanism
    # activates only if this setting is set (`FACTORY_SECOND_CHANCE=1`) **and**
    # the `second_chance_translator` role is assigned in the webui --
    # objective: measurable ablation (rate of flagged resolved without a human, cost
    # per accepted segment) before any default activation.
    second_chance: bool = False
    # Minimum gain required to replace an already published text with an identical verdict.
    # Threshold set before measurement on 26/10/2026 (quality plan A-6); any change
    # changes the comparison protocol and must be traced as such.
    second_chance_min_gain: Annotated[float, Field(ge=0.0, le=1.0)] = 0.05

    # Closed audit loop (G-1, invariant 8): maximum number of rounds
    # audit -> targeted invalidation -> re-translation -> re-audit. **Pre-registered
    # at 2** (plan section 6.3); 0 disables the correction loop (the
    # stylistic audit G-2 stays active). The loop also stops as soon as the
    # `blocking` discrepancies no longer decrease.
    audit_max_rounds: Annotated[int, Field(ge=0, le=10)] = 2

    # --- G-2: stylistic drift audit (pre-registered thresholds section 6.3) ---
    # bounded z-score (|z| <= 3) beyond which an arc drifts; minimum number
    # of measured arcs for the dispersion to be interpretable.
    style_drift_z: Annotated[float, Field(ge=1.0, le=6.0)] = 2.5
    style_drift_min_arcs: Annotated[int, Field(ge=2, le=20)] = 3
    # Sampled LLM stage (`analyst` role): audited arc boundaries,
    # segments on each side, minimum excerpt length. `max_pairs=0`
    # or `enabled=False` cuts the LLM stage (the deterministic stage stays active).
    style_audit_enabled: bool = True
    style_audit_max_pairs: Annotated[int, Field(ge=0, le=50)] = 8
    style_audit_segments: Annotated[int, Field(ge=1, le=10)] = 3
    style_audit_min_chars: Annotated[int, Field(ge=0, le=5000)] = 200

    # Full-coverage naming review (naming plan N3): optional cost
    # bound -- decisions are reviewed in decreasing frequency
    # up to this bound; default unlimited (no more implicit cap of 200).
    review_max_decisions: int | None = Field(default=None, ge=1)
    # Confidence routing threshold (naming plan N3, D-N6): an editorial
    # decision (`namer`) whose declared confidence is strictly below
    # goes to the council even if the reviewer agrees. Threshold **set before
    # measurement** (27/10/2026); any post-measurement revision must be traced
    # as a protocol change (naming plan section 6).
    naming_confidence_threshold: Annotated[float, Field(ge=0.0, le=1.0)] = 0.6

    # Multi-pass judge (C2.1): aggregated independent passes (majority of
    # issues, median score). Single source of the counts: the constants of
    # `qa.judge` (`JUDGE_PASSES_DEFAULT` / `JUDGE_PASSES_REINFORCED`), imported
    # here as defaults. The reinforced mode applies to high-stakes windows
    # (difficulty signal C2.2 or scene risks); the cap
    # `JUDGE_PASSES_MAX` (distinct seeds, one per pass) is shared with
    # the `SETTING_SCHEMAS` registry -- never two divergent bounds.
    judge_passes: Annotated[int, Field(ge=1, le=JUDGE_PASSES_MAX)] = JUDGE_PASSES_DEFAULT
    judge_passes_reinforced: Annotated[int, Field(ge=1, le=JUDGE_PASSES_MAX)] = JUDGE_PASSES_REINFORCED
    # Reinforced re-judge on inter-pass disagreement (B-6): fraction of passes in
    # disagreement on the presence of a `major+` defect from which a
    # `flagged` verdict is published only after a re-judge in reinforced mode
    # (`judge_passes_reinforced`). **Set before measurement** on 29/10/2026
    # (`qa.judge.JUDGE_DISAGREEMENT_REJUDGE_DEFAULT`, plan section 6.3); never the
    # judge's self-declared confidence (H9 undecided). Cap 0.5: a
    # dissent cannot exceed half the passes.
    judge_disagreement_rejudge: Annotated[float, Field(ge=0.0, le=0.5)] = (
        JUDGE_DISAGREEMENT_REJUDGE_DEFAULT
    )
    # Judge capacity guard (B-8, plan section 5): minimum kappa **per pair**
    # measured on an annotated set; below it, the `judge` role is not eligible to
    # carry routing alone (its verdicts only accept/flag under
    # human control). Set to 0.6 on 30/10 (kappa target J1), lowered to 0.35 on
    # 30/10 (D-J5), then **0.30 (D-J10, 30/10 evening)**: the major bar (D-J8)
    # measures test kappa at 0.323 -- the threshold qualifies the judge on the honest measurement.
    # **Configurable and modifiable** by the admin (`SETTING_SCHEMAS`, D-M26);
    # the measurement remains that of `evaluation/calibration.capacity_verdict`,
    # never assumed.
    judge_kappa_min: Annotated[float, Field(ge=0.0, le=1.0)] = 0.30
    # QA routing and scoring thresholds (plan section 2.1): **pre-registered** values
    # on 27/10/2026, moved into typed settings (admin, database) without
    # changing their value. `qa.routing` reads them through these fields; without an available
    # setting, it falls back on its historical constants (same values).
    # MQM weights: critical 25 / major 5 / minor 1 / cosmetic 0.
    mqm_weight_critical: Annotated[float, Field(ge=0.0)] = 25.0
    mqm_weight_major: Annotated[float, Field(ge=0.0)] = 5.0
    mqm_weight_minor: Annotated[float, Field(ge=0.0)] = 1.0
    mqm_weight_cosmetic: Annotated[float, Field(ge=0.0)] = 0.0
    # Density of MQM points per 100 source units from which the
    # score drops to 0 (recalibratable by `evaluation/calibration.py`).
    mqm_fail_threshold: Annotated[float, Field(gt=0.0)] = 10.0
    # Judge confidence below which a window is `flagged`.
    confidence_threshold: Annotated[float, Field(ge=0.0, le=1.0)] = 0.6
    # Number of `minor` defects beyond which a window or a segment is
    # `flagged`.
    minor_issue_threshold: Annotated[int, Field(ge=0)] = 3

    # Threshold fixing date (`ThresholdSet`, plan section 2.1): ISO `YYYY-MM-DD`.
    # Any threshold change must **raise** it (the same date with different
    # values is still detected by the fingerprint, but the history of
    # threshold sets is read by date). Pre-registered on 27/10/2026 (section 6.3).
    thresholds_fixed_at: str = "2026-10-27"

    # Generic LLM-free checks (B-5, `qa/generic.py`): thresholds **set
    # before measurement** (B-8 calibration), exposed in the "Settings" screen.
    generic_copy_of_source_ratio: Annotated[float, Field(ge=50.0, le=100.0)] = 90.0
    generic_ngram_min_repeats: Annotated[int, Field(ge=2, le=10)] = 3
    # Language identification (`lingua`, optional extra): inert while
    # the flag is closed -- never a false verdict on an absent dependency.
    generic_lingua_enabled: bool = False
    # Identification confidence threshold (0-1): below it, the segment is
    # undetermined -- never flagged.
    generic_lingua_min_confidence: Annotated[float, Field(ge=0.0, le=1.0)] = 0.5

    # Translator/editor paratext (E-5b, plan section 6.3): share of chapters at
    # the head of which the same repeated short line is paratext (structural
    # fallback, cause `repeated-header`). Pre-registered starting value
    # (80%, 27/10/2026), confirmed by probe V-14 (20/20 detected, 2/20 not).
    paratext_repeat_ratio: Annotated[float, Field(ge=0.0, le=1.0)] = (
        PARATEXT_REPEAT_RATIO_DEFAULT
    )

    # Webui (W1/W5): session cookies and lifetime. `web_cookie_secure=True`
    # by default (HTTPS delegated to the reverse proxy); browsers accept
    # `Secure` on `localhost` in dev.
    web_cookie_secure: bool = True
    web_session_ttl_hours: Annotated[int, Field(ge=1)] = 168

    artifacts_dir: Path = Path("artifacts")
    prompts_dir: Path = Path("prompts")
    # Work archiving (W6.4): copy of the source file of an archived work.
    archive_dir: Path = Path("archive")
    # UI bundle: one JSON file per language (`locales/en.json` is the
    # source language, English). Additional languages are written there
    # after translation by the model.
    locales_dir: Path = Path("locales")

    log_level: str = "INFO"
    default_target_language: str = "fr"

    @property
    def prompts_version(self) -> str:
        # Frozen prompt version (`prompts/{version}/`). Changing version
        # changes the idempotence keys: results from older versions are
        # not reused (invariant 6) -- this is the normal way to edit
        # a prompt (never a silent edit of the current version).
        # Single switch v4 -> v5: `prompts/v5/` copies `v4/` identically +
        # `namer.md` (namer role, naming plan N2/N9); the batches of the
        # quality plan (section 6.1) will complete `v5/` without a new switch.
        return "v5"


@lru_cache
def get_settings() -> Settings:
    return Settings()
