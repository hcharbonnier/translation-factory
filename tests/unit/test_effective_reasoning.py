"""Resolver of effective reasoning (`roles.resolve_effective_reasoning`).

Covers: budget default (fraction of the effective ceiling, published bounds,
headroom), explicit values preserved, lowest published effort,
`toggle`/unknown without default, `thinking: false` without lever, and consistency with
`thinking_params` (the resolved values are exactly those sent).
"""

from __future__ import annotations

import pytest

from factory.llm.client import thinking_params
from factory.llm.roles import (
    DEFAULT_REASONING_BUDGET_FRACTION,
    ModelWindowLimits,
    RoleConfig,
    resolve_effective_reasoning,
)


def _resolve(
    role: RoleConfig,
    limits: ModelWindowLimits | None = None,
    options: dict[str, object] | None = None,
) -> RoleConfig:
    return resolve_effective_reasoning(role, limits or ModelWindowLimits(), options)


# --- `budget_tokens` profile ----------------------------------------------------


def test_budget_default_is_fraction_of_effective_cap() -> None:
    resolved = _resolve(
        RoleConfig(model="m"),
        ModelWindowLimits(max_output_tokens=10_000),
        {"type": "budget_tokens", "min": 1024, "max": 20_000},
    )
    assert DEFAULT_REASONING_BUDGET_FRACTION == 0.2
    assert resolved.reasoning_budget == 2_000
    assert resolved.reasoning_budget < 10_000, "headroom sous le plafond"


def test_budget_default_uses_smaller_role_cap() -> None:
    resolved = _resolve(
        RoleConfig(model="m", max_token=1_000),
        ModelWindowLimits(max_output_tokens=10_000),
        {"type": "budget_tokens"},
    )
    assert resolved.reasoning_budget == 200
    assert resolved.reasoning_budget < 1_000


def test_budget_default_uses_role_cap_when_model_output_absent() -> None:
    resolved = _resolve(
        RoleConfig(model="m", max_token=1_000),
        ModelWindowLimits(),
        {"type": "budget_tokens"},
    )
    assert resolved.reasoning_budget == 200


def test_budget_default_is_absent_when_role_cap_below_published_min() -> None:
    resolved = _resolve(
        RoleConfig(model="m", max_token=500),
        ModelWindowLimits(),
        {"type": "budget_tokens", "min": 1_024},
    )
    assert resolved.reasoning_budget is None, "le minimum publie depasse le plafond du role"


def test_budget_default_clamps_to_provider_min() -> None:
    resolved = _resolve(
        RoleConfig(model="m"),
        ModelWindowLimits(max_output_tokens=10_000),
        {"type": "budget_tokens", "min": 4_096, "max": 16_384},
    )
    assert resolved.reasoning_budget == 4_096


def test_budget_default_clamps_to_provider_max() -> None:
    resolved = _resolve(
        RoleConfig(model="m"),
        ModelWindowLimits(max_output_tokens=100_000),
        {"type": "budget_tokens", "min": 1_024, "max": 8_000},
    )
    assert resolved.reasoning_budget == 8_000
    assert resolved.reasoning_budget < 100_000


def test_budget_default_is_absent_without_any_cap() -> None:
    resolved = _resolve(
        RoleConfig(model="m"),
        ModelWindowLimits(),
        {"type": "budget_tokens", "min": 1_024},
    )
    assert resolved.reasoning_budget is None, "aucun plafond connu = aucun defaut invente"


def test_budget_default_is_absent_when_published_min_exceeds_cap() -> None:
    resolved = _resolve(
        RoleConfig(model="m", max_token=1_000),
        ModelWindowLimits(max_output_tokens=1_000),
        {"type": "budget_tokens", "min": 1_000},
    )
    assert resolved.reasoning_budget is None, "le minimum publie ne laisse aucun headroom"


def test_explicit_budget_is_never_overridden() -> None:
    resolved = _resolve(
        RoleConfig(model="m", reasoning_budget=12_345),
        ModelWindowLimits(max_output_tokens=10_000),
        {"type": "budget_tokens"},
    )
    assert resolved.reasoning_budget == 12_345


# --- `effort` profile -----------------------------------------------------------


def test_effort_default_is_lowest_published() -> None:
    resolved = _resolve(
        RoleConfig(model="m"),
        options={"type": "effort", "values": ["low", "medium", "high"]},
    )
    assert resolved.reasoning_effort == "low"


def test_effort_default_uses_rank_not_list_order() -> None:
    """The published order is not guaranteed ascending: the rank decides."""
    unordered = _resolve(
        RoleConfig(model="m"),
        options={"type": "effort", "values": ["high", "low", "max"]},
    )
    assert unordered.reasoning_effort == "low"

    minimal = _resolve(
        RoleConfig(model="m"),
        options={"type": "effort", "values": ["high", "minimal", "low"]},
    )
    assert minimal.reasoning_effort == "minimal"


def test_effort_default_prefers_a_non_none_value() -> None:
    resolved = _resolve(
        RoleConfig(model="m"),
        options={"type": "effort", "values": ["none", "low", "high"]},
    )
    assert resolved.reasoning_effort == "low"


def test_effort_default_falls_back_to_none() -> None:
    resolved = _resolve(
        RoleConfig(model="m"),
        options={"type": "effort", "values": ["none"]},
    )
    assert resolved.reasoning_effort == "none"


def test_effort_default_absent_without_published_values() -> None:
    resolved = _resolve(RoleConfig(model="m"), options={"type": "effort"})
    assert resolved.reasoning_effort is None


def test_explicit_effort_is_never_overridden() -> None:
    resolved = _resolve(
        RoleConfig(model="m", reasoning_effort="high"),
        options={"type": "effort", "values": ["low", "high"]},
    )
    assert resolved.reasoning_effort == "high"


# --- Profiles without budget, kill-switch ------------------------------------------


@pytest.mark.parametrize(
    "options",
    [{"type": "toggle"}, {"type": "unknown"}, None, {}],
)
def test_profiles_without_default_are_untouched(options: dict[str, object] | None) -> None:
    resolved = _resolve(
        RoleConfig(model="m"),
        ModelWindowLimits(max_output_tokens=10_000),
        options,
    )
    assert resolved.reasoning_budget is None
    assert resolved.reasoning_effort is None


@pytest.mark.parametrize(
    "options",
    [
        {"type": "budget_tokens", "min": 1_024},
        {"type": "effort", "values": ["low", "high"]},
    ],
)
def test_thinking_false_has_no_bound(options: dict[str, object]) -> None:
    resolved = _resolve(
        RoleConfig(model="m", thinking=False),
        ModelWindowLimits(max_output_tokens=10_000),
        options,
    )
    assert resolved.thinking is False
    assert resolved.reasoning_budget is None
    assert resolved.reasoning_effort is None


def test_thinking_false_clears_a_manually_set_bound() -> None:
    """Defensive kill-switch: a manually set bound is removed."""
    resolved = _resolve(
        RoleConfig(
            model="m",
            thinking=False,
            reasoning_effort="high",
            reasoning_budget=8_192,
        ),
        ModelWindowLimits(max_output_tokens=10_000),
        {"type": "budget_tokens"},
    )
    assert resolved.thinking is False
    assert resolved.reasoning_effort is None
    assert resolved.reasoning_budget is None
    assert resolved.spec == "m|thinking:off"


# --- Provenance and request -----------------------------------------------------


def test_effective_budget_enters_spec() -> None:
    resolved = _resolve(
        RoleConfig(model="m", max_token=10_000),
        ModelWindowLimits(max_output_tokens=10_000),
        {"type": "budget_tokens", "min": 1_024, "max": 16_384},
    )
    assert resolved.spec == "m|thinking:on|budget:2000|max_token:10000"


def test_effective_effort_enters_spec() -> None:
    resolved = _resolve(
        RoleConfig(model="m"),
        options={"type": "effort", "values": ["low", "high"]},
    )
    assert resolved.spec == "m|thinking:on|effort:low"


def test_thinking_params_send_resolved_effective_values() -> None:
    budget = _resolve(
        RoleConfig(model="m", max_token=10_000),
        ModelWindowLimits(max_output_tokens=10_000),
        {"type": "budget_tokens"},
    )
    assert thinking_params(budget) == {
        "thinking": {"type": "enabled", "budget_tokens": 2_000}
    }
    effort = _resolve(
        RoleConfig(model="m"),
        options={"type": "effort", "values": ["low", "high"]},
    )
    assert thinking_params(effort) == {"reasoning_effort": "low"}
