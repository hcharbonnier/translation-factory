"""Tests for the LLM roles model (in-memory config) and reasoning management.

The validation of configuration entries (types, bounds, `effort_ladder`,
`thinking: false` + lever...) lives on the database write side (`config_store`) and is
tested in `tests/unit/test_config_store.py` - there is no more file
loading (D-M29).
"""

import pytest

from factory.llm.roles import (
    DEFAULT_EFFORT_LADDER,
    ModelsConfig,
    ReasoningCompatibility,
    RoleConfig,
    RoleConfigError,
    ensure_effort_ladder_ordered,
    escalate_effort,
    reasoning_compatibility,
    reasoning_guard_blocks,
    without_thinking,
)


def test_spec_embeds_reasoning() -> None:
    """Invariant 6: the effective identifier (idempotency keys, provenance)
    changes with the reasoning settings - without a setting it equals `model`."""
    assert RoleConfig(model="m/x").spec == "m/x"
    assert RoleConfig(model="m/x", thinking=False).spec == "m/x|thinking:off"
    assert RoleConfig(model="m/x", thinking=True).spec == "m/x|thinking:on"
    eff = RoleConfig(model="m/x", thinking=True, reasoning_effort="high")
    assert eff.spec == "m/x|thinking:on|effort:high"
    specs = {
        RoleConfig(model="m/x", thinking=True, reasoning_effort=e).spec
        for e in ("low", "medium", "high", "xhigh")
    }
    assert len(specs) == 4


def test_effort_implies_thinking_in_spec() -> None:
    """`reasoning_effort` set without `thinking` equals `thinking: on` in the spec."""
    rc = RoleConfig(model="m/x", reasoning_effort="xhigh")
    assert rc.thinking is None
    assert rc.spec == "m/x|thinking:on|effort:xhigh"


def test_spec_embeds_max_token_or_omits_it() -> None:
    """`max_token` appears in the spec when set; a role without a reasoning
    setting does not invent one in the spec."""
    assert RoleConfig(model="m/t", max_token=4096).spec == "m/t|max_token:4096"
    assert RoleConfig(model="m/j").spec == "m/j"


def test_get_unknown_role() -> None:
    cfg = ModelsConfig(version=1, roles={"judge": RoleConfig(model="m/j")})
    with pytest.raises(RoleConfigError):
        cfg.get("translator")


def test_without_thinking_strips_levers() -> None:
    """The "no trace" variant cuts thinking, effort and budget (dedicated spec)."""
    base = RoleConfig(model="m/x", thinking=True, reasoning_effort="high", reasoning_budget=100)
    stripped = without_thinking(base)
    assert stripped.thinking is False
    assert stripped.reasoning_effort is None and stripped.reasoning_budget is None
    assert stripped.spec == "m/x|thinking:off"


def test_escalate_effort_scale() -> None:
    """C2.2: escalation scale None/low/mid -> high, high -> xhigh, xhigh unchanged."""
    for current in (None, "low", "mid"):
        cfg = RoleConfig(model="m/x", thinking=True, reasoning_effort=current)
        escalated, effort = escalate_effort(cfg)
        assert effort == "high"
        assert escalated.reasoning_effort == "high"
        assert escalated.model == "m/x" and escalated.max_token == cfg.max_token
    escalated, effort = escalate_effort(RoleConfig(model="m/x", reasoning_effort="high"))
    assert effort == "xhigh"
    assert escalated.spec == "m/x|thinking:on|effort:xhigh"
    at_top = RoleConfig(model="m/x", thinking=True, reasoning_effort="xhigh")
    assert escalate_effort(at_top) == (at_top, None), "xhigh est le plafond"


def test_escalate_effort_changes_spec() -> None:
    """Invariant 6: the escalated spec differs from the low pass -> different key."""
    base = RoleConfig(model="m/x")
    escalated, effort = escalate_effort(base)
    assert effort == "high"
    assert escalated.spec != base.spec
    assert escalated.spec == "m/x|thinking:on|effort:high"


def test_escalate_effort_steps_are_proportional() -> None:
    """F-9: `steps=2` targets the top of the scale, one notch at a time otherwise."""
    base = RoleConfig(model="m/x")
    escalated, effort = escalate_effort(base, steps=2)
    assert effort == "xhigh"
    assert escalated.spec == "m/x|thinking:on|effort:xhigh"

    from_mid, effort = escalate_effort(RoleConfig(model="m/x", reasoning_effort="mid"), steps=2)
    assert effort == "xhigh" and from_mid.reasoning_effort == "xhigh"

    from_high, effort = escalate_effort(RoleConfig(model="m/x", reasoning_effort="high"), steps=2)
    assert effort == "xhigh" and from_high.reasoning_effort == "xhigh"

    at_top = RoleConfig(model="m/x", thinking=True, reasoning_effort="xhigh")
    assert escalate_effort(at_top, steps=2) == (at_top, None), "le sommet reste un plafond"

    qwen = RoleConfig(
        model="m/x", reasoning_effort="low", effort_ladder=("low", "mid", "xhigh")
    )
    assert escalate_effort(qwen, steps=2)[1] == "xhigh", "l'échelle du rôle prime"



def test_escalate_effort_respects_thinking_kill_switch() -> None:
    """Explicit `thinking: false`: operator kill-switch, never overridden."""
    off = RoleConfig(model="m/x", thinking=False)
    assert escalate_effort(off) == (off, None)
    assert escalate_effort(off)[0].spec == "m/x|thinking:off"


def test_effort_ladder_default_is_historical_scale() -> None:
    """Default `[low, mid, high, xhigh]` (historical scale)."""
    assert RoleConfig(model="m/t").effort_ladder == DEFAULT_EFFORT_LADDER


def test_effort_ladder_accepts_provider_vocabulary() -> None:
    """D-M21: the vocabulary is the provider's - no homegrown list;
    strict monotonicity is still required (`ensure_effort_ladder_ordered`)."""
    ensure_effort_ladder_ordered("translator", ["thinking-a", "thinking-b"])
    with pytest.raises(RoleConfigError, match="strictement croissant"):
        ensure_effort_ladder_ordered("translator", ["xhigh", "low"])


def test_escalate_effort_qwen_ladder_skips_high() -> None:
    """Qwen3 ladder `[low, mid, xhigh]`: "high" (sometimes refused by the chat
    templates) is never targeted - chain low -> mid -> xhigh."""
    ladder = ("low", "mid", "xhigh")
    expectations: dict[str | None, str | None] = {
        None: "mid",
        "low": "mid",
        "mid": "xhigh",
        "high": "xhigh",
        "xhigh": None,
    }
    for current, target in expectations.items():
        cfg = RoleConfig(model="m/x", thinking=True, reasoning_effort=current, effort_ladder=ladder)
        escalated, effort = escalate_effort(cfg)
        assert effort == target, f"effort {current!r} → {effort!r}"
        assert effort != "high", "« high » est exclu du ladder Qwen"
        if target is None:
            assert escalated == cfg, "au sommet : config inchangée"
        else:
            assert escalated.reasoning_effort == target


def test_effort_ladder_default_ladder_targets_high() -> None:
    """Default ladder: hard window -> `high`, then `xhigh` (historical
    scale preserved)."""
    expectations: dict[str | None, str | None] = {
        None: "high",
        "low": "high",
        "mid": "high",
        "high": "xhigh",
        "xhigh": None,
    }
    for current, target in expectations.items():
        cfg = RoleConfig(model="m/x", thinking=True, reasoning_effort=current)
        assert escalate_effort(cfg)[1] == target, f"effort {current!r} → {target!r}"


def test_output_mode_in_spec() -> None:
    """Invariant 6: changing the output transport changes the spec -> different key."""
    assert RoleConfig(model="m/x").spec == "m/x"
    assert RoleConfig(model="m/x", output_mode="tool_call").spec == "m/x"
    assert RoleConfig(model="m/x", output_mode="json_schema").spec == "m/x|output:json_schema"
    assert RoleConfig(model="m/x", output_mode="auto").spec == "m/x|output:auto"


def test_temperature_in_spec_only_when_set() -> None:
    """F-9: a set temperature changes the request, hence the spec (invariant 6)."""
    assert RoleConfig(model="m/x").spec == "m/x"
    assert RoleConfig(model="m/x", temperature=0.2).spec == "m/x|temp:0.2"
    assert RoleConfig(model="m/x", temperature=1.0).spec == "m/x|temp:1"


def test_effort_ladder_not_in_spec() -> None:
    """The ladder does not change the request: absent from the spec (invariant 6)."""
    plain = RoleConfig(model="m/x", thinking=True, reasoning_effort="mid")
    qwen = RoleConfig(
        model="m/x", thinking=True, reasoning_effort="mid", effort_ladder=("low", "mid", "xhigh")
    )
    assert plain.spec == qwen.spec == "m/x|thinking:on|effort:mid"


def test_reasoning_compatibility_classification() -> None:
    """Hard budget, indicative effort, reliable toggle, imposed/unknown incompatible."""
    budget = reasoning_compatibility({"type": "budget_tokens", "min": 1024})
    assert budget.status == "compatible" and budget.hard_bound is True
    assert budget.can_disable is True
    assert budget.bound_kind == "hard"
    assert budget.can_bound_reasoning is True
    assert budget.as_dict()["bound_kind"] == "hard"
    assert budget.as_dict()["can_bound_reasoning"] is True

    effort = reasoning_compatibility({"type": "effort", "values": ["low", "high"]})
    assert effort.status == "indicative" and effort.hard_bound is False
    assert effort.can_disable is True
    assert effort.bound_kind == "indicative"
    assert effort.can_bound_reasoning is False

    # A bounded but non-disableable profile stays bounded; `can_disable` says so.
    mandatory_budget = reasoning_compatibility(
        {"type": "budget_tokens", "mandatory": True}
    )
    assert mandatory_budget.status == "compatible"
    assert mandatory_budget.hard_bound is True
    assert mandatory_budget.can_disable is False
    assert mandatory_budget.bound_kind == "hard"
    mandatory_effort = reasoning_compatibility({"type": "effort", "mandatory": True})
    assert mandatory_effort.status == "indicative"
    assert mandatory_effort.can_disable is False
    assert mandatory_effort.bound_kind == "indicative"

    # A toggle is `on_off`: the kill-switch exists, but activated thinking
    # is not bounded - the model is never described as "bounded".
    toggle = reasoning_compatibility({"type": "toggle"})
    assert toggle.status == "compatible"
    assert toggle.bound_kind == "on_off"
    assert toggle.can_bound_reasoning is False

    for options in (
        {"type": "toggle", "mandatory": True},
        {"type": "toggle", "mandatory": 1},
        {"type": "toggle", "mandatory": "true"},
        {"type": "toggle", "can_disable": False},
        {"type": "toggle", "disable": False},
        # Contradictions: any published refusal wins, never a false compatible.
        {"type": "toggle", "mandatory": True, "can_disable": True},
        {"type": "toggle", "mandatory": False, "can_disable": False},
    ):
        compat = reasoning_compatibility(options)
        assert compat.status == "incompatible", options
        assert compat.reason == "reasoning_mandatory", options
        assert compat.can_disable is False
        assert compat.bound_kind == "none", options

    unknown = reasoning_compatibility(None)
    assert unknown.status == "incompatible" and unknown.reason == "unknown"
    assert unknown.bound_kind == "none"
    assert reasoning_compatibility({"type": "other"}).reason == "unknown"


def test_reasoning_guard_policy() -> None:
    """Policy: explicit request blocked on unknown profile, inheritance tolerated.

    `thinking=None` sends no lever: it is a provider inheritance, not
    an explicit request. Blocking it would refuse all existing
    assignments on a model without metadata (manual/local model). The guard
    therefore blocks as soon as reasoning is really requested, and always an
    imposed reasoning.
    """
    unknown = reasoning_compatibility(None)
    mandatory = reasoning_compatibility({"type": "toggle", "mandatory": True})
    effort = reasoning_compatibility({"type": "effort"})

    def blocks(
        compat: ReasoningCompatibility,
        thinking: bool | None,
        effort_value: str | None = None,
        budget: int | None = None,
    ) -> bool:
        return reasoning_guard_blocks(
            compat,
            thinking=thinking,
            reasoning_effort=effort_value,
            reasoning_budget=budget,
        )

    assert blocks(unknown, None) is False
    assert blocks(unknown, False) is False
    assert blocks(unknown, True) is True
    assert blocks(unknown, None, effort_value="high") is True
    assert blocks(unknown, None, budget=4096) is True

    assert blocks(mandatory, None) is True
    assert blocks(mandatory, False) is True

    assert blocks(effort, True) is False
    assert blocks(reasoning_compatibility({"type": "budget_tokens"}), True) is False
