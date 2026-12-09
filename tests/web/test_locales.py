"""W7: interface languages - JSON bundle + translation by the configured model.

The source bundle (English) is translated in batches via the LLM gateway (role
`translator`, log `llm_calls`) and written to `locales/<code>.json`; the
list and reading of bundles are public (the login screen must be able
to choose its language), the translation is reserved for editors.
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
    load_bundle,
    save_bundle,
)
from factory.locales.translate import bundle_digest
from factory.orchestration.manager import JobManager
from factory.web.app import create_app
from tests.helpers import build_stub_gateway, make_transport
from tests.web.conftest import login, make_user


def fake_translate(_model: str, body: dict[str, Any]) -> str:
    """Fake translation: each received field is prefixed "ES:"."""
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
    """Follows the background translation to its final state."""
    for _ in range(200):
        response = await client.get(f"/api/locales/{code}/progress")
        assert response.status_code == 200, response.text
        payload = response.json()
        if payload["status"] in ("done", "error"):
            return payload
        await asyncio.sleep(0.02)
    raise AssertionError("traduction non terminée")


async def test_locale_list_is_public(harness: LocalesHarness) -> None:
    """The language list is readable without authentication (login screen)."""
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
    """The bundle is translated by the configured model, written, and traced."""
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

        # The bundle is re-readable from the API and from disk.
        bundle = (await client.get("/api/locales/es")).json()
        assert bundle["locale"] == "es"
        assert bundle["label"] == "Español"
        assert bundle["source_locale"] == "en"
        assert bundle["strings"]["app.title"]["text"] == "ES:translation-factory"
        assert bundle["labels"]["nav.dashboard"]["simple"] == "ES:My books"
        assert bundle["help"]["app"]["title"] == "ES:What this app does"
        assert bundle["help"]["app"]["steps"] == ["ES:Import", "ES:Translate"]
        assert (harness.locales_dir / "es.json").is_file()

        # The persistent state keeps the requested label (read by the live banner).
        state_file = (
            Path(harness.app.state.orchestrator.settings.artifacts_dir)
            / "i18n"
            / "es.state.json"
        )
        state = json.loads(state_file.read_text(encoding="utf-8"))
        assert state["label"] == "Español"
        assert state["status"] == "done"

        # The language appears in the list.
        listed = (await client.get("/api/locales")).json()
        assert [item["code"] for item in listed["locales"]] == ["en", "es"]
        assert [item["origin"] for item in listed["locales"]] == ["source", "llm"]

        # Traced: each call is logged with the role and the prompt version.
        async with harness.session_factory() as session:
            calls = list((await session.execute(select(LlmCall))).scalars())
        assert calls, "aucun appel LLM journalisé"
        assert {call.role for call in calls} == {"translator"}
        assert {call.prompt_version for call in calls} == {"v5"}
        assert all(call.status == "ok" for call in calls)

        # Audit log.
        async with harness.session_factory() as session:
            rows = list((await session.execute(select(AuditLog))).scalars())
        actions = [row.action for row in rows]
        assert "locales.translate" in actions

    # The strings and the help carry the label -> help link (JSON contract).
    raw = json.loads((harness.locales_dir / "es.json").read_text(encoding="utf-8"))
    assert raw["strings"]["app.logout"]["help"] == "app"
    assert raw["strings"]["app.title"]["help"] is None


async def test_translate_locale_rejects_bad_code(harness: LocalesHarness) -> None:
    async with harness.client() as client:
        headers = await login(client, "alice", "password123")
        # Code too long: refused by the schema validation.
        response = await client.post(
            "/api/locales", json={"code": "../../etc/passwd", "label": "x"}, headers=headers
        )
        assert response.status_code == 422
        # Invalid code: refused by the language code validation.
        response = await client.post(
            "/api/locales", json={"code": "..", "label": "x"}, headers=headers
        )
        assert response.status_code == 400
        response = await client.post("/api/locales", json={"code": "en"}, headers=headers)
        assert response.status_code == 400


async def test_delete_locale_is_admin_only(harness: LocalesHarness) -> None:
    async with harness.client() as client:
        headers = await login(client, "alice", "password123")
        # The editor cannot delete any language (role checked first).
        response = await client.delete("/api/locales/en", headers=headers)
        assert response.status_code == 403

        await client.post("/api/locales", json={"code": "es", "label": "Español"}, headers=headers)
        await wait_translation(client, "es")

        response = await client.delete("/api/locales/es", headers=headers)
        assert response.status_code == 403

    async with harness.client() as admin:
        headers = await login(admin, "admin", "admin")
        # The source language is protected, even for an administrator.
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


# ------------------------------------------------------------- coverage


def _translated_target() -> Bundle:
    """Complete target (same content as the source) to test coverage."""
    return Bundle(
        locale="es",
        label="Español",
        source_locale="en",
        generator="llm:stub",
        strings={
            "app.title": BundleString(text="ES:translation-factory", context="App title."),
            "app.logout": BundleString(
                text="ES:Sign out", context="Header button.", help="app"
            ),
        },
        labels={"nav.dashboard": BundleLabel(simple="ES:My books", tech="ES:Dashboard")},
        help={
            "app": BundleHelp(
                title="ES:What this app does",
                plain="ES:Translates books.",
                steps=["ES:Import", "ES:Translate"],
            )
        },
    )


def _write_state(harness: LocalesHarness, code: str, state: dict[str, Any]) -> None:
    path = (
        Path(harness.app.state.orchestrator.settings.artifacts_dir)
        / "i18n"
        / f"{code}.state.json"
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(state), encoding="utf-8")


def _coverage_of(payload: dict[str, Any], code: str) -> dict[str, Any]:
    return next(item for item in payload["locales"] if item["code"] == code)


async def test_coverage_reports_complete_language(harness: LocalesHarness) -> None:
    """Complete language and up-to-date baseline: full coverage, nothing to update."""
    save_bundle(harness.locales_dir / "es.json", _translated_target())
    _write_state(harness, "es", {"status": "done", "source_digest": bundle_digest(source_bundle())})

    async with harness.client() as client:
        response = await client.get("/api/locales/coverage")
    assert response.status_code == 200, response.text
    payload = response.json()

    es = _coverage_of(payload, "es")
    assert es["total"] == 4
    assert es["translated"] == 4
    assert es["missing"] == 0
    assert es["missing_keys"] == []
    assert es["source_changed"] is False
    assert es["up_to_date"] is True
    assert payload["needs_update"] == 0
    assert payload["source_total"] == 4
    # The source language is always complete.
    en = _coverage_of(payload, "en")
    assert en["origin"] == "source"
    assert en["missing"] == 0
    assert en["up_to_date"] is True


async def test_coverage_reports_missing_keys(harness: LocalesHarness) -> None:
    """A partial target exposes the count and a bounded sample of the missing keys."""
    target = _translated_target()
    del target.strings["app.logout"]
    del target.labels["nav.dashboard"]
    save_bundle(harness.locales_dir / "es.json", target)
    _write_state(harness, "es", {"status": "done", "source_digest": bundle_digest(source_bundle())})

    async with harness.client() as client:
        payload = (await client.get("/api/locales/coverage")).json()

    es = _coverage_of(payload, "es")
    assert es["missing"] == 2
    assert es["translated"] == 2
    assert es["up_to_date"] is False
    assert len(es["missing_keys"]) == 2
    assert all(key.startswith(("strings:", "labels:", "help:")) for key in es["missing_keys"])
    assert payload["needs_update"] == 1


async def test_coverage_reports_source_changed(harness: LocalesHarness) -> None:
    """A different state digest signals a stale source."""
    save_bundle(harness.locales_dir / "es.json", _translated_target())
    _write_state(harness, "es", {"status": "done", "source_digest": "deadbeefdeadbeef"})

    async with harness.client() as client:
        payload = (await client.get("/api/locales/coverage")).json()

    es = _coverage_of(payload, "es")
    assert es["missing"] == 0
    assert es["source_changed"] is True
    assert es["up_to_date"] is False
    assert payload["needs_update"] == 1


async def test_coverage_reports_empty_target(harness: LocalesHarness) -> None:
    """An empty target (no key) is entirely missing."""
    save_bundle(
        harness.locales_dir / "es.json",
        Bundle(locale="es", label="Español", source_locale="en", generator="llm:stub"),
    )

    async with harness.client() as client:
        payload = (await client.get("/api/locales/coverage")).json()

    es = _coverage_of(payload, "es")
    assert es["total"] == 4
    assert es["translated"] == 0
    assert es["missing"] == 4
    assert es["up_to_date"] is False
    assert len(es["missing_keys"]) == 4


async def test_update_translates_only_missing_keys(harness: LocalesHarness) -> None:
    """An incomplete target (unchanged source) is completed without re-translating the rest."""
    async with harness.client() as client:
        headers = await login(client, "alice", "password123")
        started = await client.post(
            "/api/locales", json={"code": "es", "label": "Español"}, headers=headers
        )
        assert started.status_code == 200, started.text
        await wait_translation(client, "es")

        # Simulates an interrupted translation: one key is missing in the target.
        target = load_bundle(harness.locales_dir / "es.json")
        del target.strings["app.logout"]
        save_bundle(harness.locales_dir / "es.json", target)

        coverage = (await client.get("/api/locales/coverage")).json()
        assert _coverage_of(coverage, "es")["missing"] == 1

        async with harness.session_factory() as session:
            before = len(list((await session.execute(select(LlmCall))).scalars()))

        started = await client.post(
            "/api/locales", json={"code": "es", "label": "Español"}, headers=headers
        )
        assert started.status_code == 200, started.text
        assert started.json()["total"] == 1
        payload = await wait_translation(client, "es")
        assert payload["status"] == "done", payload

        updated = load_bundle(harness.locales_dir / "es.json")
        assert updated.strings["app.logout"].text == "ES:Sign out"
        # The existing translations are kept as they are.
        assert updated.strings["app.title"].text == "ES:translation-factory"
        assert updated.labels["nav.dashboard"].simple == "ES:My books"
        # The help topic included as context does not overwrite the existing translation.
        assert updated.help["app"].title == "ES:What this app does"

        state = json.loads(
            (
                Path(harness.app.state.orchestrator.settings.artifacts_dir)
                / "i18n"
                / "es.state.json"
            ).read_text(encoding="utf-8")
        )
        assert state["mode"] == "incremental"
        assert state["source_digest"] == bundle_digest(source_bundle())

        async with harness.session_factory() as session:
            after = len(list((await session.execute(select(LlmCall))).scalars()))
        assert after == before + 1

        coverage = (await client.get("/api/locales/coverage")).json()
        assert _coverage_of(coverage, "es")["up_to_date"] is True

async def test_coverage_ignores_malformed_bundle(harness: LocalesHarness) -> None:
    """An invalid JSON file is ignored, without making the coverage fail."""
    (harness.locales_dir / "bad.json").write_text("{not json", encoding="utf-8")

    async with harness.client() as client:
        response = await client.get("/api/locales/coverage")
        listing = await client.get("/api/locales")

    assert response.status_code == 200, response.text
    assert listing.status_code == 200, listing.text
    assert all(item["code"] != "bad" for item in response.json()["locales"])
    assert all(item["code"] != "bad" for item in listing.json()["locales"])


async def test_coverage_missing_locales_dir_is_server_error(harness: LocalesHarness) -> None:
    """A missing locales directory is an explicit configuration error."""
    harness.app.state.orchestrator.settings.locales_dir = harness.locales_dir / "missing"

    async with harness.client() as client:
        response = await client.get("/api/locales/coverage")

    assert response.status_code == 500
    assert "source" in response.json()["detail"]


async def test_source_changed_update_retranslates_full_bundle(harness: LocalesHarness) -> None:
    """A modified source triggers a complete re-translation, not an incremental one."""
    async with harness.client() as client:
        headers = await login(client, "alice", "password123")
        started = await client.post(
            "/api/locales", json={"code": "es", "label": "Español"}, headers=headers
        )
        assert started.status_code == 200, started.text
        await wait_translation(client, "es")

        # The source gains a key after the first translation: the state
        # digest no longer matches and the coverage reports the staleness.
        changed_source = source_bundle()
        changed_source.strings["app.new"] = BundleString(
            text="New key", context="Added after the first translation."
        )
        save_bundle(harness.locales_dir / "en.json", changed_source)

        coverage = (await client.get("/api/locales/coverage")).json()
        es = _coverage_of(coverage, "es")
        assert es["source_changed"] is True
        assert es["missing"] == 1

        started = await client.post(
            "/api/locales", json={"code": "es", "label": "Español"}, headers=headers
        )
        assert started.status_code == 200, started.text
        payload = await wait_translation(client, "es")
        assert payload["status"] == "done", payload

        state = json.loads(
            (
                Path(harness.app.state.orchestrator.settings.artifacts_dir)
                / "i18n"
                / "es.state.json"
            ).read_text(encoding="utf-8")
        )
        assert state["mode"] == "full"
        assert state["missing"] == 0

        bundle = load_bundle(harness.locales_dir / "es.json")
        assert bundle.strings["app.new"].text == "ES:New key"
        assert bundle.strings["app.title"].text == "ES:translation-factory"

        coverage = (await client.get("/api/locales/coverage")).json()
        assert _coverage_of(coverage, "es")["up_to_date"] is True


async def test_concurrent_updates_start_only_once(harness: LocalesHarness) -> None:
    """Two simultaneous requests for the same code: a single task starts."""
    async with harness.client() as client:
        headers = await login(client, "alice", "password123")
        first, second = await asyncio.gather(
            client.post(
                "/api/locales", json={"code": "es", "label": "Español"}, headers=headers
            ),
            client.post(
                "/api/locales", json={"code": "es", "label": "Español"}, headers=headers
            ),
        )
        assert sorted([first.status_code, second.status_code]) == [200, 409], (
            first.text,
            second.text,
        )
        payload = await wait_translation(client, "es")
        assert payload["status"] == "done", payload

    bundle = load_bundle(harness.locales_dir / "es.json")
    assert bundle.strings["app.title"].text == "ES:translation-factory"

async def test_update_up_to_date_locale_is_conflict(harness: LocalesHarness) -> None:
    """A complete and up-to-date language is not re-translated by mistake."""
    async with harness.client() as client:
        headers = await login(client, "alice", "password123")
        started = await client.post(
            "/api/locales", json={"code": "es", "label": "Español"}, headers=headers
        )
        assert started.status_code == 200, started.text
        await wait_translation(client, "es")

        response = await client.post(
            "/api/locales", json={"code": "es", "label": "Español"}, headers=headers
        )

    assert response.status_code == 409
    assert "jour" in response.json()["detail"]

async def test_legacy_target_without_digest_establishes_baseline(harness: LocalesHarness) -> None:
    """A target without a digest is not reported stale; the first run sets the baseline."""
    target = _translated_target()
    del target.strings["app.logout"]
    save_bundle(harness.locales_dir / "es.json", target)

    async with harness.client() as client:
        headers = await login(client, "alice", "password123")
        coverage = (await client.get("/api/locales/coverage")).json()
        es = _coverage_of(coverage, "es")
        assert es["missing"] == 1
        assert es["source_changed"] is False

        started = await client.post(
            "/api/locales", json={"code": "es", "label": "Español"}, headers=headers
        )
        assert started.status_code == 200, started.text
        await wait_translation(client, "es")

        coverage = (await client.get("/api/locales/coverage")).json()
        assert _coverage_of(coverage, "es")["up_to_date"] is True

    state = json.loads(
        (
            Path(harness.app.state.orchestrator.settings.artifacts_dir)
            / "i18n"
            / "es.state.json"
        ).read_text(encoding="utf-8")
    )
    assert state["mode"] == "incremental"
    assert state["source_digest"] == bundle_digest(source_bundle())
