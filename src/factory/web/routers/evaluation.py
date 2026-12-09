"""Webui: evaluation (W6.3, parity report section 4.2) - benchmark and calibration.

- `bench`: `bench` job (params `sample_size`, `is_witness`, `probe_size`) -
  stratified sample + contamination probes + extrapolation, result
  persisted in `jobs.result` (`BenchResult.as_dict`);
- `calibrate`: upload of an annotated JSONL set -> judge/human agreement + suggested
  threshold (`evaluation/calibration.py`), outside LLM (operational rule replayed).
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from factory.db.orm import Job as JobRow
from factory.db.orm import Work as WorkRow
from factory.evaluation import calibration as calibration_mod
from factory.evaluation.probe_report import SCHEMA as PROBE_SCHEMA
from factory.evaluation.probe_report import SCHEMA_VERSION as PROBE_SCHEMA_VERSION
from factory.llm.config_store import effective_settings
from factory.models.ir import WORK_ID_PATTERN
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
    ProbeReportOut,
    ProbeReportsOut,
    Role,
)

PROBES_MAX_LIMIT = 100
PROBES_DEFAULT_LIMIT = 20


def _supported_probe_report(payload: Any) -> bool:
    """Usable report: known schema and version, display fields present.

    A report with an unknown schema (or from a later version) is **ignored**
    rather than rendered: the webui does not guess the fields of a contract it does
    not know. The CLI always writes the current schema, a foreign file must
    never break the list.
    """
    if not isinstance(payload, dict):
        return False
    if payload.get("schema") != PROBE_SCHEMA:
        return False
    version = payload.get("schema_version")
    if isinstance(version, bool) or not isinstance(version, int) or version != PROBE_SCHEMA_VERSION:
        return False
    if not isinstance(payload.get("probe"), str) or not payload["probe"]:
        return False
    if not isinstance(payload.get("verdict"), str):
        return False
    if not isinstance(payload.get("versions"), dict):
        return False
    return isinstance(payload.get("result"), dict)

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
    """Launch the benchmark as a job (pause/resume/idempotent resume)."""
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
    """Last finished benchmark result (BenchResult + ContaminationReport)."""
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


@router.get("/works/{work_id}/probes", response_model=ProbeReportsOut)
async def list_probe_reports(
    work_id: str,
    request: Request,
    auth: Viewer,
    limit: Annotated[int, Query(ge=1, le=PROBES_MAX_LIMIT)] = PROBES_DEFAULT_LIMIT,
) -> ProbeReportsOut:
    """Probe reports of a work, from most recent to oldest (V-10b).

    Read-only of the files ``artifacts/probes/<work>/<date>.json``. Ignored,
    without ever producing a 500 error: non-UTF-8 or non-JSON files, JSON
    objects without the required fields, reports whose schema or
    version are not those of the current contract, directories named
    ``*.json`` and links leaving the work directory. The work identifier
    is validated then the resolved directories are checked inside
    ``artifacts_dir/probes`` (no traversal or symlink escape).
    ``limit`` is bounded by FastAPI (1 to 100) like the other API lists.
    """
    del auth
    if WORK_ID_PATTERN.match(work_id) is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="oeuvre introuvable")

    settings = request.app.state.orchestrator.settings
    artifacts_root = Path(settings.artifacts_dir).resolve()
    probes_root = (artifacts_root / "probes").resolve()
    try:
        probes_root.relative_to(artifacts_root)
    except ValueError:
        return ProbeReportsOut(items=[])

    work_root = (probes_root / work_id).resolve()
    try:
        work_root.relative_to(probes_root)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="oeuvre introuvable") from exc

    if not work_root.is_dir():
        return ProbeReportsOut(items=[])

    try:
        files = sorted(work_root.glob("*.json"), key=lambda path: path.name, reverse=True)
    except OSError:
        return ProbeReportsOut(items=[])
    items: list[ProbeReportOut] = []
    for path in files:
        if len(items) >= limit:
            break
        try:
            resolved = path.resolve()
            resolved.relative_to(work_root)
        except (OSError, RuntimeError, ValueError):
            continue
        try:
            payload = json.loads(resolved.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not _supported_probe_report(payload):
            continue
        date = payload.get("date")
        items.append(
            ProbeReportOut(
                date=date if isinstance(date, str) and date else path.stem,
                report=payload,
            )
        )
    return ProbeReportsOut(items=items)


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
    """Judge calibration: agreement on an annotated JSONL set + suggested threshold.

    No LLM call: the operational rule (`qa/routing.route`, deterministic
    checks then judge) is replayed on the annotated set. Recalibration stays
    manual (report of the suggested threshold).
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
