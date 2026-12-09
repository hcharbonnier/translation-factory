"""LLM gateway: wrapper around the LiteLLM SDK (`acompletion` / `responses`).

The transport is the **LiteLLM SDK** (D-M5): retries, timeouts, error
mapping, usage and cost (`model_cost`) are delegated to the SDK; this wrapper
only keeps what the SDK ignores (D-M5, section 5.2): role config, `spec` /
idempotency keys, `llm_calls` enrichment, budget cap, `output_mode`
envelope, artifacts, concurrency limiter.

Invariants:
- every call is journaled in `llm_calls` (role, model, backend, prompt
  version, tokens, latency, cost, idempotency_key, archived payload);
- idempotency keys are computed on IDs and versions, never on raw
  text (invariant 1);
- an **unusable output** (truncation, response without JSON, non-conforming
  schema) is a deterministic failure: it is not replayed identically,
  it is raised typed (`LlmResponseError`, `LlmTruncatedError`) so that
  the caller **repairs** it with a different call - `complete_resilient`
  chains the fallback plans, each with its own idempotency key
  (invariant 6);
- failures keep their evidence: real usage and raw output are archived with
  the `error` row (invariant 9);
- **a single retry layer, application-level** (D-M25 revised, 05/12/2026): the
  SDK is emitted with `num_retries=0`; the gateway replays transient
  failures, each attempt passing through the rate gate. An exhausted failure
  is raised as `LlmTransportError` (never `LlmResponseError`); never
  a model switch (appendix 1a, D-M17).

The session is passed per call: the gateway is stateless and can serve
several concurrent sessions (parallel pre-pass, one session per chapter).
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import random
import time
import warnings
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC
from email.utils import parsedate_to_datetime
from typing import Any, Literal, TypeVar, cast
from urllib.parse import urlsplit

import litellm
from pydantic import BaseModel, ValidationError
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from factory.db.orm import LlmCall
from factory.llm import inflight
from factory.llm.adapter import (
    NoJsonError,
    extract_json,
    message_candidates,
    message_content,
    select_json_content,
)
from factory.llm.affinity import Limiter, ModelAffinityGate
from factory.llm.artifacts import ArtifactStore
from factory.llm.budget import Budget, BudgetExceeded
from factory.llm.rate_limit import Clock, RateLimitRegistry, Sleep
from factory.llm.roles import ModelsConfig, RoleConfig
from factory.llm.structured import build_json_schema_response, build_tool

T = TypeVar("T", bound=BaseModel)


def litellm_version() -> str:
    """SDK version pinned in the run manifest (section 5.5, guardrail 3)."""
    import importlib.metadata as _md

    try:
        return _md.version("litellm")
    except Exception:  # noqa: BLE001 - unknown version = "n/a" manifest
        return "n/a"


def sdk_model_card(model_name: str) -> dict[str, Any] | None:
    """SDK card for a model (`model_cost`): context, costs, tiers - or `None`.

    Off the map (local, recent model...): `None`, and the cost is counted at **0 $**
    (D-M22). `reasoning_effort_levels` takes the effort tiers the SDK
    knows for the model (list of strings, D-M16) - source of the choices
    offered on screen and of the validated domain. It is the only read of the
    registry - `litellm` is imported only by this module (guardrail section 5.5-1).
    """
    entry = litellm.model_cost.get(model_name)
    if not isinstance(entry, dict):
        return None
    levels = entry.get("reasoning_effort_levels")
    return {
        "context_window": entry.get("max_input_tokens") or entry.get("max_tokens"),
        "max_output_tokens": entry.get("max_output_tokens"),
        "input_cost_per_mtok": entry.get("input_cost_per_token"),
        "output_cost_per_mtok": entry.get("output_cost_per_token"),
        "litellm_provider": entry.get("litellm_provider"),
        "reasoning_effort_levels": (
            [str(item) for item in levels] if isinstance(levels, list) and levels else None
        ),
        "default_reasoning_effort": entry.get("default_reasoning_effort"),
        "supports_response_schema": entry.get("supports_response_schema"),
        "supports_native_structured_output": entry.get("supports_native_structured_output"),
    }


class LlmError(RuntimeError):
    """Definitive failure of an LLM call (all models failed)."""


class LlmTransportError(LlmError):
    """Transient failure exhausted after all application attempts.

    Deliberately **outside** the `LlmResponseError` family: a transport
    failure (408/409/425/429/5xx, connection, timeout) is not an unusable
    output. `complete_resilient` must therefore not treat it as a schema
    rejection and launch a repair replay: the failure is raised as
    is. The message keeps the `SDK : ...` format and carries the number of
    attempts for diagnosis.
    """


class LlmResponseError(LlmError):
    """Empty, truncated or non-schema-conforming response (bounded attempt)."""


class LlmTruncatedError(LlmResponseError):
    """**Truncated** structured output: the `max_tokens` cap was reached.

    The response is incomplete: "saving" it (extraction of the first balanced
    JSON object) would produce a false verdict, silently accepted - it is therefore
    refused (invariant 4: structured output must be reliable).

    The failure is **deterministic**: with identical request and temperature, the backend
    returns the same truncated output. Replaying the request identically is therefore
    wasted time (measured: 90 s per attempt on the `analyst` role, pre-pass
    w009, 21/10); the remedy is to **change the request** (cut the reasoning
    trace, tighten the demand) - the caller's responsibility, which carries
    the fallback idempotency key (`complete_resilient`).

    The error carries the usage, the latency and the raw output of the attempt: without
    them, the failure remains unexplained (0 token journaled) - invariant 9 (full
    provenance).
    """

    def __init__(
        self,
        message: str,
        *,
        usage: Usage | None = None,
        raw: str | None = None,
        latency_ms: int = 0,
    ) -> None:
        super().__init__(message)
        self.usage = usage
        self.raw = raw
        self.latency_ms = latency_ms


class LlmSchemaError(LlmResponseError):
    """**Degraded** structured output: JSON absent or non-schema-conforming.

    Length symptom on long nested lists (D-J15/D-J16:
    `issues` stringified, truncated/malformed lists on batches of 25 with
    flash models) - a shorter batch often returns a usable output.
    Unlike infrastructure failures normalized to `LlmResponseError`
    (auth/credits, `SDK : ...`, empty response) or structural refusals
    (`JsonSchemaUnsupported`, `ReasoningMandatory`), it is therefore **eligible
    for batch division** on the judge side (`judge_window`); a singleton that
    reproduces it raises as is (real model failure, never masked).
    """


class JsonSchemaUnsupported(LlmResponseError):
    """The backend refuses the `response_format: json_schema` field.

    **Delivery** degradation, not contract: the gateway then falls back to the
    function calling transport (`tools` + `tool_choice`) for the rest of the run.
    A backend that does not know `response_format` is not a broken backend -
    but a model that cannot emit a *tool call* is (it writes the call
    in text, loops without stopping and saturates the context).
    """


class ReasoningMandatory(LlmResponseError):
    """The backend **requires** reasoning and refuses to have it cut.

    Some endpoints impose it (measured on OpenRouter: `minimax/minimax-m3.1-flash`,
    `z-ai/glm-5.3` -> 400 "Reasoning is mandatory for this endpoint and cannot be
    disabled"). A role configured in `thinking: false` (the "without trace" fallback of
    the `analyst`, the `judge`...) therefore cannot be served on these models.

    The refusal is **structural**: replaying the request identically would fail the
    same way. The gateway then relaxes the lever - it returns the request **with**
    reasoning, rather than failing the call - and reports it
    (invariant 9: the journaled row carries the trace of the degradation).
    """


@dataclass(frozen=True)
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0
    cached_tokens: int = 0
    reasoning_tokens: int = 0


@dataclass(frozen=True)
class CallContext:
    """Optional and immutable provenance of an LLM call (invariant 9).

    Carries the work unit (`job_id`, `chapter_id`, `window_id`) and, for a
    judge pass, `pass_index`, `judge_passes`, `batch_index` as well as the
    reason for the reinforced mode (`hard_window_reason`). All fields are
    nullable: a call outside the pipeline leaves the provenance absent rather than
    inventing a value. No raw text, no secret.

    The context is frozen; the judge derives a per-pass context with
    `dataclasses.replace` instead of mutating shared state.
    """

    job_id: int | None = None
    chapter_id: str | None = None
    window_id: str | None = None
    pass_index: int | None = None
    judge_passes: int | None = None
    batch_index: int | None = None
    hard_window_reason: str | None = None

    def as_fields(self) -> dict[str, Any]:
        """Corresponding `llm_calls` column fields (always complete)."""
        return {
            "job_id": self.job_id,
            "chapter_id": self.chapter_id,
            "window_id": self.window_id,
            "pass_index": self.pass_index,
            "judge_passes": self.judge_passes,
            "batch_index": self.batch_index,
            "hard_window_reason": self.hard_window_reason,
        }


def _debug_serialize(value: Any) -> str:
    """Compact and stable JSON serialization used for UTF-8 sizes.

    The stored sizes are the byte lengths of **this** serialization,
    for the requests (JSON object) as for the responses (already stored text).
    """
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str)


def _debug_bytes(text: str) -> int:
    return len(text.encode("utf-8"))


@dataclass
class DebugCapture:
    """Opt-in capture of an LLM call (`llm_debug_payloads`).

    Mutable and specific to a call: the body actually sent may change
    during a transport fallback (`json_schema` -> `tool_calls`, mandatory
    reasoning), the last emitted request is the one kept.
    No secret: the body carries neither API key nor authentication header.
    """

    request_payload: dict[str, Any] | None = None
    request_bytes: int | None = None
    response_payload: str | None = None
    response_bytes: int | None = None
    thinking: dict[str, Any] | None = None

    def record_request(self, body: dict[str, Any]) -> None:
        self.request_payload = body
        self.request_bytes = _debug_bytes(_debug_serialize(body))
        self.thinking = {
            key: body[key] for key in ("thinking", "reasoning_effort") if key in body
        }

    def record_response(self, text: str) -> None:
        self.response_payload = text
        self.response_bytes = _debug_bytes(text)


def debug_fields(capture: DebugCapture | None) -> dict[str, Any]:
    """Debug fields to pass to `log_llm_call` (empty if disabled)."""
    if capture is None:
        return {}
    return {
        "request_payload": capture.request_payload,
        "response_payload": capture.response_payload,
        "request_bytes": capture.request_bytes,
        "response_bytes": capture.response_bytes,
        "thinking": capture.thinking,
    }


# Injectable transport: (model, SDK params) -> (content, usage, latency, cost).
# Allows stubbing the gateway in tests without network; the real path
# goes through `litellm.acompletion` / `litellm.aresponses` (D-M5). The stub cost
# is provided as is (the real path computes the cost as below);
# `None` means "unknown cost" - never a silent 0.
Transport = Callable[[str, dict[str, Any]], Awaitable[tuple[str, Usage, int, float | None]]]

# Tool spec cache by (schema, role): the generation of the strict schema is
# pure and depends only on the pydantic model; it is expensive, not to be redone
# on each call.
_TOOL_CACHE: dict[tuple[type[BaseModel], str], dict[str, Any]] = {}

# `response_format` (json_schema) cache by (schema, role) - same key, same
# reasoning: the generation of the strict schema is pure.
_JSON_SCHEMA_CACHE: dict[tuple[type[BaseModel], str], dict[str, Any]] = {}


def tool_for(schema: type[BaseModel], role: str) -> dict[str, Any]:
    key = (schema, role)
    tool = _TOOL_CACHE.get(key)
    if tool is None:
        tool = build_tool(schema, role)
        _TOOL_CACHE[key] = tool
    return tool


def json_schema_for(schema: type[BaseModel], role: str) -> dict[str, Any]:
    """`response_format` (json_schema) field of a role - same strict schema as the tool."""
    key = (schema, role)
    response = _JSON_SCHEMA_CACHE.get(key)
    if response is None:
        response = build_json_schema_response(schema, role)
        _JSON_SCHEMA_CACHE[key] = response
    return response


def idempotency_key(*parts: str) -> str:
    """Stable idempotency key computed on IDs and versions (never raw text)."""
    return hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()


def prompt_fingerprint(*texts: str) -> str:
    """**Content** fingerprint of an effective prompt - digest, never the raw text.

    Enters the idempotency keys of the file-prompt stages: a file in
    `prompts/{version}/` can be edited in place under the same version
    label, and a response from the old prompt must not be replayed
    (invariant 6). Pattern of the `chapter_rule_idempotency_key` digest and of
    `_seeds_digest` (judge seeds): the "no silent edit" convention
    of a delivered version becomes mechanically verifiable again.
    """
    payload = json.dumps(list(texts), ensure_ascii=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


#: Maximum length of the rejection detail reported in a fallback: enough to quote
#: the faulty field and the refused value, never the entire response.
_REJECTION_DETAIL_CHARS = 600


#: Rejection mention template: constant versioned by its fingerprint, which
#: enters the fallback idempotency key (any edit replays the stage).
_REJECTION_TEMPLATE = (
    "\n\nTa réponse précédente a été rejetée à la validation : {detail}\n"
    "Corrige ce point précisément : la nouvelle réponse doit être conforme au schéma, "
    "chaque champ d'énumération prenant la valeur littérale exacte du schéma."
)


def _rejection_note(exc: LlmResponseError) -> tuple[str, str]:
    """Mention of the real rejection and fingerprint (template + detail) for the fallback key."""
    detail = str(exc).strip()[:_REJECTION_DETAIL_CHARS]
    note = _REJECTION_TEMPLATE.format(detail=detail)
    return note, prompt_fingerprint(_REJECTION_TEMPLATE, detail)


def _append_rejection(
    messages: list[dict[str, str]], note: str
) -> list[dict[str, str]]:
    """Copy the plan's messages adding `note` to the last one - never mutate the plan.

    The `CallPlan` are shared between attempts (the same repair plan
    can be replayed): the enriched message is a copy.
    """
    if not messages:
        return [{"role": "user", "content": note.lstrip()}]
    enriched = [dict(message) for message in messages]
    enriched[-1]["content"] = enriched[-1].get("content", "") + note
    return enriched


def _is_unsupported_json_schema(status: int, text: str) -> bool:
    """Does the backend refuse the `response_format: json_schema` field?

    4xx response **and** body mentioning the field (`response_format`) or the
    response type (`json_schema`). A 5xx is never a field refusal: it signals
    a backend failure - or a context overflow ("context size has been
    exceeded") - not a transport degradation.
    """
    if status not in (400, 404, 405, 415, 422):
        return False
    lowered = text.lower()
    return "response_format" in lowered or "json_schema" in lowered


def _is_mandatory_reasoning(status: int, text: str) -> bool:
    """Does the backend refuse to **cut** the requested reasoning?

    Some endpoints require it (measured on OpenRouter: `minimax/minimax-m3.1-flash`,
    `z-ai/glm-5.3` -> 400 "Reasoning is mandatory for this endpoint and cannot be
    disabled"). A role in `thinking: false` (the "without trace" fallback of
    the `analyst`, the `judge`...) therefore cannot be served on these models: the
    refusal is **structural**, not transient - replaying the same request would fail
    identically.

    The signal is the backend's explicit refusal ("reasoning is mandatory",
    "cannot be disabled"), not the HTTP code alone: a 400 is also the refusal
    of a JSON schema or of an unknown field.
    """
    if status not in (400, 409, 422):
        return False
    lowered = text.lower()
    return "reasoning is mandatory" in lowered or "cannot be disabled" in lowered


#: Transient HTTP statuses that deserve a new application attempt.
_RETRYABLE_STATUSES = frozenset({408, 409, 425, 429, 500, 502, 503, 504, 529})

#: Transport message hints: a connection or timeout failure is
#: transient even without an HTTP code.
_CONNECTION_TOKENS = ("connection", "timeout", "timed out")


def _exception_status(exc: BaseException) -> int | None:
    """HTTP code carried by an SDK exception, or `None`."""
    status = getattr(exc, "status_code", None)
    if isinstance(status, bool):
        return None
    if isinstance(status, int):
        return status
    response = getattr(exc, "response", None)
    status = getattr(response, "status_code", None)
    if isinstance(status, bool):
        return None
    return status if isinstance(status, int) else None


def _is_connection_or_timeout(exc: BaseException) -> bool:
    """Does the exception designate a connection failure or a timeout?"""
    name = type(exc).__name__.lower()
    text = str(exc).lower()
    return any(token in name or token in text for token in _CONNECTION_TOKENS)


def _is_retryable_transport_error(exc: BaseException) -> bool:
    """Only transient failures are replayed (D-M25 revised).

    Are **never** replayed: unusable outputs and structural refusals
    (`LlmResponseError` and its subclasses), authentication errors,
    a budget overrun and a cancellation.
    """
    if isinstance(exc, (LlmResponseError, BudgetExceeded, asyncio.CancelledError)):
        return False
    if _is_auth_failure(exc):
        return False
    status = _exception_status(exc)
    if status is not None:
        # An HTTP code decides: only the listed transient statuses are
        # replayed. A 400/401/403/404/422 is never replayed, even if its
        # message accidentally contains "timeout" or "connection".
        return status in _RETRYABLE_STATUSES
    return _is_connection_or_timeout(exc)


def _exception_headers(exc: BaseException) -> Mapping[str, Any] | None:
    """HTTP headers carried by an SDK exception (common shapes), or `None`."""
    response = getattr(exc, "response", None)
    candidates = (
        getattr(response, "headers", None),
        getattr(exc, "headers", None),
        getattr(exc, "litellm_response_headers", None),
    )
    for headers in candidates:
        if headers is not None and hasattr(headers, "items"):
            return cast(Mapping[str, Any], headers)
    return None


def _retry_after_seconds(exc: BaseException, *, now: float) -> float | None:
    """`Retry-After` (seconds or HTTP date) of an exception, or `None`.

    The HTTP date is converted relative to `now` (injectable epoch clock).
    A negative or unreadable value is ignored.
    """
    headers = _exception_headers(exc)
    if headers is None:
        return None
    raw: Any = None
    for key, value in headers.items():
        if str(key).strip().lower() == "retry-after":
            raw = value
            break
    if raw is None:
        return None
    text = str(raw).strip()
    if not text:
        return None
    try:
        return max(0.0, float(text))
    except ValueError:
        pass
    try:
        when = parsedate_to_datetime(text)
    except (TypeError, ValueError):
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    return max(0.0, when.timestamp() - now)


def _relax_reasoning(body: dict[str, Any]) -> dict[str, Any] | None:
    """Request whose reasoning lever is relaxed (the backend requires it).
    Removes the **kill-switch** `thinking: {"type": "disabled"}`: the backend
    refuses to cut thinking, so the request is served **with** thinking
    (assumed delivery degradation, `ReasoningMandatory`). The requested effort and
    budget are kept: only the "no thinking" veto is lifted.

    `None` if the request did not ask to cut thinking: the backend's refusal
    would then not be attributable to this lever (the case is raised as
    is).
    """
    thinking = body.get("thinking")
    if not isinstance(thinking, dict) or thinking.get("type") != "disabled":
        return None
    relaxed = dict(body)
    relaxed.pop("thinking", None)
    return relaxed


def _schema_present(body: dict[str, Any]) -> bool:
    """Does the body carry a **schema-constrained** output?

    `tools` (function calling) or `response_format: json_schema`: the decoder is
    constrained, the output must be a conforming JSON. The `json_object` mode (text
    path) is not constrained: the JSON there is free.
    """
    if "tools" in body:
        return True
    response_format = body.get("response_format")
    return isinstance(response_format, dict) and response_format.get("type") == "json_schema"


def _response_content(message: dict[str, Any], *, structured: bool) -> str:
    """Usable content of an assistant message (HTTP path).

    Structured output: we keep the first *usable* field (arguments of the
    *tool call*, `content`, `reasoning`) - not the first present. Text output:
    the first non-empty field.
    """
    if structured:
        return select_json_content(message_candidates(message))
    return message_content(message)


def parse_completion(
    data: dict[str, Any], *, structured: bool, latency_ms: int, cost: float | None
) -> tuple[str, Usage, int, float | None]:
    """Normalize a backend response (chat or Responses) -> content, usage, latency, cost.

    Any defect (no choices, unreadable message, empty response) is normalized into
    `LlmResponseError`. A **structured** output truncated (`finish_reason:
    length`) is refused (`LlmTruncatedError`): "saving" it would produce a
    false verdict, silently accepted - deterministic failure, never replayed
    identically. In text output, truncation is legitimate: the text is returned
    as is. Usage counters at `null` degrade to 0 (never an exception).
    """
    choices = data.get("choices")
    if isinstance(choices, list) and choices:
        first = choices[0]
        message = first.get("message") if isinstance(first, dict) else None
        if not isinstance(message, dict):
            raise LlmResponseError(f"réponse sans message : {str(data)[:300]}")
        if structured and first.get("finish_reason") == "length":
            raise LlmTruncatedError(
                "réponse structurée tronquée (plafond max_tokens atteint) : "
                "la sortie n'est pas une instance complète du schéma",
                usage=parse_usage(data.get("usage")),
                raw=_response_content(message, structured=structured),
                latency_ms=latency_ms,
            )
        content = _response_content(message, structured=structured)
    else:
        # Responses API response (`output`: items): first usable text.
        content = _responses_output_text(data, structured=structured)
    if not content or not content.strip():
        raise LlmResponseError(f"réponse vide : {str(data)[:300]}")
    return content, parse_usage(data.get("usage")), latency_ms, cost


def _is_openrouter(conn: BackendConn) -> bool:
    """Is the backend OpenRouter? (kill-switch transport mapping, probe 01/11).

    The test covers the exact **host** (`openrouter.ai` or a subdomain
    `*.openrouter.ai`), not a substring: a deceptive host such as
    `openrouter.ai.evil.example` must never receive the collection policy
    nor the OpenRouter-specific levers.
    """
    host = urlsplit(conn.base_url or "").hostname or ""
    return host == "openrouter.ai" or host.endswith(".openrouter.ai")


def _uses_responses_api(conn: BackendConn) -> bool:
    """Does the backend speak the OpenAI **Responses** protocol (section 0.6)?

    The stored `protocol` is the source of truth; the
    provider/base_url heuristic applies only to historical connections without a
    declared protocol.
    """
    if conn.protocol:
        return conn.protocol == "openai_responses"
    return "responses" in (conn.provider or "") or conn.base_url.endswith("/responses")


def _wire_model(model: str) -> str:
    """SDK-side identifier: force the OpenAI-compatible path (`openai/...`).

    Our backends are OpenAI-compatible gateways (`base_url`, D-M5):
    the registered identifier must leave **as is** to that endpoint. Without a
    prefix, the SDK tries to infer the provider from the name - a model
    it does not know (`xiaomi/mimo-v2.6-flash`) raises "LLM Provider NOT
    provided" **before** calling, and a name with a known prefix
    (`anthropic/claude-...`) would go to the native provider instead of our
    gateway. The SDK removes exactly the `openai/` prefix before sending:
    the identifier stays intact, initial segment included (an id `openai/gpt-4o`
    on a home backend stays `openai/gpt-4o` on the wire).
    """
    return f"openai/{model}"


def _card_has_positive_cost(card: dict[str, Any]) -> bool:
    """Does the SDK card carry a strictly positive cost (input or output)?"""
    for key in ("input_cost_per_mtok", "output_cost_per_mtok"):
        value = card.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0:
            return True
    return False


def unpriced_role_models(models: ModelsConfig) -> tuple[tuple[str, str], ...]:
    """Roles whose model has an unknown or zero cost in the SDK card.

    A model absent from `model_cost` (local, recent) is counted at 0 $ (D-M22):
    the USD cap can then never trip. This read is used for the
    budget guard's single warning, never to stop a run.
    """
    unpriced: list[tuple[str, str]] = []
    for role in sorted(models.roles):
        model = models.roles[role].model
        card = sdk_model_card(model)
        if card is None or not _card_has_positive_cost(card):
            unpriced.append((role, model))
    return tuple(unpriced)


def _is_auth_failure(exc: BaseException) -> bool:
    """Authentication failure: credentials refused or 401 on the endpoint side."""
    name = type(exc).__name__
    text = str(exc)
    return (
        "Authentication" in name
        or "Missing Authentication" in text
        or "invalid api key" in text.lower()
        or "invalid_api_key" in text.lower()
        or "unauthorized" in text.lower()
    )


def _auth_report(target: BackendConn) -> str:
    """Say **exactly** which authentication material was sent.

    Fingerprint only, never the key (D-M11). A custom `Authorization`
    header **replaces** the API key computed by the SDK - reporting it
    avoids looking for the failure on the endpoint side ("Missing Authentication header"
    with a key that is nonetheless configured).
    """
    from factory.llm import secrets as _sec

    if target.api_key:
        sent = f"clé API du backend envoyée (empreinte {_sec.hint(target.api_key)})"
    else:
        sent = "aucune clé API configurée sur le backend"
    auth_headers = sorted(
        key for key in (target.extra_headers or {}) if key.strip().lower() == "authorization"
    )
    if auth_headers:
        sent += f" ; en-tête personnalisé « {auth_headers[0]} » envoyé (il remplace la clé API)"
    who = f" « {target.name} »" if target.name else ""
    return f"{sent} — backend{who}, vérifiez la clé et le format attendu sur l'écran Backends"


def _responses_output_text(data: dict[str, Any], *, structured: bool) -> str:
    """Usable content of a Responses API response (`output`: items).

    Same logic as the chat path: first *usable* field. Exact SDK
    surface still to be validated on a real provider (section 14.1): the parsing remains
    conservative (`LlmResponseError` if nothing is usable).
    """
    output = data.get("output")
    if not isinstance(output, list):
        output_text = data.get("output_text")
        return output_text if isinstance(output_text, str) else ""
    parts: list[str] = []
    for item in output:
        if not isinstance(item, dict):
            continue
        item_type = item.get("type")
        if item_type == "message":
            content = item.get("content")
            if isinstance(content, list):
                for piece in content:
                    if isinstance(piece, dict) and isinstance(piece.get("text"), str):
                        parts.append(piece["text"])
        elif isinstance(item.get("text"), str):
            parts.append(item["text"])
        elif item_type in ("function_call", "custom_tool_call") and isinstance(
            item.get("arguments"), str
        ):
            parts.append(item["arguments"])
    if structured:
        return select_json_content(parts)
    return message_content({"content": "\n".join(parts)})


def _request_temperature(
    model: str, temperature: float, thinking: dict[str, Any] | None
) -> float:
    """Actually emittable temperature: constraint of GPT-5+ reasoning models.

    Verified on a real provider (30/10, D-J1): `openai/gpt-6.1-sol` - like the whole
    GPT-5/o-series family mapped by the SDK - accepts `temperature` only at
    **1** while reasoning is active (`UnsupportedParamsError` otherwise);
    explicit `reasoning_effort="none"` or the `thinking: false` kill-switch
    lift the constraint. The native regime of these models is `temperature=1`:
    the variation between passes is what the C2.1 aggregation expects. Outside the
    family, the requested temperature leaves as is. Predicate borrowed from the
    SDK (the mapping router itself): the signature is watched, an
    SDK change breaks visibly here and nowhere else.
    """
    if temperature == 1.0:
        return temperature
    if thinking and thinking.get("thinking") == {"type": "disabled"}:
        return temperature
    if thinking and thinking.get("reasoning_effort") == "none":
        return temperature
    try:
        from litellm.llms.openai.chat.gpt_5_transformation import OpenAIGPT5Config
    except Exception:  # pragma: no cover - SDK signature: the request leaves as is
        return temperature
    try:
        if OpenAIGPT5Config.is_model_gpt_5_model(model=model):
            return 1.0
    except Exception:  # pragma: no cover - same
        pass
    return temperature


def thinking_params(role: RoleConfig) -> dict[str, Any]:
    """**Native** reasoning levers of the SDK, per request (D-M21, appendix 1c).

    No more homegrown dialect (`metadata.enable_thinking`, `reasoning` object):
    the SDK maps the OpenAI levers to each provider - `thinking` (object,
    toggle / token budget) and `reasoning_effort` (tier). The values
    leave **as is** (appendix 3): no vocabulary translation.

    - `thinking: false` -> `{"type": "disabled"}` (operator kill-switch);
    - `reasoning_budget` -> `{"type": "enabled", "budget_tokens": n}` (`budget_tokens`
      profile, D-M16);
    - `reasoning_effort` -> `reasoning_effort=<tier>` (`effort` profile);
    - `thinking: true` alone -> no lever: the provider keeps its default.

    A role without a setting sends no parameter. For a local model that
    expects a specific header or parameter, the admin uses the backend's
    `extra_headers` (D-M21): the model-specific config is
    its responsibility.
    """
    params: dict[str, Any] = {}
    if role.reasoning_budget is not None:
        params["thinking"] = {"type": "enabled", "budget_tokens": role.reasoning_budget}
    elif role.thinking is False:
        params["thinking"] = {"type": "disabled"}
    if role.reasoning_effort is not None:
        params["reasoning_effort"] = role.reasoning_effort
    return params


def _cost_number(value: Any) -> float | None:
    """Usable cost number, or `None` (booleans and unreadable strings excluded)."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value)
        except ValueError:
            return None
    return None


def _usage_cost(usage: Any) -> float | None:
    """Explicit cost carried by a `usage` (SDK object or raw dict).

    OpenRouter exposes the amount actually billed in `usage.cost`; the
    `usage.cost_details` detail serves as a fallback when the direct total is missing.
    """
    if usage is None:
        return None
    if isinstance(usage, dict):
        for key in ("cost", "provider_reported_cost_usd"):
            number = _cost_number(usage.get(key))
            if number is not None:
                return number
        details = usage.get("cost_details")
    else:
        for key in ("cost", "provider_reported_cost_usd"):
            number = _cost_number(getattr(usage, key, None))
            if number is not None:
                return number
        details = getattr(usage, "cost_details", None)
    if isinstance(details, dict):
        for key in ("total", "total_cost", "cost", "upstream_inference_cost"):
            number = _cost_number(details.get(key))
            if number is not None:
                return number
    return None


def _hidden_params_costs(response: Any) -> float | None:
    """Cost stored by the SDK in the response's hidden parameters.

    The OpenRouter transformations write the provider cost into
    `_hidden_params["additional_headers"]["llm_provider-x-litellm-response-cost"]`
    (chat and Responses) - it is the source that `completion_cost` consults before
    its price card.
    """
    for attribute in ("_hidden_params", "hidden_params"):
        hidden = getattr(response, attribute, None)
        if not isinstance(hidden, dict):
            continue
        direct = _cost_number(hidden.get("response_cost"))
        if direct is not None:
            return direct
        headers = hidden.get("additional_headers")
        if isinstance(headers, dict):
            number = _cost_number(headers.get("llm_provider-x-litellm-response-cost"))
            if number is not None:
                return number
    return None


def provider_reported_cost(response: Any) -> float | None:
    """Explicit provider cost (OpenRouter `usage.cost` / hidden parameters), or `None`."""
    number = _usage_cost(getattr(response, "usage", None))
    if number is not None:
        return number
    if isinstance(response, dict):
        number = _usage_cost(response.get("usage"))
        if number is not None:
            return number
    else:
        dump = getattr(response, "model_dump", None)
        if callable(dump):
            try:
                data = dump(mode="json")
            except Exception:  # noqa: BLE001 - unexpected shape: fall through to the hidden parameters
                data = None
            if isinstance(data, dict):
                number = _usage_cost(data.get("usage"))
                if number is not None:
                    return number
    return _hidden_params_costs(response)


def sdk_cost(model: str, response: Any) -> float | None:
    """Cost (USD) of a response, or `None` when it is **unknown**.

    Resolution order:
    1. explicit provider cost (`usage.cost` / `cost_details` / hidden
       parameters) - it is the amount actually billed;
    2. SDK price card (`litellm.completion_cost`) queried with
       the provider's **original** identifier (not the `openai/...` forced on the
       wire), so that the catalogue entry is found;
    3. `None`: unknown cost, never a silent 0 (the USD budget can then
       not count this call, which is reported once per run).

    The cost does not enter any idempotency key (invariant 6).
    """
    explicit = provider_reported_cost(response)
    if explicit is not None:
        return explicit
    try:
        return float(litellm.completion_cost(completion_response=response, model=model))
    except Exception:  # noqa: BLE001 - off the map or absent usage: unknown cost
        return None



def parse_content(content: str | dict[str, Any], schema: type[BaseModel] | None) -> object:
    """Validate the LLM output against `schema` (strict JSON object), or return it as is.

    Shared by the synchronous gateway and the batch client (invariant 9: same
    parsing, same journaling, whatever the call path).
    """
    if schema is None:
        if isinstance(content, dict):
            raise LlmResponseError("payload dict sans schéma")
        return content
    if isinstance(content, dict):
        data = content
    else:
        try:
            data = extract_json(content)
        except NoJsonError as exc:
            raise LlmSchemaError(f"aucun JSON exploitable : {exc}") from exc
    if not isinstance(data, dict):
        raise LlmSchemaError(f"schéma non conforme : objet JSON attendu, obtenu {type(data).__name__}")
    try:
        return schema.model_validate(data)
    except ValidationError as exc:
        raise LlmSchemaError(f"schéma non conforme : {exc}") from exc


def _token_count(value: Any) -> int:
    """Tolerant token counter: `null` / non-numeric / negative -> 0.

    Backends sometimes expose `*_tokens` fields at `null` (partial usage):
    a missing counter must never make the parsing of a valid response fail
    nor leak an exception out of the retry loop.
    """
    if isinstance(value, bool):
        return 0
    try:
        count = int(value)
    except (TypeError, ValueError):
        return 0
    return max(count, 0)


def parse_usage(data: Any) -> Usage:
    """Usage of a backend response: absent or `null` fields degraded to 0.

    Never an exception (non-object `*_tokens_details` are ignored):
    the parsing of the usage must never kill an otherwise valid call.
    """
    if not isinstance(data, dict):
        return Usage()
    prompt_details = data.get("prompt_tokens_details")
    completion_details = data.get("completion_tokens_details")
    if not isinstance(prompt_details, dict):
        prompt_details = {}
    if not isinstance(completion_details, dict):
        completion_details = {}
    return Usage(
        input_tokens=_token_count(data.get("prompt_tokens")),
        output_tokens=_token_count(data.get("completion_tokens")),
        cached_tokens=_token_count(prompt_details.get("cached_tokens")),
        reasoning_tokens=_token_count(completion_details.get("reasoning_tokens")),
    )


async def log_llm_call(
    *,
    session: AsyncSession,
    run_id: str | None,
    role: str,
    model: str,
    prompt_version: str | None,
    usage: Usage,
    cost: float | None,
    idempotency_key: str,
    payload_ref: str | None,
    latency_ms: int,
    status: str,
    bible_version: int | None = None,
    backend_id: str | None = None,
    request_payload: dict[str, Any] | None = None,
    response_payload: str | None = None,
    request_bytes: int | None = None,
    response_bytes: int | None = None,
    thinking: dict[str, Any] | None = None,
    call_context: CallContext | None = None,
) -> LlmCall:
    """Journal an LLM call (invariant 9): shared synchronous / batch.

    `bible_version` (invariant 2/9): effective bible version at the time of
    the call; `None` for calls outside the bible (upstream pre-pass, calibration).
    `backend_id`: which backend served (multi-backend provenance, D-M1).
    `cost=None` (unknown cost) is stored at 0 - the once-per-run warning
    is emitted by the budget guard, never a silent 0.
    `request_payload`/`response_payload`/...: opt-in debug only
    (`llm_debug_payloads`); all `None` when the setting is disabled.
    `call_context`: optional provenance (job, chapter, window, judge
    pass); absent = `NULL` columns, never an invented value.
    """
    provenance = call_context.as_fields() if call_context is not None else {}
    call = LlmCall(
        run_id=run_id,
        role=role,
        model=model,
        backend_id=backend_id,
        prompt_version=prompt_version,
        bible_version=bible_version,
        input_tokens=usage.input_tokens,
        output_tokens=usage.output_tokens,
        cached_tokens=usage.cached_tokens,
        reasoning_tokens=usage.reasoning_tokens,
        latency_ms=latency_ms,
        cost_usd=0.0 if cost is None else cost,
        idempotency_key=idempotency_key,
        payload_ref=payload_ref,
        status=status,
        request_payload=request_payload,
        response_payload=response_payload,
        request_bytes=request_bytes,
        response_bytes=response_bytes,
        thinking=thinking,
        **provenance,
    )
    session.add(call)
    await session.flush()
    return call


async def find_llm_call(session: AsyncSession, idempotency_key: str) -> LlmCall | None:
    """Look up an `llm_calls` row by idempotency key.

    Shared by the synchronous gateway and the batch client: a single definition of the
    resume semantics (any evolution cannot diverge between the two call
    paths). Failed attempts are journaled `status="error"` (invariant 9);
    the `ok` row is preferred: a previous failure is never a cache, it is
    retried; a previous success is resumed even if an error row shares the key.
    """
    result = await session.execute(
        select(LlmCall)
        .where(LlmCall.idempotency_key == idempotency_key)
        .order_by((LlmCall.status == "ok").desc(), LlmCall.id)
        .limit(1)
    )
    return result.scalars().one_or_none()


async def find_llm_call_errors(
    session: AsyncSession, idempotency_key: str, *, max_rows: int = 20
) -> list[LlmCall]:
    """Recent errors with artifact, from most recent to oldest.

    Used by the deterministic resumes: an old failure or a historical artifact
    without type must not mask a truncation journaled later.
    The probe stays bounded even if the key accumulates failures over the resumes.
    """
    result = await session.execute(
        select(LlmCall)
        .where(
            LlmCall.idempotency_key == idempotency_key,
            LlmCall.status == "error",
            LlmCall.payload_ref.is_not(None),
        )
        .order_by(LlmCall.id.desc())
        .limit(max_rows)
    )
    return list(result.scalars().all())


async def role_usage(
    session: AsyncSession, *, run_id: str | Sequence[str], role: str
) -> tuple[int, float]:
    """Distinct calls and cost (USD) of a role in one or several runs - `llm_calls` read.

    Ablation counter (second chance, design decision `docs/rapport.md`
    section 6): the number of calls is counted on the **distinct** idempotency keys
    (one attempt = one key, retries and the availability fallback share
    the key), the cost sums all the role's rows - invariant 9: each call
    is journaled with its role and its cost.

    `run_id` accepts a sequence of runs: the same work journals its
    second-chance calls under `translate-{work_id}` (arc pass) **and**
    `seam-{work_id}` (M4 seam) - the three ablation counters must
    cover the same population.
    """
    run_clause = (
        LlmCall.run_id == run_id if isinstance(run_id, str) else LlmCall.run_id.in_(run_id)
    )
    row = (
        await session.execute(
            select(
                func.count(func.distinct(LlmCall.idempotency_key)),
                func.coalesce(func.sum(LlmCall.cost_usd), 0.0),
            ).where(run_clause, LlmCall.role == role)
        )
    ).one()
    return int(row[0]), float(row[1])


class AttemptJournal:
    """Journaling of the attempts of a call (section 5.2, invariant 9).

    Retries are **application-level** (D-M25 revised): each failed attempt
    is journaled by the failure callback wired below - the
    `error` row carries the usage and the raw output when the call produced them.
    The `factory_attempt` token carried by the SDK `metadata` links
    the callback to its call; the `session` (objects never serialized by the
    SDK) lives in the registry, not in the metadata.

    Stub path (tests, injected `transport`): no callback fires -
    the client then journals the outcome itself (`log_failure`).
    """

    registry: dict[str, AttemptJournal] = {}

    def __init__(
        self,
        *,
        session: AsyncSession,
        run_id: str | None,
        role: str,
        model: str,
        prompt_version: str | None,
        idempotency_key: str,
        bible_version: int | None,
        backend_id: str | None,
        call_context: CallContext | None = None,
    ) -> None:
        self.id = hashlib.sha256(idempotency_key.encode("utf-8")).hexdigest()[:16]
        self._session = session
        fields: dict[str, Any] = {
            "run_id": run_id,
            "role": role,
            "model": model,
            "prompt_version": prompt_version,
            "idempotency_key": idempotency_key,
            "bible_version": bible_version,
            "backend_id": backend_id,
        }
        if call_context is not None:
            fields.update(call_context.as_fields())
        self._fields = fields
        self.logged_attempts = 0
        # Debug capture shared with `_complete`: an SDK failure journaled
        # by the callback remains an `error` row (invariant 9), it must therefore
        # carry the request and the error text like the outcome row.
        self.capture: DebugCapture | None = None
        self._last_call: LlmCall | None = None
        AttemptJournal.registry[self.id] = self

    def log_attempt(self, exc: Exception) -> None:
        """A failed SDK attempt (callback) -> an `error` row (not flushed)."""
        usage = getattr(exc, "usage", None) or Usage()
        if self.capture is not None:
            # The text of the most recent attempt is the most useful; the
            # request was already recorded by `_send_request`.
            self.capture.record_response(str(exc))
        call = LlmCall(
            input_tokens=usage.input_tokens,
            output_tokens=usage.output_tokens,
            cached_tokens=usage.cached_tokens,
            reasoning_tokens=usage.reasoning_tokens,
            latency_ms=int(getattr(exc, "latency_ms", 0) or 0),
            cost_usd=0.0,
            payload_ref=None,
            status="error",
            **debug_fields(self.capture),
            **self._fields,
        )
        self._session.add(call)
        self._last_call = call
        self.logged_attempts += 1

    def log_failure(
        self,
        exc: Exception,
        *,
        usage: Usage,
        latency_ms: int,
        payload_ref: str | None,
        request_payload: dict[str, Any] | None = None,
        response_payload: str | None = None,
        request_bytes: int | None = None,
        response_bytes: int | None = None,
        thinking: dict[str, Any] | None = None,
    ) -> LlmCall | None:
        """Failure outcome: journaled here **only** without a callback (stub)."""
        if self.logged_attempts:
            # The row was already created by the SDK callback; the final outcome
            # (full error text) enriches it rather than duplicating it.
            if self._last_call is not None and self.capture is not None:
                self._last_call.request_payload = self.capture.request_payload
                self._last_call.response_payload = self.capture.response_payload
                self._last_call.request_bytes = self.capture.request_bytes
                self._last_call.response_bytes = self.capture.response_bytes
                self._last_call.thinking = self.capture.thinking
            return self._last_call
        call = LlmCall(
            input_tokens=usage.input_tokens,
            output_tokens=usage.output_tokens,
            cached_tokens=usage.cached_tokens,
            reasoning_tokens=usage.reasoning_tokens,
            latency_ms=latency_ms,
            cost_usd=0.0,
            payload_ref=payload_ref,
            status="error",
            request_payload=request_payload,
            response_payload=response_payload,
            request_bytes=request_bytes,
            response_bytes=response_bytes,
            thinking=thinking,
            **self._fields,
        )
        self._session.add(call)
        self.logged_attempts += 1
        return call

    def close(self) -> None:
        AttemptJournal.registry.pop(self.id, None)


def _sdk_failure_callback(*args: Any, **kwargs: Any) -> None:
    """LiteLLM callback: each failed attempt -> `error` row (section 5.2)."""
    payload = args[0] if args else kwargs
    if not isinstance(payload, dict):
        return
    litellm_params = payload.get("litellm_params")
    metadata = (
        litellm_params.get("metadata")
        if isinstance(litellm_params, dict)
        else payload.get("metadata")
    )
    if not isinstance(metadata, dict):
        return
    journal = AttemptJournal.registry.get(str(metadata.get("factory_attempt", "")))
    if journal is None:
        return
    exc = payload.get("exception")
    journal.log_attempt(exc if isinstance(exc, Exception) else LlmError(str(exc)))


if _sdk_failure_callback not in litellm.failure_callback:
    litellm.failure_callback.append(_sdk_failure_callback)


@dataclass(frozen=True)
class BackendConn:
    """Connection of an LLM backend (multi-backend, D-M5) - **never** journaled."""

    provider: str = "openai_compatible"
    base_url: str = ""
    api_key: str = ""
    extra_headers: dict[str, str] | None = None
    timeout_s: float = 600.0
    # Stored protocol (`llm_backends.protocol`, `openai_chat`/`openai_responses`):
    # source of truth for chat-vs-Responses routing. Empty = call without an attached
    # backend (tests, direct paths): the provider/base_url heuristic
    # then applies.
    protocol: str = ""
    # Backend name (error diagnostics only, never the key).
    name: str = ""
    # Rate limiter bucket: the backend's stable id, or `default:<url>`
    # for the default connection. Two distinct backends never share
    # a bucket, even if they serve the same model.
    bucket_key: str = ""
    # Rate of this backend (calls/s): `None` = inherits the gateway default,
    # 0 = unlimited, > 0 = strict minimum interval between two emissions.
    rate_limit_per_second: float | None = None


class LlmGateway:
    def __init__(
        self,
        *,
        models: ModelsConfig,
        artifacts: ArtifactStore,
        budget: Budget,
        base_url: str,
        api_key: str = "",
        run_id: str | None = None,
        transport: Transport | None = None,
        json_mode: bool = True,
        limiter: Limiter | None = None,
        rate_limiters: RateLimitRegistry | None = None,
        rate_limit_per_second: float = 0.0,
        timeout: float = 600.0,
        max_attempts: int = 3,
        retry_base_delay_s: float = 1.0,
        retry_max_delay_s: float = 30.0,
        sleep: Sleep | None = None,
        clock: Clock | None = None,
        extra_headers: dict[str, str] | None = None,
        data_collection: Literal["deny", "allow"] | None = None,
        zdr: bool = True,
        debug_payloads: bool = False,
    ) -> None:
        self.models = models
        self.artifacts = artifacts
        self.budget = budget
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.run_id = run_id
        self._transport = transport
        # Opt-in debug of the log (`llm_debug_payloads`): read at the construction
        # of the gateway, hence at the next job/activity without restart.
        self.debug_payloads = debug_payloads
        # OpenRouter policy per request (operator decision of 02/12/2026):
        # `deny` goes into `provider.data_collection`, `zdr=True` into
        # `provider.zdr`, only on an OpenRouter backend (`_send_request`).
        self._data_collection = data_collection
        self._zdr = zdr
        # Default connection: a role without `backend_id` uses it; the roles
        # of the database carry their own connection (D-M5: each call its
        # provider, its `api_base`, its key).
        self._default_conn = BackendConn(
            base_url=self.base_url,
            api_key=api_key,
            extra_headers=extra_headers,
            timeout_s=timeout,
            bucket_key=f"default:{self.base_url}",
        )
        # Per-backend cache: like the timeout, the rate override is frozen
        # for the duration of the gateway. An admin change applies to the
        # next gateway (activity/job), never to an already in-flight call.
        self._conn_cache: dict[str, BackendConn] = {}
        # `response_format: json_object` is a standard OpenAI mode, but some
        # reasoning models (dev/test backend) respond to it by placing the JSON
        # in the `reasoning` field and leaving `content` empty. `json_mode=False`
        # disables this mode: the JSON output is then constrained by the prompt alone.
        self.json_mode = json_mode
        # Cap of concurrent requests to the backend (shared limiter, see
        # `build_gateway`): excess calls wait in a queue before
        # being sent. `None` = unlimited. The journaled latency measures the request
        # alone - the queue wait is excluded (timer in `_send_request`).
        # `ModelAffinityGate`: same cap, but requests of the same model are
        # served first (O2 - fewer model switches on the local backend),
        # with a fairness bound (the other model never waits more than `batch`
        # requests): no head-of-line blocking.
        self._limiter = limiter
        # Emission rate (calls/s), **process-local** gate: the registry
        # is shared by all gateways when it is injected (Temporal worker,
        # job manager). `None` = registry specific to this
        # gateway; direct construction (tests) remains unlimited by
        # default (`rate_limit_per_second=0`). Each application attempt
        # passes through this gate (D-M25 revised): the SDK no longer replays.
        self._rate_limiters = rate_limiters if rate_limiters is not None else RateLimitRegistry()
        self._rate_limit_per_second = rate_limit_per_second
        # Application retries (D-M25 revised): the SDK is emitted with
        # `num_retries=0`; this gateway carries the single retry layer,
        # with bounded exponential backoff, bounded jitter and `Retry-After` honored.
        self._default_max_attempts = max(1, int(max_attempts))
        self._retry_base_delay_s = max(0.0, float(retry_base_delay_s))
        self._retry_max_delay_s = max(0.0, float(retry_max_delay_s))
        # Injectable sleep and clock (deterministic tests): the clock is
        # an epoch clock, used to convert a `Retry-After` date.
        self._sleep: Sleep = sleep if sleep is not None else asyncio.sleep
        self._clock: Clock = clock if clock is not None else time.time
        # Transport timeout (seconds): bound of the calls to the backend. Unlike
        # the semantic settings (model, reasoning), its modification
        # invalidates no idempotency key (invariant 6).
        self.timeout = timeout
        # Structured output transport: `json_schema` by default, `tool_call` after
        # a backend refusal (delivery degradation remembered for the run).
        self._json_schema_supported: bool | None = None
        # The automatic fallback (`auto` -> `tool_call`) is armed by `_complete` before
        # each call: it only concerns roles in `auto` mode.
        self._auto_tool_fallback = False
        # Models whose backend **requires** reasoning ("Reasoning is
        # mandatory"): the kill-switch is no longer sent there, the request is served
        # with reasoning (assumed delivery degradation). Remembered per
        # model so as not to re-test on each call.
        self._reasoning_mandatory: set[str] = set()

    @property
    def limiter(self) -> Limiter | None:
        """Bound of concurrent requests to the backend (None = unlimited)."""
        return self._limiter

    @property
    def rate_limiters(self) -> RateLimitRegistry:
        """Process-local rate registry (shared if injected)."""
        return self._rate_limiters

    @property
    def rate_limit_per_second(self) -> float:
        """Global rate of the gateway (calls/s; 0 = unlimited)."""
        return self._rate_limit_per_second

    async def __aenter__(self) -> LlmGateway:
        return self

    async def __aexit__(self, *exc: object) -> None:
        return None

    async def connection_for(
        self, session: AsyncSession, role_cfg: RoleConfig
    ) -> BackendConn:
        """Role connection: the database backend (`backend_id`) or the default.

        Each call carries its provider, its `api_base` and its key (D-M5); the
        key is decrypted on the fly (`llm.secrets`) and **never** journaled
        (D-M11) - neither in `llm_calls` nor in the artifacts. An unreadable
        key (missing or rotated master key) propagates `SecretError`:
        never a silently unauthenticated request nor a sealed header
        lost in flight.
        """
        backend_id = role_cfg.backend_id
        if not backend_id:
            return self._default_conn
        cached = self._conn_cache.get(backend_id)
        if cached is not None:
            return cached
        from factory.db.orm import LlmBackend
        from factory.llm import secrets as _sec

        row = await session.get(LlmBackend, backend_id)
        if row is None:
            return self._default_conn
        try:
            api_key = (
                _sec.decrypt(row.api_key_enc, key_cipher_id=row.key_cipher_id)
                if row.api_key_enc
                else ""
            )
            extra_headers: dict[str, str] | None = None
            if row.extra_headers:
                # Sealed headers (D-M3): decrypted on the fly, never journaled.
                extra_headers = _sec.open_headers(row.extra_headers) or None
        except _sec.SecretError as exc:
            raise _sec.SecretError(f"backend `{row.name}` : {exc}") from exc
        conn = BackendConn(
            provider=row.provider,
            protocol=row.protocol or "",
            base_url=row.base_url.rstrip("/"),
            api_key=api_key,
            extra_headers=extra_headers,
            timeout_s=row.timeout_s,
            name=row.name,
            bucket_key=backend_id,
            rate_limit_per_second=row.rate_limit_per_second,
        )
        self._conn_cache[backend_id] = conn
        return conn

    async def complete(
        self,
        *,
        session: AsyncSession,
        role: str,
        messages: list[dict[str, str]],
        schema: type[T],
        idempotency_key: str,
        prompt_version: str | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
        max_attempts: int | None = None,
        reasoning_effort: str | None = None,
        thinking: bool | None = None,
        bible_version: int | None = None,
        call_context: CallContext | None = None,
    ) -> tuple[T, LlmCall]:
        """Structured LLM call, journaled and idempotent.

        `temperature=None` (default) applies the role temperature (F-9, T11):
        value set in the database, otherwise role default (`translator` 0.2), otherwise
        0.0. An explicit value remains a call override (evaluation
        tools), which it is up to the caller to reflect in its key.
        `call_context` carries the optional provenance of the call (job,
        chapter, window, judge pass) - never raw text.
        """
        parsed, call = await self._complete(
            session=session,
            role=role,
            messages=messages,
            schema=schema,
            idempotency_key=idempotency_key,
            prompt_version=prompt_version,
            temperature=temperature,
            max_tokens=max_tokens,
            max_attempts=max_attempts if max_attempts is not None else self._default_max_attempts,
            reasoning_effort=reasoning_effort,
            thinking=thinking,
            bible_version=bible_version,
            call_context=call_context,
        )
        assert isinstance(parsed, BaseModel)
        return cast(T, parsed), call

    async def complete_text(
        self,
        *,
        session: AsyncSession,
        role: str,
        messages: list[dict[str, str]],
        idempotency_key: str,
        prompt_version: str | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
        max_attempts: int | None = None,
        reasoning_effort: str | None = None,
        thinking: bool | None = None,
        bible_version: int | None = None,
        call_context: CallContext | None = None,
    ) -> tuple[str, LlmCall]:
        parsed, call = await self._complete(
            session=session,
            role=role,
            messages=messages,
            schema=None,
            idempotency_key=idempotency_key,
            prompt_version=prompt_version,
            temperature=temperature,
            max_tokens=max_tokens,
            max_attempts=max_attempts if max_attempts is not None else self._default_max_attempts,
            reasoning_effort=reasoning_effort,
            thinking=thinking,
            bible_version=bible_version,
            call_context=call_context,
        )
        assert isinstance(parsed, str)
        return parsed, call

    async def complete_resilient(
        self,
        *,
        session: AsyncSession,
        plan: CallPlan,
        schema: type[T],
        prompt_version: str | None = None,
        replays: Sequence[CallPlan] = (),
        temperature: float | None = None,
        bible_version: int | None = None,
        call_context: CallContext | None = None,
    ) -> tuple[T, LlmCall]:
        """LLM call with **named** fallback on unusable output.

        A truncation or a response without usable JSON is a **deterministic**
        failure: replaying it identically is wasted time (the
        backend returns the same output). Each fallback is therefore a
        **different** call, with **its own idempotency key**: the result is
        attached to how it was obtained (invariant 6).

        Each fallback also carries the **mention of the real rejection** (error
        message of the previous attempt, bounded): a generic correction
        ("malformed JSON") does not describe a schema rejection and the model
        then reproduces its response; the rejection detail (faulty field, refused
        value) is what makes the repair targeted. The fallback key
        incorporates the fingerprint of the template and of the rejection detail (digest, never
        the raw text).

        The other failures (transport) are already handled by the gateway:
        they are raised as is.
        """
        last: LlmResponseError | None = None
        for candidate in (plan, *replays):
            messages = candidate.messages
            key = candidate.key
            if last is not None:
                note, note_fp = _rejection_note(last)
                messages = _append_rejection(candidate.messages, note)
                # The message differs from the plan: the key reflects it (invariant 6),
                # by fingerprint, never by raw text.
                key = idempotency_key(candidate.key, "rejection", note_fp)
            try:
                return await self.complete(
                    session=session,
                    role=candidate.role,
                    messages=messages,
                    schema=schema,
                    idempotency_key=key,
                    prompt_version=prompt_version,
                    temperature=temperature,
                    reasoning_effort=candidate.reasoning_effort,
                    thinking=candidate.thinking,
                    bible_version=bible_version,
                    call_context=call_context,
                )
            except LlmResponseError as exc:
                last = exc
                continue
        assert last is not None, "aucun plan à tenter"
        raise last

    async def _complete(
        self,
        *,
        session: AsyncSession,
        role: str,
        messages: list[dict[str, str]],
        schema: type[BaseModel] | None,
        idempotency_key: str,
        prompt_version: str | None,
        temperature: float | None,
        max_tokens: int | None,
        max_attempts: int,
        reasoning_effort: str | None = None,
        thinking: bool | None = None,
        bible_version: int | None = None,
        call_context: CallContext | None = None,
    ) -> tuple[object, LlmCall]:
        existing = await find_llm_call(session, idempotency_key)
        if existing is not None and existing.status == "ok" and existing.payload_ref:
            payload = self.artifacts.load(existing.payload_ref)
            return parse_content(payload["parsed"], schema), existing

        await self.budget.check(session)

        role_cfg = self.models.get(role)
        # F-9 (T11): temperature **per role** - a call without an explicit value
        # takes the role's (set in the database or role default), then 0.0 for
        # roles without a setting (historical behavior).
        if temperature is None:
            temperature = role_cfg.temperature if role_cfg.temperature is not None else 0.0
        # Per-call effort override (C2.2): applied to the resolved config of the
        # role, before `thinking_params` - the gateway is the only one to resolve the
        # role internally. The idempotency key reflects the effective spec computed
        # upstream (invariant 6): the override must be consistent there. The values
        # are those of the model profile (D-M16), passed as is to the SDK
        # (appendix 3) - only the `thinking: false` kill-switch is intangible.
        if reasoning_effort is not None:
            if role_cfg.thinking is False:
                raise ValueError(
                    f"rôle `{role}` : reasoning_effort={reasoning_effort!r} impossible, "
                    "`thinking: false` est un kill-switch opérateur (combinaison "
                    "refusée au chargement de la configuration)"
                )
            if not isinstance(reasoning_effort, str) or not reasoning_effort.strip():
                raise ValueError(
                    f"rôle `{role}` : reasoning_effort={reasoning_effort!r} invalide "
                    "(chaîne non vide attendue)"
                )
            role_cfg = replace(role_cfg, reasoning_effort=reasoning_effort)
        # Thinking switch **per call** (request lever, like the timeout):
        # the remedy for a call that loops in its reasoning trace (measured:
        # `analyst` role, summary folding of w009 - 80,840 characters of repeated
        # trace, truncated output). Cutting thinking also cuts the effort and the
        # budget: the `thinking: false` + lever combination is refused at
        # load time, it cannot be introduced by a fallback. The idempotency
        # key remains the caller's responsibility: it must reflect
        # the variant (invariant 6).
        if thinking is not None and thinking != role_cfg.thinking:
            role_cfg = (
                replace(role_cfg, thinking=False, reasoning_effort=None, reasoning_budget=None)
                if not thinking
                else replace(role_cfg, thinking=True)
            )
        # Single role model: **never** a model switch (appendix 1a -
        # D-M17, the provenance always says exactly which model produced what).
        # Reasoning carried by the role (native SDK levers, D-M21).
        # Output cap (`max_token` per role): explicit call value takes precedence,
        # then role setting; absent from both -> no `max_tokens` in the request.
        if max_tokens is None:
            max_tokens = role_cfg.max_token

        # Structured output: the transport is a role setting (`output_mode`).
        # - `tool_call`: function calling (`tools` + `tool_choice`) - the valid
        #   instance comes back in `tool_calls[0].function.arguments`;
        # - `json_schema`: constrained JSON response (`response_format: json_schema`) -
        #   same strict schema, but no *tool call` required (invariant 4);
        # - `auto`: `json_schema` first, fallback to `tool_call` if the backend
        #   refuses the field (delivery degradation, not contract).
        tool = tool_for(schema, role) if schema is not None else None
        response_format = self._structured_response_format(schema, role, role_cfg)
        self._auto_tool_fallback = role_cfg.output_mode == "auto"
        model = role_cfg.model
        # One log entry per logical call; the application retries
        # (D-M25 revised) are journaled attempt by attempt via the SDK
        # callbacks (section 5.2); never a model switch (appendix 1a -
        # D-M17), the provenance always says exactly which model produced what.
        journal = AttemptJournal(
            session=session,
            run_id=self.run_id,
            role=role,
            model=model,
            prompt_version=prompt_version,
            idempotency_key=idempotency_key,
            bible_version=bible_version,
            backend_id=role_cfg.backend_id,
            call_context=call_context,
        )
        capture = DebugCapture() if self.debug_payloads else None
        journal.capture = capture
        usage = Usage()
        latency_ms = 0
        cost: float | None = None
        conn = await self.connection_for(session, role_cfg)
        # HUD: one entry per logical call, removed in `finally` whatever
        # the outcome (success, error, cancellation). The registry is process-local
        # (the calls of a Temporal worker, another process, are not visible).
        inflight_token = inflight.begin(
            role,
            model,
            run_id=self.run_id,
            backend_id=role_cfg.backend_id,
            thinking=role_cfg.thinking,
            debug_payloads=capture is not None,
        )
        try:
            try:
                content, usage, latency_ms, cost = await self._call_model(
                    model,
                    messages,
                    tool=tool,
                    temperature=temperature,
                    max_tokens=max_tokens,
                    thinking=thinking_params(role_cfg),
                    response_format=response_format,
                    max_attempts=max_attempts,
                    attempt_id=journal.id,
                    conn=conn,
                    capture=capture,
                    token=inflight_token,
                )
                parsed = parse_content(content, schema)
            except asyncio.CancelledError:
                # Operator stop (job cancelled): the in-flight request is abandoned and
                # the cancellation is propagated - no retry. The attempt is
                # journaled (invariant 9); its real cost is unknown -> 0.
                with contextlib.suppress(Exception):
                    call = await log_llm_call(
                        session=session,
                        run_id=self.run_id,
                        role=role,
                        model=model,
                        prompt_version=prompt_version,
                        usage=usage,
                        cost=0.0,
                        idempotency_key=idempotency_key,
                        payload_ref=None,
                        latency_ms=latency_ms,
                        status="canceled",
                        bible_version=bible_version,
                        backend_id=role_cfg.backend_id,
                        call_context=call_context,
                        **debug_fields(capture),
                    )
                    await session.commit()
                    inflight.set_call(inflight_token, call.id, "canceled")
                raise
            except Exception as exc:
                # Broad net (invariant: every failed call leaves a trace): the
                # parsing paths are normalized to `LlmResponseError`, but no
                # exception - parsing, transport or backend - escapes without a log.
                # Failure provenance: real usage and raw output kept
                # (truncation: 16,384 output tokens for 0 usable).
                failure_usage = getattr(exc, "usage", None)
                if failure_usage is None:
                    failure_usage = usage
                failure_raw = getattr(exc, "raw", None)
                failure_latency = getattr(exc, "latency_ms", 0) or latency_ms
                if capture is not None and (
                    capture.response_payload is None or not capture.response_payload.strip()
                ):
                    # The raw response (or the error message) is the best
                    # evidence available when the transport captured nothing, or
                    # when the response was empty: the failure must remain explainable.
                    capture.record_response(
                        failure_raw if failure_raw is not None else str(exc)
                    )
                logged = journal.log_failure(
                    exc,
                    usage=failure_usage,
                    latency_ms=failure_latency,
                    # A length failure (truncation or degraded output,
                    # `LlmSchemaError`) always carries an artifact, even without
                    # content: its type allows pre-dividing the batch on resume
                    # (`_known_truncation`) without a billed re-call, and avoids
                    # replaying a parent already known as incompressible during an
                    # adaptive windowing resume.
                    payload_ref=(
                        self.artifacts.store(
                            {
                                "error": str(exc),
                                "error_type": type(exc).__name__,
                                "raw": failure_raw,
                            }
                        )
                        if failure_raw or isinstance(exc, (LlmTruncatedError, LlmSchemaError))
                        else None
                    ),
                    **debug_fields(capture),
                )
                # Invariant 9: the `error` row survives the phase rollback if
                # the failure propagates.
                await session.commit()
                inflight.set_call(
                    inflight_token,
                    None if logged is None else logged.id,
                    "error",
                )
                if isinstance(exc, (LlmTruncatedError, LlmResponseError, LlmTransportError)):
                    # Unusable output (truncation, without JSON, non-conforming):
                    # **deterministic** failure, never replayed identically - it is raised
                    # typed so that the caller repairs with a different call
                    # (`complete_resilient`, distinct idempotency key).
                    # `LlmTransportError` (exhausted transient failures) is raised
                    # as is too: it is not an unusable output,
                    # so no repair replay must be launched.
                    raise
                raise LlmError(
                    f"rôle `{role}` : le modèle `{model}` a échoué "
                    f"({type(exc).__name__}: {exc})"
                ) from exc
            if cost is None:
                # Neither the provider nor the SDK card gives an amount: the call is
                # stored at 0 USD, but the ignorance is reported (once per run and
                # per model) - the USD cap undercounts, it never fails.
                self.budget.warn_unknown_cost(model)
            stored = (
                parsed.model_dump(mode="json") if isinstance(parsed, BaseModel) else parsed
            )
            payload_ref = self.artifacts.store({"parsed": stored, "raw": content})
            call = await log_llm_call(
                session=session,
                run_id=self.run_id,
                role=role,
                model=model,
                prompt_version=prompt_version,
                usage=usage,
                cost=cost,
                idempotency_key=idempotency_key,
                payload_ref=payload_ref,
                latency_ms=latency_ms,
                status="ok",
                bible_version=bible_version,
                backend_id=role_cfg.backend_id,
                call_context=call_context,
                **debug_fields(capture),
            )
            inflight.set_call(inflight_token, call.id, "ok")
            return parsed, call
        finally:
            # The detail of a call must still be able to read the request body
            # after journaling: `end` hands over to the bounded cache.
            inflight.end(inflight_token)
            journal.close()

    async def _call_model(
        self,
        model: str,
        messages: list[dict[str, str]],
        *,
        tool: dict[str, Any] | None,
        temperature: float,
        max_tokens: int | None,
        thinking: dict[str, Any] | None = None,
        response_format: dict[str, Any] | None = None,
        max_attempts: int = 3,
        attempt_id: str = "",
        conn: BackendConn | None = None,
        capture: DebugCapture | None = None,
        token: str = "",
    ) -> tuple[str, Usage, int, float | None]:
        body: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "temperature": _request_temperature(model, temperature, thinking),
        }
        if max_tokens is not None:
            body["max_tokens"] = max_tokens
        if response_format is not None:
            # Structured output via constrained JSON response: the backend constrains the
            # decoder to the same strict schema and returns the JSON in `content`. Requires
            # no *tool call* - a model that cannot emit one writes the call
            # in text, loops without stopping and saturates the backend context.
            body["response_format"] = response_format
        elif tool is not None:
            # Structured output via function calling: the valid instance comes back in
            # `tool_calls[0].function.arguments`.
            body["tools"] = [tool]
            body["tool_choice"] = {
                "type": "function",
                "function": {"name": tool["function"]["name"]},
            }
        elif self.json_mode:
            # Text path without schema: free JSON if the mode is active.
            body["response_format"] = {"type": "json_object"}
        # Role reasoning: **native** SDK levers (D-M21), no dialect.
        body.update(thinking or {})
        if attempt_id:
            body["metadata"] = {"factory_attempt": attempt_id}
        if model in self._reasoning_mandatory:
            # Model known as requiring reasoning: we no longer insist with
            # the kill-switch (the backend refuses it), the request is served as
            # is, with thinking.
            relaxed = _relax_reasoning(body)
            if relaxed is not None:
                body = relaxed

        structured = _schema_present(body)
        target_conn = conn or self._default_conn
        # The concurrency slot is acquired **per attempt** in
        # `_send_request`: a retry's backoff does not hold a slot (see
        # `_concurrency_slot`). Each attempt therefore really goes through the queue,
        # and a transient failure cannot starve the other calls.
        return await self._dispatch(
            model, body, tool=tool, structured=structured, conn=target_conn,
            max_attempts=max_attempts, capture=capture, token=token,
        )

    @contextlib.asynccontextmanager
    async def _concurrency_slot(self, model: str, token: str) -> AsyncIterator[None]:
        """Concurrency slot of a single emission attempt.

        The context is opened in the retry loop, so the slot is
        released before the backoff and stays free during the wait between two
        attempts. The HUD shows `queued` only during the wait for
        this slot.
        """
        if self._limiter is None:
            yield
            return
        inflight.set_phase(token, "queued")
        if isinstance(self._limiter, ModelAffinityGate):
            async with self._limiter.slot(model):
                yield
        else:
            async with self._limiter:
                yield

    async def _dispatch(
        self,
        model: str,
        body: dict[str, Any],
        *,
        tool: dict[str, Any] | None,
        structured: bool,
        conn: BackendConn | None = None,
        max_attempts: int = 3,
        capture: DebugCapture | None = None,
        token: str = "",
    ) -> tuple[str, Usage, int, float | None]:
        """Send the request, with transport fallback if the backend refuses the field.

        `auto` fallback: a backend that does not know `response_format: json_schema`
        reports it; we then fall back to function calling (`tools` +
        `tool_choice`) for the rest of the run. **Delivery** degradation: the
        contract (strict schema, request) does not change, only the way the
        backend returns it changes. The fallback is remembered (`_json_schema_supported`)
        so as not to re-test a backend that already refused.

        "Mandatory reasoning" fallback: some endpoints **require**
        reasoning and refuse to have it cut. The request is then replayed
        **with** reasoning: the content returned conforms to the schema, but
        the thinking trace reappears (extra tokens, cost). It is an
        assumed delivery degradation - the alternative (call failure)
        would condemn the role on this model. The refusal is remembered for the model
        (`_reasoning_mandatory`): the following requests no longer insist.
        """
        try:
            return await self._send_request(
                model, body, structured=structured, conn=conn, max_attempts=max_attempts,
                capture=capture, token=token,
            )
        except JsonSchemaUnsupported:
            if tool is None or "response_format" not in body or not self._auto_tool_fallback:
                raise
            self._json_schema_supported = False
            fallback_body = dict(body)
            fallback_body.pop("response_format", None)
            fallback_body["tools"] = [tool]
            fallback_body["tool_choice"] = {
                "type": "function",
                "function": {"name": tool["function"]["name"]},
            }
            return await self._send_request(
                model, fallback_body, structured=structured, conn=conn,
                max_attempts=max_attempts, capture=capture, token=token,
            )
        except ReasoningMandatory:
            relaxed = _relax_reasoning(body)
            if relaxed is None:
                raise
            self._reasoning_mandatory.add(model)
            warnings.warn(
                f"modèle `{model}` : le raisonnement est obligatoire (le backend refuse "
                "qu'on le coupe) — la requête est servie avec le raisonnement, "
                "la trace de pensée revient donc dans l'usage",
                stacklevel=2,
            )
            return await self._send_request(
                model, relaxed, structured=structured, conn=conn, max_attempts=max_attempts,
                capture=capture, token=token,
            )

    def _structured_response_format(
        self, schema: type[BaseModel] | None, role: str, role_cfg: RoleConfig
    ) -> dict[str, Any] | None:
        """`response_format` field of the role, or `None` if the transport is function calling.

        `output_mode` decides the structured output transport (invariant 4):
        `json_schema` carries the strict schema via `response_format`, `tool_call` via
        `tools`, `auto` tries `json_schema` and falls back to `tool_call`. A backend
        that already refused the field (`_json_schema_supported is False`) is no longer
        re-tested.
        """
        if schema is None or role_cfg.output_mode == "tool_call":
            return None
        if role_cfg.output_mode == "auto" and self._json_schema_supported is False:
            return None
        return json_schema_for(schema, role)

    async def _send_request(
        self,
        model: str,
        body: dict[str, Any],
        *,
        structured: bool = False,
        conn: BackendConn | None = None,
        max_attempts: int = 3,
        capture: DebugCapture | None = None,
        token: str = "",
    ) -> tuple[str, Usage, int, float | None]:
        """Emission of a request (injected stub or LiteLLM SDK) and parsing.

        Single retry layer (D-M25 revised): each attempt passes through the
        rate gate just before its emission, including the injected transport
        (tests) and the transport fallbacks. The SDK is emitted with
        `num_retries=0`; only transient failures are replayed, with
        bounded exponential backoff and `Retry-After` honored. After exhaustion,
        the failure is raised as `LlmTransportError`, never as `LlmResponseError`
        (no repair replay).

        Capture point common to both transports (`llm_debug_payloads`): the
        semantic body actually sent (model, messages, temperature,
        `max_tokens`, `tools`/`response_format`, reasoning levers) and the
        raw response text (or the error text). The body never carries
        an API key nor an authentication header: these live in
        `params`/`BackendConn`, never in `body`.
        """
        target = conn or self._default_conn
        effective_rate = (
            target.rate_limit_per_second
            if target.rate_limit_per_second is not None
            else self._rate_limit_per_second
        )
        params: dict[str, Any] | None = None
        if self._transport is None:
            params = self._sdk_params(model, body, target)
        attempts = max(1, int(max_attempts))
        last_error: Exception | None = None
        for attempt in range(1, attempts + 1):
            if attempt > 1:
                # The backoff is a wait: the HUD stays `rate_limited`,
                # then the next emission goes back to `running`.
                inflight.set_phase(token, "rate_limited")
                await self._sleep(self._retry_delay(attempt - 1, last_error))
            if capture is not None:
                capture.record_request(body)
                # Common capture point: the body **actually** emitted, one
                # update per attempt (transport fallback included, the
                # last emitted request wins). Debug disabled: never
                # attached, no cost.
                inflight.set_request(token, body)
            # The concurrency slot is acquired per attempt: it is
            # released before the backoff. The rate gate is passed just
            # before the emission, under this slot; its wait remains bounded by
            # 1/rate, whereas the backoff (up to 30 s) is outside the slot.
            async with self._concurrency_slot(model, token):
                if effective_rate > 0:
                    inflight.set_phase(token, "rate_limited")
                else:
                    inflight.set_phase(token, "running")
                await self._rate_limiters.acquire(target.bucket_key, effective_rate)
                inflight.set_phase(token, "running")
                try:
                    if self._transport is not None:
                        content, usage, latency_ms, cost = await self._transport(model, body)
                        if capture is not None:
                            capture.record_response(content)
                        return content, usage, latency_ms, cost
                    assert params is not None
                    return await self._emit_sdk(model, params, target, structured, capture)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:  # noqa: BLE001 - classe ci-dessous
                    last_error = exc
                    if capture is not None and (
                        capture.response_payload is None
                        or not capture.response_payload.strip()
                    ):
                        capture.record_response(str(exc))
                    if not _is_retryable_transport_error(exc):
                        raise self._normalized_error(exc, target) from exc
                    if attempt >= attempts:
                        raise self._transport_exhausted(exc, attempt) from exc
        # Unreachable: the loop returns or raises on each iteration.
        raise self._transport_exhausted(
            last_error if last_error is not None else RuntimeError("echec inconnu"),
            attempts,
        )

    def _sdk_params(
        self, model: str, body: dict[str, Any], target: BackendConn
    ) -> dict[str, Any]:
        """LiteLLM params of a real emission (`num_retries=0`)."""
        params: dict[str, Any] = {
            # Forced OpenAI-compatible routing: the registered identifier leaves
            # as is to `base_url` (`_wire_model`).
            "model": _wire_model(model),
            "messages": body.get("messages", []),
            "temperature": body.get("temperature", 0.0),
            # Application retries only (D-M25 revised): LiteLLM maps
            # `num_retries` to `max_retries` then to the OpenAI client's
            # `client.max_retries`; 0 therefore also disables the internal SDK layer.
            "num_retries": 0,
            "timeout": target.timeout_s,
        }
        if target.base_url:
            params["api_base"] = target.base_url
        if target.api_key:
            params["api_key"] = target.api_key
        if target.extra_headers:
            params["extra_headers"] = dict(target.extra_headers)
        # The SDK imports its MCP bridge as soon as it sees `tools` (optional
        # `mcp` dependency, absent here): we never use MCP
        # tools - the bridge is disabled so as not to fail any call in
        # `output_mode: tool_call`.
        params["_skip_mcp_handler"] = True
        metadata = body.get("metadata")
        if metadata is not None:
            params["metadata"] = metadata
        for key in (
            "max_tokens",
            "response_format",
            "tools",
            "tool_choice",
            "reasoning_effort",
        ):
            if key in body:
                params[key] = body[key]
        if body.get("thinking") is not None:
            # `thinking` (kill-switch / budget, D-M21) is not a supported
            # provider openai parameter: the SDK would refuse the request
            # (UnsupportedParamsError) whereas our gateways expect it
            # in the body. `extra_body` carries it as is (appendix 1c).
            params.setdefault("extra_body", {})["thinking"] = body["thinking"]
            if body["thinking"] == {"type": "disabled"} and _is_openrouter(target):
                # OpenRouter kill-switch (probe of 01/11/2026): `thinking:
                # disabled` is ignored there - thinking runs and reasoning
                # is billed. The endpoint's native lever is
                # `reasoning: {"enabled": false}` (0 token measured). Transport
                # mapping of the SDK kill-switch to the provider wire,
                # D-M21 scope.
                params["extra_body"]["reasoning"] = {"enabled": False}
        provider: dict[str, Any] = {}
        if self._data_collection is not None:
            provider["data_collection"] = self._data_collection
        if self._zdr:
            provider["zdr"] = True
        # OpenRouter policy per request: the `provider` block is built
        # from the active settings and is never sent to a non-OpenRouter
        # backend. The two disabled settings (`None` + `False`) leave
        # the request unchanged.
        if provider and _is_openrouter(target):
            params.setdefault("extra_body", {})["provider"] = provider
        if _uses_responses_api(target):
            params["input"] = params.pop("messages", [])
        return params

    async def _emit_sdk(
        self,
        model: str,
        params: dict[str, Any],
        target: BackendConn,
        structured: bool,
        capture: DebugCapture | None,
    ) -> tuple[str, Usage, int, float | None]:
        """Single SDK emission (chat or Responses) and parsing of the response."""
        start = time.perf_counter()
        if _uses_responses_api(target):
            response = await litellm.aresponses(**params)
        else:
            response = await litellm.acompletion(**params)
        latency_ms = int((time.perf_counter() - start) * 1000)
        data = response.model_dump(mode="json") if hasattr(response, "model_dump") else (
            dict(response) if isinstance(response, dict) else {}
        )
        if capture is not None:
            capture.record_response(_debug_serialize(data))
        return parse_completion(
            data, structured=structured, latency_ms=latency_ms, cost=sdk_cost(model, response)
        )

    def _retry_delay(self, retry_index: int, exc: Exception | None) -> float:
        """Delay before the next attempt (seconds).

        `Retry-After` (seconds or HTTP date) takes precedence over exponential backoff;
        both are capped by `retry_max_delay_s`. The jitter is bounded to
        10 % of the exponential delay.
        """
        cap: float = self._retry_max_delay_s
        if exc is not None:
            retry_after = _retry_after_seconds(exc, now=self._clock())
            if retry_after is not None:
                return float(min(cap, retry_after))
        base: float = self._retry_base_delay_s
        if base <= 0:
            return 0.0
        exponential: float = base * float(2 ** (retry_index - 1))
        jitter: float = exponential * random.uniform(0.0, 0.1)
        return float(min(cap, exponential + jitter))

    def _transport_exhausted(self, exc: Exception, attempts: int) -> LlmTransportError:
        """Dedicated error after exhaustion of the transient attempts."""
        text = str(exc)[:500]
        return LlmTransportError(f"SDK : {text} (tentatives: {attempts})")

    def _normalized_error(self, exc: Exception, target: BackendConn) -> Exception:
        """Typed error of a non-replayed exception."""
        if isinstance(exc, LlmError):
            return exc
        if _is_auth_failure(exc):
            return LlmResponseError(
                f"SDK : authentification refusee par le endpoint - {_auth_report(target)}"
            )
        return self._sdk_error(exc, latency_ms=0)

    def _sdk_error(self, exc: Exception, *, latency_ms: int) -> Exception:
        """Normalize an SDK exception into the gateway's typed errors.

        Field refusal (`response_format`) and refusal to cut reasoning
        are recognized on the backend message (both are structural).
        Transient failures become `LlmTransportError` (never
        `LlmResponseError`); the other transport failures remain typed.
        """
        del latency_ms
        text = str(exc)
        status = _exception_status(exc)
        if _is_unsupported_json_schema(status or 400, text):
            return JsonSchemaUnsupported(text[:500])
        if _is_mandatory_reasoning(status or 400, text):
            return ReasoningMandatory(text[:500])
        if _is_auth_failure(exc):
            return LlmResponseError(f"SDK : {text[:500]}")
        if _is_retryable_transport_error(exc):
            return LlmTransportError(f"SDK : {text[:500]}")
        return LlmResponseError(f"SDK : {text[:500]}")


@dataclass(frozen=True)
class CallPlan:
    """A way to pose a call: role, messages, idempotency key, thinking.

    A truncation fallback is a **different call** (tightened request, thinking
    cut, different role): it therefore carries its own idempotency key - the
    result is attached to how it was obtained (invariant 6), and the
    replay of the same plan does not redo the call.
    """

    role: str
    messages: list[dict[str, str]]
    key: str
    #: Thinking switch **for this call** (`None` = role setting).
    thinking: bool | None = None
    #: Effort escalation **for this call** (C2.2, `None` = role setting).
    reasoning_effort: str | None = None


def thinking_replay(plan: CallPlan) -> CallPlan:
    """Fallback "thinking cut": remedy for a call that loops in its reasoning
    trace (output truncated at the thinking cap).

    Same demand, thinking cut - a **different call**, hence a derived
    idempotency key (invariant 6). The `thinking: false` kill-switch is
    intangible on the request side; a model with mandatory reasoning refuses this
    fallback and `complete_resilient` then raises the original failure.
    """
    return replace(plan, thinking=False, key=idempotency_key(plan.key, "sans-pensée"))
