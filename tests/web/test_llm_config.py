"""Espace admin LLM (M3) : CRUD backends/modèles/rôles, réglages, secrets, impact.

Couvre §6 du plan : 409 (ressource utilisée), CSRF, **jamais** de clé dans les
réponses (D-M11), test journalisé, rayon d'invalidation (§7.4), permissions (§9).
"""

from __future__ import annotations

from typing import Any

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from factory.db.orm import (
    AppSetting,
    AuditLog,
    Chapter,
    LlmCall,
    Segment,
    Translation,
    Work,
)
from factory.llm import secrets as sec
from factory.orchestration.manager import JobManager
from factory.web.app import create_app
from tests.helpers import build_stub_gateway, make_transport
from tests.web.conftest import login, make_user

MASTER = "master-secret-test-1234567890abcd"


@pytest.fixture(autouse=True)
def _master_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sec, "_from_env", lambda: MASTER)


class LlmHarness:
    def __init__(self, app: Any) -> None:
        self.app = app

    def client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app), base_url="http://testserver"
        )


def make_harness(engine: Any, tmp_path: Any, transport: Any) -> Any:
    async def build() -> LlmHarness:
        session_factory = async_sessionmaker(engine, expire_on_commit=False)

        async def gateway_factory(run_id: str) -> Any:
            return build_stub_gateway(None, transport, tmp_path, run_id=run_id)

        manager = JobManager(session_factory, gateway_factory=gateway_factory)
        app = create_app(session_factory, cookie_secure=False, orchestrator=manager)
        return LlmHarness(app)

    return build()


@pytest_asyncio.fixture
async def harness(engine, tmp_path) -> LlmHarness:
    transport = make_transport(lambda model, body: '{"a": 1}')
    built = await make_harness(engine, tmp_path, transport)
    async with built.app.router.lifespan_context(built.app):
        yield built


async def _create_backend(client: httpx.AsyncClient, headers: dict[str, str], **overrides: Any) -> dict:
    payload = {
        "name": "openrouter",
        "provider": "openrouter",
        "base_url": "https://openrouter.ai/api/v1",
        "api_key": "sk-live-abcdefgh1234",
    }
    payload.update(overrides)
    response = await client.post("/api/llm/backends", headers=headers, json=payload)
    assert response.status_code == 201, response.text
    return response.json()


#: Les 9 rôles : l'aperçu d'impact compare à la config **active** (§7.4, même
#: constat que le badge « corpus déprécié ») — la base est la seule source
#: (D-M29), la config n'est « prête » qu'une fois les 9 affectés.
_ALL_ROLES = (
    "extractor", "analyst", "summarizer", "translator", "second_chance_translator",
    "judge", "reviewer", "council", "chapter_rule_generator",
)


async def _assign_all_roles(
    client: httpx.AsyncClient, headers: dict[str, str], backend_id: str, translator_model: str = "m/t"
) -> None:
    for role in _ALL_ROLES:
        model = translator_model if role == "translator" else f"m/{role}"
        response = await client.put(
            f"/api/llm/roles/{role}",
            headers=headers,
            json={"backend_id": backend_id, "model": model},
        )
        assert response.status_code == 200, response.text


# ------------------------------------------------------------------ backends


async def test_provider_presets_feed_the_backend_form(harness: LlmHarness) -> None:
    client = harness.client()
    async with client:
        headers = await login(client, "admin", "admin")
        response = await client.get("/api/llm/provider-presets", headers=headers)
        assert response.status_code == 200, response.text
        presets = response.json()
        by_id = {preset["id"]: preset for preset in presets}
        assert "openrouter" in by_id
        assert by_id["openrouter"]["base_url"] == "https://openrouter.ai/api/v1"
        assert by_id["openrouter"]["key_required"] is True
        assert by_id["openrouter"]["endpoint_editable"] is False
        custom = by_id["openai_compatible"]
        assert custom["kind"] == "custom"
        assert custom["endpoint_editable"] is True
        assert custom["base_url"] == ""
        customs = [preset for preset in presets if preset["kind"] == "custom"]
        assert len(customs) == 1


async def test_backend_crud_never_returns_the_key(harness: LlmHarness) -> None:
    client = harness.client()
    async with client:
        headers = await login(client, "admin", "admin")
        created = await _create_backend(client, headers)
        assert created["id"].startswith("bk_")
        assert created["key_set"] is True
        assert created["key_hint"] == "…1234"
        assert "sk-live-abcdefgh1234" not in str(created)

        listing = (await client.get("/api/llm/backends", headers=headers)).json()
        assert len(listing) == 1
        assert "sk-live" not in str(listing)

        renamed = (
            await client.patch(
                f"/api/llm/backends/{created['id']}",
                headers=headers,
                json={"name": "or-main"},
            )
        ).json()
        assert renamed["name"] == "or-main"
        assert renamed["key_set"] is True, "la clé existante est conservée"

        assert (
            await client.delete(f"/api/llm/backends/{created['id']}", headers=headers)
        ).status_code == 204


async def test_backend_rate_limit_override_roundtrip(harness: LlmHarness) -> None:
    """Debit par backend : NULL herite, valeur posee, clear efface (D-M26)."""
    client = harness.client()
    async with client:
        headers = await login(client, "admin", "admin")
        created = await _create_backend(client, headers, rate_limit_per_second=2.5)
        assert created["rate_limit_per_second"] == 2.5

        patched = (
            await client.patch(
                f"/api/llm/backends/{created['id']}",
                headers=headers,
                json={"rate_limit_per_second": 0},
            )
        ).json()
        assert patched["rate_limit_per_second"] == 0

        cleared = (
            await client.patch(
                f"/api/llm/backends/{created['id']}",
                headers=headers,
                json={"clear_rate_limit": True},
            )
        ).json()
        assert cleared["rate_limit_per_second"] is None

        refused = await client.patch(
            f"/api/llm/backends/{created['id']}",
            headers=headers,
            json={"rate_limit_per_second": -1},
        )
        assert refused.status_code == 422


async def test_backend_name_conflict_and_used_deletion(harness: LlmHarness) -> None:
    client = harness.client()
    async with client:
        headers = await login(client, "admin", "admin")
        backend = await _create_backend(client, headers)
        duplicate = await client.post(
            "/api/llm/backends",
            headers=headers,
            json={"name": "openrouter", "provider": "p", "base_url": "u"},
        )
        assert duplicate.status_code == 409

        await client.post(
            "/api/llm/backends",
            headers=headers,
            json={"name": "second", "provider": "p", "base_url": "https://x/v1"},
        )
        models = (
            await client.post(
                f"/api/llm/backends/{backend['id']}/models",
                headers=headers,
                json={"model_name": "m/t"},
            )
        ).json()
        assert models["source"] == "manual"
        role = await client.put(
            "/api/llm/roles/translator",
            headers=headers,
            json={"backend_id": backend["id"], "model": "m/t"},
        )
        assert role.status_code == 200, role.text

        conflict = await client.delete(f"/api/llm/backends/{backend['id']}", headers=headers)
        assert conflict.status_code == 409
        assert "m/t" in conflict.json()["detail"], "la garde porte sur les modèles"

        # Suppression autorisée avec avertissement : les affectations des rôles
        # concernés sont retirées avec le modèle (rôle « à assigner »).
        deleted = await client.delete(
            f"/api/llm/backends/{backend['id']}/models/m/t", headers=headers
        )
        assert deleted.status_code == 200
        assert deleted.json() == {"model_name": "m/t", "unassigned_roles": ["translator"]}
        roles = {
            r["role"]: r for r in (await client.get("/api/llm/roles", headers=headers)).json()
        }
        assert roles["translator"]["assigned"] is False, "l'affectation meurt avec le modèle"

        # Réaffecter : l'identifiant supprimé n'est pas rétabli ; une seconde
        # suppression renvoie un 404 explicite.
        await client.put(
            "/api/llm/roles/translator",
            headers=headers,
            json={"backend_id": backend["id"], "model": "m/other"},
        )
        assert (
            await client.delete(f"/api/llm/backends/{backend['id']}/models/m/t", headers=headers)
        ).status_code == 404
        # Le backend n'a plus de modèle enregistré : suppression possible, les
        # affectations orphelines (modèle jamais enregistré) partent avec lui.
        assert (
            await client.delete(f"/api/llm/backends/{backend['id']}", headers=headers)
        ).status_code == 204
        roles = {
            r["role"]: r for r in (await client.get("/api/llm/roles", headers=headers)).json()
        }
        assert roles["translator"]["assigned"] is False
        second = (await client.get("/api/llm/backends", headers=headers)).json()[0]
        assert (
            await client.delete(f"/api/llm/backends/{second['id']}", headers=headers)
        ).status_code == 204


async def test_backend_requires_master_key_for_secrets(
    harness: LlmHarness, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sec, "_from_env", lambda: "")
    client = harness.client()
    async with client:
        headers = await login(client, "admin", "admin")
        status = (await client.get("/api/llm/secrets/status", headers=headers)).json()
        assert status["master_key_set"] is False
        assert status["master_key_state"] == "missing"
        assert status["master_key_min_len"] == sec.MIN_MASTER_KEY_LEN
        response = await client.post(
            "/api/llm/backends",
            headers=headers,
            json={"name": "x", "provider": "ollama", "base_url": "http://l/v1", "api_key": "sk-1"},
        )
        assert response.status_code == 400
        assert "clé maîtresse" in response.json()["detail"]
        # Sans authentification : possible (inférence locale).
        ok = await client.post(
            "/api/llm/backends",
            headers=headers,
            json={"name": "local", "provider": "ollama", "base_url": "http://l/v1"},
        )
        assert ok.status_code == 201
        assert ok.json()["key_set"] is False


async def test_short_master_key_reported_as_invalid_not_absent(
    harness: LlmHarness, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Une clé présente mais trop courte (ex. 9 caractères) : l'API dit
    « trop faible », jamais « absente » — le diagnostic doit mener au bon correctif."""
    monkeypatch.setattr(sec, "_from_env", lambda: "9charkey!")
    client = harness.client()
    async with client:
        headers = await login(client, "admin", "admin")
        status = (await client.get("/api/llm/secrets/status", headers=headers)).json()
        assert status["master_key_set"] is False
        assert status["master_key_state"] == "too_short"
        response = await client.post(
            "/api/llm/backends",
            headers=headers,
            json={
                "name": "x",
                "provider": "openrouter",
                "base_url": "https://openrouter.ai/api/v1",
                "api_key": "sk-1",
            },
        )
        assert response.status_code == 400
        detail = response.json()["detail"]
        assert "trop faible" in detail and "absente" not in detail


async def test_backend_test_and_model_refresh(
    harness: LlmHarness, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def fake_fetch(row: Any, *, api_key: str | None = None, timeout_s: float = 30.0) -> dict:
        assert api_key == "sk-live-abcdefgh1234", "la clé sert au test, jamais à l'affichage"
        return {"models": ["m/a", "m/b"], "latency_ms": 12}

    monkeypatch.setattr("factory.llm.catalog.fetch_provider_models", fake_fetch)
    client = harness.client()
    async with client:
        headers = await login(client, "admin", "admin")
        backend = await _create_backend(client, headers)
        tested = await client.post(
            f"/api/llm/backends/{backend['id']}/test", headers=headers
        )
        assert tested.status_code == 200
        body = tested.json()
        assert body["ok"] is True and body["models_listed"] == 2
        assert "sk-live" not in tested.text

        refreshed = await client.post(
            f"/api/llm/backends/{backend['id']}/models/refresh", headers=headers
        )
        assert refreshed.status_code == 200
        assert refreshed.json()["discovered"] == 2
        listed = (await client.get(f"/api/llm/backends/{backend['id']}/models", headers=headers)).json()
        assert {m["model_name"] for m in listed} == {"m/a", "m/b"}
        assert all(m["source"] == "provider" for m in listed)
        assert all(m["active"] is False for m in listed)

        # Découverts ≠ ajoutés : tant qu'ils ne sont pas choisis, ils ne
        # rejoignent pas le catalogue (sélecteur de la page Rôles).
        catalog = (await client.get("/api/llm/catalog", headers=headers)).json()
        assert catalog["models"] == []

        # Ajout explicite : le modèle rejoint l'instance, l'autre reste candidat.
        activated = await client.post(
            f"/api/llm/backends/{backend['id']}/models",
            headers=headers,
            json={"model_name": "m/a", "active": True},
        )
        assert activated.status_code == 200, activated.text
        assert activated.json()["active"] is True
        catalog = (await client.get("/api/llm/catalog", headers=headers)).json()
        assert {m["model_name"] for m in catalog["models"]} == {"m/a"}


# -------------------------------------------------------------------- rôles


async def test_role_save_refused_without_backend_then_works(harness: LlmHarness) -> None:
    """D-M29 : sans backend en base, aucune affectation n'est possible — le
    refus porte un message explicite (créer d'abord un backend)."""
    client = harness.client()
    async with client:
        headers = await login(client, "admin", "admin")
        refused = await client.put(
            "/api/llm/roles/judge",
            headers=headers,
            json={"backend_id": "bk_x", "model": "m/j"},
        )
        assert refused.status_code == 409
        assert "backend" in refused.json()["detail"]

        backend = await _create_backend(client, headers)
        saved = await client.put(
            "/api/llm/roles/judge",
            headers=headers,
            json={
                "backend_id": backend["id"],
                "model": "m/j",
                "temperature": 0.3,
                "reason": "calibrage",
            },
        )
        assert saved.status_code == 200, saved.text
        body = saved.json()
        assert body["assigned"] is True
        assert body["temperature"] == 0.3
        assert body["spec"].startswith(backend["id"] + ":m/j")
        assert body["spec"].endswith("|temp:0.3")
        assert body["guide_key"] == "models.guide.judge"

        roles = (await client.get("/api/llm/roles", headers=headers)).json()
        # 10 rôles : les 9 requis + le `namer` optionnel (plan nommage N2/D-N6).
        assert len(roles) == 10
        assert all(r["guide_key"] == f"models.guide.{r['role']}" for r in roles)
        assert {r["role"] for r in roles if r["assigned"]} == {"judge"}
        assert {r["role"]: r["temperature"] for r in roles}["judge"] == 0.3
        # N6 : le repli du rôle optionnel est exposé à l'UI — le badge
        # « non affecté » ne doit pas alarmer quand `analyst` prend le relais.
        fallbacks = {r["role"]: r["fallback"] for r in roles}
        assert fallbacks["namer"] == "analyst"
        assert fallbacks["judge"] is None


async def test_role_structural_validation(harness: LlmHarness) -> None:
    client = harness.client()
    async with client:
        headers = await login(client, "admin", "admin")
        backend = await _create_backend(client, headers)
        bad_mode = await client.put(
            "/api/llm/roles/judge",
            headers=headers,
            json={"backend_id": backend["id"], "model": "m/j", "output_mode": "yaml"},
        )
        assert bad_mode.status_code == 400
        assert "output_mode" in bad_mode.json()["detail"]
        bad_token = await client.put(
            "/api/llm/roles/judge",
            headers=headers,
            json={"backend_id": backend["id"], "model": "m/j", "max_token": 0},
        )
        assert bad_token.status_code == 422
        bad_temperature = await client.put(
            "/api/llm/roles/judge",
            headers=headers,
            json={"backend_id": backend["id"], "model": "m/j", "temperature": 2.5},
        )
        assert bad_temperature.status_code == 422
        bool_temperature = await client.put(
            "/api/llm/roles/judge",
            headers=headers,
            json={"backend_id": backend["id"], "model": "m/j", "temperature": True},
        )
        assert bool_temperature.status_code == 422, (
            "un booléen n'est pas une température (contrat `_check_temperature`)"
        )
        unknown = await client.put(
            "/api/llm/roles/pirate",
            headers=headers,
            json={"backend_id": backend["id"], "model": "m/j"},
        )
        assert unknown.status_code == 400
        assert "rôle inconnu" in unknown.json()["detail"]


async def test_role_reasoning_fields_roundtrip_and_shape(harness: LlmHarness) -> None:
    """Les leviers de raisonnement sont des champs du ROLE (migration 0030).

    Le modèle ne les expose plus ; le rôle les accepte et les retourne, et le
    `spec` les reflète (invalidation comme dans un build).
    """
    client = harness.client()
    async with client:
        headers = await login(client, "admin", "admin")
        backend = await _create_backend(client, headers)
        model = await client.post(
            f"/api/llm/backends/{backend['id']}/models",
            headers=headers,
            json={
                "model_name": "m/effort",
                "reasoning_options": {"type": "effort", "values": ["low", "high"]},
                # Champs legacy envoyés par un ancien client : ignores.
                "thinking": True,
                "reasoning_effort": "high",
                "reasoning_budget": 4096,
            },
        )
        assert model.status_code == 200, model.text
        body = model.json()
        assert "thinking" not in body and "reasoning_budget" not in body
        listed = (
            await client.get(
                f"/api/llm/backends/{backend['id']}/models", headers=headers
            )
        ).json()[0]
        assert "thinking" not in listed and "reasoning_effort" not in listed
        assert listed["reasoning_compatibility"]["status"] == "indicative"

        saved = await client.put(
            "/api/llm/roles/judge",
            headers=headers,
            json={
                "backend_id": backend["id"],
                "model": "m/effort",
                "thinking": True,
                "reasoning_effort": "high",
            },
        )
        assert saved.status_code == 200, saved.text
        role = saved.json()
        assert role["thinking"] is True
        assert role["reasoning_effort"] == "high"
        assert role["reasoning_budget"] is None
        assert "thinking:on" in role["spec"] and "effort:high" in role["spec"]

        fetched = {
            r["role"]: r for r in (await client.get("/api/llm/roles", headers=headers)).json()
        }["judge"]
        assert fetched["thinking"] is True and fetched["reasoning_effort"] == "high"

        catalog = (await client.get("/api/llm/catalog", headers=headers)).json()
        assert catalog["models"][0]["reasoning_options"] == {
            "type": "effort",
            "values": ["low", "high"],
        }
        assert catalog["models"][0]["reasoning_compatibility"]["status"] == "indicative"


async def test_role_reasoning_guardrail_rejects_unbounded_model(
    harness: LlmHarness,
) -> None:
    """Garde de borne exposee et bloquante cote API (profil inconnu / budget)."""
    client = harness.client()
    async with client:
        headers = await login(client, "admin", "admin")
        backend = await _create_backend(client, headers)
        for name, options in (
            ("m/plain", None),
            ("m/budget", {"type": "budget_tokens", "min": 1024, "max": 16384}),
        ):
            payload = {"model_name": name}
            if options is not None:
                payload["reasoning_options"] = options
            created = await client.post(
                f"/api/llm/backends/{backend['id']}/models",
                headers=headers,
                json=payload,
            )
            assert created.status_code == 200, created.text

        catalog = {
            model["model_name"]: model
            for model in (await client.get("/api/llm/catalog", headers=headers)).json()["models"]
        }
        assert catalog["m/plain"]["reasoning_compatibility"] == {
            "status": "incompatible",
            "profile": None,
            "hard_bound": False,
            "can_disable": False,
            "reason": "unknown",
            "bound_kind": "none",
            "can_bound_reasoning": False,
        }
        assert catalog["m/budget"]["reasoning_compatibility"]["hard_bound"] is True
        assert catalog["m/budget"]["reasoning_compatibility"]["bound_kind"] == "hard"
        assert (
            catalog["m/budget"]["reasoning_compatibility"]["can_bound_reasoning"]
            is True
        )

        refused = await client.put(
            "/api/llm/roles/judge",
            headers=headers,
            json={
                "backend_id": backend["id"],
                "model": "m/plain",
                "thinking": True,
            },
        )
        assert refused.status_code == 400
        assert "aucun profil de raisonnement" in refused.json()["detail"]

        disabled = await client.put(
            "/api/llm/roles/judge",
            headers=headers,
            json={
                "backend_id": backend["id"],
                "model": "m/plain",
                "thinking": False,
            },
        )
        assert disabled.status_code == 200, disabled.text

        budgeted = await client.put(
            "/api/llm/roles/judge",
            headers=headers,
            json={
                "backend_id": backend["id"],
                "model": "m/budget",
                "thinking": True,
                "reasoning_budget": 4096,
            },
        )
        assert budgeted.status_code == 200, budgeted.text


async def test_role_reasoning_validation_and_impact(harness: LlmHarness) -> None:
    client = harness.client()
    async with client:
        headers = await login(client, "admin", "admin")
        backend = await _create_backend(client, headers)
        await client.post(
            f"/api/llm/backends/{backend['id']}/models",
            headers=headers,
            json={
                "model_name": "m/effort",
                "reasoning_options": {"type": "effort", "values": ["low", "high"]},
            },
        )
        conflict = await client.put(
            "/api/llm/roles/judge",
            headers=headers,
            json={
                "backend_id": backend["id"],
                "model": "m/effort",
                "thinking": False,
                "reasoning_effort": "low",
            },
        )
        assert conflict.status_code == 400
        assert "thinking" in conflict.json()["detail"]

        out_of_range = await client.put(
            "/api/llm/roles/judge",
            headers=headers,
            json={
                "backend_id": backend["id"],
                "model": "m/effort",
                "reasoning_effort": "ultra",
            },
        )
        assert out_of_range.status_code == 400
        assert "hors options publiées" in out_of_range.json()["detail"]

        impact = await client.get(
            "/api/llm/roles/judge/impact",
            headers=headers,
            params={
                "backend_id": backend["id"],
                "model": "m/effort",
                "thinking": "true",
                "reasoning_effort": "high",
            },
        )
        assert impact.status_code == 200, impact.text
        assert impact.json()["changed"] is True
        assert "effort:high" in impact.json()["new_spec"]


async def test_role_impact_counts_and_unchanged(harness: LlmHarness) -> None:
    """Rayon d'invalidation (§7.4) sur la même config que le drift.

    L'aperçu compare à la config **active** (résolution base, surcharge
    dev compris — même résolution que `get_config_drift`) ; `translator` est un
    impact **global** : confirmation explicite, jamais de balayage de
    `translations` pour un compte exact.
    """
    client = harness.client()
    async with client:
        headers = await login(client, "admin", "admin")
        backend = await _create_backend(client, headers)
        await client.post(
            f"/api/llm/backends/{backend['id']}/models",
            headers=headers,
            json={"model_name": "m/t"},
        )
        await _assign_all_roles(client, headers, backend["id"], translator_model="m/t")
        roles_out = {
            r["role"]: r for r in (await client.get("/api/llm/roles", headers=headers)).json()
        }
        sc_spec = roles_out["second_chance_translator"]["spec"]

        factory = harness.app.state.session_factory
        async with factory() as session:
            session.add(Work(id="w1", title="t"))
            session.add(Chapter(id="w1.c0001", work_id="w1", index=1))
            session.add(
                Segment(
                    id="w1.c0001.s0001", chapter_id="w1.c0001", index=1,
                    source_text="源", source_hash="h1", char_count=1,
                )
            )
            # Sans `relationship()` Segment↔Translation, l'UOW ne trie pas les
            # inserts : flush explicite avant la traduction (FK).
            await session.flush()
            session.add(
                Translation(
                    segment_id="w1.c0001.s0001", texte="traduit", context_hash="c1",
                    idempotency_key="k1", model=sc_spec, status="accepted",
                )
            )
            await session.commit()

        unchanged = (
            await client.get(
                "/api/llm/roles/second_chance_translator/impact",
                headers=headers,
                params={"backend_id": backend["id"], "model": "m/second_chance_translator"},
            )
        ).json()
        assert unchanged["changed"] is False
        assert "aucun effet" in unchanged["message"]

        changed = (
            await client.get(
                "/api/llm/roles/second_chance_translator/impact",
                headers=headers,
                params={"backend_id": backend["id"], "model": "m/other"},
            )
        ).json()
        assert changed["changed"] is True
        assert changed["global_impact"] is False
        assert changed["segments"] == 1 and changed["chapters"] == 1
        assert "comme dans un build" in changed["message"]

        temp_projected = (
            await client.get(
                "/api/llm/roles/second_chance_translator/impact",
                headers=headers,
                params={
                    "backend_id": backend["id"],
                    "model": "m/other",
                    "temperature": 0.9,
                },
            )
        ).json()
        assert temp_projected["changed"] is True
        assert temp_projected["new_spec"].endswith("|temp:0.9")

        # `translator` : impact **global** → confirmation explicite ; un compte
        # exact demanderait un parcours complet de `translations` (§7.4).
        glob = (
            await client.get(
                "/api/llm/roles/translator/impact",
                headers=headers,
                params={"backend_id": backend["id"], "model": "m/other"},
            )
        ).json()
        assert glob["changed"] is True
        assert glob["global_impact"] is True
        assert glob["segments"] == 0 and glob["chapters"] == 0
        assert "impact global" in glob["message"]


async def test_role_test_endpoint_traced(harness: LlmHarness) -> None:
    client = harness.client()
    async with client:
        headers = await login(client, "admin", "admin")
        backend = await _create_backend(client, headers)
        await client.put(
            "/api/llm/roles/translator",
            headers=headers,
            json={"backend_id": backend["id"], "model": "m/t"},
        )
        response = await client.post("/api/llm/roles/translator/test", headers=headers)
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["ok"] is True and body["model"]

        alias = await client.post("/api/llm/test", headers=headers, json={"role": "translator"})
        assert alias.status_code == 200

        unknown = await client.post("/api/llm/roles/pirate/test", headers=headers)
        assert unknown.status_code == 400

        factory = harness.app.state.session_factory
        async with factory() as session:
            calls = (await session.execute(select(LlmCall))).scalars().all()
            actions = {a.action for a in (await session.execute(select(AuditLog))).scalars().all()}
        assert len(calls) >= 2
        assert "llm.test" in actions


# ----------------------------------------------------------------- réglages


async def test_settings_roundtrip_and_validation(harness: LlmHarness) -> None:
    client = harness.client()
    async with client:
        headers = await login(client, "admin", "admin")
        listing = (await client.get("/api/llm/settings", headers=headers)).json()
        keys = {s["key"] for s in listing["settings"]}
        assert {"budget_usd", "judge_passes", "dev_override_model"} <= keys
        assert {
            "audit_max_rounds",
            "style_drift_z",
            "style_audit_enabled",
            "second_chance_min_gain",
            "naming_confidence_threshold",
            "mqm_weight_critical",
            "mqm_weight_major",
            "mqm_weight_minor",
            "mqm_weight_cosmetic",
            "mqm_fail_threshold",
            "confidence_threshold",
            "minor_issue_threshold",
        } <= keys
        judge = next(s for s in listing["settings"] if s["key"] == "judge_passes")
        assert judge["kind"] == "int" and judge["value"] == 3
        assert judge["label_key"] == "settings.judge_passes.label"
        confidence = next(s for s in listing["settings"] if s["key"] == "confidence_threshold")
        assert confidence["kind"] == "float" and confidence["value"] == 0.6

        saved = await client.put(
            "/api/llm/settings/judge_passes", headers=headers, json={"value": 5}
        )
        assert saved.status_code == 200
        assert saved.json()["value"] == 5

        refused = await client.put(
            "/api/llm/settings/judge_passes", headers=headers, json={"value": 99}
        )
        assert refused.status_code == 400
        unknown = await client.put(
            "/api/llm/settings/nope", headers=headers, json={"value": 1}
        )
        assert unknown.status_code == 400
        assert "inconnu" in unknown.json()["detail"]


async def test_absolute_root_setting_does_not_break_admin_writes(harness: LlmHarness) -> None:
    """Docker regression: `/data/artifacts` in app_settings, then create a backend.

    Backend creation bumps the config version and re-validates every setting; the
    absolute root must not turn this admin write into a 400/500. Invalid traversal
    still maps to 400 through the settings endpoint.
    """
    async with harness.app.state.session_factory() as session:
        session.add(AppSetting(key="artifacts_dir", value="/data/artifacts"))
        await session.commit()
    client = harness.client()
    async with client:
        headers = await login(client, "admin", "admin")
        listing = await client.get("/api/llm/settings", headers=headers)
        assert listing.status_code == 200
        artifacts = next(s for s in listing.json()["settings"] if s["key"] == "artifacts_dir")
        assert "data" in str(artifacts["value"])
        created = await _create_backend(client, headers, name="docker-absolute")
        assert created["name"] == "docker-absolute"
        saved_absolute = await client.put(
            "/api/llm/settings/artifacts_dir", headers=headers, json={"value": "/data/artifacts"}
        )
        assert saved_absolute.status_code == 200
        saved = await client.put(
            "/api/llm/settings/artifacts_dir", headers=headers, json={"value": "relative/artifacts"}
        )
        assert saved.status_code == 200
        refused = await client.put(
            "/api/llm/settings/artifacts_dir", headers=headers, json={"value": "../escape"}
        )
        assert refused.status_code == 400
        assert "sortie du" in refused.json()["detail"]


# ------------------------------------------------------ secrets, versions, droits


async def test_secrets_status_and_rotate(harness: LlmHarness) -> None:
    client = harness.client()
    async with client:
        headers = await login(client, "admin", "admin")
        status = (await client.get("/api/llm/secrets/status", headers=headers)).json()
        assert status["master_key_set"] is True
        assert status["master_key_state"] == "ok"
        assert status["cipher_id"] == sec.cipher_id(MASTER)

        backend = await _create_backend(client, headers)
        rotated = await client.post("/api/llm/secrets/rotate", headers=headers)
        assert rotated.status_code == 200
        body = rotated.json()
        assert body["rotated"] == ["openrouter"] and body["needs_reentry"] == []
        assert "sk-live" not in rotated.text

        # La rotation ne bouge pas la `config_version` (D-M4).
        versions = (await client.get("/api/llm/versions", headers=headers)).json()
        assert versions["current_version"] == 1
        assert versions["versions"][0]["reason"].startswith("backend:created")
        del backend


async def test_permissions_and_csrf(harness: LlmHarness) -> None:
    await make_user(harness.app, "reader1", "readerpass1", "reader")
    await make_user(harness.app, "editor1", "editorpass1", "editor")
    client = harness.client()
    async with client:
        assert (await client.get("/api/llm/backends")).status_code == 401

        reader = await login(client, "reader1", "readerpass1")
        assert (await client.get("/api/llm/backends", headers=reader)).status_code == 200
        assert (
            await client.post(
                "/api/llm/backends", headers=reader,
                json={"name": "x", "provider": "p", "base_url": "u"},
            )
        ).status_code == 403
        assert (await client.get("/api/llm/settings", headers=reader)).status_code == 403

        editor = await login(client, "editor1", "editorpass1")
        assert (
            await client.get("/api/llm/settings", headers=editor)
        ).status_code == 403, "les réglages sont admin"
        assert (
            await client.post("/api/llm/backends", headers=editor,
                              json={"name": "x", "provider": "p", "base_url": "u"})
        ).status_code == 403

        admin = await login(client, "admin", "admin")
        no_csrf = dict(admin)
        no_csrf.pop("x-csrf-token", None)
        refused = await client.post(
            "/api/llm/backends",
            headers=no_csrf,
            json={"name": "y", "provider": "p", "base_url": "u"},
        )
        assert refused.status_code == 403


async def test_config_drift_marks_deprecated_corpus(harness: LlmHarness) -> None:
    """D-M24 : corpus déprécié marqué visuellement, relance facultative."""
    client = harness.client()
    async with client:
        headers = await login(client, "admin", "admin")
        backend = await _create_backend(client, headers)
        saved = await client.put(
            "/api/llm/roles/translator",
            headers=headers,
            json={"backend_id": backend["id"], "model": "m/t"},
        )
        old_spec = f"{backend['id']}:m/old"
        factory = harness.app.state.session_factory
        async with factory() as session:
            session.add(Work(id="w1", title="t"))
            session.add(Chapter(id="w1.c0001", work_id="w1", index=1))
            session.add(
                Segment(
                    id="w1.c0001.s0001", chapter_id="w1.c0001", index=1,
                    source_text="源", source_hash="h1", char_count=1,
                )
            )
            await session.flush()
            session.add(
                Translation(
                    segment_id="w1.c0001.s0001", texte="traduit", context_hash="c1",
                    idempotency_key="k1", model=old_spec, status="accepted",
                )
            )
            await session.commit()

        drift = (await client.get("/api/works/w1/config-drift", headers=headers)).json()
        assert drift["deprecated"] is True
        assert drift["stale_segments"] == 1 and drift["stale_chapters"] == 1
        assert drift["stale_specs"] == [{"spec": old_spec, "segments": 1}]
        # Les specs courantes sont celles de la configuration **active**
        # (base : rôles assignés, D-M29).
        assert drift["current_specs"]
        assert old_spec not in drift["current_specs"]
        assert saved.status_code == 200


async def test_config_drift_ignores_human_edits(harness: LlmHarness) -> None:
    """Une retouche humaine (`model="human"`) n'est jamais « dépréciée »."""
    client = harness.client()
    async with client:
        headers = await login(client, "admin", "admin")
        factory = harness.app.state.session_factory
        async with factory() as session:
            session.add(Work(id="w1", title="t"))
            session.add(Chapter(id="w1.c0001", work_id="w1", index=1))
            session.add(
                Segment(
                    id="w1.c0001.s0001", chapter_id="w1.c0001", index=1,
                    source_text="源", source_hash="h1", char_count=1,
                )
            )
            await session.flush()
            session.add(
                Translation(
                    segment_id="w1.c0001.s0001", texte="retouché", context_hash="c1",
                    idempotency_key="k1", model="human", status="accepted",
                )
            )
            await session.commit()

        drift = (await client.get("/api/works/w1/config-drift", headers=headers)).json()
        assert drift["deprecated"] is False
        assert drift["stale_segments"] == 0 and drift["stale_chapters"] == 0
        assert drift["stale_specs"] == []


async def test_role_impact_clear_max_token_matches_save(harness: LlmHarness) -> None:
    """Retirer `max_token` change le spec : l'aperçu doit projeter le retrait."""
    client = harness.client()
    async with client:
        headers = await login(client, "admin", "admin")
        backend = await _create_backend(client, headers)
        await client.post(
            f"/api/llm/backends/{backend['id']}/models",
            headers=headers,
            json={"model_name": "m/t"},
        )
        await _assign_all_roles(client, headers, backend["id"], translator_model="m/t")
        saved = await client.put(
            "/api/llm/roles/translator",
            headers=headers,
            json={"backend_id": backend["id"], "model": "m/t", "max_token": 4096},
        )
        assert "max_token:4096" in saved.json()["spec"]

        keep = (
            await client.get(
                "/api/llm/roles/translator/impact",
                headers=headers,
                params={"backend_id": backend["id"], "model": "m/t", "max_token": 4096},
            )
        ).json()
        assert keep["changed"] is False

        cleared = (
            await client.get(
                "/api/llm/roles/translator/impact",
                headers=headers,
                params={"backend_id": backend["id"], "model": "m/t", "clear_max_token": "true"},
            )
        ).json()
        assert cleared["changed"] is True
        assert "max_token" not in cleared["new_spec"]


async def test_export_contains_no_secret(harness: LlmHarness) -> None:
    """Export JSON (§6.4) : jamais de secret (D-M11)."""
    client = harness.client()
    async with client:
        headers = await login(client, "admin", "admin")
        created = await _create_backend(client, headers)
        exported = (await client.get("/api/llm/export", headers=headers)).json()
        assert exported["format"] == "translation-factory.llm-config/1"
        assert exported["config_version"] >= 1
        text = str(exported)
        assert "sk-live-abcdefgh1234" not in text
        assert "sk-live" not in text
        backend = exported["config"]["backends"][0]
        assert backend["id"] == created["id"]
        assert backend["key_set"] is True and backend["key_hint"] == "…1234"
