"""Webui: import of a work (W6.1, parity report section 4.1).

Multipart upload (TXT or EPUB) -> `ingest` job (orchestration, D-W3): the API
responds 202 with the job, progress is read on `GET /api/works/{id}/jobs`
(`progress` field, SSE stream `/works/{id}/events`) and the final report on
`GET /api/works/{id}/ingestion-report`. Ingestion stays deterministic (no
LLM call); only its execution is asynchronous.
"""

from __future__ import annotations

import uuid
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from factory.bible.inherit import RelationError, validate_relation
from factory.db import persist
from factory.db.orm import Work as WorkRow
from factory.ingestion import report as report_mod
from factory.ingestion.chapter_rules import compile_chapter_regex
from factory.ingestion.encoding import decode_text
from factory.ingestion.pipeline import next_work_id, resolve_target_lang
from factory.ingestion.suggest import suggest_chapter_rule
from factory.llm.client import LlmError
from factory.llm.config_store import effective_settings
from factory.models.ir import WORK_ID_PATTERN
from factory.models.relations import RelationKind
from factory.orchestration.manager import InvalidJobState, JobError, JobManager
from factory.web import audit
from factory.web.deps import AuthContext, get_auth, get_session, require_csrf, require_role
from factory.web.schemas import (
    ChapterCutOut,
    ChapterRuleSuggestionOut,
    IngestionReportOut,
    JobOut,
    ParatextNoteOut,
    Role,
)

router = APIRouter(prefix="/api", tags=["ingest"])

Viewer = Annotated[AuthContext, Depends(get_auth)]
EditorUser = Annotated[AuthContext, Depends(require_role(Role.EDITOR))]
DbSession = Annotated[AsyncSession, Depends(get_session)]

ALLOWED_SUFFIXES = {".txt", ".epub"}
MAX_UPLOAD_BYTES = 64 * 1024 * 1024


def report_out(rep: report_mod.IngestionReport, title: str | None = None) -> IngestionReportOut:
    return IngestionReportOut(
        work_id=rep.work_id,
        title=title,
        chapter_count=rep.chapter_count,
        segment_count=rep.segment_count,
        total_chars=rep.total_chars,
        holes=list(rep.holes),
        duplicates=list(rep.duplicates),
        truncated=list(rep.truncated),
        empty=list(rep.empty),
        fatal=rep.fatal,
        summary=rep.summary(),
        encoding=rep.encoding,
        fallback=rep.fallback,
        renumbered=rep.renumbered,
        chapter_regex=rep.chapter_regex,
        warnings=list(rep.warnings),
        paratext=[
            ParatextNoteOut(chapter_index=note.chapter_index, text=note.text, cause=note.cause)
            for note in rep.paratext
        ],
    )


@router.post(
    "/works/ingest",
    response_model=JobOut,
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(require_csrf)],
)
async def ingest_work(
    request: Request,
    auth: EditorUser,
    session: DbSession,
    file: Annotated[UploadFile, File(description="fichier source TXT ou EPUB")],
    source_lang: Annotated[str | None, Form()] = None,
    target_lang: Annotated[str | None, Form()] = None,
    work_id: Annotated[str | None, Form()] = None,
    chapter_regex: Annotated[
        str | None, Form(description="règle de titres de chapitre (regex, groupes numéro/titre)")
    ] = None,
    relation: Annotated[
        str | None,
        Form(description="relation de série (avec related_work_id) : sequel | same_universe | prequel"),
    ] = None,
    related_work_id: Annotated[
        str | None, Form(description="ID de l'œuvre de référence (série littéraire)")
    ] = None,
) -> JobOut:
    """Import a work from a file (file drop of the Import screen) - **asynchronous**.

    Stores the file under `artifacts/uploads`, creates an `ingest` job and responds
    202 with the job: progress (`parsing` -> `building` -> `saving` -> `done`)
    is read on `GET /api/works/{work_id}/jobs` (`progress` field, SSE stream
    `/works/{work_id}/events`); the final report is on
    `GET /api/works/{work_id}/ingestion-report`. An ingestion error
    (holes, duplicates, encoding) ends the job as `failed` with the message.

    ``chapter_regex`` (escape hatch E3.5): title regex provided by
    the user - groups ``(number, title)`` - validated **on receipt**
    (allowed grammar) then compiled by the parser; it replaces the
    profile patterns and is reported in provenance.

    ``relation`` / ``related_work_id`` (literary series): declares the work
    as ``sequel`` / ``same_universe`` / ``prequel`` of the reference work.
    The declaration is validated **on receipt** by the same authority as at
    job execution (`validate_relation`: existence, archive, target language,
    self-link, unique `sequel` predecessor, cycle) then re-checked at
    ingestion; the pre-pass will inherit the lexicon.
    """
    settings = await effective_settings(session, request.app.state.orchestrator.settings)
    if work_id is not None and not WORK_ID_PATTERN.match(work_id):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="identifiant d'œuvre invalide (1–32 car. [A-Za-z0-9_-])",
        )
    if chapter_regex:
        try:
            compile_chapter_regex(chapter_regex)
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    relation_kind: RelationKind | None = None
    if relation:
        try:
            relation_kind = RelationKind(relation)
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"nature de relation inconnue : {relation} (sequel | same_universe | prequel)",
            ) from exc
    if relation_kind is not None:
        if not related_work_id:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="related_work_id est requis avec une relation de série",
            )
    elif related_work_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="related_work_id sans relation : préciser sequel | same_universe | prequel",
        )

    if work_id is None:
        existing = (await session.execute(select(WorkRow.id))).scalars().all()
        work_id = next_work_id(list(existing))

    # Delegation to `validate_relation` - the same authority as at job
    # execution (re-checked in `ingest_file`): receipt and ingestion must
    # accept and refuse the same declarations (self-link, unique
    # `sequel` predecessor, cycle, target language - same resolution as `ingest_file`
    # via `resolve_target_lang`). The child record does not exist yet: languages
    # passed explicitly.
    if relation_kind is not None and related_work_id is not None:
        parent = await session.get(WorkRow, related_work_id)
        if parent is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"œuvre de référence inconnue : {related_work_id}",
            )
        try:
            await validate_relation(
                session,
                work_id,
                related_work_id,
                relation_kind,
                child_languages=(
                    source_lang or parent.source_language,
                    resolve_target_lang(target_lang),
                ),
            )
        except RelationError as exc:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    filename = Path(file.filename or "upload.txt").name
    suffix = Path(filename).suffix.lower()
    if suffix not in ALLOWED_SUFFIXES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"type de fichier refusé : {suffix or '(sans extension)'} (TXT ou EPUB)",
        )
    raw = await file.read()
    if not raw:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="fichier vide")
    if len(raw) > MAX_UPLOAD_BYTES:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail=f"fichier trop volumineux (max {MAX_UPLOAD_BYTES // (1024 * 1024)} Mo)",
        )

    # File storage under `artifacts/uploads`: no path provided by the
    # client, regenerated name (never an arbitrary write on the server).
    uploads_dir = Path(settings.artifacts_dir) / "uploads"
    uploads_dir.mkdir(parents=True, exist_ok=True)
    stored = uploads_dir / f"{uuid.uuid4().hex[:12]}{suffix}"
    stored.write_bytes(raw)

    # Work record on receipt (FK `jobs.work_id`): provisional title/languages,
    # replaced by `persist.save_work` at the end of ingestion. Committed before the
    # job: the manager opens its own session.
    if await session.get(WorkRow, work_id) is None:
        session.add(
            WorkRow(
                id=work_id,
                title=Path(filename).stem,
                source_language=source_lang or "zh-s",
                target_language=resolve_target_lang(target_lang),
                source_file=str(stored),
            )
        )
        await session.commit()

    manager: JobManager = request.app.state.orchestrator
    try:
        job = await manager.start(
            work_id,
            "ingest",
            params={
                "path": str(stored),
                "filename": filename,
                "source_lang": source_lang or None,
                "target_lang": target_lang or None,
                "chapter_regex": chapter_regex or None,
                "relation": relation_kind.value if relation_kind is not None else None,
                "related_work_id": related_work_id or None,
            },
            triggered_by=auth.user.username,
        )
    except InvalidJobState as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except JobError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    audit.record(
        session,
        action="work.ingest",
        user_id=auth.user.id,
        entity_type="work",
        entity_id=work_id,
        detail={"filename": filename, "job_id": job.id},
    )
    await session.commit()
    return JobOut.model_validate(job)


@router.post(
    "/works/ingest/suggest-chapter-regex",
    response_model=ChapterRuleSuggestionOut,
    dependencies=[Depends(require_csrf)],
)
async def suggest_chapter_regex_endpoint(
    request: Request,
    auth: EditorUser,
    session: DbSession,
    file: Annotated[UploadFile, File(description="fichier source TXT à analyser")],
) -> ChapterRuleSuggestionOut:
    """E8 v1.1 assistant: propose a title rule (regex) for a TXT.

    A fast LLM (``chapter_rule_generator`` role) receives a structured payload
    of candidates (never the raw text in bulk) and proposes a title regex;
    the rule is **validated** mechanically (allowed grammar, typed rejection
    codes) on the full text before being returned, with its preview
    (cuts, uncovered candidates, holes, long chapters). To be reused
    in the "title rule" field of the import - ingestion itself stays
    without LLM call. The route keeps its historical name ``suggest-chapter-regex``
    (webui compat) while the CLI is ``suggest-chapter-rules``.
    """
    settings = await effective_settings(session, request.app.state.orchestrator.settings)
    filename = Path(file.filename or "upload.txt").name
    if Path(filename).suffix.lower() != ".txt":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="l'assistant de découpage est réservé aux fichiers TXT",
        )
    raw = await file.read()
    if not raw:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="fichier vide")
    if len(raw) > MAX_UPLOAD_BYTES:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail=f"fichier trop volumineux (max {MAX_UPLOAD_BYTES // (1024 * 1024)} Mo)",
        )
    try:
        decoded = decode_text(raw)
    except report_mod.IngestionError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)) from exc

    gateway = await request.app.state.orchestrator.gateway(f"suggest-{uuid.uuid4().hex[:12]}")
    try:
        outcome = await suggest_chapter_rule(
            session,
            gateway,
            text=decoded.text,
            prompts_dir=settings.prompts_dir,
            prompt_version=settings.prompts_version,
        )
    except LlmError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"assistant de découpage indisponible : {exc}",
        ) from exc
    await session.commit()

    audit.record(
        session,
        action="work.suggest_rule",
        user_id=auth.user.id,
        detail={
            "filename": filename,
            "valid": outcome.valid,
            "reason_code": outcome.reason_code,
            "match_count": outcome.match_count,
            "encoding": decoded.encoding,
        },
    )
    await session.commit()
    return ChapterRuleSuggestionOut(
        pattern=outcome.pattern,
        examples=list(outcome.examples),
        valid=outcome.valid,
        reason=outcome.reason,
        reason_code=outcome.reason_code,
        match_count=outcome.match_count,
        encoding=decoded.encoding,
        warnings=list(outcome.warnings),
        uncovered=list(outcome.uncovered),
        holes=list(outcome.holes),
        cuts=[
            ChapterCutOut(
                line=cut.line_no,
                number=cut.index,
                text=cut.text,
                position=cut.position,
                chars=cut.chapter_chars,
            )
            for cut in outcome.cuts
        ],
        long_chapters=list(outcome.long_chapters),
        provenance=dict(outcome.provenance),
    )


@router.get("/works/{work_id}/ingestion-report", response_model=IngestionReportOut)
async def ingestion_report(
    work_id: str, auth: Viewer, session: DbSession
) -> IngestionReportOut:
    """Ingestion report rebuilt from the persisted IR (idempotent re-ingestion)."""
    del auth
    work_row = await session.get(WorkRow, work_id)
    if work_row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="œuvre introuvable")
    work = await persist.load_work(session, work_id)
    if work is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="œuvre introuvable")
    rep = report_mod.build_report(work_id, work.chapters)
    return report_out(rep, title=work_row.title)
