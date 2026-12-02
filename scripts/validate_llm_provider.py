"""Validate the real LiteLLM provider surfaces used by the project.

The script never prints or logs the API key. It performs at most a small,
explicit number of paid calls (hard cap 8) with a fixed output budget, and it
records the SDK model_cost rendering next to the usage the provider reports.

Usage:
    uv run python scripts/validate_llm_provider.py --model deepseek/deepseek-v4-flash --max-calls 3
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
import litellm
from dotenv import load_dotenv
from litellm.litellm_core_utils.get_model_cost_map import (
    get_model_cost_map_source_info,
)

from factory.config import get_settings
from factory.db.engine import ensure_schema, make_engine, make_session_factory
from factory.llm.artifacts import ArtifactStore
from factory.llm.budget import Budget
from factory.llm.client import LlmGateway, parse_completion, sdk_cost, sdk_model_card
from factory.llm.roles import ModelsConfig, RoleConfig

MAX_OUTPUT_TOKENS = 64
HARD_CALL_CAP = 8
FATAL_STATUS = {401, 402, 403, 429}
FATAL_NAMES = {
    "AuthenticationError",
    "PermissionDeniedError",
    "RateLimitError",
    "BudgetExceededError",
    "NotFoundError",
    "CallBudgetError",
}


class CallBudgetError(RuntimeError):
    """Raised before a paid call when the validated budget is exhausted."""


@dataclass
class CallBudget:
    """Explicit paid-call counter, claimed at every network call site."""

    limit: int
    used: int = 0

    def claim(self) -> None:
        if self.used >= self.limit:
            raise CallBudgetError(f"call budget exhausted ({self.used}/{self.limit})")
        self.used += 1


def redact(value: Any, secret: str) -> Any:
    """Recursively replace the secret in printable values (defence in depth)."""
    if not secret:
        return value
    if isinstance(value, str):
        return value.replace(secret, "[REDACTED]")
    if isinstance(value, dict):
        return {key: redact(item, secret) for key, item in value.items()}
    if isinstance(value, list):
        return [redact(item, secret) for item in value]
    return value

OPENROUTER_SAFE_FIELDS = (
    "usage",
    "usage_daily",
    "usage_weekly",
    "usage_monthly",
    "limit",
    "limit_remaining",
    "limit_reset",
    "effective_budget",
    "is_free_tier",
    "is_management_key",
    "is_provisioning_key",
    "allowed_data_regions",
    "include_byok_in_limit",
    "free_model_daily_requests",
    "expires_at",
)


def estimate_cost(model: str, input_tokens: int, output_tokens: int) -> float:
    """Cost from the SDK catalog, with the same prefix fallback as the project."""
    entry = litellm.model_cost.get(model)
    if not isinstance(entry, dict) and "/" in model:
        entry = litellm.model_cost.get(model.split("/", 1)[1])
    if not isinstance(entry, dict):
        return 0.0
    pin = entry.get("input_cost_per_token")
    pout = entry.get("output_cost_per_token")
    cost = 0.0
    if isinstance(pin, (int, float)) and not isinstance(pin, bool):
        cost += input_tokens * float(pin)
    if isinstance(pout, (int, float)) and not isinstance(pout, bool):
        cost += output_tokens * float(pout)
    return cost


def is_fatal(exc: Exception) -> bool:
    """Auth, quota or budget refusal: stop calling immediately."""
    if type(exc).__name__ in FATAL_NAMES:
        return True
    return getattr(exc, "status_code", None) in FATAL_STATUS


def usage_counts(response: Any) -> tuple[int, int]:
    """Input/output tokens from a chat or Responses usage object."""
    usage = getattr(response, "usage", None)
    if usage is None:
        return 0, 0
    inp = getattr(usage, "prompt_tokens", None)
    if inp is None:
        inp = getattr(usage, "input_tokens", 0)
    out = getattr(usage, "completion_tokens", None)
    if out is None:
        out = getattr(usage, "output_tokens", 0)
    return int(inp or 0), int(out or 0)


def privacy_probe(base_url: str, api_key: str) -> dict[str, Any]:
    """Read-only OpenRouter account/key metadata. The key is never returned."""
    result: dict[str, Any] = {"endpoint": "/key"}
    try:
        with httpx.Client(timeout=20) as client:
            response = client.get(
                base_url + "/key", headers={"Authorization": f"Bearer {api_key}"}
            )
        result["status"] = response.status_code
        if response.status_code != 200:
            result["body"] = response.text[:300]
            return result
        data = response.json().get("data", {})
        result["fields"] = sorted(data.keys())
        result["safe_values"] = {
            key: data[key] for key in OPENROUTER_SAFE_FIELDS if key in data
        }
        result["privacy_fields_present"] = [
            key
            for key in data
            if any(token in key.lower() for token in ("privacy", "training", "log"))
        ]
    except Exception as exc:  # noqa: BLE001
        result["error"] = f"{type(exc).__name__}: {exc}"
    return result


def capabilities(model: str) -> dict[str, Any]:
    """SDK capability lookup, without any network call."""
    params_openrouter: Any
    params_openai: Any
    try:
        params_openrouter = litellm.get_supported_openai_params(
            model=model, custom_llm_provider="openrouter"
        )
    except Exception as exc:  # noqa: BLE001
        params_openrouter = f"{type(exc).__name__}: {exc}"
    try:
        params_openai = litellm.get_supported_openai_params(
            model=model, custom_llm_provider="openai"
        )
    except Exception as exc:  # noqa: BLE001
        params_openai = f"{type(exc).__name__}: {exc}"
    responses_config: str | None = None
    try:
        from litellm.utils import ProviderConfigManager

        config = ProviderConfigManager.get_provider_responses_api_config(
            "openrouter", model=model
        )
        responses_config = type(config).__name__ if config is not None else None
    except Exception as exc:  # noqa: BLE001
        responses_config = f"{type(exc).__name__}: {exc}"
    entry = litellm.model_cost.get(model)
    if not isinstance(entry, dict):
        entry = {}
    return {
        "openrouter_params": params_openrouter,
        "openai_params": params_openai,
        "supports_reasoning_effort": (
            isinstance(params_openrouter, list) and "reasoning_effort" in params_openrouter
        ),
        "responses_config": responses_config,
        "sdk_card": sdk_model_card(model),
        "sdk_tier_fields": [
            key
            for key in entry
            if "cost_per_token" in key
            and key not in ("input_cost_per_token", "output_cost_per_token")
        ],
    }


def call_result(
    label: str, response: Any, latency_ms: int, content: str, reported_cost: float
) -> dict[str, Any]:
    inp, out = usage_counts(response)
    catalog = estimate_cost(getattr(response, "model", "") or "", inp, out)
    return {
        "surface": label,
        "status": "ok",
        "response_model": getattr(response, "model", None),
        "content_chars": len(content),
        "content_nonempty": bool(content.strip()),
        "input_tokens": inp,
        "output_tokens": out,
        "latency_ms": latency_ms,
        "reported_cost_usd": reported_cost,
        "catalog_cost_usd": catalog,
        "cost_gap": catalog > 0 and reported_cost == 0.0,
    }


def sdk_cost_detail(response: Any) -> tuple[float, str | None]:
    """SDK cost and, when it fails, the exact swallowed error (no secret)."""
    try:
        return float(litellm.completion_cost(completion_response=response)), None
    except Exception as exc:  # noqa: BLE001
        return 0.0, f"{type(exc).__name__}: {exc}"[:300]



async def chat_surface(
    model: str,
    base_url: str,
    api_key: str,
    artifacts_dir: Path,
    db_url: str,
    budget: CallBudget,
) -> dict[str, Any]:
    """One chat call through the project gateway, journaled in llm_calls."""
    engine = make_engine(url=db_url)
    await ensure_schema(engine)
    factory = make_session_factory(engine)
    gateway = LlmGateway(
        models=ModelsConfig(
            version=1,
            roles={
                "probe": RoleConfig(model=model, max_token=MAX_OUTPUT_TOKENS, temperature=0.0)
            },
        ),
        artifacts=ArtifactStore(artifacts_dir),
        budget=Budget(limit_usd=1.0, run_id="provider-validation"),
        base_url=base_url,
        api_key=api_key,
        run_id="provider-validation",
        json_mode=False,
        max_attempts=1,
        timeout=120.0,
    )
    started = time.perf_counter()
    try:
        async with factory() as session:
            budget.claim()
            text, call = await gateway.complete_text(
                session=session,
                role="probe",
                messages=[{"role": "user", "content": "Reply with the single word OK."}],
                idempotency_key=f"provider-validation-chat-{time.time_ns()}",
                max_tokens=MAX_OUTPUT_TOKENS,
                max_attempts=1,
            )
            await session.commit()
            catalog = estimate_cost(model, call.input_tokens, call.output_tokens)
            return {
                "surface": "chat",
                "status": "ok",
                "content_chars": len(text),
                "content_nonempty": bool(text.strip()),
                "input_tokens": call.input_tokens,
                "output_tokens": call.output_tokens,
                "latency_ms": call.latency_ms,
                "reported_cost_usd": call.cost_usd,
                "catalog_cost_usd": catalog,
                "cost_gap": catalog > 0 and call.cost_usd == 0.0,
                "llm_calls_row": {
                    "role": call.role,
                    "model": call.model,
                    "status": call.status,
                    "cost_usd": call.cost_usd,
                    "idempotency_key_set": bool(call.idempotency_key),
                    "payload_ref_set": bool(call.payload_ref),
                },
            }
    except Exception as exc:  # noqa: BLE001
        return {
            "surface": "chat",
            "status": "error",
            "error": f"{type(exc).__name__}: {exc}"[:500],
            "fatal": is_fatal(exc),
            "elapsed_ms": int((time.perf_counter() - started) * 1000),
        }
    finally:
        await engine.dispose()


async def responses_surface(
    model: str, base_url: str, api_key: str, budget: CallBudget
) -> dict[str, Any]:
    """One call on the Responses API, only with SDK capability evidence."""
    config = capabilities(model).get("responses_config")
    if not isinstance(config, str) or not config:
        return {
            "surface": "responses",
            "status": "not supported by this backend",
            "evidence": config,
        }
    started = time.perf_counter()
    try:
        budget.claim()
        response = await litellm.aresponses(
            model=f"openai/{model}",
            input="Reply with the single word OK.",
            max_output_tokens=MAX_OUTPUT_TOKENS,
            api_base=base_url,
            api_key=api_key,
            num_retries=0,
            timeout=120.0,
            _skip_mcp_handler=True,
        )
        latency_ms = int((time.perf_counter() - started) * 1000)
        model_dump = getattr(response, "model_dump", None)
        if model_dump is None:
            raise RuntimeError("unexpected streaming response")
        data = model_dump(mode="json")
        content, _usage, _latency, _cost = parse_completion(
            data, structured=False, latency_ms=latency_ms, cost=sdk_cost(model, response)
        )
        reported, cost_error = sdk_cost_detail(response)
        result = call_result("responses", response, latency_ms, content, reported)
        if cost_error:
            result["completion_cost_error"] = cost_error
        return result
    except Exception as exc:  # noqa: BLE001
        message = f"{type(exc).__name__}: {exc}"[:500]
        dependency = "mcp" if "No module named 'mcp'" in message else None
        return {
            "surface": "responses",
            "status": "blocked_by_sdk_dependency" if dependency else "error",
            "dependency": dependency,
            "error": message,
            "fatal": is_fatal(exc),
            "elapsed_ms": int((time.perf_counter() - started) * 1000),
        }


async def reasoning_surface(
    model: str, base_url: str, api_key: str, budget: CallBudget
) -> dict[str, Any]:
    """One call carrying reasoning_effort, if the SDK lists the parameter."""
    caps = capabilities(model)
    if not caps.get("supports_reasoning_effort"):
        return {
            "surface": "reasoning",
            "status": "not supported by this model",
            "evidence": caps.get("openrouter_params"),
        }
    started = time.perf_counter()
    try:
        budget.claim()
        response = await litellm.acompletion(
            model=f"openai/{model}",
            messages=[{"role": "user", "content": "Reply with the single word OK."}],
            reasoning_effort="low",
            max_tokens=MAX_OUTPUT_TOKENS,
            api_base=base_url,
            api_key=api_key,
            num_retries=0,
            timeout=120.0,
        )
        latency_ms = int((time.perf_counter() - started) * 1000)
        data = response.model_dump(mode="json")
        content, _usage, _latency, _cost = parse_completion(
            data, structured=False, latency_ms=latency_ms, cost=sdk_cost(model, response)
        )
        reported, cost_error = sdk_cost_detail(response)
        result = call_result("reasoning", response, latency_ms, content, reported)
        result["accepted_parameter"] = "reasoning_effort=low"
        if cost_error:
            result["completion_cost_error"] = cost_error
        return result
    except Exception as exc:  # noqa: BLE001
        return {
            "surface": "reasoning",
            "status": "error",
            "error": f"{type(exc).__name__}: {exc}"[:500],
            "fatal": is_fatal(exc),
            "elapsed_ms": int((time.perf_counter() - started) * 1000),
        }


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--model",
        default=os.environ.get("LITELLM_PROBE_MODEL"),
        help="explicit model id; no paid default is assumed",
    )
    parser.add_argument("--max-calls", type=int, default=3)
    parser.add_argument("--skip-chat", action="store_true")
    parser.add_argument("--skip-responses", action="store_true")
    parser.add_argument("--skip-reasoning", action="store_true")
    parser.add_argument("--skip-privacy", action="store_true")
    return parser.parse_args(argv)


async def main(argv: list[str]) -> int:
    load_dotenv()
    args = parse_args(argv)
    if args.max_calls < 1 or args.max_calls > HARD_CALL_CAP:
        print(f"max-calls must be between 1 and {HARD_CALL_CAP}", file=sys.stderr)
        return 2
    if not args.model:
        print(
            "BLOCKED: no model configured (pass --model or set LITELLM_PROBE_MODEL); "
            "no paid model is assumed",
            file=sys.stderr,
        )
        return 2
    settings = get_settings()
    base_url = (settings.llm_base_url or "").strip().rstrip("/")
    api_key = settings.llm_api_key
    if not api_key:
        print("BLOCKED: no default LLM API key configured", file=sys.stderr)
        return 2
    try:
        host = httpx.URL(base_url).host
    except Exception:
        host = None
    if not base_url or not host:
        print("BLOCKED: no usable LLM backend base URL", file=sys.stderr)
        return 2

    budget = CallBudget(args.max_calls)
    planned = [
        name
        for name, skip in (
            ("chat", args.skip_chat),
            ("responses", args.skip_responses),
            ("reasoning", args.skip_reasoning),
        )
        if not skip
    ][: args.max_calls]

    report: dict[str, Any] = {
        "model": args.model,
        "base_host": host,
        "call_budget": args.max_calls,
        "planned": planned,
        "planned_cost_estimate_usd": estimate_cost(args.model, 40, MAX_OUTPUT_TOKENS)
        * len(planned),
        "capabilities": capabilities(args.model),
        "cost_map_source": get_model_cost_map_source_info(),
    }

    with tempfile.TemporaryDirectory(prefix="provider-validation-") as tmp:
        tmp_path = Path(tmp)
        if "chat" in planned:
            report["chat"] = await chat_surface(
                args.model,
                base_url,
                api_key,
                tmp_path / "artifacts",
                f"sqlite+aiosqlite:///{(tmp_path / 'probe.db').as_posix()}",
                budget,
            )
        if "responses" in planned and not report.get("chat", {}).get("fatal"):
            report["responses"] = await responses_surface(
                args.model, base_url, api_key, budget
            )
        if "reasoning" in planned and not any(
            report.get(key, {}).get("fatal") for key in ("chat", "responses")
        ):
            report["reasoning"] = await reasoning_surface(
                args.model, base_url, api_key, budget
            )

    if not args.skip_privacy:
        report["privacy"] = privacy_probe(base_url, api_key)

    report["calls_used"] = budget.used
    actual = sum(
        float(report.get(key, {}).get("reported_cost_usd") or 0.0)
        for key in ("chat", "responses", "reasoning")
    )
    report["reported_cost_usd"] = actual
    print(json.dumps(redact(report, api_key), indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main(sys.argv[1:])))
