"""Webui : relecture des traductions, audit de cohérence, export (W4, écrans §4 5–7)."""

from __future__ import annotations

import base64
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import FileResponse
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from factory.audit import arc_audit, invalidation
from factory.db import persist
from factory.db.orm import Chapter, LlmCall, QaResult, Segment, Translation
from factory.llm.artifacts import artifact_id
from factory.llm.roles import load_models
from factory.orchestration.manager import JobManager
from factory.translation import pipeline as translation_pipeline
from factory.web import audit as audit_log
from factory.web.deps import AuthContext, get_auth, get_session, require_csrf, require_role
from factory.web.routers.bible import bible_inputs
from factory.web.schemas import (
    AuditFindingOut,
    ChapterOut,
    ChapterRetranslateRequest,
    ExportRequest,
    InvalidateOut,
    JobOut,
    LlmCallsOut,
    LlmRoleCostOut,
    QaOut,
    Role,
    SegmentEditRequest,
    SegmentOut,
    TranslationOut,
)

router = APIRouter(prefix="/api", tags=["review"])

Viewer = Annotated[AuthContext, Depends(get_auth)]
EditorUser = Annotated[AuthContext, Depends(require_role(Role.EDITOR))]
DbSession = Annotated[AsyncSession, Depends(get_session)]

FINAL_STATUSES = ("accepted", "flagged")


def _manager(request: Request) -> JobManager:
    manager: JobManager = request.app.state.orchestrator
    return manager


def _translation_out(row: Translation) -> TranslationOut:
    return TranslationOut.model_validate(row)


@router.get("/works/{work_id}/chapters", response_model=list[ChapterOut])
async def list_chapters(
    work_id: str, auth: Viewer, session: DbSession
) -> list[ChapterOut]:
    del auth
    rows = (
        (
            await session.execute(
                select(Chapter).where(Chapter.work_id == work_id).order_by(Chapter.index)
            )
        )
        .scalars()
        .all()
    )
    return [ChapterOut.model_validate(c) for c in rows]


@router.get("/works/{work_id}/chapters/{chapter_index}/segments", response_model=list[SegmentOut])
async def list_segments(
    work_id: str,
    chapter_index: int,
    auth: Viewer,
    session: DbSession,
) -> list[SegmentOut]:
    """Vue bilingue : source + dernière traduction + historique + résultats QA."""
    del auth
    chapter_id = f"{work_id}.c{chapter_index:04d}"
    segments = (
        (
            await session.execute(
                select(Segment)
                .where(Segment.chapter_id == chapter_id)
                .order_by(Segment.index)
            )
        )
        .scalars()
        .all()
    )
    result: list[SegmentOut] = []
    for seg in segments:
        rows = (
            (
                await session.execute(
                    select(Translation)
                    .where(Translation.segment_id == seg.id)
                    .order_by(Translation.attempt.desc(), Translation.id.desc())
                )
            )
            .scalars()
            .all()
        )
        finals = [r for r in rows if r.status in FINAL_STATUSES]
        current = finals[0] if finals else (rows[0] if rows else None)
        qa_rows: list[QaOut] = []
        if current is not None:
            qa = (
                (
                    await session.execute(
                        select(QaResult).where(QaResult.translation_id == current.id)
                    )
                )
                .scalars()
                .all()
            )
            qa_rows = [QaOut.model_validate(q) for q in qa]
        result.append(
            SegmentOut(
                id=seg.id,
                index=seg.index,
                type=seg.type,
                source_text=seg.source_text,
                char_count=seg.char_count,
                translation=_translation_out(current) if current is not None else None,
                history=[_translation_out(r) for r in rows],
                qa=qa_rows,
            )
        )
    return result


async def _segment_or_404(session: AsyncSession, segment_id: str) -> tuple[Segment, Chapter]:
    seg = await session.get(Segment, segment_id)
    if seg is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="segment introuvable")
    chapter = await session.get(Chapter, seg.chapter_id)
    if chapter is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="segment introuvable")
    return seg, chapter


@router.patch(
    "/segments/{segment_id}",
    response_model=SegmentOut,
    dependencies=[Depends(require_csrf)],
)
async def edit_segment(
    segment_id: str,
    payload: SegmentEditRequest,
    auth: EditorUser,
    session: DbSession,
) -> SegmentOut:
    """Édition humaine (`attempt = max + 1`, `model="human"`) ou marquage accepté/flaggué."""
    _seg, _chapter = await _segment_or_404(session, segment_id)
    rows = (
        (
            await session.execute(
                select(Translation)
                .where(Translation.segment_id == segment_id)
                .order_by(Translation.attempt.desc(), Translation.id.desc())
            )
        )
        .scalars()
        .all()
    )
    if payload.texte is not None:
        previous = rows[0] if rows else None
        attempt = (rows[0].attempt if rows else 0) + 1
        await session.execute(
            update(Translation)
            .where(Translation.segment_id == segment_id, Translation.status.in_(FINAL_STATUSES))
            .values(status="superseded")
        )
        session.add(
            Translation(
                segment_id=segment_id,
                attempt=attempt,
                texte=payload.texte,
                context_hash=previous.context_hash if previous is not None else "",
                idempotency_key=f"human:{segment_id}:{attempt}",
                model="human",
                prompt_version=previous.prompt_version if previous is not None else None,
                bible_version=previous.bible_version if previous is not None else None,
                status=payload.status or "accepted",
            )
        )
        await session.flush()
        audit_log.record(
            session,
            action="segment.edit",
            user_id=auth.user.id,
            entity_type="segment",
            entity_id=segment_id,
            detail={"attempt": attempt, "reason": payload.reason},
        )
    elif payload.status is not None:
        target = next((r for r in rows if r.status in FINAL_STATUSES), None)
        if target is None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="aucune traduction finale à marquer",
            )
        target.status = payload.status
        audit_log.record(
            session,
            action="segment.mark",
            user_id=auth.user.id,
            entity_type="segment",
            entity_id=segment_id,
            detail={"status": payload.status, "reason": payload.reason},
        )
    else:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="ni `texte` ni `status` fourni",
        )
    await session.flush()
    await session.commit()
    return await segment_view(session, segment_id)


async def segment_view(session: AsyncSession, segment_id: str) -> SegmentOut:
    seg = await session.get(Segment, segment_id)
    assert seg is not None
    rows = (
        (
            await session.execute(
                select(Translation)
                .where(Translation.segment_id == segment_id)
                .order_by(Translation.attempt.desc(), Translation.id.desc())
            )
        )
        .scalars()
        .all()
    )
    finals = [r for r in rows if r.status in FINAL_STATUSES]
    current = finals[0] if finals else (rows[0] if rows else None)
    qa_rows: list[QaOut] = []
    if current is not None:
        qa = (
            await session.execute(select(QaResult).where(QaResult.translation_id == current.id))
        ).scalars().all()
        qa_rows = [QaOut.model_validate(q) for q in qa]
    return SegmentOut(
        id=seg.id,
        index=seg.index,
        type=seg.type,
        source_text=seg.source_text,
        char_count=seg.char_count,
        translation=_translation_out(current) if current is not None else None,
        history=[_translation_out(r) for r in rows],
        qa=qa_rows,
    )


@router.post(
    "/segments/{segment_id}/retranslate",
    response_model=SegmentOut,
    dependencies=[Depends(require_csrf)],
)
async def retranslate_segment(
    segment_id: str,
    request: Request,
    auth: EditorUser,
    session: DbSession,
) -> SegmentOut:
    """Re-traduction ciblée d'un segment : nouvelle tentative (LLM, tracée)."""
    seg, chapter = await _segment_or_404(session, segment_id)
    manager = _manager(request)
    work = await persist.load_work(session, chapter.work_id)
    if work is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="œuvre introuvable")
    settings = manager.settings
    models = load_models(settings.models_file)
    gateway = manager.gateway(f"retranslate-{chapter.work_id}")
    summary = await translation_pipeline.retranslate_segments(
        session, request.app.state.session_factory, work, gateway, settings, models, [seg.id]
    )
    if summary["missing"]:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail="segment hors IR (re-traduction impossible)"
        )
    audit_log.record(
        session,
        action="segment.retranslate",
        user_id=auth.user.id,
        entity_type="segment",
        entity_id=segment_id,
    )
    await session.commit()
    return await segment_view(session, segment_id)


@router.post(
    "/works/{work_id}/chapters/{chapter_index}/retranslate",
    response_model=None,
    dependencies=[Depends(require_csrf)],
)
async def retranslate_chapter(
    work_id: str,
    chapter_index: int,
    payload: ChapterRetranslateRequest,
    request: Request,
    auth: EditorUser,
    session: DbSession,
) -> list[SegmentOut] | JobOut:
    """Re-traduction d'un chapitre : `force` = nouvelles tentatives, sinon seulement le `stale`."""
    manager = _manager(request)
    work = await persist.load_work(session, work_id)
    if work is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="œuvre introuvable")
    chapter = next((c for c in work.chapters if c.index == chapter_index), None)
    if chapter is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="chapitre introuvable")

    if payload.force:
        settings = manager.settings
        models = load_models(settings.models_file)
        gateway = manager.gateway(f"retranslate-{work_id}")
        segment_ids = [s.id for s in chapter.segments]
        await translation_pipeline.retranslate_segments(
            session, request.app.state.session_factory, work, gateway, settings, models, segment_ids
        )
        audit_log.record(
            session,
            action="chapter.retranslate",
            user_id=auth.user.id,
            entity_type="chapter",
            entity_id=f"{work_id}.c{chapter_index:04d}",
            detail={"force": True},
        )
        await session.commit()
        return await list_segments(work_id, chapter_index, auth, session)
    job = await manager.start(
        work_id,
        "translate",
        params={"only_chapters": [chapter_index]},
        triggered_by=auth.user.username,
    )
    audit_log.record(
        session,
        action="chapter.retranslate",
        user_id=auth.user.id,
        entity_type="chapter",
        entity_id=f"{work_id}.c{chapter_index:04d}",
        detail={"force": False, "job_id": job.id},
    )
    return JobOut.model_validate(job)


@router.get("/works/{work_id}/audit", response_model=list[AuditFindingOut])
async def get_audit_findings(
    work_id: str, request: Request, auth: Viewer, session: DbSession
) -> list[AuditFindingOut]:
    del auth
    bible, index, _, _ = await bible_inputs(session, work_id, _manager(request).settings)
    result = await arc_audit.audit_work(session, work_id, bible, index)
    return [
        AuditFindingOut(
            kind=f.kind, entity_id=f.entity_id, segment_id=f.segment_id, details=f.details
        )
        for f in result.findings
    ]


@router.post(
    "/works/{work_id}/invalidate",
    response_model=InvalidateOut,
    dependencies=[Depends(require_csrf)],
)
async def invalidate_work(
    work_id: str,
    request: Request,
    auth: EditorUser,
    session: DbSession,
) -> InvalidateOut:
    """Marque `stale` les traductions dont le `context_hash` a changé (invariant 6)."""
    bible, index, translator_cfg, prompt_version = await bible_inputs(
        session, work_id, _manager(request).settings
    )
    stale = await invalidation.invalidate_stale(
        session, work_id, bible, index, translator_cfg, prompt_version
    )
    count = 0
    if stale:
        count = (
            await session.execute(
                select(func.count(Translation.id))
                .where(Translation.status == "stale")
                .where(
                    Translation.segment_id.in_(
                        select(Segment.id)
                        .join(Chapter, Segment.chapter_id == Chapter.id)
                        .where(Chapter.work_id == work_id)
                    )
                )
            )
        ).scalar_one()
    audit_log.record(
        session,
        action="work.invalidate",
        user_id=auth.user.id,
        entity_type="work",
        entity_id=work_id,
        detail={"stale_chapters": stale},
    )
    await session.commit()
    return InvalidateOut(stale_chapters=stale, segment_count=int(count))


@router.post(
    "/works/{work_id}/export",
    response_model=JobOut,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_csrf)],
)
async def export_work(
    work_id: str,
    payload: ExportRequest,
    request: Request,
    auth: EditorUser,
    session: DbSession,
) -> JobOut:
    manager = _manager(request)
    job = await manager.start(
        work_id,
        "export",
        params={"glossary": payload.glossary, "output_dir": payload.output_dir},
        triggered_by=auth.user.username,
    )
    audit_log.record(
        session,
        action="work.export",
        user_id=auth.user.id,
        entity_type="job",
        entity_id=str(job.id),
        detail={"work_id": work_id},
    )
    return JobOut.model_validate(job)


def encode_artifact_id(path: str | Path, artifacts_dir: str | Path) -> str:
    """Identifiant d'artefact : chemin relatif au dépôt d'artefacts, encodé (pas de lecture arbitraire)."""
    return artifact_id(path, artifacts_dir)


@router.get("/artifacts/{artifact_id}")
async def download_artifact(
    artifact_id: str,
    request: Request,
    auth: Viewer,
) -> FileResponse:
    del auth
    settings = _manager(request).settings
    artifacts_dir = Path(settings.artifacts_dir).resolve()
    try:
        rel = Path(base64.urlsafe_b64decode(artifact_id.encode("ascii")).decode("utf-8"))
        target = (artifacts_dir / rel).resolve()
        target.relative_to(artifacts_dir)
    except Exception as exc:  # noqa: BLE001 — identifiant invalide ou chemin hors dépôt
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="artefact introuvable"
        ) from exc
    if not target.is_file():
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="artefact introuvable")
    return FileResponse(target)


@router.get("/llm-calls", response_model=LlmCallsOut)
async def llm_call_costs(auth: Viewer, session: DbSession) -> LlmCallsOut:
    del auth
    rows = (
        await session.execute(
            select(
                LlmCall.role,
                func.count(LlmCall.id),
                func.coalesce(func.sum(LlmCall.input_tokens), 0),
                func.coalesce(func.sum(LlmCall.output_tokens), 0),
                func.coalesce(func.sum(LlmCall.cost_usd), 0.0),
            ).group_by(LlmCall.role)
        )
    ).all()
    by_role = [
        LlmRoleCostOut(
            role=str(role),
            calls=int(calls),
            input_tokens=int(inp),
            output_tokens=int(out),
            cost_usd=float(cost),
        )
        for role, calls, inp, out, cost in rows
    ]
    return LlmCallsOut(
        total_calls=sum(r.calls for r in by_role),
        total_cost_usd=sum(r.cost_usd for r in by_role),
        by_role=by_role,
    )
