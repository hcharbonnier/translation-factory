"""Model catalog: provider listing, cache, manual entry (D-M6).

Three sources for the "Models" screen (plan section 5.1):

1. **the provider listing** - `GET {base_url}/models` (OpenAI-compatible
   API): what the backend actually exposes;
2. **the registry metadata** (LiteLLM / `models.dev`) - enriched at the
   SDK milestone (M5): context, costs, published thinking parameters;
3. **free entry** (`source="manual"`): an off-catalog identifier is
   usable immediately, unknown metadata tolerated (section 7.2).

Cross-reference with `models.dev` (section 14.1-4): its entries carry the thinking
options in the exact `reasoning_options` form (D-M16) - it is the source of the
published values; the provider listing completes when it publishes its own
parameters (`supported_parameters`, OpenRouter). Enrichment is
**best-effort**: an absent source never blocks a listing or an entry.

This module never touches the secret: the key is resolved from the database by
`llm.secrets` and appears in no journaled request.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass
from typing import Any

import httpx

from factory.db.orm import LlmBackend


class CatalogError(RuntimeError):
    """Provider listing unreachable or unreadable."""


@dataclass(frozen=True)
class BackendHealth:
    """Reachability of a backend (HTTP probe): never a secret or a body."""

    backend_id: str
    name: str
    ok: bool
    status_code: int | None = None
    latency_ms: int | None = None
    detail: str | None = None


def _short_error(exc: BaseException) -> str:
    """Short type and message; any URL (hence any URL credential) is masked."""
    message = " ".join(str(exc).split())
    message = re.sub(r"\w[\w+.-]*://\S+", "<url>", message)
    return f"{type(exc).__name__}: {message}"[:200] if message else type(exc).__name__


async def probe_backend(
    backend: LlmBackend,
    *,
    timeout_s: float = 3.0,
    transport: httpx.AsyncBaseTransport | None = None,
) -> BackendHealth:
    """Probe a backend's API: any HTTP response proves reachability.

    We call neither the listing nor a model (and send no secret):
    a 401/403/404/405 response is enough. Only DNS/TCP/TLS/timeout/transport
    are "out of service". The response body is never read nor returned.
    """
    url = (backend.base_url or "").rstrip("/")
    if not url:
        return BackendHealth(
            backend_id=backend.id,
            name=backend.name,
            ok=False,
            detail="adresse vide",
        )
    started = time.perf_counter()
    try:
        async with (
            httpx.AsyncClient(
                timeout=httpx.Timeout(timeout_s),
                follow_redirects=False,
                transport=transport,
            ) as client,
            client.stream("GET", url) as response,
        ):
            status_code = response.status_code
    except Exception as exc:  # noqa: BLE001 - the failure is reported without secret
        latency_ms = int((time.perf_counter() - started) * 1000)
        return BackendHealth(
            backend_id=backend.id,
            name=backend.name,
            ok=False,
            latency_ms=latency_ms,
            detail=_short_error(exc),
        )
    latency_ms = int((time.perf_counter() - started) * 1000)
    return BackendHealth(
        backend_id=backend.id,
        name=backend.name,
        ok=True,
        status_code=status_code,
        latency_ms=latency_ms,
    )


#: Community metadata registry (`models.dev`) - cross-reference of the
#: published thinking options (section 14.1-4) and prices, for the models the
#: SDK map does not cover. Process cache, 24 h TTL (section 14.1-6); best-effort:
#: unreachable -> `{}`, never a listing or entry failure.
_MODELS_DEV_URL = "https://models.dev/api.json"
_MODELS_DEV_TTL_S = 24 * 3600
_models_dev_cache: tuple[float, dict[str, Any]] | None = None


def model_card(model_name: str) -> dict[str, Any] | None:
    """Model card in the SDK registry (context, costs) - read-only.

    D-M6: the metadata comes from the LiteLLM registry (`model_cost`); off the
    map (local, recent...): `None` and the cost is counted at 0 $ (D-M22). Fallback
    on the name without provider prefix (`google/gemini-2.5-pro` ->
    `gemini-2.5-pro`): OpenRouter identifiers carry a prefix the
    map does not know, without changing the model it describes.
    """
    from factory.llm.client import sdk_model_card

    card = sdk_model_card(model_name)
    if card is not None:
        return card
    base = model_name.split("/", 1)[1] if "/" in model_name else None
    return sdk_model_card(base) if base else None


#: **Published** metadata of a provider listing entry - what the
#: backend actually exposes (OpenRouter publishes a lot, a classic OpenAI
#: listing only the identifiers). This subset is kept in
#: `llm_models.raw` (provenance, invariant 9) and feeds the display.
def listing_details(item: dict[str, Any]) -> dict[str, Any]:
    """Extract the published metadata of a listing entry (best effort)."""
    details: dict[str, Any] = {}
    if isinstance(item.get("context_length"), int):
        details["context_length"] = item["context_length"]
    params = item.get("supported_parameters")
    if isinstance(params, list):
        details["supported_parameters"] = [str(entry) for entry in params]
    pricing = item.get("pricing")
    if isinstance(pricing, dict):
        details["pricing"] = {
            str(key): value for key, value in pricing.items() if isinstance(value, str)
        }
    top = item.get("top_provider")
    if isinstance(top, dict) and isinstance(top.get("max_completion_tokens"), int):
        details["max_completion_tokens"] = top["max_completion_tokens"]
    # OpenRouter publishes `reasoning.mandatory`: reasoning cannot be
    # disabled there. `can_disable`/`disable` are accepted as variants and
    # kept only if they refuse disabling.
    flags = _reasoning_risk_flags(item.get("reasoning"))
    if flags:
        details["reasoning"] = flags
    return details


def _reasoning_risk_flags(reasoning: Any) -> dict[str, Any]:
    """Listing flags that forbid bounding reasoning.

    Only the **risky** flags are kept (imposed reasoning or
    refused disabling), to avoid any false `compatible`: `mandatory`
    is read by truth (bool, 1, non-empty string), `can_disable`/`disable` only
    count if they explicitly equal `false`. Absent or
    contradictory fields therefore can never remove a published risk.
    """
    if not isinstance(reasoning, dict):
        return {}
    flags: dict[str, Any] = {}
    if bool(reasoning.get("mandatory")):
        flags["mandatory"] = True
    if reasoning.get("can_disable") is False:
        flags["can_disable"] = False
    if reasoning.get("disable") is False:
        flags["disable"] = False
    return flags


def derive_reasoning_options(details: dict[str, Any] | None) -> dict[str, Any] | None:
    """Published thinking profile (D-M16) derived from the listing parameters.

    `reasoning_effort` published -> `effort` profile (values not enumerated by the
    listing: the entry stays sent as is, section 7.2); `reasoning` /
    `thinking` published -> `toggle` profile (thinking on/off); otherwise `None` -
    unknown metadata, tolerated. **Imposed** reasoning or a
    refused disabling (`reasoning.mandatory`, `can_disable: false`,
    `disable: false`) is kept in the profile: the guard marks it
    incompatible.
    """
    details = details or {}
    params = details.get("supported_parameters") or []
    flags = _reasoning_risk_flags(details.get("reasoning"))
    if "reasoning_effort" in params:
        return {"type": "effort", **flags}
    if "reasoning" in params or "thinking" in params:
        return {"type": "toggle", **flags}
    if flags:
        return {"type": "toggle", **flags}
    return None


def derive_structured_output(details: dict[str, Any] | None) -> bool | None:
    """Published structured output: `True` if the listing offers it, otherwise unknown."""
    params = (details or {}).get("supported_parameters") or []
    return True if "structured_outputs" in params or "response_format" in params else None


#: `models.dev` publishes the **list** of profiles supported by a model; the
#: `reasoning_options` column carries only one of them (D-M16): we keep the most
#: expressive - effort (levers + escalation, D-M20) then budget then toggle.
_DEV_PROFILE_PRIORITY: tuple[str, ...] = ("effort", "budget_tokens", "toggle")


def dev_reasoning_options(dev: dict[str, Any]) -> dict[str, Any] | None:
    """`reasoning_options` profile from a `models.dev` entry (values included)."""
    published = dev.get("reasoning_options")
    if not isinstance(published, list):
        return None
    by_type = {
        item.get("type"): item for item in published if isinstance(item, dict) and item.get("type")
    }
    for kind in _DEV_PROFILE_PRIORITY:
        candidate = by_type.get(kind)
        if isinstance(candidate, dict):
            return dict(candidate)
    return None


def _dict_at(container: dict[str, Any], key: str) -> dict[str, Any]:
    value = container.get(key)
    return value if isinstance(value, dict) else {}


def effort_levels(sdk: dict[str, Any] | None) -> list[str]:
    """Effort tiers the SDK knows for the model (`model_cost` map).

    `reasoning_effort_levels` is the exact list of values accepted by the
    SDK: it is what feeds the on-screen choice (D-M16). Empty = unknown.
    """
    values = (sdk or {}).get("reasoning_effort_levels")
    if not isinstance(values, list):
        return []
    return [str(item) for item in values]


def apply_effort_values(
    reasoning_options: dict[str, Any] | None, levels: list[str]
) -> dict[str, Any] | None:
    """Publish the effort values **known to the SDK** into the profile (D-M16).

    When the SDK knows the tiers, they become the value list of the
    `effort` profile (possible choices on screen + validated domain); a
    `toggle` / `budget_tokens` profile is left as is - these models have no
    effort tier. Without a known tier, the profile stays unchanged.
    """
    if not levels:
        return reasoning_options
    if reasoning_options is None:
        return {"type": "effort", "values": list(levels)}
    if reasoning_options.get("type") == "effort":
        merged = dict(reasoning_options)
        merged["values"] = list(levels)
        return merged
    return reasoning_options


def sdk_structured_support(sdk: dict[str, Any] | None) -> bool | None:
    """Structured output: `True` if the SDK knows it is supported, otherwise unknown."""
    if sdk and (sdk.get("supports_response_schema") or sdk.get("supports_native_structured_output")):
        return True
    return None


def models_dev_card(
    data: dict[str, Any], model_name: str, *, bucket: str | None = None
) -> dict[str, Any] | None:
    """`models.dev` entry of a model - provider bucket first, otherwise scan.

    `models.dev` indexes by provider bucket (`{bucket: {models: {id: ...}}}`);
    the same identifier can exist in several buckets (different prices):
    the backend's bucket (`provider_of`) is preferred, the rest serves as fallback.
    """
    names = [name for name in ([bucket] if bucket else []) if name in data]
    names.extend(name for name in sorted(data) if name != bucket)
    for name in names:
        bucket_data = data.get(name)
        models = bucket_data.get("models") if isinstance(bucket_data, dict) else None
        entry = models.get(model_name) if isinstance(models, dict) else None
        if isinstance(entry, dict):
            return entry
    return None


async def fetch_models_dev(*, timeout_s: float = 15.0) -> dict[str, Any]:
    """Load `models.dev` (process cache, 24 h TTL) - `{}` if unreachable.

    Optional registry (section 14.1-4): enriching must never block a refresh
    or an entry; a failure is silent and remembered for the TTL.
    """
    global _models_dev_cache
    now = time.time()
    if _models_dev_cache is not None and now - _models_dev_cache[0] < _MODELS_DEV_TTL_S:
        return _models_dev_cache[1]
    try:
        async with httpx.AsyncClient(timeout=timeout_s) as client:
            response = await client.get(_MODELS_DEV_URL)
            response.raise_for_status()
            payload = response.json()
    except Exception:  # noqa: BLE001 - optional registry, never blocking
        return _models_dev_cache[1] if _models_dev_cache is not None else {}
    data = payload if isinstance(payload, dict) else {}
    _models_dev_cache = (now, data)
    return data


def enrich_fields(
    *,
    details: dict[str, Any] | None,
    dev: dict[str, Any] | None,
    sdk: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """`llm_models` columns derived from the published metadata (best effort).

    Priority: `models.dev` (complete profiles with values, prices, context) then
    provider listing (published parameters); the **effort values** known
    to the SDK (`reasoning_effort_levels`, D-M16) take precedence over any other source -
    it is the exact list of tiers it will accept. What is not published
    stays `None` - never guessed. `raw` keeps the sources as is
    (provenance, invariant 9).
    """
    listing = details or {}
    dev = dev or {}
    dev_limit = _dict_at(dev, "limit")
    levels = effort_levels(sdk)

    options = apply_effort_values(
        dev_reasoning_options(dev) or derive_reasoning_options(listing), levels
    )
    context = listing.get("context_length") or dev_limit.get("context")
    structured = dev.get("structured_output")
    if not isinstance(structured, bool):
        structured = derive_structured_output(listing)
    if not isinstance(structured, bool):
        structured = sdk_structured_support(sdk)

    raw: dict[str, Any] = {}
    if listing:
        raw["listing"] = listing
    if dev:
        raw["models_dev"] = {
            key: dev.get(key)
            for key in ("reasoning_options", "limit", "cost", "structured_output")
        }
    if levels:
        raw["sdk"] = {"reasoning_effort_levels": levels}
    return {
        "context_window": context if isinstance(context, int) and context > 0 else None,
        "supports_structured_output": structured,
        "reasoning_options": options,
        "raw": raw or None,
    }


def published_card(raw: Any) -> dict[str, Any] | None:
    """Information card from `llm_models.raw` (published metadata).

    Same shape as `sdk_card` - including its historical `*_per_mtok` keys that
    actually carry a value **per token** (the UI multiplies by 10^6). Displayed
    price != counted cost: the budget stays on the SDK map (D-M22), it is
    information, not billing.
    """
    if not isinstance(raw, dict):
        return None
    listing = _dict_at(raw, "listing")
    dev = _dict_at(raw, "models_dev")
    dev_limit = _dict_at(dev, "limit")
    dev_cost = _dict_at(dev, "cost")
    pricing = _dict_at(listing, "pricing")

    def per_token(value: Any, *, per_mtok: bool = False) -> float | None:
        try:
            parsed = float(value)
        except (TypeError, ValueError):
            return None
        return parsed / 1_000_000 if per_mtok else parsed

    prompt = pricing.get("prompt")
    completion = pricing.get("completion")
    card = {
        "context_window": listing.get("context_length") or dev_limit.get("context"),
        "max_output_tokens": listing.get("max_completion_tokens") or dev_limit.get("output"),
        "input_cost_per_mtok": per_token(prompt)
        if prompt is not None
        else per_token(dev_cost.get("input"), per_mtok=True),
        "output_cost_per_mtok": per_token(completion)
        if completion is not None
        else per_token(dev_cost.get("output"), per_mtok=True),
    }
    return card if any(value is not None for value in card.values()) else None


def provider_of(base_url: str) -> str:
    """Infer the LiteLLM registry provider key from the address (section 8.1)."""
    url = base_url.lower()
    if "openrouter.ai" in url:
        return "openrouter"
    if "api.openai.com" in url:
        return "openai"
    if "generativelanguage.googleapis.com" in url:
        return "gemini"
    if "anthropic.com" in url:
        return "anthropic"
    if ":11434" in url or "ollama" in url:
        return "ollama"
    if "localhost" in url or "127.0.0.1" in url:
        return "openai_compatible"
    return "openai_compatible"


async def fetch_provider_models(
    backend: LlmBackend, *, api_key: str | None = None, timeout_s: float = 30.0
) -> dict[str, Any]:
    """Query the backend's model listing -> `{models, details, latency_ms}`.

    `GET {base_url}/models` (OpenAI format); the identifiers are returned
    as is (never normalized - the provider id is the truth).
    `details` groups the **published** metadata per model (context,
    parameters, prices) when the listing carries it - empty otherwise, without error.
    """
    url = backend.base_url.rstrip("/") + "/models"
    headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
    started = time.perf_counter()
    try:
        async with httpx.AsyncClient(timeout=timeout_s) as client:
            response = await client.get(url, headers=headers)
            response.raise_for_status()
            payload = response.json()
    except Exception as exc:  # noqa: BLE001 - the error is reported as is (D-M11: without secret)
        raise CatalogError(f"listing injoignable ({type(exc).__name__}: {exc})") from exc
    latency_ms = int((time.perf_counter() - started) * 1000)
    items = payload.get("data") if isinstance(payload, dict) else payload
    models: list[str] = []
    details: dict[str, dict[str, Any]] = {}
    if isinstance(items, list):
        for item in items:
            if isinstance(item, dict) and isinstance(item.get("id"), str):
                name = item["id"]
                models.append(name)
                published = listing_details(item)
                if published:
                    details[name] = published
            elif isinstance(item, str):
                models.append(item)
    return {"models": models, "details": details, "latency_ms": latency_ms}
