"""Webui fixtures: FastAPI app on in-memory SQLite, HTTP clients isolated per session."""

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
    """The `models.dev` registry is outside the test scope: empty stub.

    Enrichment is best-effort (D-M6) - the web tests must never
    depend on the network; a test that wants published metadata re-stubs
    `fetch_models_dev` with its own fixture.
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
    """Logs in the client (cookies set) and returns the up-to-date CSRF headers."""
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
    """Seeds the LLM config in the database: one backend + the 9 assigned roles.

    Since D-M29 the database is the **only** source of model configuration
    (no more fallback file): web tests whose routes resolve a
    role (e.g. `translator`) must assign it.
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
