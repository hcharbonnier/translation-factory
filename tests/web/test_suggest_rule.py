"""Webui : assistant de découpage (E8) — propose une règle de titres, hors ingestion."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest_asyncio
from sqlalchemy.ext.asyncio import async_sessionmaker

from factory.orchestration.manager import JobManager
from factory.web.app import create_app
from tests.helpers import build_stub_gateway, make_transport
from tests.web.conftest import login, make_user

TXT = (
    "Titre 1 - Un\n"
    + "Un corps de texte narratif, suffisamment long pour être un paragraphe. " * 4
    + "\nTitre 2 - Deux\n"
    + "Un corps de texte narratif, suffisamment long pour être un paragraphe. " * 4
    + "\nTitre 3 - Trois\n"
    + "Un corps de texte narratif, suffisamment long pour être un paragraphe. " * 4
)
PATTERN = r"^Titre ([0-9]+) - (.*)$"


class SuggestHarness:
    def __init__(self, app: Any) -> None:
        self.app = app

    def client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app), base_url="http://testserver"
        )


def make_harness(engine: Any, tmp_path: Any, transport: Any) -> Any:
    async def build() -> SuggestHarness:
        session_factory = async_sessionmaker(engine, expire_on_commit=False)

        async def gateway_factory(run_id: str) -> Any:
            return build_stub_gateway(None, transport, tmp_path, run_id=run_id)

        manager = JobManager(session_factory, gateway_factory=gateway_factory)
        app = create_app(session_factory, cookie_secure=False, orchestrator=manager)
        return SuggestHarness(app)

    return build()


def upload(
    client: httpx.AsyncClient,
    headers: dict[str, str],
    content: bytes,
    filename: str = "r.txt",
) -> httpx.Request:
    return client.build_request(
        "POST",
        "/api/works/ingest/suggest-chapter-regex",
        headers=headers,
        files={"file": (filename, content, "application/octet-stream")},
    )


@pytest_asyncio.fixture
async def harness(engine, tmp_path) -> SuggestHarness:
    transport = make_transport(
        lambda model, body: json.dumps({"pattern": PATTERN, "examples": ["Titre 1 - Un"]})
    )
    built = await make_harness(engine, tmp_path, transport)
    async with built.app.router.lifespan_context(built.app):
        yield built


@pytest_asyncio.fixture
async def broken_harness(engine, tmp_path) -> SuggestHarness:
    def boom(model: str, body: dict[str, Any]) -> str:
        del model, body
        raise RuntimeError("endpoint injoignable")

    built = await make_harness(engine, tmp_path, make_transport(boom))
    async with built.app.router.lifespan_context(built.app):
        yield built


async def test_suggest_returns_validated_rule(harness: SuggestHarness) -> None:
    client = harness.client()
    async with client:
        headers = await login(client, "admin", "admin")
        response = await client.send(upload(client, headers, TXT.encode("utf-8")))
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["valid"] is True
        assert body["pattern"] == PATTERN
        assert body["match_count"] == 3
        # Exemples = lignes RÉELLEMENT matchées (validation), pas les dires du modèle.
        assert body["examples"] == ["Titre 1 - Un", "Titre 2 - Deux", "Titre 3 - Trois"]
        assert body["encoding"] == "utf-8"


async def test_suggest_rejects_bad_rule(harness: SuggestHarness) -> None:
    # Le stub renvoie toujours PATTERN ; un texte sans match valide → rejet
    # motivé, jamais une règle appliquée de force.
    client = harness.client()
    async with client:
        headers = await login(client, "admin", "admin")
        content = "aucun titre ici, seulement du texte narratif ordinaire.\n" * 3
        response = await client.send(upload(client, headers, content.encode("utf-8")))
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["valid"] is False
        assert body["reason"]


async def test_suggest_llm_failure_is_soft_rejection(broken_harness: SuggestHarness) -> None:
    # L'assistant est optionnel : son indisponibilité dégrade en motif de rejet,
    # elle ne bloque jamais l'import (le filet reste l'échelle de repli du parser).
    client = broken_harness.client()
    async with client:
        headers = await login(client, "admin", "admin")
        response = await client.send(upload(client, headers, TXT.encode("utf-8")))
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["valid"] is False
        assert "non exploitable" in (body["reason"] or "")


async def test_suggest_rejects_non_txt(harness: SuggestHarness) -> None:
    client = harness.client()
    async with client:
        headers = await login(client, "admin", "admin")
        response = await client.send(upload(client, headers, b"MZ...", filename="x.epub"))
        assert response.status_code == 400
        assert "TXT" in response.json()["detail"]


async def test_suggest_rejects_garbage(harness: SuggestHarness) -> None:
    client = harness.client()
    async with client:
        headers = await login(client, "admin", "admin")
        response = await client.send(upload(client, headers, bytes(range(256)) * 4))
        assert response.status_code == 422
        assert "indéchiffrable" in response.json()["detail"]


async def test_suggest_requires_editor_role(engine, tmp_path) -> None:
    transport = make_transport(lambda model, body: json.dumps({"pattern": PATTERN, "examples": []}))
    harness = await make_harness(engine, tmp_path, transport)
    async with harness.app.router.lifespan_context(harness.app):
        await make_user(harness.app, "lecteur", "motdepasse1", "reader")
        client = harness.client()
        async with client:
            headers = await login(client, "lecteur", "motdepasse1")
            response = await client.send(upload(client, headers, TXT.encode("utf-8")))
            assert response.status_code == 403
