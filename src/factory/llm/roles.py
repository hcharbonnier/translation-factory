"""In-memory model of LLM roles: role -> model + reasoning + caps.

The effective configuration comes from the database (`factory.llm.config_store`, D-M1);
the webui is its only editor - there is no model configuration file
(D-M29). The `fallback` keys no longer exist (appendix 1a: the fallback
model is removed - we want certainty about the model used).

Reasoning management (hybrid models such as Qwen3), per role:
- `thinking: true|false` - thinking enabled / cut for the role's calls;
- `reasoning_effort: low | mid | high | xhigh` - reasoning effort; set
  without `thinking`, it means `thinking: true`; `thinking: false` +
  `reasoning_effort` is refused by the configuration validation;
- `effort_ladder: [tiers...]` - escalation ladder of hard windows
  (`escalate_effort`): strictly increasing list of at least 2 tiers,
  default `[low, mid, high, xhigh]`; escalation targets the second-to-last tier
  then the last. The Qwen3 family (chat templates low/medium/xhigh, "high"
  sometimes refused) uses `[low, mid, xhigh]`;
- `max_token: <integer > 0>` - output token cap of the role's calls
  (`max_tokens` field of the request); absent: no cap sent to the backend;
- `output_mode: tool_call | json_schema | auto` - transport of the structured
  output: function calling (`tools` + `tool_choice`) or constrained JSON
  response (`response_format: json_schema`), same strict schema in both
  cases. `auto` tries `json_schema` and falls back to `tool_call` if the backend
  refuses the `response_format` field. Default: `tool_call` (historical) - a
  model that cannot emit a *tool call* writes the call in text, **loops
  without stopping** and saturates the backend context (invariant 4: structured
  output must be *reliable*, not merely constrained).

These settings are carried by the **role** (operator decision, migration `0030`):
two roles sharing the same model can think differently. The published
profile of the model (`reasoning_options`) remains the source of allowed values and
bounds the choice.

**Invariant 5 (judge from another family) = admin responsibility (D-M9)**:
no more detection or blocking in the code (appendix 1b); the methodological
reminder lives in the guide card of the `judge` role (appendix 2).
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import Any

#: "Second chance" role: guided re-translation of flagged segments with
#: a dedicated, stronger model, before publication (design decision,
#: `docs/rapport.md` section 6). Short, no collision with `reviewer` (review of the
#: pre-pass naming). Its `spec` enters the idempotency keys
#: `second_chance_key` (`translation/repair.py`) and it is journaled as is
#: in `llm_calls.role`.
SECOND_CHANCE_ROLE = "second_chance_translator"

#: Default temperature of the translation roles (F-9, T11): low, for a
#: stable and reproducible output. The other roles keep the historical
#: call value (0.0) as long as the admin has set nothing. An explicit value in the database
#: (`llm_roles.temperature`) takes precedence; `None` falls back to this role default.
DEFAULT_ROLE_TEMPERATURES: dict[str, float] = {
    "translator": 0.2,
    SECOND_CHANCE_ROLE: 0.2,
}

#: Structured output transports (invariant 4: "structured output in JSON schema").
#:
#: - `tool_call` - function calling (`tools` + `tool_choice`): the response comes back in
#:   `tool_calls[*].function.arguments`. Requires the model to emit a *tool call*.
#: - `json_schema` - constrained JSON response (`response_format: json_schema`): the backend
#:   constrains the decoder to the **same** strict schema and returns the JSON in `content`.
#:   Requires no *tool call* - a model that writes the call in text and loops without
#:   stopping (measured on the `judge` role) remains usable.
#: - `auto` - `json_schema` first, automatic fallback to `tool_call` if the backend
#:   refuses the `response_format` field (delivery degradation, not contract).
OUTPUT_MODES: tuple[str, ...] = ("tool_call", "json_schema", "auto")

#: Default transport: function calling (historical behavior).
DEFAULT_OUTPUT_MODE = "tool_call"

# Default escalation ladder (historical behavior of `escalate_effort`):
# a hard window targets `high`, then `xhigh`. Configurable per role via
# `effort_ladder` (role setting) - see `escalate_effort`.
DEFAULT_EFFORT_LADDER: tuple[str, ...] = ("low", "mid", "high", "xhigh")


class RoleConfigError(ValueError):
    pass


@dataclass(frozen=True)
class RoleConfig:
    model: str
    thinking: bool | None = None
    reasoning_effort: str | None = None
    reasoning_budget: int | None = None
    max_token: int | None = None
    #: Role temperature (F-9, T11). `None` = no setting: the caller
    #: keeps the historical value (0.0), except for a role default
    #: (`DEFAULT_ROLE_TEMPERATURES`, resolved when loading the database). The
    #: constraint of reasoning models (GPT-5+ family) is applied at
    #: request time by `llm.client._request_temperature`: a
    #: temperature != 1 there is brought back to 1 while thinking is active.
    temperature: float | None = None
    effort_ladder: tuple[str, ...] = DEFAULT_EFFORT_LADDER
    output_mode: str = DEFAULT_OUTPUT_MODE
    # Backend that served the request (`llm_backends.id`, stable id `bk_...`, D-M8):
    # present, it prefixes the `spec` - two backends serving the same model name
    # are two different requests (invariant 6); `None` = call without an attached
    # backend (tests, direct paths).
    backend_id: str | None = None

    @property
    def spec(self) -> str:
        """Effective role identifier: model + behavior settings.

        For idempotency keys and provenance (invariant 6): changing
        `thinking`/`reasoning_effort`/`reasoning_budget`/`max_token`/`output_mode`
        changes the identifier -> segments already processed by the role are
        invalidated and reprocessed, as in a build. Without a setting: identical
        to the `model` (backward compatibility). `temperature` (F-9) enters the
        spec only when it is **set** (`None` = historical call
        behavior): an explicit value changes the request, hence the key.

        Each component appears only if it changes the request: `thinking:on`
        when it is set (or a `reasoning_effort`/`reasoning_budget`
        implies it), never for a role that sends no reasoning
        lever. `effort_ladder` is excluded: it drives the escalation of
        hard windows, not the request.

        `output_mode` is mentioned only if it differs from the default (`tool_call`):
        the structured output transport is part of the request
        contract (same schema, different decoding constraint). The automatic
        fallback `auto -> tool_call`, however, is a delivery degradation
        (like the timeout): it does not enter the `spec`.

        With a `backend_id` (D-M8), the first component is
        `<backend_id>:<model>`: renaming a backend invalidates nothing (the id is
        stable), changing backend invalidates (different request).
        """
        head = f"{self.backend_id}:{self.model}" if self.backend_id else self.model
        parts = [head]
        levers = (self.reasoning_effort, self.reasoning_budget)
        if self.thinking is not None or any(lever is not None for lever in levers):
            parts.append(f"thinking:{'off' if self.thinking is False else 'on'}")
        if self.reasoning_effort is not None:
            parts.append(f"effort:{self.reasoning_effort}")
        if self.reasoning_budget is not None:
            parts.append(f"budget:{self.reasoning_budget}")
        if self.max_token is not None:
            parts.append(f"max_token:{self.max_token}")
        if self.temperature is not None:
            parts.append(f"temp:{self.temperature:g}")
        if self.output_mode != DEFAULT_OUTPUT_MODE:
            parts.append(f"output:{self.output_mode}")
        return "|".join(parts)


def positive_int(value: Any) -> int | None:
    """Strictly positive integer; `bool` is explicitly excluded."""
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else None


@dataclass(frozen=True)
class ModelWindowLimits:
    """Published limits of a model, pinned with the role configuration.

    `context_window` is the value editable by the admin; the other metadata
    comes from the provider/LiteLLM card. These are technical caps:
    windowing applies its own margins and quality bounds to them.
    """

    context_window: int | None = None
    max_output_tokens: int | None = None
    default_reasoning_effort: str | None = None

    def to_dict(self) -> dict[str, object]:
        return {
            "context_window": self.context_window,
            "max_output_tokens": self.max_output_tokens,
            "default_reasoning_effort": self.default_reasoning_effort,
        }


#: Fraction of the effective output cap kept as the default reasoning budget
#: (profile `budget_tokens`) when the user has set no bound.
#: 0.2 (20 %) leaves most of the window to the response and stays
#: strictly under the cap; see `resolve_effective_reasoning`.
DEFAULT_REASONING_BUDGET_FRACTION = 0.2

#: Statuses of the reasoning guard (invariant 4: reliable and bounded output).
#:
#: - `compatible`: the provider exposes a usable bound (hard budget or
#:   on/off switch that honors the kill-switch);
#: - `indicative`: the provider exposes only an effort, a **soft** bound:
#:   the role remains usable, but the guard reports it as not hard;
#: - `incompatible`: no usable bound (unknown profile, or imposed reasoning
#:   that ignores `thinking: false`).
REASONING_COMPATIBLE = "compatible"
REASONING_INDICATIVE = "indicative"
REASONING_INCOMPATIBLE = "incompatible"

#: Stable reasons (the UI translates them, the backend uses them for the message).
REASONING_REASON_BUDGET = "budget_tokens"
REASONING_REASON_EFFORT = "effort_indicative"
REASONING_REASON_TOGGLE = "toggle"
REASONING_REASON_MANDATORY = "reasoning_mandatory"
REASONING_REASON_UNKNOWN = "unknown"

#: Nature of the reasoning bound - single vocabulary shared by backend/UI.
#:
#: - `hard`: token budget (a **hard**, graduated bound);
#: - `indicative`: effort only (a **soft** bound, non-capping);
#: - `on_off`: reliable on/off switch (kill-switch available, no graduated
#:   bound: enabled thinking is **not** capped);
#: - `none`: no usable bound (unknown profile, imposed reasoning).
#:
#: `hard_bound` remains exposed for backward compatibility; `can_bound_reasoning`
#: is the only "graduated bound" flag (true only for `hard`).
BOUND_KIND_HARD = "hard"
BOUND_KIND_INDICATIVE = "indicative"
BOUND_KIND_ON_OFF = "on_off"
BOUND_KIND_NONE = "none"


@dataclass(frozen=True)
class ReasoningCompatibility:
    """Classification of a published profile with respect to the reasoning bound.

    Single source of the rule, shared by the save validation
    (`config_store`) and the catalogue exposure (webui): a model that cannot
    bound its reasoning must be visible as such, and a role that
    would request that reasoning must be refused.

    `bound_kind` carries the common vocabulary (`hard`, `indicative`, `on_off`,
    `none`): a `toggle` profile is `on_off`, **never** "bounded", even if the
    kill-switch makes it compatible. `can_bound_reasoning` is true only for a
    **graduated** bound (`hard`).
    """

    status: str
    profile: str | None
    hard_bound: bool
    can_disable: bool
    reason: str
    bound_kind: str = BOUND_KIND_NONE

    @property
    def compatible(self) -> bool:
        return self.status != REASONING_INCOMPATIBLE

    @property
    def can_bound_reasoning(self) -> bool:
        return self.bound_kind == BOUND_KIND_HARD

    def as_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "profile": self.profile,
            "hard_bound": self.hard_bound,
            "can_disable": self.can_disable,
            "reason": self.reason,
            "bound_kind": self.bound_kind,
            "can_bound_reasoning": self.can_bound_reasoning,
        }


def _reasoning_refuses_disable(reasoning_options: dict[str, Any]) -> bool:
    """Does the provider explicitly refuse disabling reasoning?

    Any published refusal wins: `mandatory` read by truth (bool, 1, non-empty
    string), `can_disable: false` or `disable: false`. Contradictory fields
    therefore can never produce a false compatible.
    """
    return (
        bool(reasoning_options.get("mandatory"))
        or reasoning_options.get("can_disable") is False
        or reasoning_options.get("disable") is False
    )


def reasoning_compatibility(
    reasoning_options: dict[str, Any] | None,
) -> ReasoningCompatibility:
    """Classify a model's published profile (budget / effort / toggle / unknown).

    Rules (documented in the interface):

    - `budget_tokens` -> `compatible`, **hard** bound;
    - `effort` -> `indicative`: the level steers reasoning without
      capping it (assumed degradation, reported in the UI);
    - `toggle` -> `compatible` if disabling is possible, otherwise
      `incompatible` (`mandatory: true`, `can_disable: false` or
      `disable: false` published by the provider). A `toggle` without a published refusal
      is assumed disableable (the provider publishes only on/off); an explicit
      refusal always wins, including against a contradictory field;
    - absent or unknown profile -> `incompatible` (reason `unknown`).

    `None`/`unknown` is **not** an unconditional refusal: the validation only
    blocks if the role actually requests reasoning (see
    `reasoning_guard_blocks`), which preserves existing assignments that
    enable nothing.
    """
    if not isinstance(reasoning_options, dict):
        return ReasoningCompatibility(
            status=REASONING_INCOMPATIBLE,
            profile=None,
            hard_bound=False,
            can_disable=False,
            reason=REASONING_REASON_UNKNOWN,
            bound_kind=BOUND_KIND_NONE,
        )
    profile = reasoning_options.get("type")
    if profile == "budget_tokens":
        return ReasoningCompatibility(
            status=REASONING_COMPATIBLE,
            profile=profile,
            hard_bound=True,
            can_disable=not _reasoning_refuses_disable(reasoning_options),
            reason=REASONING_REASON_BUDGET,
            bound_kind=BOUND_KIND_HARD,
        )
    if profile == "effort":
        return ReasoningCompatibility(
            status=REASONING_INDICATIVE,
            profile=profile,
            hard_bound=False,
            can_disable=not _reasoning_refuses_disable(reasoning_options),
            reason=REASONING_REASON_EFFORT,
            bound_kind=BOUND_KIND_INDICATIVE,
        )
    if profile == "toggle":
        # Any published risk wins: `mandatory` is read by truth (bool, 1,
        # non-empty string) and an explicitly refused disabling
        # (`can_disable: false`, `disable: false`) is enough. Contradictory
        # fields therefore can never produce a false compatible.
        mandatory = _reasoning_refuses_disable(reasoning_options)
        if mandatory:
            return ReasoningCompatibility(
                status=REASONING_INCOMPATIBLE,
                profile=profile,
                hard_bound=False,
                can_disable=False,
                reason=REASONING_REASON_MANDATORY,
                bound_kind=BOUND_KIND_NONE,
            )
        return ReasoningCompatibility(
            status=REASONING_COMPATIBLE,
            profile=profile,
            hard_bound=False,
            can_disable=True,
            reason=REASONING_REASON_TOGGLE,
            bound_kind=BOUND_KIND_ON_OFF,
        )
    return ReasoningCompatibility(
        status=REASONING_INCOMPATIBLE,
        profile=profile if isinstance(profile, str) else None,
        hard_bound=False,
        can_disable=False,
        reason=REASONING_REASON_UNKNOWN,
        bound_kind=BOUND_KIND_NONE,
    )


def reasoning_requested(
    thinking: bool | None,
    reasoning_effort: str | None,
    reasoning_budget: int | None,
) -> bool:
    """Does the role explicitly request reasoning?

    `thinking: true`, an effort or a budget set the request. `thinking: None`
    (provider inheritance) is not an explicit request: existing assignments
    that set nothing remain valid. A profile that **imposes** reasoning
    is handled separately (it cannot be disabled).
    """
    return thinking is True or reasoning_effort is not None or reasoning_budget is not None


def reasoning_guard_blocks(
    compat: ReasoningCompatibility,
    *,
    thinking: bool | None,
    reasoning_effort: str | None,
    reasoning_budget: int | None,
) -> bool:
    """Must the save be refused for this model and this choice?

    **Imposed** reasoning is always incompatible (the kill-switch is
    ignored). An unknown profile blocks only if the role requests reasoning.
    """
    if compat.status != REASONING_INCOMPATIBLE:
        return False
    if compat.reason == REASONING_REASON_MANDATORY:
        return True
    return reasoning_requested(thinking, reasoning_effort, reasoning_budget)


def resolve_effective_reasoning(
    role: RoleConfig,
    limits: ModelWindowLimits,
    reasoning_options: dict[str, Any] | None,
) -> RoleConfig:
    """Resolve the effective reasoning of a role (sent levers and `spec`).

    A role that enables reasoning without an explicit bound must send a
    safe value: otherwise the planner reserves a budget the request
    does not send (judge) or reserves none (translation), and the `spec` does not
    reflect what actually leaves. Rules, per published profile:

    - `thinking: false` -> no lever (operator kill-switch);
    - explicit `reasoning_budget` -> kept as is (never overwritten);
    - `budget_tokens` profile without budget -> default
      `DEFAULT_REASONING_BUDGET_FRACTION * effective cap`, bounded by the
      published `[min, max]` and strictly under the effective cap;
    - `effort` profile without effort -> smallest published tier (a tier other
      than `none` is preferred);
    - `toggle`/unknown profile -> no default (on/off only).

    Pure function: it reads neither the database nor the network, and only applies
    before the `spec` computation (provenance and idempotency key).
    """
    if role.thinking is False:
        # Operator kill-switch: no lever, even if a hand-built config
        # carries a bound (the save validation already forbids it).
        if role.reasoning_effort is None and role.reasoning_budget is None:
            return role
        return replace(role, reasoning_effort=None, reasoning_budget=None)
    profile = reasoning_options.get("type") if isinstance(reasoning_options, dict) else None
    if profile == "budget_tokens":
        if role.reasoning_budget is not None:
            return role
        budget = _default_reasoning_budget(role, limits, reasoning_options)
        return role if budget is None else replace(role, reasoning_budget=budget)
    if profile == "effort":
        if role.reasoning_effort is not None:
            return role
        effort = _default_reasoning_effort(reasoning_options)
        return role if effort is None else replace(role, reasoning_effort=effort)
    return role


def _option_int(options: dict[str, Any] | None, key: str) -> int | None:
    """Published integer of a profile option (`min`/`max`), `bool` excluded."""
    value = options.get(key) if isinstance(options, dict) else None
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value


def _default_reasoning_budget(
    role: RoleConfig, limits: ModelWindowLimits, options: dict[str, Any] | None
) -> int | None:
    """Default reasoning budget (`budget_tokens` profile).

    Effective cap = `min(published max_output_tokens, role max_token)` (the
    role cap is ignored if absent). Without a known cap, no
    default is invented. The result is bounded by the published `[min, max]` then
    brought strictly under the cap (headroom); a published minimum >= the
    cap makes the default impossible and returns `None`.
    """
    caps = [
        value
        for value in (positive_int(limits.max_output_tokens), positive_int(role.max_token))
        if value is not None
    ]
    if not caps:
        return None
    cap = min(caps)
    budget = int(cap * DEFAULT_REASONING_BUDGET_FRACTION)
    low = _option_int(options, "min")
    high = _option_int(options, "max")
    if low is not None and budget < low:
        budget = low
    if high is not None and budget > high:
        budget = high
    if budget <= 0 or budget >= cap:
        return None
    return budget


def _default_reasoning_effort(options: dict[str, Any] | None) -> str | None:
    """Smallest published tier (a tier other than `none` preferred).

    The lowest is chosen by rank (`_effort_rank`), not by position in the
    list: the published order is not guaranteed ascending. A tier other than
    `none` is preferred as soon as one exists; without a published list, no
    default.
    """
    values = options.get("values") if isinstance(options, dict) else None
    if not isinstance(values, list) or not values:
        return None
    published = [value for value in values if isinstance(value, str)]
    if not published:
        return None
    candidates = [value for value in published if value != "none"] or published
    return min(candidates, key=_effort_rank)


@dataclass(frozen=True)
class ModelsConfig:
    version: int
    roles: dict[str, RoleConfig]
    # Active dev/test override (D-M13): all roles target the same model.
    # `json_mode` is disabled in this case (the dev/test model is a reasoning
    # model) - `build_gateway` relies on this flag, never on a
    # second read point of the override.
    dev_override: bool = False
    #: Metadata resolved at the same time as the roles, never re-read mid-call.
    window_limits: dict[str, ModelWindowLimits] = field(default_factory=dict)

    def get(self, role: str) -> RoleConfig:
        try:
            return self.roles[role]
        except KeyError as exc:
            raise RoleConfigError(
                f"rôle inconnu ou non configuré : {role} — assignez un modèle dans la webui (écran Modèles)"
            ) from exc


def without_thinking(cfg: RoleConfig) -> RoleConfig:
    """Role config with **thinking cut** - fallback variant of a call.

    The remedy for a reasoning-trace loop (invariant 4: structured output
    must be *reliable*): the same question, asked without a trace. The
    `spec` changes (`thinking:off`): the fallback therefore carries **its own
    idempotency key** (invariant 6) - it is a *different call*, not a replay.

    Effort and budget are removed with thinking: the combination
    `thinking: false` + `reasoning_effort` is refused by the configuration
    validation, it cannot be introduced by a fallback.
    """
    return replace(cfg, thinking=False, reasoning_effort=None, reasoning_budget=None)


def escalate_effort(role: RoleConfig, *, steps: int = 1) -> tuple[RoleConfig, str | None]:
    """Escalate a role's reasoning effort for a hard window (C2.2).

    The ladder is the role's (`effort_ladder`, default
    `low -> mid -> high -> xhigh`): a hard window targets the second-to-last tier
    of the ladder, the next one the last. With the default, this reproduces exactly
    the historical ladder `None`/`low`/`mid` -> `high`, `high` -> `xhigh`. A ladder
    without "high" (Qwen3 family: chat templates low/medium/xhigh, where "high"
    may be refused with a 4xx) therefore avoids targeting a tier the backend
    would refuse - e.g. `[low, mid, xhigh]` gives `low -> mid -> xhigh`.
    Explicit `thinking: false` is an operator kill-switch: no escalation,
    thinking is not re-enabled behind its back. A profile without a ladder
    (empty ladder: `toggle`/`budget_tokens`, D-M20) does not escalate either.
    Returns the escalated config (`replace`: the spec changes, invariant 6) and
    the effort to pass to the call via `gateway.complete(reasoning_effort=...)`;
    `(role, None)` if there is nothing to do.

    `steps` (F-9) makes escalation **proportional**: 1 step = historical
    behavior (second-to-last tier then last), 2 steps = target the top
    directly (a window whose hard segments weigh half). The top
    remains a cap: beyond it, the config is returned unchanged.
    """
    if role.thinking is False:
        return role, None
    if len(role.effort_ladder) < 2:
        return role, None
    target = _escalation_target(role.reasoning_effort, role.effort_ladder, max(1, steps))
    if target is None:
        return role, None
    return replace(role, reasoning_effort=target), target


#: Effort ranks for escalation when the current tier is off the ladder:
#: usual provider order (the homegrown vocabulary is no longer a validation
#: constraint - D-M21 - but remains a comparison rank for escalation).
_RANK_HINTS: dict[str, float] = {
    "minimal": -1.0,
    "none": -1.0,
    "low": 0.0,
    "mid": 1.0,
    "medium": 1.0,
    "high": 2.0,
    "xhigh": 3.0,
    "x-high": 3.0,
    "max": 4.0,
}
#: Unknown tier: intermediate rank (between `mid` and `high`).
_RANK_UNKNOWN = 1.5


def _effort_rank(value: str) -> float:
    return _RANK_HINTS.get(value, _RANK_UNKNOWN)


def _escalation_target(current: str | None, ladder: tuple[str, ...], steps: int) -> str | None:
    """Target tier after `steps` escalation steps (F-9, `escalate_effort`).

    The first step targets the second-to-last tier (`ladder[-2]`, historical
    behavior); the following ones climb one tier, up to the top. `current`
    off the ladder is located by `_RANK_HINTS` (provider vocabulary, D-M16).
    `None` returned = top reached, nothing to escalate.
    """
    if len(ladder) < 2:
        return None
    hard_idx = len(ladder) - 2
    top_idx = len(ladder) - 1
    if current is None:
        start = hard_idx
    elif current in ladder:
        idx = ladder.index(current)
        if idx >= top_idx:
            return None
        start = max(idx + 1, hard_idx)
    else:
        rank = _effort_rank(current)
        found = next(
            (i for i, value in enumerate(ladder) if _effort_rank(value) > rank),
            None,
        )
        if found is None:
            return None
        start = max(found, hard_idx)
    return ladder[min(start + max(1, steps) - 1, top_idx)]


def ensure_effort_ladder_ordered(role: str, ladder: Any) -> None:
    """Strict monotonicity of the ladder according to the usual effort order (D-M21).

    **Single** rule shared by the configuration validation
    (`config_store._check_effort_ladder`): a ladder accepted by one is
    valid for escalation (`escalate_effort`). Unknown values remain
    accepted (provider vocabulary takes precedence) and are compared via
    `_effort_rank`.
    """
    ranks = [_effort_rank(item) for item in ladder]
    if len(set(ranks)) == len(ranks) and ranks != sorted(ranks):
        raise RoleConfigError(
            f"rôle `{role}` : `effort_ladder` doit être strictement croissant : {list(ladder)!r}"
        )
