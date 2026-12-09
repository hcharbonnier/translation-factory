"""Reasoning levers of an out-of-pipeline proposal (D-J35, C2.2).

A proposal (alternative text of a segment, name variants) substitutes
**in memory** the role's model for a single call: the stored configuration of the
role is never modified (D-M1/D-M12). This module isolates the
compatibility rule between the role's levers and the published profile of the chosen
model, shared by the review (`review.py`) and the multi-model synonym assistant.

`proposal_reasoning` is pure (no I/O); `build_proposal_config` reads the
published limits of the chosen model and applies the effective reasoning
(`resolve_effective_reasoning`) before computing the `spec` - provenance and
idempotency key therefore carry what actually leaves (invariant 6).
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from factory.llm.config_store import resolve_model_window_limits
from factory.llm.roles import RoleConfig, resolve_effective_reasoning


def proposal_reasoning(
    options: dict[str, Any] | None, base: RoleConfig
) -> tuple[bool | None, str | None, int | None, bool, str | None, bool]:
    """Reasoning levers compatible with the published profile of the chosen model.

    Returns ``(thinking, effort, budget, fallback, note, allow_escalation)``.
    The stored role keeps its parameters: the override lives only for the proposal
    call. If a configured lever is not supported by the profile
    (`toggle`, `effort`, `budget_tokens`), it is never sent: the proposal
    leaves **without reasoning** and `fallback` says so in the response.
    `allow_escalation` stays false outside the `effort`/free profile, so as not to
    reintroduce a `reasoning_effort` through window escalation (C2.2).
    """
    if base.thinking is False:
        return False, None, None, False, None, False
    has_levers = (
        base.thinking is not None
        or base.reasoning_effort is not None
        or base.reasoning_budget is not None
    )
    if not isinstance(options, dict) or options.get("type") is None:
        return (
            False,
            None,
            None,
            has_levers,
            (
                "profil de raisonnement non publie, proposition sans raisonnement"
                if has_levers
                else None
            ),
            False,
        )
    profile_type = options.get("type")
    if profile_type == "toggle":
        if base.reasoning_effort is not None or base.reasoning_budget is not None:
            return (
                False,
                None,
                None,
                True,
                "profil toggle : effort/budget incompatibles, proposition sans raisonnement",
                False,
            )
        return base.thinking, None, None, False, None, False
    if profile_type == "effort":
        if base.reasoning_budget is not None:
            return (
                False,
                None,
                None,
                True,
                "profil effort : budget incompatible, proposition sans raisonnement",
                False,
            )
        values = options.get("values")
        if (
            base.reasoning_effort is not None
            and isinstance(values, list)
            and values
            and base.reasoning_effort not in values
        ):
            return (
                False,
                None,
                None,
                True,
                "palier hors profil publie, proposition sans raisonnement",
                False,
            )
        return base.thinking, base.reasoning_effort, None, False, None, True
    if profile_type == "budget_tokens":
        if base.reasoning_effort is not None:
            return (
                False,
                None,
                None,
                True,
                "profil budget_tokens : effort incompatible, proposition sans raisonnement",
                False,
            )
        low = options.get("min")
        high = options.get("max")
        budget = base.reasoning_budget
        if budget is not None and (
            (isinstance(low, int) and budget < low)
            or (isinstance(high, int) and budget > high)
        ):
            return (
                False,
                None,
                None,
                True,
                "budget hors bornes publiees, proposition sans raisonnement",
                False,
            )
        return base.thinking, None, budget, False, None, False
    return (
        False,
        None,
        None,
        has_levers,
        (
            "profil de raisonnement inconnu, proposition sans raisonnement"
            if has_levers
            else None
        ),
        False,
    )


async def build_proposal_config(
    session: AsyncSession,
    base: RoleConfig,
    *,
    model: str,
    backend_id: str | None,
    reasoning_options: dict[str, Any] | None,
) -> tuple[RoleConfig, bool, str | None]:
    """Effective config of a proposal for a chosen model.

    The model and the backend are substituted **in memory**; the levers are
    filtered by `proposal_reasoning` then completed by the published defaults
    (`resolve_effective_reasoning`). The structured output transport remains
    that of the base role: `supports_structured_output` is catalogue
    information, never a filter - a model that cannot serve the transport
    fails **for its own call** and the caller reports it.
    """
    thinking, effort, budget, fallback, note, allow_escalation = proposal_reasoning(
        reasoning_options, base
    )
    cfg = replace(
        base,
        model=model,
        backend_id=backend_id,
        thinking=thinking,
        reasoning_effort=effort,
        reasoning_budget=budget,
        effort_ladder=base.effort_ladder if allow_escalation else (),
    )
    limits = await resolve_model_window_limits(session, cfg)
    cfg = resolve_effective_reasoning(cfg, limits, reasoning_options)
    return cfg, fallback, note
