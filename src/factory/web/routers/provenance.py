"""Webui : provenance consultable (W6.3, rapport de parité §4.5, invariant 9).

Tout est déjà journalisé (`runs`, `llm_calls`, payloads content-addressés) ;
cette API rend la consultation possible depuis l'UI :
- `GET /api/llm-calls/detail` — journal paginé et filtrable des appels LLM ;
- `GET /api/llm-calls/{id}/payload` — brouillon intermédiaire (artefact décodé) ;
- `GET /api/llm-calls/{id}/debug` - payloads de debug persistes (bornes, assainis) ;
- `GET /api/works/{id}/runs` — manifestes de run (modèles, prompts, bible, conf,
  commit Git).
"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import defer

from factory.db.orm import LlmCall, Run
from factory.llm.artifacts import ArtifactStore
from factory.web.deps import AuthContext, get_auth, get_session
from factory.web.payload_view import (
    has_debug_payload_expression,
    provenance_debug_view,
)

router = APIRouter(prefix="/api", tags=["provenance"])

Viewer = Annotated[AuthContext, Depends(get_auth)]
DbSession = Annotated[AsyncSession, Depends(get_session)]

RUN_PREFIXES = ("prepass-", "translate-", "bench-", "retranslate-", "synonyms-")
MAX_PAGE = 200


@router.get("/llm-calls/detail")
async def llm_calls_detail(
    auth: Viewer,
    session: DbSession,
    role: str | None = None,
    run_id: str | None = None,
    status_filter: Annotated[str | None, Query(alias="status")] = None,
    limit: Annotated[int, Query(ge=1, le=MAX_PAGE)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> dict[str, Any]:
    """Journal paginé des appels LLM (rôle, modèle, tokens, coût, versions, clés)."""
    del auth
    stmt = select(LlmCall)
    count_stmt = select(func.count(LlmCall.id))
    if role:
        stmt = stmt.where(LlmCall.role == role)
        count_stmt = count_stmt.where(LlmCall.role == role)
    if run_id:
        stmt = stmt.where(LlmCall.run_id == run_id)
        count_stmt = count_stmt.where(LlmCall.run_id == run_id)
    if status_filter:
        stmt = stmt.where(LlmCall.status == status_filter)
        count_stmt = count_stmt.where(LlmCall.status == status_filter)
    total = int((await session.execute(count_stmt)).scalar_one())
    # Presence is computed in SQL, so the list never loads full bodies.
    has_debug = has_debug_payload_expression()
    rows = (
        await session.execute(
            stmt.add_columns(has_debug.label("has_debug_payload"))
            # Les corps de debug ne sont pas lus par la liste ; seule leur
            # presence est calculee en SQL.
            .options(defer(LlmCall.request_payload), defer(LlmCall.response_payload))
            .order_by(LlmCall.id.desc())
            .limit(limit)
            .offset(offset)
        )
    ).all()
    return {
        "items": [
            {
                "id": r.id,
                "run_id": r.run_id,
                "role": r.role,
                "model": r.model,
                "prompt_version": r.prompt_version,
                "bible_version": r.bible_version,
                "input_tokens": r.input_tokens,
                "output_tokens": r.output_tokens,
                "cached_tokens": r.cached_tokens,
                "reasoning_tokens": r.reasoning_tokens,
                "latency_ms": r.latency_ms,
                "cost_usd": r.cost_usd,
                "idempotency_key": r.idempotency_key,
                "status": r.status,
                "payload_ref": r.payload_ref,
                "has_debug_payload": bool(has_debug_payload),
                "created_at": r.created_at,
            }
            for r, has_debug_payload in rows
        ],
        "total": total,
        "limit": limit,
        "offset": offset,
    }


@router.get("/llm-calls/{call_id}/payload")
async def llm_call_payload(
    call_id: int, request: Request, auth: Viewer, session: DbSession
) -> dict[str, Any]:
    """Brouillon intermédiaire d'un appel : artefact content-addressé décodé."""
    del auth
    row = await session.get(LlmCall, call_id)
    if row is None or not row.payload_ref:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="brouillon introuvable"
        )
    settings = request.app.state.orchestrator.settings
    store = ArtifactStore(settings.artifacts_dir)
    try:
        return store.load(row.payload_ref)
    except FileNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="artefact absent du dépôt"
        ) from exc


@router.get("/llm-calls/{call_id}/debug")
async def llm_call_debug(call_id: int, auth: Viewer, session: DbSession) -> dict[str, Any]:
    """Persisted debug payloads of a call: bounded, sanitized, consultable.

    Unlike `/payload` (content-addressed artifact), this endpoint reads the
    `llm_calls` columns written only when `llm_debug_payloads` was enabled. A
    call without a capture answers `available=false` with a reason.
    """
    del auth
    row = await session.get(LlmCall, call_id)
    if row is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="appel introuvable"
        )
    return provenance_debug_view(row)


@router.get("/works/{work_id}/runs")
async def work_runs(work_id: str, auth: Viewer, session: DbSession) -> list[dict[str, Any]]:
    """Manifestes de run de l'œuvre (append-only, invariant 9)."""
    del auth
    patterns = [f"{prefix}{work_id}%" for prefix in RUN_PREFIXES]
    rows = (
        (
            await session.execute(
                select(Run).where(or_(*[Run.id.like(p) for p in patterns])).order_by(Run.id)
            )
        )
        .scalars()
        .all()
    )
    return [
        {
            "id": r.id,
            "started_at": r.started_at,
            "finished_at": r.finished_at,
            "models": r.models,
            "prompts_version": r.prompts_version,
            "bible_version": r.bible_version,
            "config": r.config,
            "git_commit": r.git_commit,
            "status": r.status,
        }
        for r in rows
    ]
