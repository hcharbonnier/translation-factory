"""Webui : authentification (login, logout, moi, changement de mot de passe)."""

from __future__ import annotations

from datetime import timedelta
from typing import Annotated, cast

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from factory.db.orm import User as UserRow
from factory.db.orm import UserSession as UserSessionRow
from factory.db.orm import utcnow
from factory.web import audit
from factory.web.deps import (
    AuthContext,
    clear_session_cookies,
    get_auth,
    get_session,
    require_csrf,
    set_session_cookies,
)
from factory.web.schemas import (
    LoginRequest,
    LoginResponse,
    PasswordChangeRequest,
    SessionOut,
    ThemeUpdateRequest,
    UserOut,
)
from factory.web.security import hash_password, new_token, token_digest, verify_password

router = APIRouter(prefix="/api/auth", tags=["auth"])

_GENERIC_LOGIN_ERROR = "identifiants invalides"

DbSession = Annotated[AsyncSession, Depends(get_session)]


def _session_ttl(request: Request) -> timedelta:
    return cast("timedelta", request.app.state.session_ttl)


def _cookie_secure(request: Request) -> bool:
    return bool(request.app.state.cookie_secure)


async def _open_session(
    session: AsyncSession, request: Request, response: Response, user: UserRow
) -> tuple[str, str]:
    """Crée une session serveur révocable et pose les cookies (D-W2)."""
    token = new_token()
    csrf = new_token()
    ttl = _session_ttl(request)
    row = UserSessionRow(
        user_id=user.id,
        token_hash=token_digest(token),
        csrf_hash=token_digest(csrf),
        expires_at=utcnow() + ttl,
        ip=request.client.host if request.client else None,
        user_agent=request.headers.get("user-agent"),
    )
    session.add(row)
    user.last_login_at = utcnow()
    set_session_cookies(response, token, csrf, max_age=ttl, secure=_cookie_secure(request))
    return token, csrf


@router.post("/login", response_model=LoginResponse)
async def login(
    payload: LoginRequest,
    request: Request,
    response: Response,
    session: DbSession,
) -> LoginResponse:
    row = (
        await session.execute(select(UserRow).where(UserRow.username == payload.username))
    ).scalar_one_or_none()
    if row is None or not verify_password(row.password_hash, payload.password):
        audit.record(
            session,
            action="auth.login_failed",
            user_id=row.id if row is not None else None,
            entity_type="user",
            entity_id=payload.username,
        )
        await session.commit()
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=_GENERIC_LOGIN_ERROR)
    if not row.is_active:
        audit.record(
            session,
            action="auth.login_failed",
            user_id=row.id,
            entity_type="user",
            entity_id=row.username,
            detail={"reason": "compte inactif"},
        )
        await session.commit()
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=_GENERIC_LOGIN_ERROR)
    await session.execute(
        delete(UserSessionRow).where(
            UserSessionRow.user_id == row.id, UserSessionRow.expires_at <= utcnow()
        )
    )
    _, csrf = await _open_session(session, request, response, row)
    audit.record(
        session,
        action="auth.login",
        user_id=row.id,
        entity_type="user",
        entity_id=row.username,
    )
    await session.flush()
    return LoginResponse(user=UserOut.model_validate(row), csrf_token=csrf)


@router.post("/logout", dependencies=[Depends(require_csrf)])
async def logout(
    response: Response,
    auth: Annotated[AuthContext, Depends(get_auth)],
    session: DbSession,
) -> dict[str, bool]:
    await session.delete(auth.session)
    audit.record(
        session,
        action="auth.logout",
        user_id=auth.user.id,
        entity_type="user",
        entity_id=auth.user.username,
    )
    clear_session_cookies(response)
    return {"ok": True}


@router.get("/me", response_model=UserOut)
async def me(auth: Annotated[AuthContext, Depends(get_auth)]) -> UserOut:
    return UserOut.model_validate(auth.user)


@router.put("/theme", response_model=UserOut, dependencies=[Depends(require_csrf)])
async def set_theme(
    payload: ThemeUpdateRequest,
    auth: Annotated[AuthContext, Depends(get_auth)],
    session: DbSession,
) -> UserOut:
    """Préférence de thème du compte (W6) : suit l'utilisateur, quel que soit le navigateur.

    `theme=None` rend le compte au suivi navigateur (`localStorage` puis
    `prefers-color-scheme`). La webui miroire la valeur dans `localStorage`.
    """
    auth.user.theme = payload.theme
    audit.record(
        session,
        action="auth.theme_change",
        user_id=auth.user.id,
        entity_type="user",
        entity_id=auth.user.username,
        detail={"theme": payload.theme},
    )
    await session.flush()
    return UserOut.model_validate(auth.user)


@router.get("/sessions", response_model=list[SessionOut])
async def my_sessions(
    auth: Annotated[AuthContext, Depends(get_auth)],
    session: DbSession,
) -> list[SessionOut]:
    """Sessions personnelles (W6.5) : les siennes, avec révocation possible."""
    rows = (
        (
            await session.execute(
                select(UserSessionRow)
                .where(UserSessionRow.user_id == auth.user.id)
                .order_by(UserSessionRow.id.desc())
            )
        )
        .scalars()
        .all()
    )
    return [
        SessionOut(
            id=row.id,
            created_at=row.created_at,
            expires_at=row.expires_at,
            ip=row.ip,
            user_agent=row.user_agent,
            current=row.id == auth.session.id,
        )
        for row in rows
    ]


@router.delete("/sessions/{session_id}", dependencies=[Depends(require_csrf)])
async def revoke_my_session(
    session_id: int,
    auth: Annotated[AuthContext, Depends(get_auth)],
    session: DbSession,
) -> dict[str, bool]:
    """Révoque une de ses propres sessions (jamais celles d'un autre compte)."""
    row = await session.get(UserSessionRow, session_id)
    if row is None or row.user_id != auth.user.id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="session introuvable")
    await session.delete(row)
    audit.record(
        session,
        action="auth.session_revoke",
        user_id=auth.user.id,
        entity_type="session",
        entity_id=str(session_id),
    )
    await session.flush()
    return {"ok": True}


@router.post("/password", response_model=UserOut, dependencies=[Depends(require_csrf)])
async def change_password(
    payload: PasswordChangeRequest,
    request: Request,
    response: Response,
    auth: Annotated[AuthContext, Depends(get_auth)],
    session: DbSession,
) -> UserOut:
    if not verify_password(auth.user.password_hash, payload.current_password):
        audit.record(
            session,
            action="auth.password_change_failed",
            user_id=auth.user.id,
            entity_type="user",
            entity_id=auth.user.username,
        )
        await session.commit()
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="mot de passe actuel invalide"
        )
    auth.user.password_hash = hash_password(payload.new_password)
    auth.user.must_change_password = False
    # Rotation complète des sessions (y compris la courante) : toute session
    # ouverte avant le changement de mot de passe est révoquée (D-W2).
    await session.execute(delete(UserSessionRow).where(UserSessionRow.user_id == auth.user.id))
    await _open_session(session, request, response, auth.user)
    audit.record(
        session,
        action="auth.password_change",
        user_id=auth.user.id,
        entity_type="user",
        entity_id=auth.user.username,
    )
    await session.flush()
    return UserOut.model_validate(auth.user)
