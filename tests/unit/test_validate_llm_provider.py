"""Tests for the provider validation script helpers (no network, no paid call)."""

from __future__ import annotations

import importlib.util
from pathlib import Path
from types import SimpleNamespace
from typing import Any


def _load_script() -> Any:
    path = Path(__file__).resolve().parents[2] / "scripts" / "validate_llm_provider.py"
    spec = importlib.util.spec_from_file_location("validate_llm_provider", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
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
