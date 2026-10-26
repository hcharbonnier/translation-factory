"""Fixtures webui : app FastAPI sur SQLite mémoire, clients HTTP isolés par session."""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any

import httpx
import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import async_sessionmaker

from factory.db.orm import User as UserRow
from factory.web.app import create_app
from factory.web.security import CSRF_COOKIE, hash_password

SEED = ("admin", "admin")


@pytest.fixture(autouse=True)
def _stub_models_dev(monkeypatch: pytest.MonkeyPatch) -> None:
    """Le registre `models.dev` est hors périmètre des tests : stub vide.

    L'enrichissement est best-effort (D-M6) — les tests web ne doivent jamais
    dépendre du réseau ; un test qui veut des métadonnées publiées re-stubbe
    `fetch_models_dev` avec sa propre fixture.
    """

    async def empty(*, timeout_s: float = 15.0) -> dict[str, Any]:
        del timeout_s
        return {}

    monkeypatch.setattr("factory.llm.catalog.fetch_models_dev", empty)


@pytest_asyncio.fixture
async def app(engine):
    factory = async_sessionmaker(engine, expire_on_commit=False)
    return create_app(factory, cookie_secure=False, seed=True)


@pytest_asyncio.fixture
async def app_lifespan(app) -> AsyncIterator:
    async with app.router.lifespan_context(app):
        yield app


@pytest_asyncio.fixture
async def make_client(app_lifespan) -> AsyncIterator[Callable[[], Awaitable[httpx.AsyncClient]]]:
    created: list[httpx.AsyncClient] = []

    async def factory() -> httpx.AsyncClient:
        client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app_lifespan),
            base_url="http://testserver",
        )
        created.append(client)
        return client

    yield factory
    for client in created:
        await client.aclose()


@pytest_asyncio.fixture
async def client(make_client) -> AsyncIterator[httpx.AsyncClient]:
    yield await make_client()


def csrf_of(client: httpx.AsyncClient) -> dict[str, str]:
    token = client.cookies.get(CSRF_COOKIE)
    assert token, "cookie CSRF absent"
    return {"x-csrf-token": token}


async def login(client: httpx.AsyncClient, username: str, password: str) -> dict[str, str]:
    """Connecte le client (cookies posés) et renvoie les headers CSRF à jour."""
    response = await client.post(
        "/api/auth/login", json={"username": username, "password": password}
    )
    assert response.status_code == 200, response.text
    return csrf_of(client)


async def make_user(app, username: str, password: str, role: str) -> None:
    async with app.state.session_factory() as session:
        session.add(
            UserRow(
                username=username,
                password_hash=hash_password(password),
                role=role,
                is_active=True,
            )
        )
        await session.commit()


async def seed_llm_config(session_factory) -> None:
    """Ensemence la config LLM en base : un backend + les 9 rôles assignés.

    Depuis D-M29 la base est la **seule** source de configuration de modèles
    (plus de fichier de repli) : les tests web dont les routes résolvent un
    rôle (ex. `translator`) doivent l'affecter.
    """
    from factory.llm import config_store as cs

    async with session_factory() as session:
        backend = await cs.create_backend(
            session,
            name="test-backend",
            provider="openai",
            base_url="https://test.invalid/v1",
            bump=False,
        )
        for role in cs.KNOWN_ROLES:
            await cs.save_role(
                session, role, backend_id=backend.id, model=f"m/{role}", bump=False
            )
        await session.commit()
