"""W1 : CSRF double-submit lié à la session (D-W2) sur toute mutation."""

from __future__ import annotations

import httpx

from tests.web.conftest import csrf_of, login


async def test_mutation_without_csrf_header_rejected(client: httpx.AsyncClient) -> None:
    headers = await login(client, "admin", "admin")
    assert headers
    response = await client.post("/api/auth/logout")
    assert response.status_code == 403
    assert (await client.get("/api/auth/me")).status_code == 200


async def test_mutation_with_wrong_csrf_token_rejected(client: httpx.AsyncClient) -> None:
    await login(client, "admin", "admin")
    response = await client.post(
        "/api/auth/logout", headers={"x-csrf-token": "jeton-invalide"}
    )
    assert response.status_code == 403


async def test_mutation_with_valid_csrf_token_accepted(client: httpx.AsyncClient) -> None:
    headers = await login(client, "admin", "admin")
    response = await client.post("/api/auth/logout", headers=headers)
    assert response.status_code == 200


async def test_get_without_csrf_accepted(client: httpx.AsyncClient) -> None:
    await login(client, "admin", "admin")
    assert (await client.get("/api/users")).status_code == 200


async def test_login_without_csrf_accepted(client: httpx.AsyncClient) -> None:
    response = await client.post(
        "/api/auth/login", json={"username": "admin", "password": "admin"}
    )
    assert response.status_code == 200


async def test_csrf_token_is_session_bound(make_client) -> None:
    """Un jeton copié d'une autre session ne valide pas les mutations (double-submit + binding)."""
    client_a = await make_client()
    client_b = await make_client()
    foreign_token = (await login(client_a, "admin", "admin"))["x-csrf-token"]
    await login(client_b, "admin", "admin")
    session_b = client_b.cookies.get("factory_session")
    assert session_b
    # Même valeur des deux côtés (cookie et header) mais étrangère à la session B :
    # le double-submit passe, le hash de session non.
    client_b.cookies.clear()
    client_b.cookies.set("factory_session", session_b)
    client_b.cookies.set("factory_csrf", foreign_token)
    response = await client_b.post(
        "/api/auth/logout", headers={"x-csrf-token": foreign_token}
    )
    assert response.status_code == 403
    assert (await client_b.get("/api/auth/me")).status_code == 200


async def test_csrf_cookie_renewed_on_password_change(client: httpx.AsyncClient) -> None:
    headers = await login(client, "admin", "admin")
    before = headers["x-csrf-token"]
    changed = await client.post(
        "/api/auth/password",
        headers=headers,
        json={"current_password": "admin", "new_password": "newpassword"},
    )
    assert changed.status_code == 200
    after = csrf_of(client)
    assert after["x-csrf-token"] != before
    assert (await client.post("/api/auth/logout", headers=after)).status_code == 200
