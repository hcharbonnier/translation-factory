"""Tests for the provider validation script helpers (no network, no paid call)."""

from __future__ import annotations

import asyncio
import importlib.util
import os
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

os.environ.setdefault("LITELLM_LOCAL_MODEL_COST_MAP", "True")


def _load_script() -> Any:
    path = Path(__file__).resolve().parents[2] / "scripts" / "validate_llm_provider.py"
    spec = importlib.util.spec_from_file_location("validate_llm_provider", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_estimate_cost_matches_sdk_catalog() -> None:
    module = _load_script()
    import litellm

    entry = litellm.model_cost["gpt-4o-mini"]
    expected = 1000 * entry["input_cost_per_token"] + 100 * entry["output_cost_per_token"]
    assert module.estimate_cost("gpt-4o-mini", 1000, 100) == expected


def test_estimate_cost_unknown_model_is_zero() -> None:
    module = _load_script()
    assert module.estimate_cost("not-a-model/nowhere", 10, 10) == 0.0


def test_is_fatal_flags_auth_and_quota() -> None:
    module = _load_script()

    class Unauthorized(Exception):
        status_code = 401

    class Generic(Exception):
        status_code = 500

    assert module.is_fatal(Unauthorized()) is True
    assert module.is_fatal(Generic()) is False


def test_usage_counts_reads_chat_and_responses_usage() -> None:
    module = _load_script()
    chat = SimpleNamespace(usage=SimpleNamespace(prompt_tokens=12, completion_tokens=3))
    responses = SimpleNamespace(usage=SimpleNamespace(input_tokens=7, output_tokens=2))
    assert module.usage_counts(chat) == (12, 3)
    assert module.usage_counts(responses) == (7, 2)


def test_call_result_flags_catalog_cost_gap() -> None:
    module = _load_script()
    response = SimpleNamespace(
        model="gpt-4o-mini",
        usage=SimpleNamespace(prompt_tokens=1000, completion_tokens=100),
    )
    result = module.call_result("chat", response, 10, "OK", 0.0)
    assert result["catalog_cost_usd"] > 0
    assert result["cost_gap"] is True


def test_sdk_cost_detail_reports_swallowed_error() -> None:
    module = _load_script()
    cost, error = module.sdk_cost_detail(SimpleNamespace(model="not-a-model/nowhere"))
    assert cost == 0.0
    assert error and "Error" in error


def test_call_budget_refuses_past_limit() -> None:
    module = _load_script()
    budget = module.CallBudget(1)
    budget.claim()
    with pytest.raises(module.CallBudgetError):
        budget.claim()


def test_redact_removes_secret_from_nested_report() -> None:
    module = _load_script()
    value = {"error": "prefix-secret-suffix", "items": ["secret"]}
    assert module.redact(value, "secret") == {
        "error": "prefix-[REDACTED]-suffix",
        "items": ["[REDACTED]"],
    }


def _settings(base_url: str = "https://example.invalid/v1", key: str = "test-key") -> Any:
    return SimpleNamespace(llm_base_url=base_url, llm_api_key=key)


def test_main_requires_explicit_model(monkeypatch: pytest.MonkeyPatch) -> None:
    module = _load_script()
    monkeypatch.setattr(module, "load_dotenv", lambda: None)
    monkeypatch.setattr(module, "get_settings", lambda: _settings())
    monkeypatch.delenv("LITELLM_PROBE_MODEL", raising=False)
    assert asyncio.run(module.main(["--skip-privacy"])) == 2


def test_main_requires_api_key(monkeypatch: pytest.MonkeyPatch) -> None:
    module = _load_script()
    monkeypatch.setattr(module, "load_dotenv", lambda: None)
    monkeypatch.setattr(module, "get_settings", lambda: _settings(key=""))
    assert asyncio.run(module.main(["--model", "fake/model", "--skip-privacy"])) == 2


def test_main_requires_backend(monkeypatch: pytest.MonkeyPatch) -> None:
    module = _load_script()
    monkeypatch.setattr(module, "load_dotenv", lambda: None)
    monkeypatch.setattr(module, "get_settings", lambda: _settings(base_url=""))
    assert asyncio.run(module.main(["--model", "fake/model", "--skip-privacy"])) == 2


def test_main_passes_the_call_budget_and_never_overspends(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module = _load_script()
    seen: list[str] = []

    async def fake_chat(*args: Any) -> dict[str, Any]:
        args[-1].claim()
        seen.append("chat")
        return {"surface": "chat", "status": "ok", "reported_cost_usd": 0.0}

    async def fake_responses(*args: Any) -> dict[str, Any]:
        args[-1].claim()
        seen.append("responses")
        return {"surface": "responses", "status": "ok", "reported_cost_usd": 0.0}

    async def fake_reasoning(*args: Any) -> dict[str, Any]:
        args[-1].claim()
        seen.append("reasoning")
        return {"surface": "reasoning", "status": "ok", "reported_cost_usd": 0.0}

    monkeypatch.setattr(module, "load_dotenv", lambda: None)
    monkeypatch.setattr(module, "get_settings", lambda: _settings())
    monkeypatch.setattr(module, "chat_surface", fake_chat)
    monkeypatch.setattr(module, "responses_surface", fake_responses)
    monkeypatch.setattr(module, "reasoning_surface", fake_reasoning)
    monkeypatch.setattr(module, "privacy_probe", lambda *args: {"status": 200})

    assert asyncio.run(module.main(["--model", "fake/model", "--max-calls", "2"])) == 0
    assert seen == ["chat", "responses"]
