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

import json
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from factory.db.orm import Job, LlmCall, Work
from factory.llm import inflight
from factory.orchestration.manager import ACTIVE_STATUSES
from factory.web.deps import AuthContext, get_session, require_role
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

#: Borne de payload renvoyee par le detail (1 MiB) : au-dela, texte tronque.
MAX_PAYLOAD_BYTES = 1024 * 1024


def _serialize(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str)


def _cap_payload(value: Any) -> tuple[Any, bool]:
    """Borne la taille d'un payload ; `(valeur, tronque)`.

    Les payloads sont du JSON ou du texte. Au-dela de `MAX_PAYLOAD_BYTES`, la
    valeur est remplacee par un prefixe texte : l'API dit explicitement qu'elle
    est tronquee plutot que de renvoyer un document coupable de saturer le
    navigateur.
    """
    if value is None:
        return None, False
    text = value if isinstance(value, str) else _serialize(value)
    raw = text.encode("utf-8")
    if len(raw) <= MAX_PAYLOAD_BYTES:
        return value, False
    return raw[:MAX_PAYLOAD_BYTES].decode("utf-8", errors="ignore"), True


def _thinking_flag(value: Any) -> bool | None:
    """Raisonnement actif/inactif depuis le dictionnaire de debug persiste."""
    if value is None:
        return None
    if isinstance(value, bool):
        return value
    if isinstance(value, dict):
        raw = value.get("thinking")
        if raw is False:
            return False
        if isinstance(raw, dict):
            return raw.get("type") != "disabled"
        if value.get("reasoning_effort") is not None:
            return True
    return None


def _reasoning_note(value: Any) -> str | None:
    """Mention compacte des leviers de raisonnement effectivement envoyes."""
    if not isinstance(value, dict) or not value:
        return None
    return _serialize(value)


def _row_detail(row: LlmCall) -> dict[str, Any]:
    """Detail d'une ligne persistee `llm_calls`.

    Le corps persiste est re-assaini ici : une ligne anterieure (ou ecrite par
    un autre processus) ne doit jamais faire fuiter d'en-tete d'authentification
    ni de cle, meme si le filtre n'existait pas au moment de l'ecriture.
    """
    request_payload, request_truncated = _cap_payload(
        inflight.sanitize_payload(row.request_payload)
    )
    response_payload, response_truncated = _cap_payload(row.response_payload)
    available = row.request_payload is not None or row.response_payload is not None
    return {
        "id": str(row.id),
        "role": row.role,
        "model": row.model,
        "model_label": None,
        "run_id": row.run_id,
        "backend_id": row.backend_id,
        "thinking": _thinking_flag(row.thinking),
        "status": row.status,
        "started_at": row.created_at,
        "elapsed_ms": row.latency_ms,
        "cost_usd": row.cost_usd,
        "request_payload": request_payload,
        "request_bytes": row.request_bytes,
        "response_payload": response_payload,
        "response_bytes": row.response_bytes,
        "cached": None,
        "reasoning_note": _reasoning_note(row.thinking),
        "available": available,
        "reason": None if available else "debug payloads disabled (llm_debug_payloads off)",
        "truncated": request_truncated or response_truncated,
    }


def _entry_detail(entry: dict[str, Any], row: LlmCall | None) -> dict[str, Any]:
    """Detail d'une entree du registre, enrichi de la ligne persistee si connue."""
    request_source = (
        entry.get("request_payload")
        if entry.get("request_payload") is not None
        else (row.request_payload if row is not None else None)
    )
    response_source = row.response_payload if row is not None else None
    request_payload, request_truncated = _cap_payload(
        inflight.sanitize_payload(request_source)
    )
    response_payload, response_truncated = _cap_payload(response_source)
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
        thinking = _thinking_flag(row.thinking)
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
        "reasoning_note": _reasoning_note(row.thinking) if row is not None else None,
        "available": available,
        "reason": reason,
        "truncated": request_truncated or response_truncated,
    }


@router.get("/live", response_model=LiveOut)
async def get_live(auth: Viewer, session: DbSession) -> LiveOut:
    del auth

    calls = inflight.snapshot()
    llm = LiveLlmOut(
        count=len(calls),
        calls=[LiveLlmCallOut(**call) for call in calls[:LIVE_LIMIT]],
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
