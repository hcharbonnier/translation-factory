"""Webui : dépendances FastAPI (session DB, authentification, rôles, CSRF)."""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass
from datetime import timedelta
from typing import Annotated

from fastapi import Depends, HTTPException, Request, Response, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from factory.db.orm import User as UserRow
from factory.db.orm import UserSession as UserSessionRow
from factory.db.orm import utcnow
from factory.web.schemas import ROLE_RANK, Role
from factory.web.security import CSRF_COOKIE, CSRF_HEADER, SESSION_COOKIE, token_digest


@dataclass(frozen=True)
class AuthContext:
    user: UserRow
    session: UserSessionRow


async def get_session(request: Request) -> AsyncIterator[AsyncSession]:
    factory: async_sessionmaker[AsyncSession] = request.app.state.session_factory
    async with factory() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise


async def get_auth(
    request: Request,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> AuthContext:
    token = request.cookies.get(SESSION_COOKIE)
    if not token:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="non authentifié")
    # Expiration comparée en SQL (jamais en Python) : SQLite renvoie des datetimes
    # naïfs, PostgreSQL des aware — la comparaison doit rester côté base.
    row = (
        await session.execute(
            select(UserSessionRow).where(
                UserSessionRow.token_hash == token_digest(token),
                UserSessionRow.expires_at > utcnow(),
            )
        )
    ).scalar_one_or_none()
    if row is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="session expirée")
    user = await session.get(UserRow, row.user_id)
    if user is None or not user.is_active:
        await session.delete(row)
        await session.commit()
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="compte inactif")
    return AuthContext(user=user, session=row)


def require_role(minimum: Role) -> Callable[..., Awaitable[AuthContext]]:
    """Garde de rôle : le rang du compte doit être >= `minimum` (§5 du plan)."""

    async def guard(auth: Annotated[AuthContext, Depends(get_auth)]) -> AuthContext:
        if ROLE_RANK[Role(auth.user.role)] < ROLE_RANK[minimum]:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="droit insuffisant")
        return auth

    return guard


async def require_csrf(
    request: Request,
    auth: Annotated[AuthContext, Depends(get_auth)],
) -> None:
    """CSRF double-submit lié à la session (D-W2) sur toute mutation.

    Le header `X-CSRF-Token` doit valoir le jeton du cookie `factory_csrf` et
    correspondre à l'empreinte stockée dans la session.
    """
    header = request.headers.get(CSRF_HEADER)
    cookie = request.cookies.get(CSRF_COOKIE)
    if not header or not cookie or header != cookie:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="jeton CSRF absent")
    if token_digest(header) != auth.session.csrf_hash:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="jeton CSRF invalide")


def set_session_cookies(
    response: Response, token: str, csrf: str, *, max_age: timedelta, secure: bool
) -> None:
    response.set_cookie(
        SESSION_COOKIE,
        token,
        max_age=int(max_age.total_seconds()),
        httponly=True,
        samesite="lax",
        secure=secure,
        path="/",
    )
    # Cookie lisible par le front (double-submit) : indispensable au header CSRF.
    response.set_cookie(
        CSRF_COOKIE,
        csrf,
        max_age=int(max_age.total_seconds()),
        httponly=False,
        samesite="lax",
        secure=secure,
        path="/",
    )


def clear_session_cookies(response: Response) -> None:
    response.delete_cookie(SESSION_COOKIE, path="/")
    response.delete_cookie(CSRF_COOKIE, path="/")
