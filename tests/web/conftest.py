"""Fixtures webui : app FastAPI sur SQLite mémoire, clients HTTP isolés par session."""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable

import httpx
import pytest_asyncio
from sqlalchemy.ext.asyncio import async_sessionmaker

from factory.db.orm import User as UserRow
from factory.web.app import create_app
from factory.web.security import CSRF_COOKIE, hash_password

SEED = ("admin", "admin")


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
