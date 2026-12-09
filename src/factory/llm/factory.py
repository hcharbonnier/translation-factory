"""Build the LLM gateway from the configuration + .env (dev/test).

The `OPENAI_URL` / `OPENAI_APIKEY` variables (`.env` file, outside the repo) give
access to a working model during development; they are not the
application configuration (that one remains carried by `FACTORY_*` and the
configuration database, D-M1/D-M29).

The dev/test override of a single **model** (D-M13) is not read here: it
comes from the config resolution (`config_store.dev_override_model` - database
before env) and carries the `ModelsConfig.dev_override` flag. A single point of
decision: the called model is always the one displayed (dev banner included).
"""

from __future__ import annotations

import os

from dotenv import load_dotenv
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from factory.config import Settings
from factory.llm.affinity import Limiter, ModelAffinityGate
from factory.llm.artifacts import ArtifactStore
from factory.llm.budget import Budget
from factory.llm.client import LlmGateway, unpriced_role_models
from factory.llm.rate_limit import RateLimitRegistry
from factory.llm.roles import ModelsConfig


def build_gateway(
    settings: Settings,
    models: ModelsConfig,
    session_factory: async_sessionmaker[AsyncSession],
    *,
    run_id: str | None = None,
    limiter: Limiter | None = None,
    rate_limiters: RateLimitRegistry | None = None,
    json_mode: bool | None = None,
) -> LlmGateway:
    # Cap of concurrent requests to the backend (`llm_max_concurrency`,
    # 0 = unlimited): queue in the gateway. A shared limiter
    # can be injected (`limiter`) to globally bound distinct
    # gateways - needed by the Temporal worker, which builds one gateway
    # per activity; otherwise it is derived from the settings (CLI case).
    # The affinity gate (O2) serves requests of the same model first:
    # same cap, fewer model switches on the local backend (fairness
    # bound: the other model never waits more than `batch` requests).
    if limiter is None and settings.llm_max_concurrency > 0:
        limiter = ModelAffinityGate(settings.llm_max_concurrency)
    # Emission rate (calls/s, 0 = unlimited): process-local registry. A
    # shared registry can be injected (Temporal worker, job manager)
    # to bound all the gateways of the process; otherwise it is specific
    # to this gateway (CLI case). Application-level retries pass through the gate.
    if rate_limiters is None:
        rate_limiters = RateLimitRegistry()
    # The OPENAI_* variables (.env file, outside the repo) give dev/test access to a
    # working model. They are not the application config (FACTORY_*).
    # override=False (default): idempotent, never overrides vars already present
    # (e.g. FACTORY_DB_URL passed by the environment).
    load_dotenv(override=False)
    base_url = os.environ.get("OPENAI_URL") or settings.llm_base_url
    api_key = os.environ.get("OPENAI_APIKEY") or settings.llm_api_key
    return LlmGateway(
        models=models,
        artifacts=ArtifactStore(settings.artifacts_dir),
        budget=Budget(
            settings.budget_usd,
            run_id=run_id,
            limit_tokens=settings.budget_token_cap,
            unpriced_roles=unpriced_role_models(models),
        ),
        base_url=base_url,
        api_key=api_key,
        run_id=run_id,
        # Dev/test (D-M13): the override model is a reasoning model
        # which, in `response_format: json_object`, places the JSON in `reasoning` and
        # leaves `content` empty - JSON mode is disabled when the override is
        # active (`models.dev_override`): the prompt already enforces strict JSON.
        # Explicit `json_mode` (chapter route: free text output): a call
        # without a schema must never be constrained to JSON - the fallback
        # `response_format: json_object` would there collapse the model into a
        # degenerate dictionary (measured: 11 129 reasoning tokens for
        # 78 bytes of output).
        json_mode=(
            (not models.dev_override) if json_mode is None else json_mode
        ),
        limiter=limiter,
        rate_limiters=rate_limiters,
        rate_limit_per_second=settings.llm_rate_limit_per_second,
        timeout=settings.llm_timeout,
        max_attempts=settings.llm_max_attempts,
        retry_base_delay_s=settings.llm_retry_base_delay_s,
        retry_max_delay_s=settings.llm_retry_max_delay_s,
        data_collection=settings.llm_data_collection,
        zdr=settings.llm_zdr,
        debug_payloads=settings.llm_debug_payloads,
    )
