"""Statique webui : assets du front et page d'erreur 404 = `index.html`."""

from __future__ import annotations

import re
from collections.abc import AsyncIterator
from pathlib import Path

import httpx
import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from factory.web.app import create_app

REPO_ROOT = Path(__file__).resolve().parents[2]

INDEX_HTML = "<!doctype html><title>webui</title><div id=root></div>"


@pytest_asyncio.fixture
async def static_dir(tmp_path: Path) -> Path:
    (tmp_path / "assets").mkdir()
    (tmp_path / "index.html").write_text(INDEX_HTML, encoding="utf-8")
    (tmp_path / "assets" / "app.js").write_text("console.log(1)", encoding="utf-8")
    return tmp_path


@pytest_asyncio.fixture
async def client(engine: AsyncEngine, static_dir: Path) -> AsyncIterator[httpx.AsyncClient]:
    factory: async_sessionmaker[AsyncSession] = async_sessionmaker(engine, expire_on_commit=False)
    app = create_app(factory, cookie_secure=False, static_dir=static_dir)
    async with app.router.lifespan_context(app), httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://testserver"
    ) as http:
        yield http


async def test_root_serves_index(client: httpx.AsyncClient) -> None:
    response = await client.get("/")
    assert response.status_code == 200
    assert response.text == INDEX_HTML


async def test_asset_served(client: httpx.AsyncClient) -> None:
    response = await client.get("/assets/app.js")
    assert response.status_code == 200
    assert response.text == "console.log(1)"


async def test_unknown_page_is_index(client: httpx.AsyncClient) -> None:
    response = await client.get("/page-inconnue")
    assert response.status_code == 404
    assert response.text == INDEX_HTML
    assert response.headers["content-type"].startswith("text/html")


async def test_deep_link_is_index(client: httpx.AsyncClient) -> None:
    response = await client.get("/works/w1/review")
    assert response.status_code == 404
    assert response.text == INDEX_HTML


async def test_api_404_stays_json(client: httpx.AsyncClient) -> None:
    response = await client.get("/api/inconnu")
    assert response.status_code == 404
    assert response.json() == {"detail": "Not Found"}


async def test_api_root_404_stays_json(client: httpx.AsyncClient) -> None:
    response = await client.get("/api")
    assert response.status_code == 404
    assert response.json() == {"detail": "Not Found"}


async def test_unknown_non_get_keeps_405(client: httpx.AsyncClient) -> None:
    response = await client.post("/page-inconnue", json={})
    assert response.status_code == 405
    assert response.text != INDEX_HTML


async def test_missing_index_falls_back_plain_404(engine: AsyncEngine, tmp_path: Path) -> None:
    factory: async_sessionmaker[AsyncSession] = async_sessionmaker(engine, expire_on_commit=False)
    app = create_app(factory, cookie_secure=False, static_dir=tmp_path)
    async with app.router.lifespan_context(app), httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://testserver"
    ) as http:
        response = await http.get("/page-inconnue")
    assert response.status_code == 404
    assert response.text != INDEX_HTML


@pytest.mark.parametrize("path", ["/page-inconnue", "/works/w1/eval"])
async def test_head_unknown_is_index(client: httpx.AsyncClient, path: str) -> None:
    response = await client.head(path)
    assert response.status_code == 404
    assert response.headers["content-type"].startswith("text/html")


def test_theme_boot_is_csp_compliant() -> None:
    """Le script de restauration du thème doit être EXTERNE (CSP `script-src 'self'`).

    Régression F5 : le script de restauration était en ligne dans `index.html`,
    donc refusé par la CSP à chaque chargement — la bascule sombre était perdue
    au rechargement malgré la sauvegarde `localStorage`.
    """
    index = (REPO_ROOT / "webui" / "index.html").read_text(encoding="utf-8")
    tags = re.findall(r"<script\b[^>]*>", index)
    assert tags, "au moins un script attendu dans la SPA"
    for tag in tags:
        assert "src=" in tag, f"script en ligne refusé par la CSP : {tag}"
    assert 'src="/theme-boot.js"' in index, "le boot du thème est référencé"
    boot = REPO_ROOT / "webui" / "public" / "theme-boot.js"
    assert boot.is_file(), "theme-boot.js doit être un asset public (copié tel quel par Vite)"
    assert 'localStorage.getItem("theme")' in boot.read_text(encoding="utf-8")
