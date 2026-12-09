"""Synonyms assistant (webui W3): **traced** LLM calls, role `analyst` (invariant 3).

Never a silent external service: each call goes through the gateway (log
`llm_calls`, cost, latency, prompt and bible version). The idempotency key
- IDs, versions and content hash of the context (same convention as the pre-pass
map with `chapter_hash`) - serves as a short cache: the same repeated click does not
re-run the model (plan section 9).

The multi-model variant (`suggest_synonyms_multi`) queries **each model
active on an available backend**, whatever its assigned role: one
gateway per model, one idempotency key per effective `spec` (backend +
model + levers), and failure isolation per model. The proposals remain
ephemeral: no bible decision is written.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from factory.db.orm import LlmCall
from factory.llm.client import LlmGateway, find_llm_call, prompt_fingerprint
from factory.llm.parallel import fan_out, unit_limit, unit_session
from factory.llm.proposals import build_proposal_config
from factory.llm.roles import RoleConfig
from factory.orchestration.errors import JobCanceled

SYNONYMS_PROMPT_FILE = "synonyms.md"
SYNONYMS_ROLE = "analyst"

#: Maximum length of `llm_calls.idempotency_key` (`String(128)`).
IDEMPOTENCY_KEY_MAX = 128


class SynonymCandidate(BaseModel):
    """Variant proposed for the target form, with its justification."""

    form: str = Field(min_length=1, max_length=512)
    justification: str = Field(default="", max_length=2000)


class SynonymSuggestions(BaseModel):
    candidates: list[SynonymCandidate] = Field(default_factory=list)


@dataclass(frozen=True)
class SynonymModelTarget:
    """Active model selected for a multi-model proposal.

    `reasoning_options` is the model's published profile (`llm_models`): it bounds
    the reasoning levers of the call, never the model choice.
    """

    model_id: int
    model_name: str
    backend_id: str
    backend_name: str
    reasoning_options: dict[str, Any] | None = None


@dataclass(frozen=True)
class SynonymProposal:
    """Result of one model: candidates or isolated error (never both)."""

    model_id: int
    model_name: str
    backend_id: str
    backend_name: str
    candidates: list[SynonymCandidate]
    cost_usd: float | None
    latency_ms: int
    cached: bool
    error: str | None = None
    llm_call_id: int | None = None


def load_synonyms_prompt(prompts_dir: str | Path, version: str) -> str:
    path = Path(prompts_dir) / version / SYNONYMS_PROMPT_FILE
    return path.read_text(encoding="utf-8")


def synonyms_idempotency_key(
    entity_id: str,
    decision_version: int,
    prompt_version: str,
    context: str,
    prompt_text: str,
    *,
    model_spec: str | None = None,
) -> str:
    """Idempotency/cache key: IDs + versions + content hash (never the raw text).

    The **content** fingerprint of the prompt (`prompt_text`) enters the key: the
    file can be edited in place under the same version label, a
    response from the old prompt is not replayed (invariant 6, section 6.1).

    `model_spec` (multi-model) adds the stable fingerprint of the effective model
    (backend + model + levers): without it, a shared key would make the
    response of the first model be read for all the following ones. The fingerprint is reduced to
    16 hex; if the key exceeded `IDEMPOTENCY_KEY_MAX`, it is compacted into a
    digest of the preimage (which already contains the model fingerprint).
    """
    digest = hashlib.sha256(context.encode("utf-8")).hexdigest()[:16]
    key = (
        f"synonyms:{entity_id}:v{decision_version}:{prompt_version}:{digest}"
        f":{prompt_fingerprint(prompt_text)[:16]}"
    )
    if model_spec is None:
        return key
    model_digest = hashlib.sha256(model_spec.encode("utf-8")).hexdigest()[:16]
    key = f"{key}:{model_digest}"
    if len(key) > IDEMPOTENCY_KEY_MAX:
        compact = hashlib.sha256(key.encode("utf-8")).hexdigest()[:64]
        key = f"synonyms-multi:{compact}"
    return key


def synonyms_messages(
    *,
    entity_id: str,
    canonical_form: str,
    entity_type: str,
    aliases: list[str],
    target_form: str,
    strategie: str | None,
    decision_version: int,
    context: str,
    system_prompt: str,
) -> list[dict[str, str]]:
    """Messages of the synonyms assistant (prompt file + stable JSON payload)."""
    user_payload = {
        "entity": {
            "id": entity_id,
            "type": entity_type,
            "canonical_form": canonical_form,
            "aliases": aliases,
        },
        "decision": {
            "target_form": target_form,
            "strategie": strategie,
            "version": decision_version,
        },
        "context": context,
    }
    return [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": json.dumps(user_payload, ensure_ascii=False)},
    ]


async def suggest_synonyms(
    session: AsyncSession,
    gateway: LlmGateway,
    *,
    entity_id: str,
    canonical_form: str,
    entity_type: str,
    aliases: list[str],
    target_form: str,
    strategie: str | None,
    decision_version: int,
    context: str,
    prompts_dir: str | Path,
    prompt_version: str,
    bible_version: int | None = None,
    model_spec: str | None = None,
) -> tuple[SynonymSuggestions, LlmCall]:
    """Propose variants of the target form (role `analyst`, never `translator`)."""
    system_prompt = load_synonyms_prompt(prompts_dir, prompt_version)
    messages = synonyms_messages(
        entity_id=entity_id,
        canonical_form=canonical_form,
        entity_type=entity_type,
        aliases=aliases,
        target_form=target_form,
        strategie=strategie,
        decision_version=decision_version,
        context=context,
        system_prompt=system_prompt,
    )
    return await gateway.complete(
        session=session,
        role=SYNONYMS_ROLE,
        messages=messages,
        schema=SynonymSuggestions,
        idempotency_key=synonyms_idempotency_key(
            entity_id,
            decision_version,
            prompt_version,
            context,
            system_prompt,
            model_spec=model_spec,
        ),
        prompt_version=prompt_version,
        bible_version=bible_version,
    )


async def _latest_call(
    session: AsyncSession, key: str, *, after_id: int
) -> LlmCall | None:
    """Last `llm_calls` line **created by this call** (id > `after_id`).

    The id filter avoids attributing to a current failure an old error
    line of the same key (budget refused before any log). Best-effort:
    the LLM failure is already reported in the proposal; a failure of this
    provenance read must not mask the result.
    """
    try:
        return await session.scalar(
            select(LlmCall)
            .where(LlmCall.idempotency_key == key, LlmCall.id > after_id)
            .order_by(LlmCall.id.desc())
            .limit(1)
        )
    except Exception:  # noqa: BLE001 - best-effort provenance, never a second failure
        return None


async def suggest_synonyms_multi(
    session: AsyncSession,
    *,
    gateway_factory: Callable[[str], Awaitable[LlmGateway]],
    targets: Sequence[SynonymModelTarget],
    analyst_cfg: RoleConfig,
    entity_id: str,
    canonical_form: str,
    entity_type: str,
    aliases: list[str],
    target_form: str,
    strategie: str | None,
    decision_version: int,
    context: str,
    prompts_dir: str | Path,
    prompt_version: str,
    bible_version: int | None = None,
    concurrency: int = 4,
    run_id: str,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
) -> list[SynonymProposal]:
    """Query each selected `(backend, model)`, isolating the failures.

    One **gateway per model** (never a mutation of a shared gateway
    between concurrent calls) receives the effective config of the chosen model,
    built from the `analyst` DB (model + backend + compatible levers).
    The idempotency key includes the effective `spec`: two models never share
    a cache. A failure (budget, schema, truncation, transport) becomes an
    `error` proposal for this model alone; the other results are returned.
    """
    system_prompt = load_synonyms_prompt(prompts_dir, prompt_version)

    async def _one(target: SynonymModelTarget) -> SynonymProposal:
        async with unit_session(session_factory, session) as unit:
            key: str | None = None
            before_id = 0
            try:
                cfg, _fallback, _note = await build_proposal_config(
                    unit,
                    analyst_cfg,
                    model=target.model_name,
                    backend_id=target.backend_id,
                    reasoning_options=target.reasoning_options,
                )
                key = synonyms_idempotency_key(
                    entity_id,
                    decision_version,
                    prompt_version,
                    context,
                    system_prompt,
                    model_spec=cfg.spec,
                )
                existing = await find_llm_call(unit, key)
                before_id = existing.id if existing is not None else 0
                cached = (
                    existing is not None
                    and existing.status == "ok"
                    and existing.payload_ref is not None
                )
                gateway = await gateway_factory(run_id)
                gateway.models = replace(
                    gateway.models,
                    roles={**gateway.models.roles, SYNONYMS_ROLE: cfg},
                )
                suggestions, call = await suggest_synonyms(
                    unit,
                    gateway,
                    entity_id=entity_id,
                    canonical_form=canonical_form,
                    entity_type=entity_type,
                    aliases=aliases,
                    target_form=target_form,
                    strategie=strategie,
                    decision_version=decision_version,
                    context=context,
                    prompts_dir=prompts_dir,
                    prompt_version=prompt_version,
                    bible_version=bible_version,
                    model_spec=cfg.spec,
                )
                # Write boundary: each model commits its call before
                # the next one shares the lock (SQLite) - the provenance
                # of a successful model is never lost by the failure of another.
                await unit.commit()
                return SynonymProposal(
                    model_id=target.model_id,
                    model_name=target.model_name,
                    backend_id=target.backend_id,
                    backend_name=target.backend_name,
                    candidates=list(suggestions.candidates),
                    cost_usd=call.cost_usd,
                    latency_ms=call.latency_ms,
                    cached=cached,
                    llm_call_id=call.id,
                )
            except JobCanceled:
                raise
            except Exception as exc:  # noqa: BLE001 - isolation per model
                # The gateway has already logged and committed its `error` line
                # (invariant 9): the failure is reported, never swallowed. We recover
                # its provenance (id, cost, latency) even on failure.
                failed = (
                    None
                    if key is None
                    else await _latest_call(unit, key, after_id=before_id)
                )
                return SynonymProposal(
                    model_id=target.model_id,
                    model_name=target.model_name,
                    backend_id=target.backend_id,
                    backend_name=target.backend_name,
                    candidates=[],
                    cost_usd=failed.cost_usd if failed is not None else 0.0,
                    latency_ms=failed.latency_ms if failed is not None else 0,
                    cached=False,
                    error=f"{type(exc).__name__}: {exc}",
                    llm_call_id=failed.id if failed is not None else None,
                )

    return await fan_out(list(targets), _one, limit=unit_limit(session_factory, concurrency))
