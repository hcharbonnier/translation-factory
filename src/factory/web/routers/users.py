"""Webui : administration des comptes (admin uniquement, §5 du plan)."""

from __future__ import annotations

from typing import Annotated, NoReturn

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from factory.db.orm import AuditLog
from factory.db.orm import User as UserRow
from factory.db.orm import UserSession as UserSessionRow
from factory.web import audit
from factory.web.deps import AuthContext, get_session, require_csrf, require_role
from factory.web.schemas import AuditLogOut, Role, UserCreateRequest, UserOut, UserUpdateRequest
from factory.web.security import hash_password

router = APIRouter(prefix="/api", tags=["users"])

AdminUser = Annotated[AuthContext, Depends(require_role(Role.ADMIN))]
DbSession = Annotated[AsyncSession, Depends(get_session)]


async def _lock_active_admin_ids(session: AsyncSession) -> list[int]:
    """Verrouille et renvoie les admins actifs dans l'ordre des ids.

    PostgreSQL (`FOR UPDATE`) serialise les transactions concurrentes qui
    touchent le meme ensemble : la seconde attend le commit de la premiere puis
    relit un ensemble a jour, ce qui empeche deux suppressions/demotions
    concurrentes de retirer les deux derniers admins actifs. SQLite ignore
    `FOR UPDATE`, mais les tests web y sont sequentiels ; l'invariant reste
    garanti cote PostgreSQL, la cible de production.
    """
    rows = await session.execute(
        select(UserRow.id)
        .where(UserRow.role == Role.ADMIN.value, UserRow.is_active.is_(True))
        .order_by(UserRow.id)
        .with_for_update()
    )
    return list(rows.scalars().all())


def _refuse_last_admin(detail: str) -> NoReturn:
    raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=detail)


@router.get("/users", response_model=list[UserOut])
async def list_users(auth: AdminUser, session: DbSession) -> list[UserRow]:
    del auth
    return list((await session.execute(select(UserRow).order_by(UserRow.id))).scalars().all())


@router.post(
    "/users",
    response_model=UserOut,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_csrf)],
)
async def create_user(
    payload: UserCreateRequest,
    auth: AdminUser,
    session: DbSession,
) -> UserRow:
    row = UserRow(
        username=payload.username,
        password_hash=hash_password(payload.password),
        role=payload.role.value,
        is_active=True,
    )
    session.add(row)
    try:
        await session.flush()
    except IntegrityError as err:
        await session.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail="nom d'utilisateur pris"
        ) from err
    audit.record(
        session,
        action="user.create",
        user_id=auth.user.id,
        entity_type="user",
        entity_id=payload.username,
        detail={"role": payload.role.value},
    )
    return row


@router.patch("/users/{user_id}", response_model=UserOut, dependencies=[Depends(require_csrf)])
async def update_user(
    user_id: int,
    payload: UserUpdateRequest,
    auth: AdminUser,
    session: DbSession,
) -> UserRow:
    row = await session.get(UserRow, user_id)
    if row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="compte introuvable")
    target_role = payload.role.value if payload.role is not None else row.role
    target_active = payload.is_active if payload.is_active is not None else row.is_active
    removes_active_admin = (
        row.role == Role.ADMIN.value
        and row.is_active
        and (target_role != Role.ADMIN.value or not target_active)
    )
    if removes_active_admin:
        admin_ids = await _lock_active_admin_ids(session)
        if not any(admin_id != row.id for admin_id in admin_ids):
            if target_role != Role.ADMIN.value:
                _refuse_last_admin(
                    "impossible de retirer le role administrateur au dernier administrateur actif"
                )
            _refuse_last_admin("impossible de desactiver le dernier administrateur actif")
    changed: dict[str, object] = {}
    if payload.role is not None and payload.role.value != row.role:
        changed["role"] = payload.role.value
        row.role = payload.role.value
    if payload.is_active is not None and payload.is_active != row.is_active:
        changed["is_active"] = payload.is_active
        row.is_active = payload.is_active
        if not payload.is_active:
            await session.execute(delete(UserSessionRow).where(UserSessionRow.user_id == row.id))
    if payload.password is not None:
        row.password_hash = hash_password(payload.password)
        row.must_change_password = bool(payload.must_change_password)
        changed["password"] = "changé"
        # Toute session ouverte avant la réinitialisation est révoquée (D-W2).
        await session.execute(delete(UserSessionRow).where(UserSessionRow.user_id == row.id))
    elif payload.must_change_password is not None and payload.must_change_password != (
        row.must_change_password
    ):
        row.must_change_password = payload.must_change_password
        changed["must_change_password"] = payload.must_change_password
    if changed:
        audit.record(
            session,
            action="user.update",
            user_id=auth.user.id,
            entity_type="user",
            entity_id=row.username,
            detail=changed,
        )
    return row


@router.delete("/users/{user_id}", dependencies=[Depends(require_csrf)])
async def delete_user(
    user_id: int,
    auth: AdminUser,
    session: DbSession,
) -> dict[str, bool]:
    row = await session.get(UserRow, user_id)
    if row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="compte introuvable")
    if row.id == auth.user.id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="impossible de supprimer son propre compte",
        )
    if row.role == Role.ADMIN.value and row.is_active:
        admin_ids = await _lock_active_admin_ids(session)
        if not any(admin_id != row.id for admin_id in admin_ids):
            _refuse_last_admin("impossible de supprimer le dernier administrateur actif")
    username = row.username
    await session.execute(delete(UserSessionRow).where(UserSessionRow.user_id == row.id))
    await session.delete(row)
    audit.record(
        session,
        action="user.delete",
        user_id=auth.user.id,
        entity_type="user",
        entity_id=username,
    )
    return {"ok": True}


@router.post("/users/{user_id}/revoke-sessions", dependencies=[Depends(require_csrf)])
async def revoke_sessions(
    user_id: int,
    auth: AdminUser,
    session: DbSession,
) -> dict[str, int]:
    row = await session.get(UserRow, user_id)
    if row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="compte introuvable")
    count = (
        await session.execute(
            select(func.count(UserSessionRow.id)).where(UserSessionRow.user_id == row.id)
        )
    ).scalar_one()
    await session.execute(delete(UserSessionRow).where(UserSessionRow.user_id == row.id))
    audit.record(
        session,
        action="user.revoke_sessions",
        user_id=auth.user.id,
        entity_type="user",
        entity_id=row.username,
    )
    return {"revoked": count}


@router.get("/audit-log", response_model=list[AuditLogOut])
async def list_audit_log(
    auth: AdminUser,
    session: DbSession,
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
) -> list[AuditLog]:
    del auth
    rows = (
        await session.execute(
            select(AuditLog).order_by(AuditLog.id.desc()).limit(limit).offset(offset)
        )
    ).scalars().all()
    return list(rows)


@router.get("/audit-log/count")
async def count_audit_log(auth: AdminUser, session: DbSession) -> dict[str, int]:
    del auth
    total = (await session.execute(select(func.count(AuditLog.id)))).scalar_one()
    return {"total": total}
