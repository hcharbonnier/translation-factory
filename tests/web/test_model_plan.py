"""Plan de modeles guide par slots (API backend, sans UI).

Couvre : plan vide, sauvegarde inerte, application vers l'ensemble exact des
roles, surcharges respectees, parametres des roles conserves, avertissements
famille/seconde chance/`toggle`, garde de raisonnement surfacée et bloquante a
l'application, validation des selections et rayon d'invalidation.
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

    # La sauvegarde du plan ne touche a aucun role et ne bumpe pas la version.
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

    # Sans surcharge, le juge change de modele : les autres reglages restent.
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


async def test_main_slot_warns_about_shared_naming_and_review_independence(
    client: httpx.AsyncClient,
) -> None:
    """Le slot `main` partage le modele avec namer/reviewer/council (souple).

    C'est le compromis assume de la structure equilibree : l'avertissement est
    non bloquant, et les surcharges de role le font disparaitre (moins de deux
    roles encore servis par `main`).
    """
    headers = await login(client, "admin", "admin")
    backend = await _new_backend(client, headers)
    backend_id = backend["id"]
    await _add_model(client, headers, backend_id, "qwen/qwen3-max")

    saved = await _save_plan(
        client, headers, {"main": _selection(backend_id, "qwen/qwen3-max")}
    )
    assert saved.status_code == 200, saved.text
    shared = [
        warning
        for warning in saved.json()["warnings"]
        if warning["code"] == "main_shared_naming_review_independence"
    ]
    assert len(shared) == 1
    assert shared[0]["severity"] == "warning"
    assert shared[0]["slot_id"] == "main"
    for role in ("namer", "reviewer", "council"):
        assert role in shared[0]["message"]
    assert shared[0]["guidance"]

    # Avertissement souple : l'application passe.
    applied = await client.post("/api/llm/model-plan/apply", headers=headers)
    assert applied.status_code == 200, applied.text

    # Surcharger deux des trois roles supprime le partage effectif.
    saved = await _save_plan(
        client,
        headers,
        {"main": _selection(backend_id, "qwen/qwen3-max")},
        overrides={"reviewer": True, "council": True},
    )
    assert saved.status_code == 200, saved.text
    assert not [
        warning
        for warning in saved.json()["warnings"]
        if warning["code"] == "main_shared_naming_review_independence"
    ]


async def test_preview_returns_live_warnings_without_persisting(
    client: httpx.AsyncClient, app: Any
) -> None:
    """L'apercu projette la vue complete sans ecrire plan, role ni version.

    Il porte aussi le vocabulaire de borne : un modele `toggle` est `on_off`,
    jamais « borne » (`can_bound_reasoning` faux).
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

    # Aucune ecriture : plan toujours vide, aucun role assigne, version stable.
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
    """Un conflit projete (toggle + effort stocke) est visible des l'apercu."""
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

    # L'apercu n'a rien persiste ni applique.
    assert (await _plan(client, headers))["slots"][0]["selected"] is None
    assert (await _roles(client, headers))["reviewer"]["model"] == "m/effort"
    async with app.state.session_factory() as session:
        assert await session.get(AppSetting, mp.MODEL_PLAN_SETTING_KEY) is None


async def test_preview_reports_unavailable_selection_without_persisting(
    client: httpx.AsyncClient, app: Any
) -> None:
    """Une selection supprimee est signalee en erreur par l'apercu, sans ecriture."""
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

    # La surcharge du role est la porte de sortie : aucune ecriture le concernant.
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
    """Un role du slot principal garde `reasoning_effort` : un modele `toggle` le refuse.

    La vue du plan doit remonter l'erreur (role + slot) exactement comme
    `role_impact`, et l'application doit refuser sans ecrire aucun role.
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

    # Le reviewer (slot principal) porte un effort stocke, valide sur un modele effort.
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

    # Aucune ecriture : le reviewer conserve son modele et son effort.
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
    # Les slots non selectionnes (juge) ne touchent aucun role. La seconde
    # chance non renseignee retombe sur le modele du slot principal.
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
    """Atomicite : une echelle incompatible sur le juge annule tout l'apply."""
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
    # La vue du plan remonte aussi l'echelle refusee (meme helper que l'apply).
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
    # Aucune ecriture partielle : le traducteur (valide) n'a pas bouge non plus.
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
    """Les roles surcharges d'un slot invalide sont ignores, pas ecrits.

    Les surcharges sont **par role** (pas par slot) : pour ignorer un modele de
    slot devenu indisponible, tous les roles du slot doivent etre surcharges.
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
    # Famille inconnue : aucune comparaison possible, donc aucun faux positif.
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
    # Le registre des reglages reste inchange : `model_plan` n'y figure pas.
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


# ------------------------------------------------------- thinking par slot


async def _version(client: httpx.AsyncClient, headers: dict[str, str]) -> int:
    response = await client.get("/api/llm/versions", headers=headers)
    assert response.status_code == 200, response.text
    return response.json()["current_version"]


async def test_apply_slot_thinking_off_clears_reasoning_levers(
    client: httpx.AsyncClient,
) -> None:
    """Slot `false` : le role est coupe et ses leviers effaces dans la meme ecriture."""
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
    # Une seule version bumpee pour toute l'application.
    assert await _version(client, headers) == before_apply + 1

    role = (await _roles(client, headers))["translator"]
    assert role["thinking"] is False
    assert role["reasoning_budget"] is None
    # La seconde chance vide herite la selection entiere du slot principal.
    second = (await _roles(client, headers))["second_chance_translator"]
    assert second["thinking"] is False

    # Idempotent : re-appliquer ne change rien et ne bumpe plus.
    version_after = await _version(client, headers)
    again = await client.post("/api/llm/model-plan/apply", headers=headers)
    assert again.status_code == 200, again.text
    assert all(impact["changed"] is False for impact in again.json()["impacts"])
    assert await _version(client, headers) == version_after


async def test_apply_slot_thinking_inherit_leaves_stored_thinking_unchanged(
    client: httpx.AsyncClient,
) -> None:
    """Slot `null` : le thinking stocke du role n'est pas touche."""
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
    """`True` active la pensee sans toucher au budget stocke du role."""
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
            # Aucun thinking explicite (herite du provider) mais un budget pose.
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
    # Un thinking `True` ne doit pas effacer les leviers deja poses.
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

    # Thinking herite : backend/modele suffisent.
    inherited = await _save_plan(
        client, headers, {"judge": _selection(backend_id, "m/t")}
    )
    assert inherited.status_code == 200, inherited.text
    assert match(inherited.json()) is True

    # Thinking explicite different du stocke : pas d'egalite.
    differs = await _save_plan(
        client, headers, {"judge": _selection(backend_id, "m/t", thinking=True)}
    )
    assert differs.status_code == 200, differs.text
    assert match(differs.json()) is False

    # Thinking explicite egal au stocke : egalite.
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
    # L'apercu ne persiste rien.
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
    """Decision : un second-chance vide herite modele **et** tri-etat du slot principal."""
    headers = await login(client, "admin", "admin")
    backend = await _new_backend(client, headers)
    backend_id = backend["id"]
    for model in ("m/toggle-a", "m/toggle-b"):
        await _add_model(client, headers, backend_id, model, {"type": "toggle"})

    # Une affectation existante, avec un autre modele et un autre thinking, est
    # bien remplacee par la selection heritee du slot traducteur.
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

    # Un slot second_chance explicite garde son propre tri-etat : `None` laisse
    # le thinking stocke (True), il n'herite pas du traducteur (False).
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

    # `True` explicite force la pensee, meme si le stocke est coupe.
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
    """Translator `thinking: null` : le repli herite `None` (conserve le stocke)."""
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
    # Le tri-etat herite est `None` : le thinking stocke du role est conserve.
    assert second["thinking"] is False


async def test_v1_plan_loads_with_inherited_thinking_and_is_not_rewritten(
    client: httpx.AsyncClient, app: Any
) -> None:
    """Tolerance v1 : un plan sans `thinking` se lit tel quel, sans reecriture."""
    headers = await login(client, "admin", "admin")
    backend = await _new_backend(client, headers)
    backend_id = backend["id"]
    await _add_model(client, headers, backend_id, "m/t")
    legacy = {
        "version": 1,
        "slots": {
            "translator": {"backend_id": backend_id, "model": "m/t"},
            # Valeur non booleenne : tolerance -> `None` (heriter), pas d'echec.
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

    # Le chargement ne migre ni ne reecrit le plan : la valeur v1 reste intacte.
    async with app.state.session_factory() as session:
        row = await session.get(AppSetting, mp.MODEL_PLAN_SETTING_KEY)
        assert row is not None
        assert row.value == legacy
        assert "thinking" not in row.value["slots"]["translator"]

    # Le prochain PUT reecrit en v3, avec le champ `thinking` explicite.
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
    """Tolerance v2 : `main` vient de `translator`, `naming`/`utility` sont ignores.

    Aucune reecriture ni surcharge silencieuse au chargement : les roles des
    anciens slots gardent leur modele courant ; ils ne changent qu'a la
    prochaine application (qui ecrit `main` sur tous ses roles).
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
    # Les anciens slots `naming`/`utility` n'apparaissent pas comme slots.
    assert body["overrides"] == {"namer": True}

    # Lecture seule : la valeur v2 stockee n'est pas reecrite.
    async with app.state.session_factory() as session:
        row = await session.get(AppSetting, mp.MODEL_PLAN_SETTING_KEY)
        assert row is not None
        assert row.value == legacy
    # Aucun role n'a ete ecrit par la lecture.
    roles = await _roles(client, headers)
    assert not any(role["assigned"] for role in roles.values())


async def test_thinking_only_change_bumps_config_version_once_and_is_idempotent(
    client: httpx.AsyncClient,
) -> None:
    """Un changement de thinking seul change le spec : un bump, puis idempotence."""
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
    # Le spec ne differe que par le thinking : un seul bump pour l'application.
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
    """Une echelle sur modele `effort` reste stockee mais inerte sous thinking off."""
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
    # L'echelle n'est pas effacee : elle reste stockee (inerte) pour un
    # rallumage ulterieur de la pensee.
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
    """Thinking off n'efface pas une echelle invalide pour le nouveau modele.

    Comportement choisi : la vue signale l'erreur et l'application refuse sans
    ecriture partielle (jamais un effacement silencieux de l'echelle). Couvre
    les deux profils qui refusent l'escalade (`toggle` et `budget_tokens`).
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
