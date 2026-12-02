"""W1 : comptes et rôles — matrice de droits, CRUD admin, révocation, journal d'audit."""

from __future__ import annotations

from datetime import timedelta

import httpx
from sqlalchemy import select

from factory.db.orm import AuditLog, utcnow
from factory.db.orm import User as UserRow
from factory.db.orm import UserSession as UserSessionRow
from factory.web.deps import AuthContext, get_auth
from factory.web.security import token_digest
from tests.web.conftest import login, make_user


async def test_users_endpoints_require_authentication(client: httpx.AsyncClient) -> None:
    assert (await client.get("/api/users")).status_code == 401
    assert (await client.post("/api/users", json={})).status_code == 401
    assert (await client.get("/api/audit-log")).status_code == 401


async def test_rights_matrix_by_role(make_client, app) -> None:
    await make_user(app, "reader1", "readerpass1", "reader")
    await make_user(app, "editor1", "editorpass1", "editor")

    for username, password, can_admin in (
        ("reader1", "readerpass1", False),
        ("editor1", "editorpass1", False),
        ("admin", "admin", True),
    ):
        client = await make_client()
        headers = await login(client, username, password)
        assert (await client.get("/api/auth/me")).status_code == 200
        users = await client.get("/api/users")
        create = await client.post(
            "/api/users",
            headers=headers,
            json={"username": f"u-{username}", "password": "password1", "role": "reader"},
        )
        audit_log = await client.get("/api/audit-log")
        if can_admin:
            assert users.status_code == 200
            assert create.status_code == 201
            assert audit_log.status_code == 200
        else:
            assert users.status_code == 403
            assert create.status_code == 403
            assert audit_log.status_code == 403


async def test_admin_create_update_delete_user(make_client, app) -> None:
    admin = await make_client()
    headers = await login(admin, "admin", "admin")

    created = await admin.post(
        "/api/users",
        headers=headers,
        json={"username": "alice", "password": "alicepass1", "role": "editor"},
    )
    assert created.status_code == 201
    user_id = created.json()["id"]

    duplicate = await admin.post(
        "/api/users",
        headers=headers,
        json={"username": "alice", "password": "alicepass1", "role": "editor"},
    )
    assert duplicate.status_code == 409

    updated = await admin.patch(
        f"/api/users/{user_id}", headers=headers, json={"role": "reader"}
    )
    assert updated.status_code == 200
    assert updated.json()["role"] == "reader"

    alice = await make_client()
    await login(alice, "alice", "alicepass1")
    assert (await alice.get("/api/auth/me")).json()["role"] == "reader"

    deleted = await admin.delete(f"/api/users/{user_id}", headers=headers)
    assert deleted.status_code == 200
    assert (await alice.get("/api/auth/me")).status_code == 401
    assert (await admin.get("/api/users")).status_code == 200


async def test_admin_cannot_delete_self(make_client) -> None:
    admin = await make_client()
    headers = await login(admin, "admin", "admin")
    me = (await admin.get("/api/auth/me")).json()
    response = await admin.delete(f"/api/users/{me['id']}", headers=headers)
    assert response.status_code == 400
    assert (await admin.get("/api/auth/me")).json()["role"] == "admin"


async def test_last_active_admin_cannot_be_demoted_or_deactivated(make_client) -> None:
    admin = await make_client()
    headers = await login(admin, "admin", "admin")
    me = (await admin.get("/api/auth/me")).json()

    demoted = await admin.patch(
        f"/api/users/{me['id']}", headers=headers, json={"role": "editor"}
    )
    assert demoted.status_code == 409
    assert "dernier administrateur actif" in demoted.json()["detail"]

    deactivated = await admin.patch(
        f"/api/users/{me['id']}", headers=headers, json={"is_active": False}
    )
    assert deactivated.status_code == 409
    assert "dernier administrateur actif" in deactivated.json()["detail"]

    current = (await admin.get("/api/auth/me")).json()
    assert current["role"] == "admin"
    assert current["is_active"] is True


async def test_delete_last_active_admin_is_refused(make_client, app) -> None:
    admin = await make_client()
    headers = await login(admin, "admin", "admin")
    me = (await admin.get("/api/auth/me")).json()

    ghost = UserRow(
        id=999,
        username="ghost",
        password_hash="x",
        role="admin",
        is_active=True,
    )
    ghost_session = UserSessionRow(
        user_id=999,
        token_hash="x",
        csrf_hash=token_digest(headers["x-csrf-token"]),
        expires_at=utcnow() + timedelta(hours=1),
    )

    async def ghost_auth() -> AuthContext:
        return AuthContext(user=ghost, session=ghost_session)

    app.dependency_overrides[get_auth] = ghost_auth
    try:
        response = await admin.delete(f"/api/users/{me['id']}", headers=headers)
    finally:
        app.dependency_overrides.pop(get_auth, None)

    assert response.status_code == 409
    assert "dernier administrateur actif" in response.json()["detail"]
    assert (await admin.get("/api/auth/me")).json()["role"] == "admin"


async def test_second_admin_allows_demotion_and_deactivation(make_client, app) -> None:
    await make_user(app, "root", "rootpass12", "admin")
    admin = await make_client()
    headers = await login(admin, "admin", "admin")
    users = (await admin.get("/api/users")).json()
    root = next(u for u in users if u["username"] == "root")

    demoted = await admin.patch(
        f"/api/users/{root['id']}", headers=headers, json={"role": "editor"}
    )
    assert demoted.status_code == 200
    assert demoted.json()["role"] == "editor"

    promoted = await admin.patch(
        f"/api/users/{root['id']}", headers=headers, json={"role": "admin"}
    )
    assert promoted.status_code == 200

    deactivated = await admin.patch(
        f"/api/users/{root['id']}", headers=headers, json={"is_active": False}
    )
    assert deactivated.status_code == 200
    assert deactivated.json()["is_active"] is False

    assert (await admin.get("/api/auth/me")).json()["role"] == "admin"


async def test_delete_admin_with_other_active_admin_succeeds(make_client, app) -> None:
    await make_user(app, "root", "rootpass12", "admin")
    admin = await make_client()
    headers = await login(admin, "admin", "admin")
    users = (await admin.get("/api/users")).json()
    root = next(u for u in users if u["username"] == "root")

    deleted = await admin.delete(f"/api/users/{root['id']}", headers=headers)
    assert deleted.status_code == 200

    current = (await admin.get("/api/auth/me")).json()
    assert current["role"] == "admin"
    assert current["is_active"] is True


async def test_deactivation_revokes_sessions(make_client, app) -> None:
    await make_user(app, "bob", "bobpass123", "editor")
    admin = await make_client()
    admin_headers = await login(admin, "admin", "admin")
    users = (await admin.get("/api/users")).json()
    bob = next(u for u in users if u["username"] == "bob")

    bob_client = await make_client()
    await login(bob_client, "bob", "bobpass123")
    assert (await bob_client.get("/api/auth/me")).status_code == 200

    deactivated = await admin.patch(
        f"/api/users/{bob['id']}", headers=admin_headers, json={"is_active": False}
    )
    assert deactivated.status_code == 200
    assert (await bob_client.get("/api/auth/me")).status_code == 401

    reactivated = await admin.patch(
        f"/api/users/{bob['id']}", headers=admin_headers, json={"is_active": True}
    )
    assert reactivated.status_code == 200
    assert (await login(bob_client, "bob", "bobpass123"))["x-csrf-token"]


async def test_revoke_sessions_endpoint(make_client, app) -> None:
    await make_user(app, "carol", "carolpass1", "reader")
    admin = await make_client()
    admin_headers = await login(admin, "admin", "admin")
    users = (await admin.get("/api/users")).json()
    carol = next(u for u in users if u["username"] == "carol")

    carol_client = await make_client()
    await login(carol_client, "carol", "carolpass1")
    revoked = await admin.post(
        f"/api/users/{carol['id']}/revoke-sessions", headers=admin_headers
    )
    assert revoked.status_code == 200
    assert revoked.json()["revoked"] == 1
    assert (await carol_client.get("/api/auth/me")).status_code == 401


async def test_audit_log_records_mutations(make_client, app) -> None:
    admin = await make_client()
    headers = await login(admin, "admin", "admin")
    await admin.post(
        "/api/users",
        headers=headers,
        json={"username": "dave", "password": "davepass12", "role": "reader"},
    )
    entries = (await admin.get("/api/audit-log")).json()
    actions = {entry["action"] for entry in entries}
    assert "user.seed" in actions
    assert "auth.login" in actions
    assert "user.create" in actions
    create_entry = next(e for e in entries if e["action"] == "user.create")
    assert create_entry["entity_id"] == "dave"
    assert create_entry["detail"] == {"role": "reader"}
    async with app.state.session_factory() as session:
        rows = (await session.execute(select(AuditLog))).scalars().all()
    assert len(rows) >= 3
    count = (await admin.get("/api/audit-log/count")).json()
    assert count["total"] == len(rows)


async def test_password_reset_by_admin_revokes_sessions(make_client, app) -> None:
    await make_user(app, "erin", "erinpass12", "editor")
    admin = await make_client()
    admin_headers = await login(admin, "admin", "admin")
    users = (await admin.get("/api/users")).json()
    erin = next(u for u in users if u["username"] == "erin")

    erin_client = await make_client()
    await login(erin_client, "erin", "erinpass12")
    reset = await admin.patch(
        f"/api/users/{erin['id']}",
        headers=admin_headers,
        json={"password": "resetpass99", "must_change_password": True},
    )
    assert reset.status_code == 200
    assert (await erin_client.get("/api/auth/me")).status_code == 401
    relogin = await login(erin_client, "erin", "resetpass99")
    assert relogin["x-csrf-token"]
    me = (await erin_client.get("/api/auth/me")).json()
    assert me["must_change_password"] is True
