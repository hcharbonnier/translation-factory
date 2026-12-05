"""Webui : système (W6.5) — santé des services et pilotage du budget.

- `GET /api/system/health` : DB, serveur Temporal et backends LLM (conf en base)
  dont les états sont **réels** : `SELECT 1` pour la base, sonde bornée pour
  Temporal, sonde HTTP concurrente de chaque backend pour le LLM ;
- `GET /api/budget` + `POST /api/budget/{pause,resume,stop}` : plafond, consommé,
  statut auto (90 % / 100 %) et commandes de l'opérateur (rôle éditeur+, journal
  d'audit) — voir `factory/web/budgetstate.py` ; `POST /api/budget/reset` purge
  l'historique `llm_calls` (le consomme repart a zero, le plafond reste).
"""

from __future__ import annotations

import asyncio
import re
from typing import Annotated, Any, cast

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy import CursorResult, delete, func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from factory.db.orm import LlmCall
from factory.llm import config_store as llm_config
from factory.llm.catalog import probe_backend
from factory.orchestration.temporal import TEMPORAL_PROBE_TIMEOUT_S
from factory.web import audit, budgetstate
from factory.web.deps import AuthContext, get_auth, get_session, require_csrf, require_role
from factory.web.schemas import (
    BackendHealthOut,
    BudgetOut,
    HealthOut,
    Role,
    ServiceHealthOut,
)

router = APIRouter(prefix="/api", tags=["system"])

Viewer = Annotated[AuthContext, Depends(get_auth)]
EditorUser = Annotated[AuthContext, Depends(require_role(Role.EDITOR))]
DbSession = Annotated[AsyncSession, Depends(get_session)]


def _short_detail(exc: BaseException) -> str:
    """Message court sans secret : URL et mots de passe masqués."""
    message = " ".join(str(exc).split())
    message = re.sub(r"\w[\w+.-]*://\S+", "<url>", message)
    message = re.sub(r"(?i)password=\S+", "password=***", message)
    return f"{type(exc).__name__}: {message}"[:200] if message else type(exc).__name__


async def _temporal_health(temporal: object | None) -> ServiceHealthOut:
    """Sonde le serveur Temporal configuré (ou signale son absence)."""
    if temporal is None:
        return ServiceHealthOut(
            name="temporal",
            ok=False,
            status="not_configured",
            detail="non configuré (exécution locale)",
        )
    probe = getattr(temporal, "probe", None)
    if probe is None:
        return ServiceHealthOut(
            name="temporal",
            ok=False,
            status="down",
            detail="sonde de joignabilité indisponible",
        )
    try:
        result = await asyncio.wait_for(probe(), timeout=TEMPORAL_PROBE_TIMEOUT_S + 1.0)
        if not result.ok:
            return ServiceHealthOut(
                name="temporal",
                ok=False,
                status="down",
                detail=result.detail or "serveur injoignable",
            )
        latency = f" en {result.latency_ms} ms" if result.latency_ms is not None else ""
        return ServiceHealthOut(name="temporal", ok=True, status="ok", detail=f"joignable{latency}")
    except Exception as exc:  # noqa: BLE001 - la santé doit dire l'échec
        return ServiceHealthOut(name="temporal", ok=False, status="down", detail=_short_detail(exc))


async def _llm_health(session: AsyncSession) -> ServiceHealthOut:
    """Sonde en parallèle l'API de chaque backend configuré (jamais un modèle)."""
    backends = await llm_config.list_backends(session)
    version = await llm_config.current_config_version(session)
    if not backends:
        return ServiceHealthOut(
            name="llm",
            ok=False,
            status="not_configured",
            detail="aucun backend configuré",
        )
    probes = await asyncio.gather(*(probe_backend(backend) for backend in backends))
    entries = [
        BackendHealthOut(
            id=probe.backend_id,
            name=probe.name,
            ok=probe.ok,
            status_code=probe.status_code,
            latency_ms=probe.latency_ms,
            detail=probe.detail,
        )
        for probe in probes
    ]
    reachable = sum(1 for probe in probes if probe.ok)
    all_ok = reachable == len(probes)
    return ServiceHealthOut(
        name="llm",
        ok=all_ok,
        status="ok" if all_ok else "down",
        detail=f"{reachable}/{len(probes)} backends joignables · config v{version}",
        backends=entries,
    )


@router.get("/system/health", response_model=HealthOut)
async def system_health(request: Request, auth: Viewer, session: DbSession) -> HealthOut:
    del auth
    from factory.db.orm import utcnow

    manager = request.app.state.orchestrator
    services: list[ServiceHealthOut] = []

    try:
        await session.execute(text("SELECT 1"))
        services.append(ServiceHealthOut(name="db", ok=True, status="ok"))
    except Exception as exc:  # noqa: BLE001 — la santé doit dire l'erreur, pas la cacher
        services.append(
            ServiceHealthOut(name="db", ok=False, status="down", detail=_short_detail(exc))
        )

    services.append(await _temporal_health(manager.temporal))

    try:
        services.append(await _llm_health(session))
    except Exception as exc:  # noqa: BLE001
        services.append(
            ServiceHealthOut(name="llm", ok=False, status="down", detail=_short_detail(exc))
        )

    return HealthOut(
        status="ok" if all(service.status == "ok" for service in services) else "degraded",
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
