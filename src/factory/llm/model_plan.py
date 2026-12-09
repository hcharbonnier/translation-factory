"""Capacity-driven model plan (backend only, no UI).

The plan is a **manual** choice: the operator designates a model per *slot*
(capacity slot) and the system propagates that model to the slot's roles. There
is neither a preset nor automatic derivation from the current roles: a fresh
plan is empty (`GET` returns the slots without a selection).

**Balanced** structure (operator decision) - 2 slots + an optional
second chance:

- `main`            -> `translator`, `extractor`, `summarizer`, `analyst`,
  `chapter_rule_generator`, `namer`, `reviewer`, `council` (a single model for
  translation, the utilities and the naming/review/council);
- `judge`           -> `judge` (a **different** family from `main` expected; a soft
  guard, never blocking);
- `second_chance`   -> `second_chance_translator` (optional; unset,
  the role falls back to the `main` slot model).

Each slot selection carries a **tri-state** `thinking` setting:
`None` = inherit (change nothing on the role), `True` = force thinking,
`False` = cut it. An unset `second_chance` slot inherits from the `main`
slot selection **the model and the `thinking` tri-state**; an inherited
tri-state `None` therefore leaves each role with its stored thinking
(it is not a copied effective value). `apply_plan` writes this thinking;
cutting thinking (`False`) clears `reasoning_effort`/`reasoning_budget` in the
same write (combination refused by `config_store`).

Persistence: a **single JSON value** in `app_settings` (key `model_plan`),
without a schema migration. `save_plan` is **inert**: it writes no role and
does not change `config_version` (no translation invalidated). Only
`apply_plan` writes the roles, via `config_store.save_role` (hence with its
validations and its version log).

JSON format: `MODEL_PLAN_VERSION = 3` restructures the plan into slots
`main`/`judge`/`second_chance`. Loading remains tolerant of older plans
(v1 and v2): `main` is read from the old `translator` slot, `judge` and
`second_chance` keep their identifier, and the old `naming`/`utility` slots
are **ignored** (the affected roles keep their current model until the
next application; no silent override). No migration or rewrite is done
on load: an old plan is read as is and is rewritten to v3 on the next
`save_plan`.

Guardrails: family and second-chance warnings never block
**ever**; they signal. An unknown family (identifier without a provider
prefix) is never guessed: no family comparison is then
possible, so no family warning is emitted. On the other hand, the shared projected
validation (`config_store.validate_role_projection`: published profile,
D-J35 reasoning guard and effort ladder) remains applied:
`plan_view` raises each conflict as a **blocking error** (role + slot) and
`apply_plan` pre-validates exactly the same projection, so the view and
the application cannot diverge. Overridden roles
(`overrides[role] = true`) are neither validated nor written: it is the exit
door for a hand-set role. A selection that becomes unavailable (model
deleted or removed from the instance) is a **validation error**, not a soft
warning: it is reported on read and refused on application,
like any invalid selection.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from factory.db.orm import AppSetting, utcnow
from factory.llm import config_store as cs
from factory.llm.roles import (
    DEFAULT_OUTPUT_MODE,
    reasoning_compatibility,
)

#: `app_settings` key of the plan (single JSON value, no dedicated table).
MODEL_PLAN_SETTING_KEY = "model_plan"

#: Version of the persisted JSON format (additive evolution).
#: v2: `slots[slot].thinking` (tri-state; absent = inherit).
#: v3: balanced structure `main`/`judge`/`second_chance`. Loading
#: accepts v1/v2 plans without migration (see `LEGACY_SLOT_MAP`).
MODEL_PLAN_VERSION = 3

#: Old slot -> equivalent new slot, applied **on read only**.
#: A v1/v2 plan without `main` feeds `main` from `translator`; `judge` and
#: `second_chance` keep their identifier. `naming`/`utility` are not
#: mapped: they are ignored, without overriding the current models of the roles.
LEGACY_SLOT_MAP: dict[str, str] = {"translator": "main"}

#: Static help message of the second chance: no reliable metric of
#: "stronger" exists, the recommendation is therefore qualitative.
SECOND_CHANCE_GUIDANCE = (
    "No reliable strength metric exists: prefer a model that is strictly "
    "stronger than the main slot and from another family. This is "
    "guidance only; the plan never blocks on it."
)


@dataclass(frozen=True)
class SlotDefinition:
    """Definition of a capacity slot (static, server side)."""

    id: str
    label_key: str
    qualities: tuple[str, ...]
    roles: tuple[str, ...]
    optional: bool = False
    fallback_slot: str | None = None


SLOT_DEFINITIONS: tuple[SlotDefinition, ...] = (
    SlotDefinition(
        id="main",
        label_key="models.plan.slot.main",
        qualities=(
            "translation_quality",
            "structured_output",
            "long_context",
            "cost_volume",
        ),
        roles=(
            "translator",
            "extractor",
            "summarizer",
            "analyst",
            "chapter_rule_generator",
            "namer",
            "reviewer",
            "council",
        ),
    ),
    SlotDefinition(
        id="judge",
        label_key="models.plan.slot.judge",
        qualities=(
            "independent_family_from_main",
            "reasoning_structured_output",
            "calibration",
        ),
        roles=("judge",),
    ),
    SlotDefinition(
        id="second_chance",
        label_key="models.plan.slot.second_chance",
        qualities=("stronger_than_main", "distinct_model_or_family"),
        roles=("second_chance_translator",),
        optional=True,
        fallback_slot="main",
    ),
)

SLOT_BY_ID: dict[str, SlotDefinition] = {slot.id: slot for slot in SLOT_DEFINITIONS}

#: Set of roles covered by a slot (static union).
PLAN_ROLES: tuple[str, ...] = tuple(
    role for slot in SLOT_DEFINITIONS for role in slot.roles
)

#: Stable warning codes (the UI translates them, the backend uses them).
WARNING_JUDGE_FAMILY = "judge_family_matches_main"
WARNING_SECOND_CHANCE_IDENTICAL = "second_chance_matches_main"
WARNING_SECOND_CHANCE_FAMILY = "second_chance_family_matches_main"
WARNING_TOGGLE_UNBOUNDED = "reasoning_toggle_unbounded"
WARNING_REASONING_INCOMPATIBLE = "reasoning_incompatible"
WARNING_SELECTION_UNAVAILABLE = "selection_unavailable"

SEVERITY_WARNING = "warning"
SEVERITY_ERROR = "error"


@dataclass(frozen=True)
class PlanSelection:
    """Model chosen for a slot (backend + provider identifier).

    `thinking` is tri-state: `None` = inherit (change nothing on the role),
    `True` = force thinking, `False` = cut it (and clear the reasoning levers of
    the role in the same write).
    """

    backend_id: str
    model: str
    thinking: bool | None = None


@dataclass(frozen=True)
class ModelPlan:
    """Persisted plan: selections per slot + overrides per role."""

    slots: dict[str, PlanSelection]
    overrides: dict[str, bool]


@dataclass(frozen=True)
class PlanTarget:
    """Target role of an application, with the selection that feeds it."""

    role: str
    slot_id: str
    selection: PlanSelection | None
    source_slot_id: str | None
    overridden: bool


def model_family(model_name: str) -> str | None:
    """Family derived from the provider prefix (`qwen/`, `deepseek/`, ...).

    The catalogue carries no `family` column: the OpenRouter identifier
    prefix is the only stable information. An identifier without a prefix
    (`deepseek-chat`) remains of unknown family (`None`): never a family
    guessed from the model name.
    """
    name = (model_name or "").strip().lower()
    if "/" not in name:
        return None
    prefix = name.split("/", 1)[0].strip()
    return prefix or None


def resolve_targets(plan: ModelPlan) -> list[PlanTarget]:
    """Target roles of the plan, in slot order.

    An unset second chance falls back to the `main` slot:
    `source_slot_id` is then `main` (the role keeps its `slot_id`
    `second_chance`). Inheritance covers the **entire selection**, hence the
    model **and** the `thinking` tri-state of the `main` slot: an inherited
    tri-state `None` keeps the stored thinking of each role (the role keeps its
    own setting). An overridden role remains a target but will be neither validated nor
    written by `apply_plan`.
    """
    targets: list[PlanTarget] = []
    for slot in SLOT_DEFINITIONS:
        selection = plan.slots.get(slot.id)
        source_slot_id: str | None = slot.id if selection is not None else None
        if selection is None and slot.fallback_slot is not None:
            selection = plan.slots.get(slot.fallback_slot)
            if selection is not None:
                source_slot_id = slot.fallback_slot
        for role in slot.roles:
            targets.append(
                PlanTarget(
                    role=role,
                    slot_id=slot.id,
                    selection=selection,
                    source_slot_id=source_slot_id,
                    overridden=bool(plan.overrides.get(role)),
                )
            )
    return targets


def projected_reasoning(
    selection: PlanSelection, row: Any
) -> tuple[bool | None, str | None, int | None]:
    """Reasoning projected after applying the slot's thinking.

    **Single** source shared by `plan_view` and `apply_plan`: `None` in the
    slot = keep the stored thinking; `False` = cut thinking **and**
    clear `reasoning_effort`/`reasoning_budget` (combination refused by
    `config_store`). Returns `(thinking, effort, budget)`.

    `effort_ladder` is deliberately **out** of this projection:
    - a cut thinking on an effort model keeps the stored ladder,
      but it is **inert** (`escalate_effort` never runs under
      `thinking: false`): it is used if the operator turns thinking back on later;
    - a model change to `toggle`/`budget_tokens` makes a stored ladder
      **invalid** (D-M20). This case is not silently cleared:
      `plan_view` reports it as a blocking error and `apply_plan` refuses without
      partial write. The operator removes the ladder (or overrides the role).
    """
    stored_thinking = row.thinking if row is not None else None
    thinking = selection.thinking if selection.thinking is not None else stored_thinking
    if thinking is False:
        return thinking, None, None
    effort = row.reasoning_effort if row is not None else None
    budget = row.reasoning_budget if row is not None else None
    return thinking, effort, budget


async def validate_selection(session: AsyncSession, selection: PlanSelection) -> None:
    """The chosen model exists and has been **added to the instance**.

    A mere catalogue candidate (`active=False`) is not a choice: it must
    first be added (same contract as the role selection). No
    model is invented or normalized: the provider identifier is the truth.
    """
    backend = await cs.get_backend(session, selection.backend_id)
    row = await cs.get_model(session, selection.backend_id, selection.model)
    if row is None:
        raise cs.ConfigError(
            f"modele non enregistre : {selection.model!r} sur le backend "
            f"{backend.name!r} — ajoutez-le d'abord (ecran Modeles)"
        )
    if not row.active:
        raise cs.ConfigError(
            f"modele non ajoute a l'instance : {selection.model!r} — "
            "ajoutez-le d'abord (ecran Modeles)"
        )


async def load_plan(session: AsyncSession) -> ModelPlan:
    """Persisted plan; an **empty** plan if the key is absent or unreadable.

    A corrupted value never breaks the read: invalid selections
    are ignored (the UI starts from an empty slot). Older plans (v1/v2) are
    read without migration: `main` comes from the old `translator` slot when it is
    present, `judge`/`second_chance` keep their identifier, and
    `naming`/`utility` are ignored (the affected roles keep their current
    model until the next application).
    """
    row = await session.get(AppSetting, MODEL_PLAN_SETTING_KEY)
    data = row.value if row is not None and isinstance(row.value, dict) else {}
    slots: dict[str, PlanSelection] = {}
    raw_slots = data.get("slots")
    if isinstance(raw_slots, dict):
        # Ascending tolerance: a plan without `main` but with `translator`.
        read_slots = dict(raw_slots)
        for legacy_id, slot_id in LEGACY_SLOT_MAP.items():
            if slot_id not in read_slots and legacy_id in read_slots:
                read_slots[slot_id] = read_slots[legacy_id]
        for slot_id in SLOT_BY_ID:
            raw = read_slots.get(slot_id)
            if not isinstance(raw, dict):
                continue
            backend_id = raw.get("backend_id")
            model = raw.get("model")
            if (
                isinstance(backend_id, str)
                and backend_id
                and isinstance(model, str)
                and model
            ):
                raw_thinking = raw.get("thinking")
                slots[slot_id] = PlanSelection(
                    backend_id=backend_id,
                    model=model,
                    # v1 without field / invalid value -> inherit (`None`).
                    thinking=raw_thinking if isinstance(raw_thinking, bool) else None,
                )
    overrides: dict[str, bool] = {}
    raw_overrides = data.get("overrides")
    if isinstance(raw_overrides, dict):
        for role, value in raw_overrides.items():
            if role in PLAN_ROLES and value is True:
                overrides[role] = True
    return ModelPlan(slots=slots, overrides=overrides)


async def save_plan(
    session: AsyncSession,
    *,
    selections: dict[str, PlanSelection | None],
    overrides: dict[str, bool],
    user_id: int | None = None,
) -> ModelPlan:
    """Replace the persisted plan - **without writing any role** (inert).

    The body is authoritative for the covered slots: an absent or `None` slot
    clears the selection. Each selection is validated (backend + added model);
    an override can only target a role covered by a slot. No bump of
    `config_version`: the plan alone invalidates nothing.
    """
    slots = _validated_slots(selections, overrides)
    for selection in slots.values():
        await validate_selection(session, selection)
    normalized = _normalized_overrides(overrides)
    payload: dict[str, Any] = {
        "version": MODEL_PLAN_VERSION,
        "slots": {
            slot_id: {
                "backend_id": selection.backend_id,
                "model": selection.model,
                "thinking": selection.thinking,
            }
            for slot_id, selection in slots.items()
        },
        "overrides": normalized,
    }
    row = await session.get(AppSetting, MODEL_PLAN_SETTING_KEY)
    if row is None:
        session.add(
            AppSetting(key=MODEL_PLAN_SETTING_KEY, value=payload, updated_by=user_id)
        )
    else:
        row.value = payload
        row.updated_by = user_id
        row.updated_at = utcnow()
    await session.flush()
    return ModelPlan(slots=slots, overrides=normalized)


def _validated_slots(
    selections: dict[str, PlanSelection | None],
    overrides: dict[str, bool],
) -> dict[str, PlanSelection]:
    """Validate the slot/role names and return the non-null selections.

    The body is authoritative: an absent or `None` slot is cleared. No
    selection is invented or normalized; the model's existence is validated
    separately (`validate_selection` for the save, `plan_view` for the preview).
    """
    unknown = sorted(set(selections) - set(SLOT_BY_ID))
    if unknown:
        raise cs.ConfigError(
            f"slot inconnu : {', '.join(unknown)} "
            f"(attendu : {', '.join(SLOT_BY_ID)})"
        )
    unknown_roles = sorted(set(overrides) - set(PLAN_ROLES))
    if unknown_roles:
        raise cs.ConfigError(
            f"role inconnu pour une surcharge : {', '.join(unknown_roles)} "
            f"(attendu : {', '.join(PLAN_ROLES)})"
        )
    return {
        slot_id: selection
        for slot_id, selection in selections.items()
        if selection is not None
    }


def _normalized_overrides(overrides: dict[str, bool]) -> dict[str, bool]:
    return {role: True for role, value in overrides.items() if value}


async def preview_plan_view(
    session: AsyncSession,
    *,
    selections: dict[str, PlanSelection | None],
    overrides: dict[str, bool],
) -> dict[str, Any]:
    """**Non-persistent** preview of the projected plan (same body as the PUT).

    Builds the plan in memory, then calls exactly `plan_view`: the
    projection warnings and errors are those of the persisted view, without
    writing `app_settings`, any role, or bumping `config_version`. No audit
    is journaled (the preview is not an action). Unlike
    `save_plan`, the preview does not refuse an unavailable selection: it
    reports it as a `selection_unavailable` error (`plan_view` behavior).
    """
    plan = ModelPlan(
        slots=_validated_slots(selections, overrides),
        overrides=_normalized_overrides(overrides),
    )
    return await plan_view(session, plan)


async def plan_view(
    session: AsyncSession, plan: ModelPlan | None = None
) -> dict[str, Any]:
    """Complete view consumed by the API (slots, roles, overrides, warnings).

    The warnings are recomputed on each read: family, second
    chance, `toggle` profile, selection become unavailable and projected
    validation of each non-overridden role. Projected conflicts (published profile
    incompatible, e.g. `toggle` + `reasoning_effort`, or refused ladder) and
    unavailable selections are **errors** that block the application;
    the others remain soft warnings. The projected validation is
    that of `apply_plan` (`validate_role_projection`), so the view cannot
    announce as applicable roles that the application would refuse.
    """
    current = plan if plan is not None else await load_plan(session)
    stored = await cs.load_roles(session)
    details: dict[str, dict[str, Any]] = {}
    # Model row per backend/model pair: a single read per selection,
    # reused for the details and the projected validation of each role.
    model_rows: dict[tuple[str, str], Any] = {}
    slots_out: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []

    for slot in SLOT_DEFINITIONS:
        selection = current.slots.get(slot.id)
        detail = None
        if selection is not None:
            key = (selection.backend_id, selection.model)
            if key in model_rows:
                model_row = model_rows[key]
            else:
                model_row = await cs.get_model(
                    session, selection.backend_id, selection.model
                )
                model_rows[key] = model_row
            detail = _selection_details(selection, model_row)
            details[slot.id] = detail
            if not detail["available"]:
                warnings.append(
                    _warning(
                        WARNING_SELECTION_UNAVAILABLE,
                        SEVERITY_ERROR,
                        slot_id=slot.id,
                        message=(
                            f"slot `{slot.id}`: model `{selection.model}` is no longer "
                            "registered and active on its backend; re-select it."
                        ),
                    )
                )
            elif detail["profile_type"] == "toggle":
                warnings.append(
                    _warning(
                        WARNING_TOGGLE_UNBOUNDED,
                        SEVERITY_WARNING,
                        slot_id=slot.id,
                        message=(
                            f"slot `{slot.id}`: model `{selection.model}` is on/off only; "
                            "thinking ON is unbounded (thinking OFF is a hard bound)."
                        ),
                        guidance=(
                            "Choose a budget_tokens model for a graded bound, or an "
                            "effort model for an indicative bound."
                        ),
                    )
                )
        slots_out.append(
            {
                "id": slot.id,
                "label_key": slot.label_key,
                "qualities": list(slot.qualities),
                "roles": list(slot.roles),
                "optional": slot.optional,
                "fallback_slot": slot.fallback_slot,
                "selected": detail,
            }
        )

    warnings.extend(_family_warnings(current, details))

    targets = resolve_targets(current)
    roles_out: list[dict[str, Any]] = []
    for target in targets:
        row = stored.get(target.role)
        current_backend = row.backend_id if row is not None else None
        current_model = row.model if row is not None else None
        selection = target.selection
        planned_backend = selection.backend_id if selection is not None else None
        planned_model = selection.model if selection is not None else None
        current_thinking = row.thinking if row is not None else None
        planned_thinking = selection.thinking if selection is not None else None
        matches = (
            selection is not None
            and row is not None
            and row.backend_id == selection.backend_id
            and row.model == selection.model
            # `None` = inherit: the stored thinking does not enter the comparison.
            and (selection.thinking is None or row.thinking == selection.thinking)
        )
        roles_out.append(
            {
                "role": target.role,
                "slot_id": target.slot_id,
                "overridden": target.overridden,
                "backend_id": current_backend,
                "model": current_model,
                "thinking": current_thinking,
                "planned_backend_id": planned_backend,
                "planned_model": planned_model,
                "planned_thinking": planned_thinking,
                "planned_slot_id": target.source_slot_id,
                "matches_plan": matches,
            }
        )
        if target.overridden or selection is None:
            continue
        detail = details.get(target.source_slot_id or "")
        if detail is None or not detail["available"]:
            continue
        model_row = model_rows.get((selection.backend_id, selection.model))
        # Exact projection of `apply_plan`: cutting thinking clears the
        # reasoning levers in the same write, so the projected validation
        # must see them absent (otherwise a phantom conflict).
        projected_thinking, projected_effort, projected_budget = projected_reasoning(
            selection, row
        )
        try:
            cs.validate_role_projection(
                target.role,
                selection.model,
                model_row,
                thinking=projected_thinking,
                reasoning_effort=projected_effort,
                reasoning_budget=projected_budget,
                effort_ladder=(
                    list(row.effort_ladder)
                    if row is not None and row.effort_ladder
                    else None
                ),
            )
        except cs.ConfigError as exc:
            warnings.append(
                _warning(
                    WARNING_REASONING_INCOMPATIBLE,
                    SEVERITY_ERROR,
                    slot_id=target.slot_id,
                    role=target.role,
                    message=str(exc),
                    guidance=(
                        "Clear the conflicting role setting (reasoning effort, "
                        "budget or effort ladder), choose a model that publishes "
                        "the matching profile, or override this role."
                    ),
                )
            )

    return {
        "slots": slots_out,
        "overrides": {role: True for role, value in current.overrides.items() if value},
        "roles": roles_out,
        "warnings": warnings,
        "second_chance_guidance": SECOND_CHANCE_GUIDANCE,
    }


async def apply_plan(
    session: AsyncSession, *, user_id: int | None = None
) -> dict[str, Any]:
    """Write the roles of the selected slots, respecting the overrides.

    Pre-validation **before any write**: existing selections, then
    projected validation of each non-overridden role
    (`config_store.validate_role_projection` - the **same** as `plan_view`:
    published profile, D-J35 guard and effort ladder), then invalidation scope
    (`config_store.role_impact`). An error on a role cancels the whole
    application (no partial write); the role override is the exit
    door. The slot thinking is written as is (`None` = keep the stored
    thinking); cutting it (`False`) clears `reasoning_effort` and
    `reasoning_budget` in the same write. The other role parameters
    (max_token, temperature, output_mode, ladder) are kept: only the
    backend/model pair and the thinking change. The effort ladder is
    never cleared by a thinking off: it stays stored but inert. On the
    other hand, if the model change makes the stored ladder invalid
    (`toggle`/`budget_tokens`, D-M20), the view reports it and the application is
    refused before any write - never a silent clearing. A single bump
    of `config_version` closes the application when at least one `spec` changes
    (an idempotent application invalidates nothing).

    The writes are wrapped in a savepoint: even a validation error
    that escaped the pre-validation leaves no partial write
    behind it.
    """
    plan = await load_plan(session)
    stored = await cs.load_roles(session)
    targets = resolve_targets(plan)
    selected = [target for target in targets if target.selection is not None]
    skipped = [target.role for target in selected if target.overridden]
    to_apply = [target for target in selected if not target.overridden]

    checked: set[tuple[str, str]] = set()
    for target in to_apply:
        selection = target.selection
        assert selection is not None
        key = (selection.backend_id, selection.model)
        if key in checked:
            continue
        checked.add(key)
        await validate_selection(session, selection)

    impacts: list[dict[str, Any]] = []
    errors: list[str] = []
    for target in to_apply:
        selection = target.selection
        assert selection is not None
        row = stored.get(target.role)
        model_row = await cs.get_model(session, selection.backend_id, selection.model)
        projected_thinking, projected_effort, projected_budget = projected_reasoning(
            selection, row
        )
        try:
            # Same projected validation as `plan_view`: if the view reported an
            # error, the application refuses it; if it reported nothing, nothing
            # is refused here for a settings conflict.
            cs.validate_role_projection(
                target.role,
                selection.model,
                model_row,
                thinking=projected_thinking,
                reasoning_effort=projected_effort,
                reasoning_budget=projected_budget,
                effort_ladder=(
                    list(row.effort_ladder)
                    if row is not None and row.effort_ladder
                    else None
                ),
            )
            impact = await cs.role_impact(
                session,
                target.role,
                backend_id=selection.backend_id,
                model=selection.model,
                # `None` = keep the stored thinking; `False` = cut it,
                # which also projects the removal of effort/budget (same write).
                thinking=selection.thinking,
                clear_reasoning_effort=projected_thinking is False,
                clear_reasoning_budget=projected_thinking is False,
            )
        except cs.ConfigError as exc:
            errors.append(f"{target.role}: {exc}")
        else:
            impacts.append(impact)
    if errors:
        raise cs.ConfigError(
            "plan de modeles refuse (aucun role ecrit) : " + " ; ".join(errors)
        )

    try:
        async with session.begin_nested():
            for target in to_apply:
                selection = target.selection
                assert selection is not None
                row = stored.get(target.role)
                projected_thinking, projected_effort, projected_budget = (
                    projected_reasoning(selection, row)
                )
                await cs.save_role(
                    session,
                    target.role,
                    backend_id=selection.backend_id,
                    model=selection.model,
                    max_token=row.max_token if row is not None else None,
                    temperature=row.temperature if row is not None else None,
                    thinking=projected_thinking,
                    reasoning_effort=projected_effort,
                    reasoning_budget=projected_budget,
                    effort_ladder=(
                        list(row.effort_ladder)
                        if row is not None and row.effort_ladder
                        else None
                    ),
                    output_mode=(
                        row.output_mode if row is not None else DEFAULT_OUTPUT_MODE
                    ),
                    updated_by=user_id,
                    reason=f"model-plan:{target.slot_id}",
                    bump=False,
                )
    except cs.ConfigError as exc:
        raise cs.ConfigError(
            "plan de modeles refuse (aucun role ecrit) : " + str(exc)
        ) from exc
    if to_apply and any(bool(impact.get("changed")) for impact in impacts):
        await cs.bump_config_version(
            session, changed_by=user_id, reason="model-plan:applied"
        )

    view = await plan_view(session, plan)
    return {
        "applied_roles": [target.role for target in to_apply],
        "skipped_roles": skipped,
        "impacts": impacts,
        "warnings": view["warnings"],
    }


def _selection_details(
    selection: PlanSelection, row: Any
) -> dict[str, Any]:
    """Details of a selection: family, published profile, bound, availability."""
    options = row.reasoning_options if row is not None else None
    compat = reasoning_compatibility(options)
    profile_type = options.get("type") if isinstance(options, dict) else None
    return {
        "backend_id": selection.backend_id,
        "model": selection.model,
        # Slot tri-state: `None` = inherit. Exposed as is (no default
        # invented here) so that the UI distinguishes "inherit" from "on/off".
        "thinking": selection.thinking,
        "family": model_family(selection.model),
        "available": row is not None and row.active,
        "reasoning_options": options,
        "reasoning_compatibility": compat.as_dict(),
        "can_bound_reasoning": compat.can_bound_reasoning,
        "profile_type": profile_type,
    }


def _family(
    selection: PlanSelection | None,
    details: dict[str, dict[str, Any]],
    slot_id: str,
) -> str | None:
    if selection is None:
        return None
    detail = details.get(slot_id)
    if detail is None:
        return model_family(selection.model)
    family = detail.get("family")
    return family if isinstance(family, str) else None


def _same_family(
    left: PlanSelection | None,
    right: PlanSelection | None,
    details: dict[str, dict[str, Any]],
    left_slot: str,
    right_slot: str,
) -> bool:
    left_family = _family(left, details, left_slot)
    right_family = _family(right, details, right_slot)
    return left_family is not None and left_family == right_family


def _family_warnings(
    plan: ModelPlan, details: dict[str, dict[str, Any]]
) -> list[dict[str, Any]]:
    """Warn about family crossings (never blocking).

    An unknown family (identifier without provider prefix) cannot be
    compared: **no** family warning is then emitted, rather than a
    family guessed from the model name. Only the exact model equality
    remains detectable in this case.
    """
    warnings: list[dict[str, Any]] = []
    main = plan.slots.get("main")
    judge = plan.slots.get("judge")
    second = plan.slots.get("second_chance")

    if main is not None and judge is not None:
        identical = main.model == judge.model
        if identical or _same_family(judge, main, details, "judge", "main"):
            warnings.append(
                _warning(
                    WARNING_JUDGE_FAMILY,
                    SEVERITY_WARNING,
                    slot_id="judge",
                    message=(
                        f"judge slot model `{judge.model}` is in the same family as "
                        f"main slot model `{main.model}` (or identical); "
                        "the judge guardrail expects another family."
                    ),
                )
            )

    if main is not None and second is not None:
        if second.model == main.model:
            warnings.append(
                _warning(
                    WARNING_SECOND_CHANCE_IDENTICAL,
                    SEVERITY_WARNING,
                    slot_id="second_chance",
                    message=(
                        f"second-chance model `{second.model}` is identical to the "
                        f"main slot model `{main.model}`."
                    ),
                    guidance=SECOND_CHANCE_GUIDANCE,
                )
            )
        elif _same_family(second, main, details, "second_chance", "main"):
            warnings.append(
                _warning(
                    WARNING_SECOND_CHANCE_FAMILY,
                    SEVERITY_WARNING,
                    slot_id="second_chance",
                    message=(
                        f"second-chance model `{second.model}` is in the same family "
                        f"as the main slot model `{main.model}`."
                    ),
                    guidance=SECOND_CHANCE_GUIDANCE,
                )
            )
    return warnings


def _warning(
    code: str,
    severity: str,
    *,
    slot_id: str | None = None,
    role: str | None = None,
    message: str,
    guidance: str | None = None,
) -> dict[str, Any]:
    return {
        "code": code,
        "severity": severity,
        "slot_id": slot_id,
        "role": role,
        "message": message,
        "guidance": guidance,
    }
