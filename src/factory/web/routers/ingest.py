"""Webui : import d'une œuvre (W6.1, rapport de parité §4.1).

Upload multipart (TXT ou EPUB) → ingestion via le même pipeline que la CLI
(`ingestion.pipeline.ingest_file`, étape `ingest` du registre) → rapport
d'ingestion affiché immédiatement + fiche œuvre créée. L'ingestion est
déterministe (aucun appel LLM) : exécution directe, pas de job.
"""

from __future__ import annotations

import re
import uuid
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile, status
from sqlalchemy.ext.asyncio import AsyncSession

from factory.db import persist
from factory.db.orm import Work as WorkRow
from factory.ingestion import report as report_mod
from factory.ingestion.encoding import decode_text
from factory.ingestion.pipeline import ingest_file
from factory.ingestion.suggest import suggest_chapter_rule
from factory.llm.gateway import LlmError
from factory.web import audit
from factory.web.deps import AuthContext, get_auth, get_session, require_csrf, require_role
from factory.web.schemas import (
    ChapterCutOut,
    ChapterRuleSuggestionOut,
    IngestionReportOut,
    IngestResultOut,
    Role,
)

router = APIRouter(prefix="/api", tags=["ingest"])

Viewer = Annotated[AuthContext, Depends(get_auth)]
EditorUser = Annotated[AuthContext, Depends(require_role(Role.EDITOR))]
DbSession = Annotated[AsyncSession, Depends(get_session)]

ALLOWED_SUFFIXES = {".txt", ".epub"}
MAX_UPLOAD_BYTES = 64 * 1024 * 1024
WORK_ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]{1,32}$")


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
    )


@router.post(
    "/works/ingest",
    response_model=IngestResultOut,
    status_code=status.HTTP_201_CREATED,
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
) -> IngestResultOut:
    """Importe une œuvre depuis un fichier (dépôt de fichier de l'écran Import).

    ``chapter_regex`` (échappatoire E3.5) : regex de titres fournie par
    l'utilisateur — groupes ``(numéro, titre)`` — validée et compilée par le
    parser ; elle remplace les patterns du profil et est reportée en provenance.
    """
    settings = request.app.state.orchestrator.settings
    if work_id is not None and not WORK_ID_PATTERN.match(work_id):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="identifiant d'œuvre invalide (1–32 car. [A-Za-z0-9_-])",
        )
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

    # Dépôt du fichier sous `artifacts/uploads` : pas de chemin fourni par le
    # client, nom régénéré (jamais d'écriture arbitraire sur le serveur).
    uploads_dir = Path(settings.artifacts_dir) / "uploads"
    uploads_dir.mkdir(parents=True, exist_ok=True)
    stored = uploads_dir / f"{uuid.uuid4().hex[:12]}{suffix}"
    stored.write_bytes(raw)

    try:
        work, rep = await ingest_file(
            session,
            stored,
            work_id,
            source_lang or None,
            target_lang or None,
            chapter_regex or None,
        )
        await session.commit()
    except report_mod.IngestionError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    audit.record(
        session,
        action="work.ingest",
        user_id=auth.user.id,
        entity_type="work",
        entity_id=work.id,
        detail={
            "filename": filename,
            "source_lang": work.source_language,
            "target_lang": work.target_language,
            "chapters": len(work.chapters),
        },
    )
    await session.commit()
    return IngestResultOut(
        work_id=work.id,
        title=work.title,
        chapters=len(work.chapters),
        report=report_out(rep, title=work.title),
    )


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
    """Assistant E8 v1.1 : propose une règle de titres (regex) pour un TXT.

    Un LLM rapide (rôle ``chapter_rule_generator``) reçoit un payload structuré
    de candidats (jamais le texte brut en vrac) et propose une regex de titres ;
    la règle est **validée** mécaniquement (grammaire autorisée, codes de rejet
    typés) sur le texte complet avant d'être retournée, avec son aperçu
    (coupures, candidats non couverts, trous, chapitres longs). À réutiliser
    dans le champ « règle de titres » de l'import — l'ingestion elle-même reste
    sans appel LLM. La route garde son nom historique ``suggest-chapter-regex``
    (compat webui) alors que la CLI est ``suggest-chapter-rules``.
    """
    settings = request.app.state.orchestrator.settings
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

    gateway = request.app.state.orchestrator.gateway(f"suggest-{uuid.uuid4().hex[:12]}")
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
    """Rapport d'ingestion reconstruit depuis l'IR persistée (ré-ingestion idempotente)."""
    del auth
    work_row = await session.get(WorkRow, work_id)
    if work_row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="œuvre introuvable")
    work = await persist.load_work(session, work_id)
    if work is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="œuvre introuvable")
    rep = report_mod.build_report(work_id, work.chapters)
    return report_out(rep, title=work_row.title)
