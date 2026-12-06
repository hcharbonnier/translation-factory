"""Plan de modeles guide par slots (API backend, sans UI).

Couvre : plan vide, sauvegarde inerte, application vers l'ensemble exact des
roles, surcharges respectees, parametres des roles conserves, avertissements
famille/seconde chance/`toggle`, garde de raisonnement surfacée et bloquante a
l'application, validation des selections et rayon d'invalidation.
"""

from __future__ import annotations

from typing import Any

import httpx

from factory.llm import config_store as cs
from tests.web.conftest import login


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


def _selection(backend_id: str, model: str) -> dict[str, str]:
    return {"backend_id": backend_id, "model": model}


async def test_empty_plan_exposes_slots_without_selection(client: httpx.AsyncClient) -> None:
    headers = await login(client, "admin", "admin")
    body = await _plan(client, headers)

    slots = {slot["id"]: slot for slot in body["slots"]}
    assert set(slots) == {"translator", "judge", "naming", "utility", "second_chance"}
    assert slots["judge"]["roles"] == ["judge", "reviewer", "council"]
    assert slots["utility"]["roles"] == [
        "extractor",
        "summarizer",
        "analyst",
        "chapter_rule_generator",
    ]
    assert slots["second_chance"]["optional"] is True
    assert slots["second_chance"]["fallback_slot"] == "translator"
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
    models = ("qwen/qwen3-max", "deepseek/deepseek-chat", "z-ai/glm-4.6", "xiaomi/mimo")
    for model in models:
        await _add_model(client, headers, backend_id, model)

    before_version = (await client.get("/api/llm/versions", headers=headers)).json()[
        "current_version"
    ]
    saved = await _save_plan(
        client,
        headers,
        {
            "translator": _selection(backend_id, "qwen/qwen3-max"),
            "judge": _selection(backend_id, "deepseek/deepseek-chat"),
            "naming": _selection(backend_id, "z-ai/glm-4.6"),
            "utility": _selection(backend_id, "xiaomi/mimo"),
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
        "judge": "deepseek/deepseek-chat",
        "reviewer": "deepseek/deepseek-chat",
        "council": "deepseek/deepseek-chat",
        "namer": "z-ai/glm-4.6",
        "extractor": "xiaomi/mimo",
        "summarizer": "xiaomi/mimo",
        "analyst": "xiaomi/mimo",
        "chapter_rule_generator": "xiaomi/mimo",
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
            "translator": _selection(backend_id, "m/translator"),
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
            "translator": _selection(backend_id, "m/translator"),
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
    for model in ("qwen/qwen3-max", "qwen/qwen3-namer"):
        await _add_model(client, headers, backend_id, model, toggle)

    saved = await _save_plan(
        client,
        headers,
        {
            "translator": _selection(backend_id, "qwen/qwen3-max"),
            "judge": _selection(backend_id, "qwen/qwen3-max"),
            "naming": _selection(backend_id, "qwen/qwen3-namer"),
            "second_chance": _selection(backend_id, "qwen/qwen3-max"),
        },
    )
    assert saved.status_code == 200, saved.text
    body = saved.json()

    codes = [warning["code"] for warning in body["warnings"]]
    assert "judge_family_matches_translator" in codes
    assert "naming_family_matches_judge" in codes
    assert "second_chance_matches_translator" in codes
    assert codes.count("reasoning_toggle_unbounded") == 4
    assert all(warning["severity"] == "warning" for warning in body["warnings"])
    second = next(
        warning
        for warning in body["warnings"]
        if warning["code"] == "second_chance_matches_translator"
    )
    assert second["guidance"] == body["second_chance_guidance"]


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


async def test_selection_validation_never_invents_a_model(
    client: httpx.AsyncClient, app: Any
) -> None:
    headers = await login(client, "admin", "admin")
    backend = await _new_backend(client, headers)
    backend_id = backend["id"]
    await _add_model(client, headers, backend_id, "m/known")

    unknown_backend = await _save_plan(
        client, headers, {"translator": _selection("bk_missing", "m/known")}
    )
    assert unknown_backend.status_code == 404

    unknown_model = await _save_plan(
        client, headers, {"translator": _selection(backend_id, "m/unknown")}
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
        client, headers, {"translator": _selection(backend_id, "m/candidate")}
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
        {"translator": _selection(backend_id, "m/known")},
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
        client, headers, {"translator": _selection(backend_id, "m/new")}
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
