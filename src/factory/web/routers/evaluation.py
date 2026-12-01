"""Webui : évaluation (W6.3, rapport de parité §4.2) — banc d'essai et calibration.

- `bench` : job `bench` (params `sample_size`, `is_witness`, `probe_size`) —
  échantillon stratifié + sondes de contamination + extrapolation, résultat
  persisté dans `jobs.result` (`BenchResult.as_dict`) ;
- `calibrate` : upload d'un jeu annoté JSONL → accord juge/humain + seuil
  suggéré (`evaluation/calibration.py`), hors LLM (règle opérationnelle rejouée).
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from factory.db.orm import Job as JobRow
from factory.db.orm import Work as WorkRow
from factory.evaluation import calibration as calibration_mod
from factory.llm.config_store import effective_settings
from factory.orchestration.manager import InvalidJobState, JobError, UnknownStage
from factory.web import audit
from factory.web.deps import AuthContext, get_auth, get_session, require_csrf, require_role
from factory.web.schemas import (
    AgreementOut,
    BenchRequest,
    BenchResultOut,
    CalibrationOut,
    CalibrationRequest,
    JobOut,
    Role,
)

router = APIRouter(prefix="/api", tags=["evaluation"])

Viewer = Annotated[AuthContext, Depends(get_auth)]
EditorUser = Annotated[AuthContext, Depends(require_role(Role.EDITOR))]
DbSession = Annotated[AsyncSession, Depends(get_session)]


def bench_out(
    result: dict[str, Any], *, job_id: int | None, finished_at: datetime | None = None
) -> BenchResultOut:
    return BenchResultOut.model_validate({**result, "job_id": job_id, "finished_at": finished_at})


@router.post(
    "/works/{work_id}/bench",
    response_model=JobOut,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_csrf)],
)
async def start_bench(
    work_id: str,
    payload: BenchRequest,
    request: Request,
    auth: EditorUser,
    session: DbSession,
) -> JobOut:
    """Lance le banc d'essai comme job (pause/reprise/reprise idempotente)."""
    work = await session.get(WorkRow, work_id)
    if work is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="œuvre introuvable")
    manager = request.app.state.orchestrator
    try:
        job = await manager.start(
            work_id,
            "bench",
            params={
                "sample_size": payload.sample_size,
                "is_witness": payload.is_witness,
                "probe_size": payload.probe_size,
            },
            triggered_by=auth.user.username,
        )
    except UnknownStage as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except InvalidJobState as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except JobError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    audit.record(
        session,
        action="work.bench",
        user_id=auth.user.id,
        entity_type="job",
        entity_id=str(job.id),
        detail={"work_id": work_id, "params": job.params},
    )
    return JobOut.model_validate(job)


@router.get("/works/{work_id}/bench", response_model=BenchResultOut)
async def latest_bench(work_id: str, auth: Viewer, session: DbSession) -> BenchResultOut:
    """Dernier résultat de banc d'essai terminé (BenchResult + ContaminationReport)."""
    del auth
    job = (
        (
            await session.execute(
                select(JobRow)
                .where(JobRow.work_id == work_id, JobRow.stage == "bench", JobRow.status == "done")
                .order_by(JobRow.id.desc())
            )
        )
        .scalars()
        .first()
    )
    if job is None or not job.result:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="aucun banc d'essai terminé"
        )
    return bench_out(job.result, job_id=job.id, finished_at=job.finished_at)


@router.post(
    "/calibrate",
    response_model=CalibrationOut,
    dependencies=[Depends(require_csrf)],
)
async def calibrate_judge(
    payload: CalibrationRequest,
    auth: EditorUser,
    session: DbSession,
) -> CalibrationOut:
    """Calibration du juge : accord sur jeu annoté JSONL + seuil suggéré.

    Aucun appel LLM : la règle opérationnelle (`qa/routing.route`, checks
    déterministes puis juge) est rejouée sur le jeu annoté. Le recalibrage reste
    manuel (report du seuil suggéré).
    """
    try:
        annotations = calibration_mod.loads_annotations(payload.annotations, source="upload")
        settings = await effective_settings(session)
        threshold, report = calibration_mod.suggest_confidence_threshold(
            annotations, operational_threshold=settings.confidence_threshold
        )
    except calibration_mod.CalibrationError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)) from exc
    audit.record(
        session,
        action="judge.calibrate",
        user_id=auth.user.id,
        entity_type="calibration",
        entity_id=None,
        detail={"segments": report.n, "suggested_threshold": threshold},
    )
    return CalibrationOut(
        suggested_threshold=threshold,
        operational_threshold=settings.confidence_threshold,
        agreement=AgreementOut(
            n=report.n,
            accuracy=report.accuracy,
            kappa=report.kappa,
            confusion=report.confusion,
        ),
        report=calibration_mod.format_report(
            report, threshold, operational_threshold=settings.confidence_threshold
        ),
    )
