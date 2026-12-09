"""Slot-guided model plan (backend API, no UI).

Covers: empty plan, inert save, application to the exact set of
roles, respected overrides, preserved role parameters, family/second chance/`toggle`
warnings, reasoning guard surfaced and blocking on
application, selection validation and invalidation radius.
"""

from __future__ import annotations

from typing import Any

import httpx
import pytest
from sqlalchemy import select

from factory.db.orm import AppSetting, AuditLog
from factory.llm import config_store as cs
from factory.llm import model_plan as mp
from tests.web.conftest import login, make_user


async def _new_backend(
    client: httpx.AsyncClient, headers: dict[str, str], name: str = "plan-backend"
) -> dict[str, Any]:
    response = await client.post(
        "/api/llm/backends",
        headers=headers,
        json={
            "name": name,
            "provider": "openrouter",
            "base_url": "https://openrouter.ai/api/v1",
        },
    )
    assert response.status_code == 201, response.text
    return response.json()


async def _add_model(
    client: httpx.AsyncClient,
    headers: dict[str, str],
    backend_id: str,
    model_name: str,
    reasoning_options: dict[str, Any] | None = None,
) -> None:
    payload: dict[str, Any] = {"model_name": model_name}
    if reasoning_options is not None:
        payload["reasoning_options"] = reasoning_options
    response = await client.post(
        f"/api/llm/backends/{backend_id}/models", headers=headers, json=payload
    )
    assert response.status_code == 200, response.text


async def _plan(
    client: httpx.AsyncClient, headers: dict[str, str]
) -> dict[str, Any]:
    response = await client.get("/api/llm/model-plan", headers=headers)
    assert response.status_code == 200, response.text
    return response.json()


async def _roles(
    client: httpx.AsyncClient, headers: dict[str, str]
) -> dict[str, dict[str, Any]]:
    response = await client.get("/api/llm/roles", headers=headers)
    assert response.status_code == 200, response.text
    return {role["role"]: role for role in response.json()}


async def _save_plan(
    client: httpx.AsyncClient,
    headers: dict[str, str],
    slots: dict[str, dict[str, str] | None],
    overrides: dict[str, bool] | None = None,
) -> httpx.Response:
    return await client.put(
        "/api/llm/model-plan",
        headers=headers,
        json={"slots": slots, "overrides": overrides or {}},
    )


async def _preview_plan(
    client: httpx.AsyncClient,
    headers: dict[str, str],
    slots: dict[str, dict[str, str] | None],
    overrides: dict[str, bool] | None = None,
) -> httpx.Response:
    return await client.post(
        "/api/llm/model-plan/preview",
        headers=headers,
        json={"slots": slots, "overrides": overrides or {}},
    )


def _selection(
    backend_id: str, model: str, thinking: bool | None = None
) -> dict[str, Any]:
    payload: dict[str, Any] = {"backend_id": backend_id, "model": model}
    if thinking is not None:
        payload["thinking"] = thinking
    return payload


async def test_empty_plan_exposes_slots_without_selection(client: httpx.AsyncClient) -> None:
    headers = await login(client, "admin", "admin")
    body = await _plan(client, headers)

    slots = {slot["id"]: slot for slot in body["slots"]}
    assert set(slots) == {"main", "judge", "second_chance"}
    assert slots["judge"]["roles"] == ["judge"]
    assert slots["main"]["roles"] == [
        "translator",
        "extractor",
        "summarizer",
        "analyst",
        "chapter_rule_generator",
        "namer",
        "reviewer",
        "council",
    ]
    assert slots["second_chance"]["optional"] is True
    assert slots["second_chance"]["fallback_slot"] == "main"
    assert all(slot["selected"] is None for slot in body["slots"])
    assert body["overrides"] == {}
    assert body["warnings"] == []
    assert body["second_chance_guidance"]
    roles = {role["role"]: role for role in body["roles"]}
    assert roles["second_chance_translator"]["planned_backend_id"] is None
    assert roles["translator"]["matches_plan"] is False


async def test_save_is_inert_then_apply_maps_the_exact_role_set(
    client: httpx.AsyncClient,
) -> None:
    headers = await login(client, "admin", "admin")
    backend = await _new_backend(client, headers)
    backend_id = backend["id"]
    models = ("qwen/qwen3-max", "deepseek/deepseek-chat")
    for model in models:
        await _add_model(client, headers, backend_id, model)

    before_version = (await client.get("/api/llm/versions", headers=headers)).json()[
        "current_version"
    ]
    saved = await _save_plan(
        client,
        headers,
        {
            "main": _selection(backend_id, "qwen/qwen3-max"),
            "judge": _selection(backend_id, "deepseek/deepseek-chat"),
        },
    )
    assert saved.status_code == 200, saved.text
    assert saved.json()["slots"][0]["selected"]["model"] == "qwen/qwen3-max"

    # Saving the plan touches no role and does not bump the version.
    roles_after_save = await _roles(client, headers)
    assert not any(role["assigned"] for role in roles_after_save.values())
    after_version = (await client.get("/api/llm/versions", headers=headers)).json()[
        "current_version"
    ]
    assert after_version == before_version

    applied = await client.post("/api/llm/model-plan/apply", headers=headers)
    assert applied.status_code == 200, applied.text
    body = applied.json()
    assert set(body["applied_roles"]) == set(cs.KNOWN_ROLES)
    assert body["skipped_roles"] == []

    roles = await _roles(client, headers)
    expected = {
        "translator": "qwen/qwen3-max",
        "second_chance_translator": "qwen/qwen3-max",
        "extractor": "qwen/qwen3-max",
        "summarizer": "qwen/qwen3-max",
        "analyst": "qwen/qwen3-max",
        "chapter_rule_generator": "qwen/qwen3-max",
        "namer": "qwen/qwen3-max",
        "reviewer": "qwen/qwen3-max",
        "council": "qwen/qwen3-max",
        "judge": "deepseek/deepseek-chat",
    }
    assert {role: roles[role]["model"] for role in expected} == expected
    assert all(roles[role]["backend_id"] == backend_id for role in expected)
    assert all(roles[role]["assigned"] for role in expected)


async def test_apply_respects_overrides_and_preserves_other_parameters(
    client: httpx.AsyncClient,
) -> None:
    headers = await login(client, "admin", "admin")
    backend = await _new_backend(client, headers)
    backend_id = backend["id"]
    for model in ("m/translator", "m/judge-old", "m/judge-new"):
        await _add_model(client, headers, backend_id, model)

    assigned = await client.put(
        "/api/llm/roles/judge",
        headers=headers,
        json={
            "backend_id": backend_id,
            "model": "m/judge-old",
            "max_token": 1234,
            "temperature": 0.7,
            "thinking": False,
            "output_mode": "json_schema",
        },
    )
    assert assigned.status_code == 200, assigned.text

    saved = await _save_plan(
        client,
        headers,
        {
            "main": _selection(backend_id, "m/translator"),
            "judge": _selection(backend_id, "m/judge-new"),
        },
        overrides={"judge": True},
    )
    assert saved.status_code == 200, saved.text

    skipped = await client.post("/api/llm/model-plan/apply", headers=headers)
    assert skipped.status_code == 200, skipped.text
    assert skipped.json()["skipped_roles"] == ["judge"]
    roles = await _roles(client, headers)
    assert roles["judge"]["model"] == "m/judge-old"
    assert roles["translator"]["model"] == "m/translator"

    # Without override, the judge changes model: the other settings stay.
    saved = await _save_plan(
        client,
        headers,
        {
            "main": _selection(backend_id, "m/translator"),
            "judge": _selection(backend_id, "m/judge-new"),
        },
    )
    assert saved.status_code == 200, saved.text
    applied = await client.post("/api/llm/model-plan/apply", headers=headers)
    assert applied.status_code == 200, applied.text
    judge = (await _roles(client, headers))["judge"]
    assert judge["model"] == "m/judge-new"
    assert judge["max_token"] == 1234
    assert judge["temperature"] == 0.7
    assert judge["thinking"] is False
    assert judge["output_mode"] == "json_schema"


async def test_family_second_chance_and_toggle_warnings(client: httpx.AsyncClient) -> None:
    headers = await login(client, "admin", "admin")
    backend = await _new_backend(client, headers)
    backend_id = backend["id"]
    toggle = {"type": "toggle"}
    for model in ("qwen/qwen3-max", "qwen/qwen3-judge"):
        await _add_model(client, headers, backend_id, model, toggle)

    saved = await _save_plan(
        client,
        headers,
        {
            "main": _selection(backend_id, "qwen/qwen3-max"),
            "judge": _selection(backend_id, "qwen/qwen3-max"),
            "second_chance": _selection(backend_id, "qwen/qwen3-max"),
        },
    )
    assert saved.status_code == 200, saved.text
    body = saved.json()

    codes = [warning["code"] for warning in body["warnings"]]
    assert "judge_family_matches_main" in codes
    assert "second_chance_matches_main" in codes
    assert codes.count("reasoning_toggle_unbounded") == 3
    assert all(warning["severity"] == "warning" for warning in body["warnings"])
    second = next(
        warning
        for warning in body["warnings"]
        if warning["code"] == "second_chance_matches_main"
    )
    assert second["guidance"] == body["second_chance_guidance"]


async def test_main_slot_does_not_warn_about_shared_naming_and_review_independence(
    client: httpx.AsyncClient,
) -> None:
    """The balanced mode no longer reports an independence warning.

    `main` also serves `namer`/`reviewer`/`council`: it is an accepted compromise,
    documented without a warning. The application remains possible.
    """
    headers = await login(client, "admin", "admin")
    backend = await _new_backend(client, headers)
    backend_id = backend["id"]
    await _add_model(client, headers, backend_id, "qwen/qwen3-max")

    saved = await _save_plan(
        client, headers, {"main": _selection(backend_id, "qwen/qwen3-max")}
    )
    assert saved.status_code == 200, saved.text
    assert not [
        warning
        for warning in saved.json()["warnings"]
        if warning["code"] == "main_shared_naming_review_independence"
    ]

    # No blocking: the application passes.
    applied = await client.post("/api/llm/model-plan/apply", headers=headers)
    assert applied.status_code == 200, applied.text


async def test_preview_returns_live_warnings_without_persisting(
    client: httpx.AsyncClient, app: Any
) -> None:
    """The preview projects the complete view without writing plan, role or version.

    It also carries the bound vocabulary: a `toggle` model is `on_off`,
    never "bounded" (`can_bound_reasoning` false).
    """
    headers = await login(client, "admin", "admin")
    backend = await _new_backend(client, headers)
    backend_id = backend["id"]
    toggle = {"type": "toggle"}
    for model in ("qwen/qwen3-max", "qwen/qwen3-judge"):
        await _add_model(client, headers, backend_id, model, toggle)

    before_version = (
        await client.get("/api/llm/versions", headers=headers)
    ).json()["current_version"]
    preview = await _preview_plan(
        client,
        headers,
        {
            "main": _selection(backend_id, "qwen/qwen3-max"),
            "judge": _selection(backend_id, "qwen/qwen3-judge"),
            "second_chance": _selection(backend_id, "qwen/qwen3-max"),
        },
    )
    assert preview.status_code == 200, preview.text
    body = preview.json()
    codes = [warning["code"] for warning in body["warnings"]]
    assert codes.count("reasoning_toggle_unbounded") == 3
    assert "judge_family_matches_main" in codes
    assert "second_chance_matches_main" in codes
    slots = {slot["id"]: slot for slot in body["slots"]}
    compat = slots["main"]["selected"]["reasoning_compatibility"]
    assert compat["status"] == "compatible"
    assert compat["bound_kind"] == "on_off"
    assert compat["hard_bound"] is False
    assert compat["can_bound_reasoning"] is False
    assert slots["main"]["selected"]["can_bound_reasoning"] is False

    # No write: plan still empty, no role assigned, stable version.
    assert (await _plan(client, headers))["slots"][0]["selected"] is None
    roles = await _roles(client, headers)
    assert not any(role["assigned"] for role in roles.values())
    after_version = (
        await client.get("/api/llm/versions", headers=headers)
    ).json()["current_version"]
    assert after_version == before_version
    async with app.state.session_factory() as session:
        assert await session.get(AppSetting, mp.MODEL_PLAN_SETTING_KEY) is None
        rows = list(await session.scalars(select(AuditLog)))
    assert all(row.action != "llm.model_plan.saved" for row in rows)


async def test_preview_surfaces_projected_role_conflicts_before_save(
    client: httpx.AsyncClient, app: Any
) -> None:
    """A projected conflict (toggle + stored effort) is visible from the preview."""
    headers = await login(client, "admin", "admin")
    backend = await _new_backend(client, headers)
    backend_id = backend["id"]
    await _add_model(
        client,
        headers,
        backend_id,
        "m/effort",
        {"type": "effort", "values": ["low", "high"]},
    )
    await _add_model(client, headers, backend_id, "m/toggle", {"type": "toggle"})
    assigned = await client.put(
        "/api/llm/roles/reviewer",
        headers=headers,
        json={
            "backend_id": backend_id,
            "model": "m/effort",
            "thinking": True,
            "reasoning_effort": "low",
        },
    )
    assert assigned.status_code == 200, assigned.text

    preview = await _preview_plan(
        client, headers, {"main": _selection(backend_id, "m/toggle")}
    )
    assert preview.status_code == 200, preview.text
    conflicts = [
        warning
        for warning in preview.json()["warnings"]
        if warning["code"] == "reasoning_incompatible"
    ]
    reviewer = next(
        (warning for warning in conflicts if warning["role"] == "reviewer"), None
    )
    assert reviewer is not None
    assert reviewer["severity"] == "error"
    assert reviewer["slot_id"] == "main"

    # The preview persisted and applied nothing.
    assert (await _plan(client, headers))["slots"][0]["selected"] is None
    assert (await _roles(client, headers))["reviewer"]["model"] == "m/effort"
    async with app.state.session_factory() as session:
        assert await session.get(AppSetting, mp.MODEL_PLAN_SETTING_KEY) is None


async def test_preview_reports_unavailable_selection_without_persisting(
    client: httpx.AsyncClient, app: Any
) -> None:
    """A deleted selection is reported as an error by the preview, without writing."""
    headers = await login(client, "admin", "admin")
    backend = await _new_backend(client, headers)
    backend_id = backend["id"]
    await _add_model(client, headers, backend_id, "m/gone")
    deleted = await client.delete(
        f"/api/llm/backends/{backend_id}/models/m/gone", headers=headers
    )
    assert deleted.status_code == 200, deleted.text

    preview = await _preview_plan(
        client, headers, {"judge": _selection(backend_id, "m/gone")}
    )
    assert preview.status_code == 200, preview.text
    unavailable = [
        warning
        for warning in preview.json()["warnings"]
        if warning["code"] == "selection_unavailable"
    ]
    assert len(unavailable) == 1
    assert unavailable[0]["severity"] == "error"
    assert unavailable[0]["slot_id"] == "judge"

    assert (await _plan(client, headers))["slots"][0]["selected"] is None
    async with app.state.session_factory() as session:
        assert await session.get(AppSetting, mp.MODEL_PLAN_SETTING_KEY) is None


async def test_preview_rejects_unknown_slot_or_override(client: httpx.AsyncClient) -> None:
    headers = await login(client, "admin", "admin")
    backend = await _new_backend(client, headers)
    backend_id = backend["id"]
    await _add_model(client, headers, backend_id, "m/known")

    unknown_slot = await _preview_plan(
        client, headers, {"pirate": _selection(backend_id, "m/known")}
    )
    assert unknown_slot.status_code == 400
    unknown_override = await _preview_plan(
        client,
        headers,
        {"main": _selection(backend_id, "m/known")},
        overrides={"pirate": True},
    )
    assert unknown_override.status_code == 400


async def test_reasoning_guardrail_is_surfaced_and_blocks_apply(
    client: httpx.AsyncClient,
) -> None:
    headers = await login(client, "admin", "admin")
    backend = await _new_backend(client, headers)
    backend_id = backend["id"]
    await _add_model(client, headers, backend_id, "m/plain")
    await _add_model(
        client,
        headers,
        backend_id,
        "m/budget",
        {"type": "budget_tokens", "min": 1024, "max": 16384},
    )

    assigned = await client.put(
        "/api/llm/roles/judge",
        headers=headers,
        json={
            "backend_id": backend_id,
            "model": "m/budget",
            "thinking": True,
            "reasoning_budget": 4096,
        },
    )
    assert assigned.status_code == 200, assigned.text

    saved = await _save_plan(
        client, headers, {"judge": _selection(backend_id, "m/plain")}
    )
    assert saved.status_code == 200, saved.text
    warnings = saved.json()["warnings"]
    reasoning = [warning for warning in warnings if warning["role"] == "judge"]
    assert reasoning and reasoning[0]["code"] == "reasoning_incompatible"
    assert reasoning[0]["severity"] == "error"
    assert reasoning[0]["slot_id"] == "judge"

    blocked = await client.post("/api/llm/model-plan/apply", headers=headers)
    assert blocked.status_code == 400
    assert "plan de modeles refuse" in blocked.json()["detail"]
    judge = (await _roles(client, headers))["judge"]
    assert judge["model"] == "m/budget"
    assert judge["reasoning_budget"] == 4096

    # The role override is the escape hatch: no write concerning it.
    saved = await _save_plan(
        client,
        headers,
        {"judge": _selection(backend_id, "m/plain")},
        overrides={"judge": True},
    )
    assert saved.status_code == 200, saved.text
    bypass = await client.post("/api/llm/model-plan/apply", headers=headers)
    assert bypass.status_code == 200, bypass.text
    assert bypass.json()["skipped_roles"] == ["judge"]
    assert (await _roles(client, headers))["judge"]["model"] == "m/budget"


async def test_toggle_plan_conflicting_with_a_stored_effort_is_surfaced_and_blocks_apply(
    client: httpx.AsyncClient,
) -> None:
    """A role of the main slot keeps `reasoning_effort`: a `toggle` model refuses it.

    The plan view must report the error (role + slot) exactly like
    `role_impact`, and the application must refuse without writing any role.
    """
    headers = await login(client, "admin", "admin")
    backend = await _new_backend(client, headers)
    backend_id = backend["id"]
    await _add_model(
        client,
        headers,
        backend_id,
        "m/effort",
        {"type": "effort", "values": ["low", "high"]},
    )
    await _add_model(client, headers, backend_id, "m/toggle", {"type": "toggle"})

    # The reviewer (main slot) carries a stored effort, valid on an effort model.
    assigned = await client.put(
        "/api/llm/roles/reviewer",
        headers=headers,
        json={
            "backend_id": backend_id,
            "model": "m/effort",
            "thinking": True,
            "reasoning_effort": "low",
        },
    )
    assert assigned.status_code == 200, assigned.text

    saved = await _save_plan(
        client, headers, {"main": _selection(backend_id, "m/toggle")}
    )
    assert saved.status_code == 200, saved.text
    conflicts = [
        warning
        for warning in saved.json()["warnings"]
        if warning["code"] == "reasoning_incompatible"
    ]
    reviewer = next(
        (warning for warning in conflicts if warning["role"] == "reviewer"), None
    )
    assert reviewer is not None
    assert reviewer["severity"] == "error"
    assert reviewer["slot_id"] == "main"

    before_version = (
        await client.get("/api/llm/versions", headers=headers)
    ).json()["current_version"]
    blocked = await client.post("/api/llm/model-plan/apply", headers=headers)
    assert blocked.status_code == 400
    assert "plan de modeles refuse" in blocked.json()["detail"]
    assert "reviewer" in blocked.json()["detail"]

    # No write: the reviewer keeps its model and its effort.
    roles = await _roles(client, headers)
    assert roles["reviewer"]["model"] == "m/effort"
    assert roles["reviewer"]["reasoning_effort"] == "low"
    after_version = (
        await client.get("/api/llm/versions", headers=headers)
    ).json()["current_version"]
    assert after_version == before_version


async def test_selection_validation_never_invents_a_model(
    client: httpx.AsyncClient, app: Any
) -> None:
    headers = await login(client, "admin", "admin")
    backend = await _new_backend(client, headers)
    backend_id = backend["id"]
    await _add_model(client, headers, backend_id, "m/known")

    unknown_backend = await _save_plan(
        client, headers, {"main": _selection("bk_missing", "m/known")}
    )
    assert unknown_backend.status_code == 404

    unknown_model = await _save_plan(
        client, headers, {"main": _selection(backend_id, "m/unknown")}
    )
    assert unknown_model.status_code == 400
    assert "non enregistre" in unknown_model.json()["detail"]

    async with app.state.session_factory() as session:
        await cs.upsert_model(
            session,
            backend_id,
            model_name="m/candidate",
            source="provider",
            active=False,
            bump=False,
        )
        await session.commit()
    candidate = await _save_plan(
        client, headers, {"main": _selection(backend_id, "m/candidate")}
    )
    assert candidate.status_code == 400
    assert "non ajoute" in candidate.json()["detail"]

    unknown_slot = await _save_plan(
        client, headers, {"pirate": _selection(backend_id, "m/known")}
    )
    assert unknown_slot.status_code == 400
    unknown_role = await _save_plan(
        client,
        headers,
        {"main": _selection(backend_id, "m/known")},
        overrides={"pirate": True},
    )
    assert unknown_role.status_code == 400


async def test_apply_returns_invalidation_impact_and_is_idempotent(
    client: httpx.AsyncClient,
) -> None:
    headers = await login(client, "admin", "admin")
    backend = await _new_backend(client, headers)
    backend_id = backend["id"]
    for model in ("m/old", "m/new"):
        await _add_model(client, headers, backend_id, model)
    assigned = await client.put(
        "/api/llm/roles/translator",
        headers=headers,
        json={"backend_id": backend_id, "model": "m/old"},
    )
    assert assigned.status_code == 200, assigned.text

    saved = await _save_plan(
        client, headers, {"main": _selection(backend_id, "m/new")}
    )
    assert saved.status_code == 200, saved.text
    version_after_save = (
        await client.get("/api/llm/versions", headers=headers)
    ).json()["current_version"]

    first = await client.post("/api/llm/model-plan/apply", headers=headers)
    assert first.status_code == 200, first.text
    impact = first.json()["impacts"][0]
    assert impact["role"] == "translator"
    assert impact["changed"] is True
    assert impact["global_impact"] is True
    version_after_apply = (
        await client.get("/api/llm/versions", headers=headers)
    ).json()["current_version"]
    assert version_after_apply == version_after_save + 1

    second = await client.post("/api/llm/model-plan/apply", headers=headers)
    assert second.status_code == 200, second.text
    assert second.json()["impacts"][0]["changed"] is False
    version_after_second = (
        await client.get("/api/llm/versions", headers=headers)
    ).json()["current_version"]
    assert version_after_second == version_after_apply


async def test_empty_plan_apply_is_a_safe_no_op(client: httpx.AsyncClient) -> None:
    headers = await login(client, "admin", "admin")
    before = (await client.get("/api/llm/versions", headers=headers)).json()[
        "current_version"
    ]
    applied = await client.post("/api/llm/model-plan/apply", headers=headers)
    assert applied.status_code == 200, applied.text
    body = applied.json()
    assert body["applied_roles"] == []
    assert body["skipped_roles"] == []
    assert body["impacts"] == []
    after = (await client.get("/api/llm/versions", headers=headers)).json()[
        "current_version"
    ]
    assert after == before


async def test_partial_plan_only_touches_selected_slots(
    client: httpx.AsyncClient,
) -> None:
    headers = await login(client, "admin", "admin")
    backend = await _new_backend(client, headers)
    await _add_model(client, headers, backend["id"], "m/t")
    saved = await _save_plan(
        client, headers, {"main": _selection(backend["id"], "m/t")}
    )
    assert saved.status_code == 200, saved.text

    applied = await client.post("/api/llm/model-plan/apply", headers=headers)
    assert applied.status_code == 200, applied.text
    assert set(applied.json()["applied_roles"]) == {
        "translator",
        "extractor",
        "summarizer",
        "analyst",
        "chapter_rule_generator",
        "namer",
        "reviewer",
        "council",
        "second_chance_translator",
    }
    roles = await _roles(client, headers)
    assigned = {role for role, row in roles.items() if row["assigned"]}
    # Unselected slots (judge) touch no role. The unset second
    # chance falls back to the model of the main slot.
    assert assigned == {
        "translator",
        "extractor",
        "summarizer",
        "analyst",
        "chapter_rule_generator",
        "namer",
        "reviewer",
        "council",
        "second_chance_translator",
    }
    assert roles["translator"]["model"] == "m/t"
    assert roles["second_chance_translator"]["model"] == "m/t"
    assert roles["judge"]["assigned"] is False


async def test_apply_refuses_invalid_effort_ladder_before_any_write(
    client: httpx.AsyncClient,
) -> None:
    """Atomicity: an incompatible ladder on the judge cancels the whole apply."""
    headers = await login(client, "admin", "admin")
    backend = await _new_backend(client, headers)
    backend_id = backend["id"]
    await _add_model(
        client,
        headers,
        backend_id,
        "m/effort",
        {"type": "effort", "values": ["low", "high"]},
    )
    await _add_model(client, headers, backend_id, "m/toggle", {"type": "toggle"})
    await _add_model(client, headers, backend_id, "m/old")

    judge = await client.put(
        "/api/llm/roles/judge",
        headers=headers,
        json={
            "backend_id": backend_id,
            "model": "m/effort",
            "thinking": True,
            "effort_ladder": ["low", "high"],
        },
    )
    assert judge.status_code == 200, judge.text
    translator = await client.put(
        "/api/llm/roles/translator",
        headers=headers,
        json={"backend_id": backend_id, "model": "m/old"},
    )
    assert translator.status_code == 200, translator.text

    saved = await _save_plan(
        client,
        headers,
        {
            "main": _selection(backend_id, "m/toggle"),
            "judge": _selection(backend_id, "m/toggle"),
        },
    )
    assert saved.status_code == 200, saved.text
    # The plan view also reports the refused ladder (same helper as apply).
    ladder_errors = [
        warning
        for warning in saved.json()["warnings"]
        if warning["code"] == "reasoning_incompatible" and warning["role"] == "judge"
    ]
    assert ladder_errors
    assert ladder_errors[0]["severity"] == "error"
    assert ladder_errors[0]["slot_id"] == "judge"
    before_version = (
        await client.get("/api/llm/versions", headers=headers)
    ).json()["current_version"]

    refused = await client.post("/api/llm/model-plan/apply", headers=headers)
    assert refused.status_code == 400
    detail = refused.json()["detail"]
    assert "plan de modeles refuse" in detail
    assert "judge" in detail
    # No partial write: the translator (valid) did not move either.
    roles = await _roles(client, headers)
    assert roles["translator"]["model"] == "m/old"
    assert roles["judge"]["model"] == "m/effort"
    after_version = (
        await client.get("/api/llm/versions", headers=headers)
    ).json()["current_version"]
    assert after_version == before_version


async def test_overridden_role_with_unavailable_selection_is_skipped(
    client: httpx.AsyncClient,
) -> None:
    """The overridden roles of an invalid slot are ignored, not written.

    Overrides are **per role** (not per slot): to ignore a model of a
    slot that became unavailable, all the roles of the slot must be overridden.
    """
    headers = await login(client, "admin", "admin")
    backend = await _new_backend(client, headers)
    backend_id = backend["id"]
    for model in ("m/t", "m/j"):
        await _add_model(client, headers, backend_id, model)
    saved = await _save_plan(
        client,
        headers,
        {
            "main": _selection(backend_id, "m/t"),
            "judge": _selection(backend_id, "m/j"),
        },
        overrides={"judge": True, "reviewer": True, "council": True},
    )
    assert saved.status_code == 200, saved.text

    deleted = await client.delete(
        f"/api/llm/backends/{backend_id}/models/m/j", headers=headers
    )
    assert deleted.status_code == 200, deleted.text

    applied = await client.post("/api/llm/model-plan/apply", headers=headers)
    assert applied.status_code == 200, applied.text
    body = applied.json()
    assert set(body["skipped_roles"]) == {"judge", "reviewer", "council"}
    assert "translator" in body["applied_roles"]
    assert any(
        warning["code"] == "selection_unavailable" and warning["slot_id"] == "judge"
        for warning in body["warnings"]
    )
    roles = await _roles(client, headers)
    assert all(
        roles[role]["assigned"] is False for role in ("judge", "reviewer", "council")
    )
    assert roles["translator"]["model"] == "m/t"


async def test_unknown_family_is_reported_but_never_guessed(
    client: httpx.AsyncClient,
) -> None:
    headers = await login(client, "admin", "admin")
    backend = await _new_backend(client, headers)
    backend_id = backend["id"]
    for model in ("translator-a", "judge-b"):
        await _add_model(client, headers, backend_id, model)
    saved = await _save_plan(
        client,
        headers,
        {
            "main": _selection(backend_id, "translator-a"),
            "judge": _selection(backend_id, "judge-b"),
        },
    )
    assert saved.status_code == 200, saved.text
    body = saved.json()
    slots = {slot["id"]: slot for slot in body["slots"]}
    assert slots["main"]["selected"]["family"] is None
    assert slots["judge"]["selected"]["family"] is None
    # Unknown family: no comparison possible, so no false positive.
    assert all(
        warning["code"] != "judge_family_matches_main"
        for warning in body["warnings"]
    )


async def test_plan_persistence_is_a_single_app_setting(
    client: httpx.AsyncClient, app: Any
) -> None:
    headers = await login(client, "admin", "admin")
    backend = await _new_backend(client, headers)
    await _add_model(client, headers, backend["id"], "qwen/qwen3-max")
    saved = await _save_plan(
        client, headers, {"main": _selection(backend["id"], "qwen/qwen3-max")}
    )
    assert saved.status_code == 200, saved.text

    assert mp.MODEL_PLAN_SETTING_KEY not in cs.SETTING_SCHEMAS
    async with app.state.session_factory() as session:
        row = await session.get(AppSetting, mp.MODEL_PLAN_SETTING_KEY)
        assert row is not None
        assert row.value["version"] == mp.MODEL_PLAN_VERSION
        assert row.value["slots"]["main"]["model"] == "qwen/qwen3-max"
    roles = await _roles(client, headers)
    assert roles["translator"]["assigned"] is False
    # The settings registry stays unchanged: `model_plan` is not part of it.
    settings = (await client.get("/api/llm/settings", headers=headers)).json()
    assert mp.MODEL_PLAN_SETTING_KEY not in {
        entry["key"] for entry in settings["settings"]
    }


async def test_model_plan_permissions_csrf_and_audit(
    client: httpx.AsyncClient, app: Any
) -> None:
    await make_user(app, "reader-plan", "readerpass1", "reader")
    await make_user(app, "editor-plan", "editorpass1", "editor")
    assert (await client.get("/api/llm/model-plan")).status_code == 401

    reader = await login(client, "reader-plan", "readerpass1")
    assert (await client.get("/api/llm/model-plan", headers=reader)).status_code == 200
    assert (
        await client.put(
            "/api/llm/model-plan", headers=reader, json={"slots": {}, "overrides": {}}
        )
    ).status_code == 403
    assert (
        await client.post(
            "/api/llm/model-plan/preview",
            headers=reader,
            json={"slots": {}, "overrides": {}},
        )
    ).status_code == 403
    assert (
        await client.post("/api/llm/model-plan/apply", headers=reader)
    ).status_code == 403

    editor = await login(client, "editor-plan", "editorpass1")
    assert (
        await client.put(
            "/api/llm/model-plan", headers=editor, json={"slots": {}, "overrides": {}}
        )
    ).status_code == 403
    assert (
        await client.post(
            "/api/llm/model-plan/preview",
            headers=editor,
            json={"slots": {}, "overrides": {}},
        )
    ).status_code == 403

    admin = await login(client, "admin", "admin")
    no_csrf = dict(admin)
    no_csrf.pop("x-csrf-token", None)
    assert (
        await client.put(
            "/api/llm/model-plan", headers=no_csrf, json={"slots": {}, "overrides": {}}
        )
    ).status_code == 403
    assert (
        await client.post(
            "/api/llm/model-plan/preview",
            headers=no_csrf,
            json={"slots": {}, "overrides": {}},
        )
    ).status_code == 403
    assert (
        await client.post("/api/llm/model-plan/apply", headers=no_csrf)
    ).status_code == 403

    backend = await _new_backend(client, admin)
    await _add_model(client, admin, backend["id"], "m/t")
    saved = await _save_plan(
        client, admin, {"main": _selection(backend["id"], "m/t")}
    )
    assert saved.status_code == 200, saved.text
    applied = await client.post("/api/llm/model-plan/apply", headers=admin)
    assert applied.status_code == 200, applied.text

    async with app.state.session_factory() as session:
        rows = list(await session.scalars(select(AuditLog)))
    actions = {(row.action, row.entity_id) for row in rows}
    assert ("llm.model_plan.saved", mp.MODEL_PLAN_SETTING_KEY) in actions
    assert ("llm.model_plan.applied", mp.MODEL_PLAN_SETTING_KEY) in actions


# ------------------------------------------------------- thinking per slot


async def _version(client: httpx.AsyncClient, headers: dict[str, str]) -> int:
    response = await client.get("/api/llm/versions", headers=headers)
    assert response.status_code == 200, response.text
    return response.json()["current_version"]


async def test_apply_slot_thinking_off_clears_reasoning_levers(
    client: httpx.AsyncClient,
) -> None:
    """Slot `false`: the role is turned off and its levers erased in the same write."""
    headers = await login(client, "admin", "admin")
    backend = await _new_backend(client, headers)
    backend_id = backend["id"]
    await _add_model(
        client,
        headers,
        backend_id,
        "m/reasoning",
        {"type": "budget_tokens", "min": 1024, "max": 16384},
    )
    assigned = await client.put(
        "/api/llm/roles/translator",
        headers=headers,
        json={
            "backend_id": backend_id,
            "model": "m/reasoning",
            "thinking": True,
            "reasoning_budget": 4096,
        },
    )
    assert assigned.status_code == 200, assigned.text

    saved = await _save_plan(
        client,
        headers,
        {"main": _selection(backend_id, "m/reasoning", thinking=False)},
    )
    assert saved.status_code == 200, saved.text
    body = saved.json()
    translator = next(slot for slot in body["slots"] if slot["id"] == "main")
    assert translator["selected"]["thinking"] is False
    role = next(row for row in body["roles"] if row["role"] == "translator")
    assert role["planned_thinking"] is False
    assert role["thinking"] is True
    assert role["matches_plan"] is False

    before_apply = await _version(client, headers)
    applied = await client.post("/api/llm/model-plan/apply", headers=headers)
    assert applied.status_code == 200, applied.text
    impacts = {impact["role"]: impact for impact in applied.json()["impacts"]}
    assert impacts["translator"]["changed"] is True
    # A single version bumped for the whole application.
    assert await _version(client, headers) == before_apply + 1

    role = (await _roles(client, headers))["translator"]
    assert role["thinking"] is False
    assert role["reasoning_budget"] is None
    # The empty second chance inherits the entire selection of the main slot.
    second = (await _roles(client, headers))["second_chance_translator"]
    assert second["thinking"] is False

    # Idempotent: re-applying changes nothing and no longer bumps.
    version_after = await _version(client, headers)
    again = await client.post("/api/llm/model-plan/apply", headers=headers)
    assert again.status_code == 200, again.text
    assert all(impact["changed"] is False for impact in again.json()["impacts"])
    assert await _version(client, headers) == version_after


async def test_apply_slot_thinking_inherit_leaves_stored_thinking_unchanged(
    client: httpx.AsyncClient,
) -> None:
    """Slot `null`: the stored thinking of the role is not touched."""
    headers = await login(client, "admin", "admin")
    backend = await _new_backend(client, headers)
    backend_id = backend["id"]
    await _add_model(
        client,
        headers,
        backend_id,
        "m/reasoning",
        {"type": "budget_tokens", "min": 1024, "max": 16384},
    )
    assigned = await client.put(
        "/api/llm/roles/judge",
        headers=headers,
        json={
            "backend_id": backend_id,
            "model": "m/reasoning",
            "thinking": True,
            "reasoning_budget": 4096,
        },
    )
    assert assigned.status_code == 200, assigned.text

    saved = await _save_plan(
        client, headers, {"judge": _selection(backend_id, "m/reasoning")}
    )
    assert saved.status_code == 200, saved.text
    role = next(row for row in saved.json()["roles"] if row["role"] == "judge")
    assert role["planned_thinking"] is None
    assert role["matches_plan"] is True

    applied = await client.post("/api/llm/model-plan/apply", headers=headers)
    assert applied.status_code == 200, applied.text
    judge = (await _roles(client, headers))["judge"]
    assert judge["thinking"] is True
    assert judge["reasoning_budget"] == 4096


async def test_apply_slot_thinking_on_sets_explicit_true(client: httpx.AsyncClient) -> None:
    """`True` enables thinking without touching the stored budget of the role."""
    headers = await login(client, "admin", "admin")
    backend = await _new_backend(client, headers)
    backend_id = backend["id"]
    await _add_model(
        client,
        headers,
        backend_id,
        "m/reasoning",
        {"type": "budget_tokens", "min": 1024, "max": 16384},
    )
    assigned = await client.put(
        "/api/llm/roles/translator",
        headers=headers,
        json={
            "backend_id": backend_id,
            "model": "m/reasoning",
            # No explicit thinking (inherited from the provider) but a budget set.
            "reasoning_budget": 4096,
        },
    )
    assert assigned.status_code == 200, assigned.text

    saved = await _save_plan(
        client,
        headers,
        {"main": _selection(backend_id, "m/reasoning", thinking=True)},
    )
    assert saved.status_code == 200, saved.text
    applied = await client.post("/api/llm/model-plan/apply", headers=headers)
    assert applied.status_code == 200, applied.text
    role = (await _roles(client, headers))["translator"]
    assert role["thinking"] is True
    # A `True` thinking must not erase the levers already set.
    assert role["reasoning_budget"] == 4096


async def test_matches_plan_accounts_for_the_slot_thinking(
    client: httpx.AsyncClient,
) -> None:
    headers = await login(client, "admin", "admin")
    backend = await _new_backend(client, headers)
    backend_id = backend["id"]
    await _add_model(client, headers, backend_id, "m/t")
    assigned = await client.put(
        "/api/llm/roles/judge",
        headers=headers,
        json={"backend_id": backend_id, "model": "m/t", "thinking": False},
    )
    assert assigned.status_code == 200, assigned.text

    def match(body: dict[str, Any]) -> bool:
        return next(row for row in body["roles"] if row["role"] == "judge")[
            "matches_plan"
        ]

    # Inherited thinking: backend/model are enough.
    inherited = await _save_plan(
        client, headers, {"judge": _selection(backend_id, "m/t")}
    )
    assert inherited.status_code == 200, inherited.text
    assert match(inherited.json()) is True

    # Explicit thinking different from the stored one: no equality.
    differs = await _save_plan(
        client, headers, {"judge": _selection(backend_id, "m/t", thinking=True)}
    )
    assert differs.status_code == 200, differs.text
    assert match(differs.json()) is False

    # Explicit thinking equal to the stored one: equality.
    same = await _save_plan(
        client, headers, {"judge": _selection(backend_id, "m/t", thinking=False)}
    )
    assert same.status_code == 200, same.text
    assert match(same.json()) is True


async def test_preview_accepts_and_exposes_slot_thinking(
    client: httpx.AsyncClient, app: Any
) -> None:
    headers = await login(client, "admin", "admin")
    backend = await _new_backend(client, headers)
    backend_id = backend["id"]
    await _add_model(client, headers, backend_id, "m/t")

    preview = await _preview_plan(
        client,
        headers,
        {"main": _selection(backend_id, "m/t", thinking=False)},
    )
    assert preview.status_code == 200, preview.text
    body = preview.json()
    slots = {slot["id"]: slot for slot in body["slots"]}
    assert slots["main"]["selected"]["thinking"] is False
    roles = {row["role"]: row for row in body["roles"]}
    assert roles["second_chance_translator"]["planned_thinking"] is False
    # The preview persists nothing.
    async with app.state.session_factory() as session:
        assert await session.get(AppSetting, mp.MODEL_PLAN_SETTING_KEY) is None


async def test_plan_refuses_thinking_off_on_a_mandatory_reasoning_model(
    client: httpx.AsyncClient,
) -> None:
    headers = await login(client, "admin", "admin")
    backend = await _new_backend(client, headers)
    backend_id = backend["id"]
    await _add_model(
        client,
        headers,
        backend_id,
        "m/mandatory",
        {"type": "toggle", "mandatory": True},
    )

    saved = await _save_plan(
        client,
        headers,
        {"judge": _selection(backend_id, "m/mandatory", thinking=False)},
    )
    assert saved.status_code == 200, saved.text
    errors = [
        warning
        for warning in saved.json()["warnings"]
        if warning["code"] == "reasoning_incompatible"
        and warning["role"] == "judge"
    ]
    assert errors
    assert errors[0]["severity"] == "error"
    assert errors[0]["slot_id"] == "judge"

    blocked = await client.post("/api/llm/model-plan/apply", headers=headers)
    assert blocked.status_code == 400
    assert "plan de modeles refuse" in blocked.json()["detail"]
    assert (await _roles(client, headers))["judge"]["assigned"] is False


async def test_plan_refuses_thinking_on_an_unknown_reasoning_profile(
    client: httpx.AsyncClient,
) -> None:
    headers = await login(client, "admin", "admin")
    backend = await _new_backend(client, headers)
    backend_id = backend["id"]
    await _add_model(client, headers, backend_id, "m/unknown-profile")

    saved = await _save_plan(
        client,
        headers,
        {"judge": _selection(backend_id, "m/unknown-profile", thinking=True)},
    )
    assert saved.status_code == 200, saved.text
    errors = [
        warning
        for warning in saved.json()["warnings"]
        if warning["code"] == "reasoning_incompatible"
        and warning["role"] == "judge"
    ]
    assert errors
    assert errors[0]["severity"] == "error"

    blocked = await client.post("/api/llm/model-plan/apply", headers=headers)
    assert blocked.status_code == 400
    assert "plan de modeles refuse" in blocked.json()["detail"]


async def test_second_chance_empty_inherits_the_main_model_and_thinking(
    client: httpx.AsyncClient,
) -> None:
    """Decision: an empty second chance inherits model **and** tri-state of the main slot."""
    headers = await login(client, "admin", "admin")
    backend = await _new_backend(client, headers)
    backend_id = backend["id"]
    for model in ("m/toggle-a", "m/toggle-b"):
        await _add_model(client, headers, backend_id, model, {"type": "toggle"})

    # An existing assignment, with another model and another thinking, is
    # indeed replaced by the selection inherited from the translator slot.
    assigned = await client.put(
        "/api/llm/roles/second_chance_translator",
        headers=headers,
        json={
            "backend_id": backend_id,
            "model": "m/toggle-b",
            "thinking": True,
        },
    )
    assert assigned.status_code == 200, assigned.text

    saved = await _save_plan(
        client,
        headers,
        {"main": _selection(backend_id, "m/toggle-a", thinking=False)},
    )
    assert saved.status_code == 200, saved.text
    roles = {row["role"]: row for row in saved.json()["roles"]}
    assert roles["second_chance_translator"]["planned_model"] == "m/toggle-a"
    assert roles["second_chance_translator"]["planned_thinking"] is False
    assert roles["second_chance_translator"]["planned_slot_id"] == "main"

    applied = await client.post("/api/llm/model-plan/apply", headers=headers)
    assert applied.status_code == 200, applied.text
    second = (await _roles(client, headers))["second_chance_translator"]
    assert second["model"] == "m/toggle-a"
    assert second["thinking"] is False

    # An explicit second_chance slot keeps its own tri-state: `None` leaves
    # the stored thinking (True), it does not inherit from the translator (False).
    assigned = await client.put(
        "/api/llm/roles/second_chance_translator",
        headers=headers,
        json={
            "backend_id": backend_id,
            "model": "m/toggle-b",
            "thinking": True,
        },
    )
    assert assigned.status_code == 200, assigned.text
    saved = await _save_plan(
        client,
        headers,
        {
            "main": _selection(backend_id, "m/toggle-a", thinking=False),
            "second_chance": _selection(backend_id, "m/toggle-b"),
        },
    )
    assert saved.status_code == 200, saved.text
    roles = {row["role"]: row for row in saved.json()["roles"]}
    assert roles["second_chance_translator"]["planned_model"] == "m/toggle-b"
    assert roles["second_chance_translator"]["planned_thinking"] is None
    applied = await client.post("/api/llm/model-plan/apply", headers=headers)
    assert applied.status_code == 200, applied.text
    second = (await _roles(client, headers))["second_chance_translator"]
    assert second["model"] == "m/toggle-b"
    assert second["thinking"] is True

    # Explicit `True` forces thinking, even if the stored one is off.
    assigned = await client.put(
        "/api/llm/roles/second_chance_translator",
        headers=headers,
        json={
            "backend_id": backend_id,
            "model": "m/toggle-b",
            "thinking": False,
        },
    )
    assert assigned.status_code == 200, assigned.text
    saved = await _save_plan(
        client,
        headers,
        {
            "main": _selection(backend_id, "m/toggle-a", thinking=False),
            "second_chance": _selection(backend_id, "m/toggle-b", thinking=True),
        },
    )
    assert saved.status_code == 200, saved.text
    applied = await client.post("/api/llm/model-plan/apply", headers=headers)
    assert applied.status_code == 200, applied.text
    assert (await _roles(client, headers))["second_chance_translator"]["thinking"] is True


async def test_second_chance_inherit_none_leaves_each_role_stored_thinking(
    client: httpx.AsyncClient,
) -> None:
    """Translator `thinking: null`: the fallback inherits `None` (keeps the stored one)."""
    headers = await login(client, "admin", "admin")
    backend = await _new_backend(client, headers)
    backend_id = backend["id"]
    for model in ("m/toggle-a", "m/toggle-b"):
        await _add_model(client, headers, backend_id, model, {"type": "toggle"})
    assigned = await client.put(
        "/api/llm/roles/second_chance_translator",
        headers=headers,
        json={
            "backend_id": backend_id,
            "model": "m/toggle-b",
            "thinking": False,
        },
    )
    assert assigned.status_code == 200, assigned.text

    saved = await _save_plan(
        client, headers, {"main": _selection(backend_id, "m/toggle-a")}
    )
    assert saved.status_code == 200, saved.text
    roles = {row["role"]: row for row in saved.json()["roles"]}
    assert roles["second_chance_translator"]["planned_model"] == "m/toggle-a"
    assert roles["second_chance_translator"]["planned_thinking"] is None

    applied = await client.post("/api/llm/model-plan/apply", headers=headers)
    assert applied.status_code == 200, applied.text
    second = (await _roles(client, headers))["second_chance_translator"]
    assert second["model"] == "m/toggle-a"
    # The inherited tri-state is `None`: the stored thinking of the role is kept.
    assert second["thinking"] is False


async def test_v1_plan_loads_with_inherited_thinking_and_is_not_rewritten(
    client: httpx.AsyncClient, app: Any
) -> None:
    """v1 tolerance: a plan without `thinking` is read as is, without rewriting."""
    headers = await login(client, "admin", "admin")
    backend = await _new_backend(client, headers)
    backend_id = backend["id"]
    await _add_model(client, headers, backend_id, "m/t")
    legacy = {
        "version": 1,
        "slots": {
            "translator": {"backend_id": backend_id, "model": "m/t"},
            # Non-boolean value: tolerance -> `None` (inherit), no failure.
            "judge": {
                "backend_id": backend_id,
                "model": "m/t",
                "thinking": "yes",
            },
        },
        "overrides": {},
    }
    async with app.state.session_factory() as session:
        session.add(AppSetting(key=mp.MODEL_PLAN_SETTING_KEY, value=legacy))
        await session.commit()

    body = await _plan(client, headers)
    slots = {slot["id"]: slot for slot in body["slots"]}
    assert slots["main"]["selected"]["thinking"] is None
    assert slots["judge"]["selected"]["thinking"] is None

    # Loading neither migrates nor rewrites the plan: the v1 value stays intact.
    async with app.state.session_factory() as session:
        row = await session.get(AppSetting, mp.MODEL_PLAN_SETTING_KEY)
        assert row is not None
        assert row.value == legacy
        assert "thinking" not in row.value["slots"]["translator"]

    # The next PUT rewrites in v3, with the explicit `thinking` field.
    saved = await _save_plan(
        client, headers, {"main": _selection(backend_id, "m/t")}
    )
    assert saved.status_code == 200, saved.text
    async with app.state.session_factory() as session:
        row = await session.get(AppSetting, mp.MODEL_PLAN_SETTING_KEY)
        assert row is not None
        assert row.value["version"] == 3
        assert row.value["slots"]["main"]["thinking"] is None


async def test_legacy_v2_plan_maps_translator_to_main_and_ignores_naming_utility(
    client: httpx.AsyncClient, app: Any
) -> None:
    """v2 tolerance: `main` comes from `translator`, `naming`/`utility` are ignored.

    No rewriting or silent override on load: the roles of the
    old slots keep their current model; they change only on the
    next application (which writes `main` to all its roles).
    """
    headers = await login(client, "admin", "admin")
    backend = await _new_backend(client, headers)
    backend_id = backend["id"]
    for model in ("m/main", "m/judge", "m/naming", "m/utility", "m/second"):
        await _add_model(client, headers, backend_id, model)
    legacy = {
        "version": 2,
        "slots": {
            "translator": {"backend_id": backend_id, "model": "m/main", "thinking": False},
            "judge": {"backend_id": backend_id, "model": "m/judge", "thinking": None},
            "naming": {"backend_id": backend_id, "model": "m/naming", "thinking": None},
            "utility": {"backend_id": backend_id, "model": "m/utility", "thinking": None},
            "second_chance": {
                "backend_id": backend_id,
                "model": "m/second",
                "thinking": True,
            },
        },
        "overrides": {"namer": True},
    }
    async with app.state.session_factory() as session:
        session.add(AppSetting(key=mp.MODEL_PLAN_SETTING_KEY, value=legacy))
        await session.commit()

    body = await _plan(client, headers)
    slots = {slot["id"]: slot for slot in body["slots"]}
    assert set(slots) == {"main", "judge", "second_chance"}
    assert slots["main"]["selected"]["model"] == "m/main"
    assert slots["main"]["selected"]["thinking"] is False
    assert slots["judge"]["selected"]["model"] == "m/judge"
    assert slots["second_chance"]["selected"]["model"] == "m/second"
    # The former `naming`/`utility` slots do not appear as slots.
    assert body["overrides"] == {"namer": True}

    # Read-only: the stored v2 value is not rewritten.
    async with app.state.session_factory() as session:
        row = await session.get(AppSetting, mp.MODEL_PLAN_SETTING_KEY)
        assert row is not None
        assert row.value == legacy
    # No role was written by the read.
    roles = await _roles(client, headers)
    assert not any(role["assigned"] for role in roles.values())


async def test_thinking_only_change_bumps_config_version_once_and_is_idempotent(
    client: httpx.AsyncClient,
) -> None:
    """A thinking-only change changes the spec: one bump, then idempotence."""
    headers = await login(client, "admin", "admin")
    backend = await _new_backend(client, headers)
    backend_id = backend["id"]
    await _add_model(client, headers, backend_id, "m/toggle", {"type": "toggle"})
    assigned = await client.put(
        "/api/llm/roles/translator",
        headers=headers,
        json={
            "backend_id": backend_id,
            "model": "m/toggle",
            "thinking": True,
        },
    )
    assert assigned.status_code == 200, assigned.text

    saved = await _save_plan(
        client,
        headers,
        {"main": _selection(backend_id, "m/toggle", thinking=False)},
    )
    assert saved.status_code == 200, saved.text

    before_apply = await _version(client, headers)
    applied = await client.post("/api/llm/model-plan/apply", headers=headers)
    assert applied.status_code == 200, applied.text
    impacts = {impact["role"]: impact for impact in applied.json()["impacts"]}
    assert impacts["translator"]["changed"] is True
    # The spec differs only by thinking: a single bump for the application.
    assert await _version(client, headers) == before_apply + 1
    assert (await _roles(client, headers))["translator"]["thinking"] is False

    version_after = await _version(client, headers)
    again = await client.post("/api/llm/model-plan/apply", headers=headers)
    assert again.status_code == 200, again.text
    assert all(impact["changed"] is False for impact in again.json()["impacts"])
    assert await _version(client, headers) == version_after


async def test_thinking_off_keeps_an_inert_effort_ladder_on_an_effort_model(
    client: httpx.AsyncClient,
) -> None:
    """A ladder on an `effort` model stays stored but inert under thinking off."""
    headers = await login(client, "admin", "admin")
    backend = await _new_backend(client, headers)
    backend_id = backend["id"]
    await _add_model(
        client,
        headers,
        backend_id,
        "m/effort",
        {"type": "effort", "values": ["low", "high"]},
    )
    assigned = await client.put(
        "/api/llm/roles/judge",
        headers=headers,
        json={
            "backend_id": backend_id,
            "model": "m/effort",
            "thinking": True,
            "reasoning_effort": "low",
            "effort_ladder": ["low", "high"],
        },
    )
    assert assigned.status_code == 200, assigned.text

    saved = await _save_plan(
        client,
        headers,
        {"judge": _selection(backend_id, "m/effort", thinking=False)},
    )
    assert saved.status_code == 200, saved.text
    assert not [
        warning
        for warning in saved.json()["warnings"]
        if warning["code"] == "reasoning_incompatible"
    ]

    applied = await client.post("/api/llm/model-plan/apply", headers=headers)
    assert applied.status_code == 200, applied.text
    judge = (await _roles(client, headers))["judge"]
    assert judge["thinking"] is False
    assert judge["reasoning_effort"] is None
    # The ladder is not erased: it stays stored (inert) for a later
    # re-enabling of thinking.
    assert judge["effort_ladder"] == ["low", "high"]


@pytest.mark.parametrize(
    "target_model, target_profile",
    [
        ("m/toggle", {"type": "toggle"}),
        ("m/budget", {"type": "budget_tokens", "min": 1024, "max": 16384}),
    ],
)
async def test_invalid_ladder_with_thinking_off_and_model_change_is_surfaced(
    client: httpx.AsyncClient,
    target_model: str,
    target_profile: dict[str, Any],
) -> None:
    """Thinking off does not erase a ladder invalid for the new model.

    Chosen behavior: the view reports the error and the application refuses without
    partial writing (never a silent erasure of the ladder). Covers
    the two profiles that refuse escalation (`toggle` and `budget_tokens`).
    """
    headers = await login(client, "admin", "admin")
    backend = await _new_backend(client, headers)
    backend_id = backend["id"]
    await _add_model(
        client,
        headers,
        backend_id,
        "m/effort",
        {"type": "effort", "values": ["low", "high"]},
    )
    await _add_model(client, headers, backend_id, target_model, target_profile)
    assigned = await client.put(
        "/api/llm/roles/reviewer",
        headers=headers,
        json={
            "backend_id": backend_id,
            "model": "m/effort",
            "thinking": True,
            "effort_ladder": ["low", "high"],
        },
    )
    assert assigned.status_code == 200, assigned.text

    saved = await _save_plan(
        client,
        headers,
        {"main": _selection(backend_id, target_model, thinking=False)},
    )
    assert saved.status_code == 200, saved.text
    errors = [
        warning
        for warning in saved.json()["warnings"]
        if warning["code"] == "reasoning_incompatible"
        and warning["role"] == "reviewer"
    ]
    assert errors
    assert errors[0]["severity"] == "error"

    before_version = await _version(client, headers)
    blocked = await client.post("/api/llm/model-plan/apply", headers=headers)
    assert blocked.status_code == 400
    assert "plan de modeles refuse" in blocked.json()["detail"]
    reviewer = (await _roles(client, headers))["reviewer"]
    assert reviewer["model"] == "m/effort"
    assert reviewer["effort_ladder"] == ["low", "high"]
    assert await _version(client, headers) == before_version
