"""W7 : langues de l'interface — bundle JSON + traduction par le modèle configuré.

Le bundle source (anglais) est traduit par lots via la passerelle LLM (rôle
`translator`, journal `llm_calls`) et écrit dans `locales/<code>.json` ; la
liste et la lecture des bundles sont publiques (l'écran de connexion doit
pouvoir choisir sa langue), la traduction est réservée aux éditeurs.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from factory.config import Settings
from factory.db.orm import AuditLog, LlmCall
from factory.locales.bundle import (
    Bundle,
    BundleHelp,
    BundleLabel,
    BundleString,
    save_bundle,
)
from factory.orchestration.manager import JobManager
from factory.web.app import create_app
from tests.helpers import build_stub_gateway, make_transport
from tests.web.conftest import login, make_user


def fake_translate(_model: str, body: dict[str, Any]) -> str:
    """Traduction factice : chaque champ reçu est préfixé « ES: »."""
    payload = json.loads(body["messages"][-1]["content"])
    items: list[dict[str, Any]] = []
    for item in payload["items"]:
        out: dict[str, Any] = {
            "key": item["key"],
            "text": "",
            "simple": "",
            "tech": "",
            "title": "",
            "plain": "",
            "steps": [],
            "technical": "",
            "warning": "",
        }
        kind = item.get("kind")
        if kind == "string":
            out["text"] = f"ES:{item['text']}"
        elif kind == "label":
            out["simple"] = f"ES:{item['simple']}"
            out["tech"] = f"ES:{item['tech']}"
        else:
            out["title"] = f"ES:{item['title']}"
            out["plain"] = f"ES:{item['plain']}"
            out["steps"] = [f"ES:{step}" for step in item.get("steps", [])]
            out["technical"] = f"ES:{item.get('technical', '')}"
            out["warning"] = f"ES:{item.get('warning', '')}"
        items.append(out)
    return json.dumps({"items": items})


def source_bundle() -> Bundle:
    return Bundle(
        locale="en",
        label="English",
        generator="source",
        strings={
            "app.title": BundleString(text="translation-factory", context="App title."),
            "app.logout": BundleString(
                text="Sign out", context="Header button.", help="app"
            ),
        },
        labels={"nav.dashboard": BundleLabel(simple="My books", tech="Dashboard")},
        help={
            "app": BundleHelp(
                title="What this app does",
                plain="Translates books.",
                steps=["Import", "Translate"],
            )
        },
    )


class LocalesHarness:
    def __init__(self, app: Any, session_factory: Any, locales_dir: Path) -> None:
        self.app = app
        self.session_factory = session_factory
        self.locales_dir = locales_dir

    def client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app),
            base_url="http://testserver",
        )


@pytest_asyncio.fixture
async def harness(engine, tmp_path: Path) -> AsyncIterator[LocalesHarness]:
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    locales_dir = tmp_path / "locales"
    save_bundle(locales_dir / "en.json", source_bundle())

    async def gateway_factory(run_id: str) -> Any:
        return build_stub_gateway(None, make_transport(fake_translate), tmp_path, run_id=run_id)

    settings = Settings(
        artifacts_dir=tmp_path / "artifacts",
        locales_dir=locales_dir,
    )
    manager = JobManager(
        session_factory,
        settings=settings,
        gateway_factory=gateway_factory,
        poll_interval=0.05,
    )
    app = create_app(session_factory, cookie_secure=False, orchestrator=manager)
    async with app.router.lifespan_context(app):
        await make_user(app, "alice", "password123", "editor")
        await make_user(app, "bob", "password123", "reader")
        yield LocalesHarness(app, session_factory, locales_dir)


async def wait_translation(client: httpx.AsyncClient, code: str) -> dict[str, Any]:
    """Suit la traduction de fond jusqu'à son état final."""
    for _ in range(200):
        response = await client.get(f"/api/locales/{code}/progress")
        assert response.status_code == 200, response.text
        payload = response.json()
        if payload["status"] in ("done", "error"):
            return payload
        await asyncio.sleep(0.02)
    raise AssertionError("traduction non terminée")


async def test_locale_list_is_public(harness: LocalesHarness) -> None:
    """La liste des langues est lisible sans authentification (écran de login)."""
    async with harness.client() as client:
        response = await client.get("/api/locales")
    assert response.status_code == 200
    payload = response.json()
    assert payload["default_locale"] == "en"
    codes = [item["code"] for item in payload["locales"]]
    assert codes == ["en"]
    assert payload["locales"][0]["origin"] == "source"


async def test_locale_bundle_is_public(harness: LocalesHarness) -> None:
    async with harness.client() as client:
        response = await client.get("/api/locales/en")
    assert response.status_code == 200
    payload = response.json()
    assert payload["locale"] == "en"
    assert payload["strings"]["app.title"]["text"] == "translation-factory"
    assert payload["labels"]["nav.dashboard"]["simple"] == "My books"


async def test_translate_locale_requires_editor(harness: LocalesHarness) -> None:
    async with harness.client() as anonymous:
        response = await anonymous.post("/api/locales", json={"code": "es", "label": "Español"})
        assert response.status_code == 401

    async with harness.client() as reader:
        headers = await login(reader, "bob", "password123")
        response = await reader.post(
            "/api/locales", json={"code": "es", "label": "Español"}, headers=headers
        )
        assert response.status_code == 403


async def test_translate_locale_writes_bundle_and_logs_calls(harness: LocalesHarness) -> None:
    """Le bundle est traduit par le modèle configuré, écrit, et tracé."""
    async with harness.client() as client:
        headers = await login(client, "alice", "password123")
        started = await client.post(
            "/api/locales", json={"code": "es", "label": "Español"}, headers=headers
        )
        assert started.status_code == 200, started.text
        assert started.json()["status"] == "running"

        payload = await wait_translation(client, "es")
        assert payload["status"] == "done", payload
        assert payload["total"] >= 1

        # Le bundle est relisible depuis l'API et depuis le disque.
        bundle = (await client.get("/api/locales/es")).json()
        assert bundle["locale"] == "es"
        assert bundle["label"] == "Español"
        assert bundle["source_locale"] == "en"
        assert bundle["strings"]["app.title"]["text"] == "ES:translation-factory"
        assert bundle["labels"]["nav.dashboard"]["simple"] == "ES:My books"
        assert bundle["help"]["app"]["title"] == "ES:What this app does"
        assert bundle["help"]["app"]["steps"] == ["ES:Import", "ES:Translate"]
        assert (harness.locales_dir / "es.json").is_file()

        # L'etat persistant conserve le libelle demande (lu par le bandeau live).
        state_file = (
            Path(harness.app.state.orchestrator.settings.artifacts_dir)
            / "i18n"
            / "es.state.json"
        )
        state = json.loads(state_file.read_text(encoding="utf-8"))
        assert state["label"] == "Español"
        assert state["status"] == "done"

        # La langue apparaît dans la liste.
        listed = (await client.get("/api/locales")).json()
        assert [item["code"] for item in listed["locales"]] == ["en", "es"]
        assert [item["origin"] for item in listed["locales"]] == ["source", "llm"]

        # Tracé : chaque appel est journalisé avec le rôle et la version de prompt.
        async with harness.session_factory() as session:
            calls = list((await session.execute(select(LlmCall))).scalars())
        assert calls, "aucun appel LLM journalisé"
        assert {call.role for call in calls} == {"translator"}
        assert {call.prompt_version for call in calls} == {"v5"}
        assert all(call.status == "ok" for call in calls)

        # Journal d'audit.
        async with harness.session_factory() as session:
            rows = list((await session.execute(select(AuditLog))).scalars())
        actions = [row.action for row in rows]
        assert "locales.translate" in actions

    # Les chaînes et l'aide portent bien le lien libellé → aide (contrat JSON).
    raw = json.loads((harness.locales_dir / "es.json").read_text(encoding="utf-8"))
    assert raw["strings"]["app.logout"]["help"] == "app"
    assert raw["strings"]["app.title"]["help"] is None


async def test_translate_locale_rejects_bad_code(harness: LocalesHarness) -> None:
    async with harness.client() as client:
        headers = await login(client, "alice", "password123")
        # Code trop long : refusé par la validation du schéma.
        response = await client.post(
            "/api/locales", json={"code": "../../etc/passwd", "label": "x"}, headers=headers
        )
        assert response.status_code == 422
        # Code invalide : refusé par la validation du code de langue.
        response = await client.post(
            "/api/locales", json={"code": "..", "label": "x"}, headers=headers
        )
        assert response.status_code == 400
        response = await client.post("/api/locales", json={"code": "en"}, headers=headers)
        assert response.status_code == 400


async def test_delete_locale_is_admin_only(harness: LocalesHarness) -> None:
    async with harness.client() as client:
        headers = await login(client, "alice", "password123")
        # L'éditeur ne peut supprimer aucune langue (rôle vérifié en premier).
        response = await client.delete("/api/locales/en", headers=headers)
        assert response.status_code == 403

        await client.post("/api/locales", json={"code": "es", "label": "Español"}, headers=headers)
        await wait_translation(client, "es")

        response = await client.delete("/api/locales/es", headers=headers)
        assert response.status_code == 403

    async with harness.client() as admin:
        headers = await login(admin, "admin", "admin")
        # La langue source est protégée, même pour un administrateur.
        response = await admin.delete("/api/locales/en", headers=headers)
        assert response.status_code == 400

        response = await admin.delete("/api/locales/es", headers=headers)
        assert response.status_code == 204
        assert not (harness.locales_dir / "es.json").exists()

        listed = (await admin.get("/api/locales")).json()
        assert [item["code"] for item in listed["locales"]] == ["en"]


@pytest.mark.parametrize("code", ["ES", "es_MX", "fr-fr"])
async def test_locale_codes_are_normalised(harness: LocalesHarness, code: str) -> None:
    async with harness.client() as client:
        headers = await login(client, "alice", "password123")
        started = await client.post(
            "/api/locales", json={"code": code, "label": "x"}, headers=headers
        )
        assert started.status_code == 200, started.text
        assert started.json()["code"] == code.lower().replace("_", "-")
        await wait_translation(client, code.lower().replace("_", "-"))
