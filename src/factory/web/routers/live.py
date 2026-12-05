"""Webui : compteurs temps reel du bandeau (`GET /api/live`) et detail LLM.

Lecture seule, reservee aux comptes `reader`+. Trois sources :

- **Requetes LLM en vol** : registre process-local `factory.llm.inflight`. Le
  processus web ne voit que les appels qu'il emet lui-meme ; les appels d'un
  worker Temporal (autre processus) ne sont pas visibles - aucune agregation
  inter-processus n'est inventee ici.
- **Jobs actifs** : table `jobs`, statuts actifs du gestionnaire
  (`ACTIVE_STATUSES`), jointure sur `works` pour le titre. Liste plafonnee a 50,
  les plus recents d'abord ; `count` reste le total.
- **Detail d'un appel** (`GET /api/live/llm/{call_id}`) : registre d'abord (en
  vol ou cache borne des appels recemment termines), puis table `llm_calls` pour
  un identifiant persiste. Le corps n'est present que si le debug opt-in etait
  actif ; sinon la reponse est un 200 avec `available=false` et une raison.

Aucun secret, aucun en-tete : uniquement les metadonnees de suivi et, en debug
opt-in, le corps JSON assaini qui a ete emis.
"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from factory.db.orm import Job, LlmCall, Work
from factory.llm import inflight
from factory.orchestration.manager import ACTIVE_STATUSES
from factory.web.deps import AuthContext, get_session, require_role
from factory.web.payload_view import (
    cap_payload,
    reasoning_note,
    row_payload_view,
    thinking_flag,
)
from factory.web.schemas import (
    LiveJobOut,
    LiveJobsOut,
    LiveLlmCallDetailOut,
    LiveLlmCallOut,
    LiveLlmOut,
    LiveOut,
    Role,
)

router = APIRouter(prefix="/api", tags=["live"])

Viewer = Annotated[AuthContext, Depends(require_role(Role.READER))]
DbSession = Annotated[AsyncSession, Depends(get_session)]

#: Borne des listes de detail : les compteurs restent les totaux.
LIVE_LIMIT = 50


def _row_detail(row: LlmCall) -> dict[str, Any]:
    """Detail d'une ligne persistee `llm_calls`.

    Le corps persiste est re-assaini ici : une ligne anterieure (ou ecrite par
    un autre processus) ne doit jamais faire fuiter d'en-tete d'authentification
    ni de cle, meme si le filtre n'existait pas au moment de l'ecriture.
    """
    payload_view = row_payload_view(row)
    available = payload_view["available"]
    return {
        "id": str(row.id),
        "role": row.role,
        "model": row.model,
        "model_label": None,
        "run_id": row.run_id,
        "backend_id": row.backend_id,
        "thinking": thinking_flag(row.thinking),
        "status": row.status,
        "started_at": row.created_at,
        "elapsed_ms": row.latency_ms,
        "cost_usd": row.cost_usd,
        "request_payload": payload_view["request_payload"],
        "request_bytes": row.request_bytes,
        "response_payload": payload_view["response_payload"],
        "response_bytes": row.response_bytes,
        "cached": None,
        "reasoning_note": reasoning_note(row.thinking),
        "available": available,
        "reason": None if available else "debug payloads disabled (llm_debug_payloads off)",
        "truncated": payload_view["truncated"],
    }


def _entry_detail(entry: dict[str, Any], row: LlmCall | None) -> dict[str, Any]:
    """Detail d'une entree du registre, enrichi de la ligne persistee si connue."""
    request_source = (
        entry.get("request_payload")
        if entry.get("request_payload") is not None
        else (row.request_payload if row is not None else None)
    )
    response_source = row.response_payload if row is not None else None
    request_payload, request_truncated = cap_payload(
        inflight.sanitize_payload(request_source)
    )
    response_payload, response_truncated = cap_payload(response_source)
    available = request_source is not None or response_source is not None
    reason: str | None
    if available:
        reason = None
    elif not entry.get("debug_payloads"):
        reason = "debug payloads disabled (llm_debug_payloads off)"
    elif entry.get("status") in inflight.INFLIGHT_PHASES:
        # `queued`/`rate_limited`/`running` : l'appel est encore en vol, le corps
        # n'est simplement pas encore attache (ou jamais, si la capture est off).
        reason = "request not captured yet"
    else:
        reason = "no payload recorded"
    thinking = entry.get("thinking")
    if thinking is None and row is not None:
        thinking = thinking_flag(row.thinking)
    return {
        "id": entry["id"],
        "role": entry["role"],
        "model": entry["model"],
        "model_label": None,
        "run_id": entry.get("run_id"),
        "backend_id": entry.get("backend_id"),
        "thinking": thinking,
        "status": row.status if row is not None else entry.get("status", "queued"),
        "started_at": entry.get("started_at"),
        "elapsed_ms": entry.get("elapsed_ms"),
        "cost_usd": row.cost_usd if row is not None else None,
        "request_payload": request_payload,
        "request_bytes": (
            entry.get("request_bytes")
            if entry.get("request_bytes") is not None
            else (row.request_bytes if row is not None else None)
        ),
        "response_payload": response_payload,
        "response_bytes": row.response_bytes if row is not None else None,
        "cached": None,
        "reasoning_note": reasoning_note(row.thinking) if row is not None else None,
        "available": available,
        "reason": reason,
        "truncated": request_truncated or response_truncated,
    }


@router.get("/live", response_model=LiveOut)
async def get_live(auth: Viewer, session: DbSession) -> LiveOut:
    del auth

    calls = inflight.snapshot()
    completed = inflight.completed_snapshot()
    llm = LiveLlmOut(
        count=len(calls),
        calls=[LiveLlmCallOut(**call) for call in calls[:LIVE_LIMIT]],
        completed=[LiveLlmCallOut(**call) for call in completed[:LIVE_LIMIT]],
    )

    total_jobs = (
        await session.execute(
            select(func.count(Job.id)).where(Job.status.in_(ACTIVE_STATUSES))
        )
    ).scalar_one()
    rows = (
        (
            await session.execute(
                select(Job, Work.title)
                .join(Work, Work.id == Job.work_id)
                .where(Job.status.in_(ACTIVE_STATUSES))
                .order_by(Job.id.desc())
                .limit(LIVE_LIMIT)
            )
        )
        .all()
    )
    # Commit explicite meme en lecture : evite un rollback implicite qui
    # destructurerait les ecritures d'une autre session (SQLite StaticPool).
    await session.commit()

    jobs = LiveJobsOut(
        count=total_jobs,
        jobs=[
            LiveJobOut(
                id=job.id,
                work_id=job.work_id,
                work_title=title,
                stage=job.stage,
                status=job.status,
                started_at=job.started_at,
                progress=job.progress,
            )
            for job, title in rows
        ],
    )

    return LiveOut(llm=llm, jobs=jobs)


@router.get("/live/llm/{call_id}", response_model=LiveLlmCallDetailOut)
async def get_live_llm_call(
    call_id: str, request: Request, auth: Viewer, session: DbSession
) -> LiveLlmCallDetailOut:
    """Vue de debug en lecture seule : requete emise, reponse, metadonnees.

    Le registre process-local est consulte en premier (appel en vol ou termine
    depuis moins de 60 s) ; sinon la table `llm_calls` sert de repli pour un
    identifiant persiste. Aucun secret ni en-tete n'est expose.
    """
    del auth, request

    entry = inflight.get(call_id)
    row: LlmCall | None = None
    if entry is not None and entry.get("llm_call_id") is not None:
        row = await session.get(LlmCall, int(entry["llm_call_id"]))
    elif entry is None:
        try:
            row = await session.get(LlmCall, int(call_id))
        except (TypeError, ValueError):
            row = None

    await session.commit()

    if entry is not None:
        return LiveLlmCallDetailOut(**_entry_detail(entry, row))
    if row is not None:
        return LiveLlmCallDetailOut(**_row_detail(row))
    raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="appel introuvable")
