"""Webui : pilotage du pipeline — œuvres, jobs, pause/reprise/relance, SSE (D-W3)."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import StreamingResponse
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from factory.db.orm import Chapter, Entity, LlmCall, TermDecision
from factory.db.orm import Job as JobRow
from factory.db.orm import Work as WorkRow
from factory.orchestration.manager import (
    STAGES,
    InvalidJobState,
    JobError,
    JobManager,
    UnknownStage,
)
from factory.web import audit
from factory.web.deps import AuthContext, get_auth, get_session, require_csrf, require_role
from factory.web.schemas import (
    JobCreateRequest,
    JobOut,
    RerunRequest,
    Role,
    WorkDetailOut,
    WorkOut,
)

router = APIRouter(prefix="/api", tags=["pipeline"])

Viewer = Annotated[AuthContext, Depends(get_auth)]
EditorUser = Annotated[AuthContext, Depends(require_role(Role.EDITOR))]
DbSession = Annotated[AsyncSession, Depends(get_session)]


def _orchestrator(request: Request) -> JobManager:
    manager: JobManager = request.app.state.orchestrator
    return manager


def _http_error(exc: JobError) -> HTTPException:
    if isinstance(exc, UnknownStage):
        return HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))
    if isinstance(exc, InvalidJobState):
        return HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc))
    return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))


async def _work_state(session: AsyncSession, work: WorkRow) -> dict[str, Any]:
    chapters = (
        (
            await session.execute(
                select(Chapter.status, func.count(Chapter.id))
                .where(Chapter.work_id == work.id)
                .group_by(Chapter.status)
            )
        )
        .all()
    )
    # Coût par œuvre : les runs des étapes sont nommés `prepass-{id}` / `translate-{id}`.
    cost = (
        await session.execute(
            select(func.coalesce(func.sum(LlmCall.cost_usd), 0.0)).where(
                LlmCall.run_id.in_([f"prepass-{work.id}", f"translate-{work.id}"])
            )
        )
    ).scalar_one()
    bible_version = (
        await session.execute(
            select(func.max(TermDecision.version))
            .join(Entity, TermDecision.entity_id == Entity.id)
            .where(Entity.work_id == work.id)
        )
    ).scalar_one()
    return {
        "chapter_status": {str(s): int(n) for s, n in chapters},
        "cost_usd": float(cost or 0.0),
        "bible_version": int(bible_version) if bible_version else None,
    }


@router.get("/works", response_model=list[WorkOut])
async def list_works(auth: Viewer, session: DbSession) -> list[WorkOut]:
    del auth
    works = (
        (await session.execute(select(WorkRow).order_by(WorkRow.ingested_at.desc()))).scalars().all()
    )
    result: list[WorkOut] = []
    for work in works:
        state = await _work_state(session, work)
        active = (
            await session.execute(
                select(func.count(JobRow.id)).where(
                    JobRow.work_id == work.id,
                    JobRow.status.in_(("pending", "running", "paused")),
                )
            )
        ).scalar_one()
        result.append(
            WorkOut(
                id=work.id,
                title=work.title,
                source_language=work.source_language,
                target_language=work.target_language,
                chapter_count=sum(state["chapter_status"].values()),
                chapter_status=state["chapter_status"],
                cost_usd=state["cost_usd"],
                bible_version=state["bible_version"],
                active_jobs=int(active),
            )
        )
    return result


@router.get("/works/{work_id}", response_model=WorkDetailOut)
async def get_work(
    work_id: str, request: Request, auth: Viewer, session: DbSession
) -> WorkDetailOut:
    del auth
    work = await session.get(WorkRow, work_id)
    if work is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="œuvre introuvable")
    state = await _work_state(session, work)
    manager = _orchestrator(request)
    jobs = [JobOut.model_validate(j) for j in await manager.list_jobs(work_id)]
    latest = {j.stage: j for j in jobs}
    stages = {stage: (latest[stage].status if stage in latest else "none") for stage in STAGES}
    return WorkDetailOut(
        id=work.id,
        title=work.title,
        source_language=work.source_language,
        target_language=work.target_language,
        chapter_count=sum(state["chapter_status"].values()),
        chapter_status=state["chapter_status"],
        cost_usd=state["cost_usd"],
        bible_version=state["bible_version"],
        active_jobs=sum(1 for j in jobs if j.status in ("pending", "running", "paused")),
        jobs=jobs,
        stages=stages,
    )


@router.get("/works/{work_id}/jobs", response_model=list[JobOut])
async def list_jobs(work_id: str, request: Request, auth: Viewer) -> list[JobOut]:
    del auth
    manager = _orchestrator(request)
    return [JobOut.model_validate(j) for j in await manager.list_jobs(work_id)]


@router.post(
    "/works/{work_id}/jobs",
    response_model=JobOut,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_csrf)],
)
async def create_job(
    work_id: str,
    payload: JobCreateRequest,
    request: Request,
    auth: EditorUser,
    session: DbSession,
) -> JobOut:
    work = await session.get(WorkRow, work_id)
    if work is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="œuvre introuvable")
    manager = _orchestrator(request)
    try:
        job = await manager.start(
            work_id,
            payload.stage,
            params=payload.params,
            triggered_by=auth.user.username,
        )
    except JobError as exc:
        raise _http_error(exc) from exc
    audit.record(
        session,
        action="job.start",
        user_id=auth.user.id,
        entity_type="job",
        entity_id=str(job.id),
        detail={"stage": job.stage, "work_id": work_id},
    )
    return JobOut.model_validate(job)


async def _job_action(
    request: Request,
    session: AsyncSession,
    auth: AuthContext,
    job_id: int,
    action: str,
    *,
    force: bool = False,
) -> JobOut:
    manager = _orchestrator(request)
    try:
        if action == "pause":
            job = await manager.pause(job_id)
        elif action == "resume":
            job = await manager.resume(job_id)
        elif action == "stop":
            job = await manager.stop(job_id)
        else:
            job = await manager.rerun(job_id, force=force, triggered_by=auth.user.username)
    except JobError as exc:
        raise _http_error(exc) from exc
    audit.record(
        session,
        action=f"job.{action}",
        user_id=auth.user.id,
        entity_type="job",
        entity_id=str(job_id),
    )
    return JobOut.model_validate(job)


@router.post("/jobs/{job_id}/pause", dependencies=[Depends(require_csrf)])
async def pause_job(job_id: int, request: Request, auth: EditorUser, session: DbSession) -> JobOut:
    return await _job_action(request, session, auth, job_id, "pause")


@router.post("/jobs/{job_id}/resume", dependencies=[Depends(require_csrf)])
async def resume_job(job_id: int, request: Request, auth: EditorUser, session: DbSession) -> JobOut:
    return await _job_action(request, session, auth, job_id, "resume")


@router.post("/jobs/{job_id}/stop", dependencies=[Depends(require_csrf)])
async def stop_job(job_id: int, request: Request, auth: EditorUser, session: DbSession) -> JobOut:
    return await _job_action(request, session, auth, job_id, "stop")


@router.post("/jobs/{job_id}/rerun", dependencies=[Depends(require_csrf)])
async def rerun_job(
    job_id: int,
    payload: RerunRequest,
    request: Request,
    auth: EditorUser,
    session: DbSession,
) -> JobOut:
    return await _job_action(request, session, auth, job_id, "rerun", force=payload.force)


@router.get("/works/{work_id}/events")
async def work_events(work_id: str, request: Request, auth: Viewer) -> StreamingResponse:
    """SSE : progression des jobs de l'œuvre (D-W1, flux serveur → client)."""
    del auth
    manager = _orchestrator(request)
    queue = manager.bus.subscribe(work_id)

    async def generate() -> AsyncIterator[str]:
        # Pas de `request.is_disconnected()` : inutilisable derrière ASGITransport,
        # et Starlette annule déjà le générateur à la déconnexion du client.
        try:
            yield "retry: 3000\n\n"
            while True:
                try:
                    event = await asyncio.wait_for(queue.get(), timeout=15.0)
                except TimeoutError:
                    yield ": keepalive\n\n"
                    continue
                yield f"data: {json.dumps(event, ensure_ascii=False)}\n\n"
        finally:
            manager.bus.unsubscribe(work_id, queue)

    return StreamingResponse(
        generate(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
    )
