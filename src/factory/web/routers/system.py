"""Webui : système (W6.5) — santé des services et pilotage du budget.

- `GET /api/system/health` : DB, pont Temporal, endpoint LLM (conf en base)
  — contrôle **local**, sans appel réseau qui pourrait traîner (le test LLM réel
  reste `POST /api/llm/test`) ;
- `GET /api/budget` + `POST /api/budget/{pause,resume,stop}` : plafond, consommé,
  statut auto (90 % / 100 %) et commandes de l'opérateur (rôle éditeur+, journal
  d'audit) — voir `factory/web/budgetstate.py` ; `POST /api/budget/reset` purge
  l'historique `llm_calls` (le consomme repart a zero, le plafond reste).
"""

from __future__ import annotations

from typing import Annotated, Any, cast

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy import CursorResult, delete, func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from factory.db.orm import LlmCall
from factory.llm import config_store as llm_config
from factory.llm.config_store import effective_models
from factory.web import audit, budgetstate
from factory.web.deps import AuthContext, get_auth, get_session, require_csrf, require_role
from factory.web.schemas import BudgetOut, HealthOut, Role, ServiceHealthOut

router = APIRouter(prefix="/api", tags=["system"])

Viewer = Annotated[AuthContext, Depends(get_auth)]
EditorUser = Annotated[AuthContext, Depends(require_role(Role.EDITOR))]
DbSession = Annotated[AsyncSession, Depends(get_session)]


@router.get("/system/health", response_model=HealthOut)
async def system_health(request: Request, auth: Viewer, session: DbSession) -> HealthOut:
    del auth
    from factory.db.orm import utcnow

    manager = request.app.state.orchestrator
    services: list[ServiceHealthOut] = []

    try:
        await session.execute(text("SELECT 1"))
        services.append(ServiceHealthOut(name="db", ok=True))
    except Exception as exc:  # noqa: BLE001 — la santé doit dire l'erreur, pas la cacher
        services.append(ServiceHealthOut(name="db", ok=False, detail=str(exc)[:200]))

    temporal = manager.temporal
    services.append(
        ServiceHealthOut(
            name="temporal",
            ok=True,
            detail="pont configuré" if temporal is not None else "non configuré (exécution locale)",
        )
    )

    try:
        models = await effective_models(session)
        backends = await llm_config.list_backends(session)
        services.append(
            ServiceHealthOut(
                name="llm",
                ok=True,
                detail=(
                    f"{len(backends)} backends · {len(models.roles)} rôles · "
                    f"config v{models.version}"
                ),
            )
        )
    except Exception as exc:  # noqa: BLE001
        services.append(ServiceHealthOut(name="llm", ok=False, detail=str(exc)[:200]))

    return HealthOut(
        status="ok" if all(s.ok for s in services) else "degraded",
        services=services,
        checked_at=utcnow(),
    )


@router.get("/budget", response_model=BudgetOut)
async def get_budget(request: Request, auth: Viewer, session: DbSession) -> BudgetOut:
    del auth
    settings = request.app.state.orchestrator.settings
    return await budgetstate.budget_out(session, settings)


@router.post(
    "/budget/reset",
    response_model=BudgetOut,
    dependencies=[Depends(require_csrf)],
)
async def reset_budget(
    request: Request,
    auth: EditorUser,
    session: DbSession,
) -> BudgetOut:
    """Supprime tout l'historique des appels LLM : le consomme repart a zero."""
    expected = int((await session.execute(select(func.count(LlmCall.id)))).scalar_one())
    result = cast(
        "CursorResult[Any]",
        await session.execute(
            delete(LlmCall).execution_options(synchronize_session=False)
        ),
    )
    rowcount = result.rowcount
    deleted = rowcount if rowcount is not None and rowcount >= 0 else expected
    audit.record(
        session,
        action="budget.reset",
        user_id=auth.user.id,
        entity_type="budget",
        entity_id=None,
        detail={"deleted": deleted},
    )
    await session.flush()
    settings = request.app.state.orchestrator.settings
    return await budgetstate.budget_out(session, settings)


@router.post(
    "/budget/{action}",
    response_model=BudgetOut,
    dependencies=[Depends(require_csrf)],
)
async def set_budget_state(
    action: str,
    request: Request,
    auth: EditorUser,
    session: DbSession,
) -> BudgetOut:
    """Commande opérateur : `pause` / `resume` / `stop` (journalisée, append-only)."""
    if action not in ("pause", "resume", "stop"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="action inconnue (pause | resume | stop)",
        )
    settings = request.app.state.orchestrator.settings
    audit.record(
        session,
        action=f"budget.{action}",
        user_id=auth.user.id,
        entity_type="budget",
        entity_id=None,
    )
    await session.flush()
    return await budgetstate.budget_out(session, settings)
