"""W1 : authentification — seed admin/admin, login, logout, mot de passe, sessions."""

from __future__ import annotations

from datetime import timedelta

import httpx
from sqlalchemy import select

from factory.db.orm import AuditLog, utcnow
from factory.db.orm import User as UserRow
from factory.db.orm import UserSession as UserSessionRow
from tests.web.conftest import login, make_user


async def test_health_public(client: httpx.AsyncClient) -> None:
    response = await client.get("/api/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}
    assert response.headers["X-Content-Type-Options"] == "nosniff"
    assert response.headers["Referrer-Policy"] == "no-referrer"
    assert response.headers["X-Frame-Options"] == "DENY"
    assert "default-src 'self'" in response.headers["Content-Security-Policy"]
    assert response.headers["Permissions-Policy"]


async def test_body_size_limit(client: httpx.AsyncClient) -> None:
    """§7 : corps de requête borné côté application (au-delà de 64 KiB → 413)."""
    big = "x" * (65 * 1024)
    response = await client.post(
        "/api/auth/login", json={"username": "admin", "password": big}
    )
    assert response.status_code == 413


async def test_seed_admin_default_credentials(client: httpx.AsyncClient) -> None:
    headers = await login(client, "admin", "admin")
    assert headers["x-csrf-token"]
    me = await client.get("/api/auth/me")
    assert me.status_code == 200
    body = me.json()
    assert body["username"] == "admin"
    assert body["role"] == "admin"
    assert body["must_change_password"] is True


async def test_login_unknown_user_or_bad_password(client: httpx.AsyncClient) -> None:
    bad_user = await client.post(
        "/api/auth/login", json={"username": "ghost", "password": "whatever"}
    )
    assert bad_user.status_code == 401
    bad_password = await client.post(
        "/api/auth/login", json={"username": "admin", "password": "wrong"}
    )
    assert bad_password.status_code == 401
    me = await client.get("/api/auth/me")
    assert me.status_code == 401


async def test_login_failure_is_audited(client: httpx.AsyncClient, app) -> None:
    await client.post("/api/auth/login", json={"username": "admin", "password": "wrong"})
    async with app.state.session_factory() as session:
        rows = (
            (await session.execute(select(AuditLog).where(AuditLog.action == "auth.login_failed")))
            .scalars()
            .all()
        )
    assert len(rows) == 1
    assert rows[0].entity_id == "admin"


async def test_me_requires_session(client: httpx.AsyncClient) -> None:
    response = await client.get("/api/auth/me")
    assert response.status_code == 401


async def test_validation_error_shape_for_ui(client: httpx.AsyncClient) -> None:
    """Contrat consommé par la webui : `detail` est une liste pydantic (loc + msg)."""
    headers = await login(client, "admin", "admin")
    response = await client.post(
        "/api/auth/password",
        headers=headers,
        json={"current_password": "admin", "new_password": "admin"},
    )
    assert response.status_code == 422
    detail = response.json()["detail"]
    assert isinstance(detail, list)
    entry = next(e for e in detail if e["loc"] == ["body", "new_password"])
    assert entry["type"] == "string_too_short"


async def test_logout_revokes_session(client: httpx.AsyncClient) -> None:
    headers = await login(client, "admin", "admin")
    logout = await client.post("/api/auth/logout", headers=headers)
    assert logout.status_code == 200
    me = await client.get("/api/auth/me")
    assert me.status_code == 401


async def test_password_change_rotates_and_revokes_other_sessions(
    make_client, app
) -> None:
    client_a = await make_client()
    client_b = await make_client()
    headers_a = await login(client_a, "admin", "admin")
    await login(client_b, "admin", "admin")

    wrong = await client_a.post(
        "/api/auth/password",
        headers=headers_a,
        json={"current_password": "bad", "new_password": "newpassword"},
    )
    assert wrong.status_code == 400

    changed = await client_a.post(
        "/api/auth/password",
        headers=headers_a,
        json={"current_password": "admin", "new_password": "newpassword"},
    )
    assert changed.status_code == 200
    assert changed.json()["must_change_password"] is False

    old_login = await client_a.post(
        "/api/auth/login", json={"username": "admin", "password": "admin"}
    )
    assert old_login.status_code == 401
    assert (await client_b.get("/api/auth/me")).status_code == 401
    assert (await client_a.get("/api/auth/me")).status_code == 200

    fresh = await make_client()
    assert (await login(fresh, "admin", "newpassword"))["x-csrf-token"]
    async with app.state.session_factory() as session:
        rows = (
            (await session.execute(select(AuditLog).where(AuditLog.action == "auth.password_change")))
            .scalars()
            .all()
        )
    assert len(rows) == 1


async def test_inactive_user_cannot_login(make_client, app) -> None:
    await make_user(app, "alice", "alicepass1", "editor")
    async with app.state.session_factory() as session:
        row = (
            await session.execute(select(UserRow).where(UserRow.username == "alice"))
        ).scalar_one()
        row.is_active = False
        await session.commit()
    client = await make_client()
    response = await client.post(
        "/api/auth/login", json={"username": "alice", "password": "alicepass1"}
    )
    assert response.status_code == 401


async def test_expired_session_rejected(client: httpx.AsyncClient, app) -> None:
    headers = await login(client, "admin", "admin")
    async with app.state.session_factory() as session:
        rows = (await session.execute(select(UserSessionRow))).scalars().all()
        assert rows
        for row in rows:
            row.expires_at = utcnow() - timedelta(hours=1)
        await session.commit()
    assert (await client.get("/api/auth/me", headers=headers)).status_code == 401


async def test_theme_preference_persists_across_sessions(
    client: httpx.AsyncClient, app
) -> None:
    """Préférence de thème par compte (W6) : suit l'utilisateur, pas le navigateur.

    `theme=None` (défaut) = suivre le navigateur ; une valeur explicite survit à
    la déconnexion/reconnexion ; la valeur est auditée.
    """
    headers = await login(client, "admin", "admin")
    me = await client.get("/api/auth/me", headers=headers)
    assert me.json()["theme"] is None, "par défaut : suivi navigateur"

    saved = await client.put(
        "/api/auth/theme", json={"theme": "dark"}, headers=headers
    )
    assert saved.status_code == 200
    assert saved.json()["theme"] == "dark"

    await client.post("/api/auth/logout", headers=headers)
    headers = await login(client, "admin", "admin")
    me = await client.get("/api/auth/me", headers=headers)
    assert me.json()["theme"] == "dark", "la préférence suit le compte"

    reset = await client.put("/api/auth/theme", json={"theme": None}, headers=headers)
    assert reset.status_code == 200
    assert reset.json()["theme"] is None, "retour au suivi navigateur"

    invalid = await client.put(
        "/api/auth/theme", json={"theme": "blue"}, headers=headers
    )
    assert invalid.status_code == 422

    async with app.state.session_factory() as session:
        rows = (
            (
                await session.execute(
                    select(AuditLog).where(AuditLog.action == "auth.theme_change")
                )
            )
            .scalars()
            .all()
        )
    assert len(rows) == 2, "chaque changement de thème est journalisé"
