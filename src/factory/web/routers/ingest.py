"""Webui : import d'une œuvre (W6.1, rapport de parité §4.1).

Upload multipart (TXT ou EPUB) → job `ingest` (orchestration, D-W3) : l'API
répond 202 avec le job, la progression se lit sur `GET /api/works/{id}/jobs`
(champ `progress`, flux SSE `/works/{id}/events`) et le rapport final sur
`GET /api/works/{id}/ingestion-report`. L'ingestion reste déterministe (aucun
appel LLM) ; seul son déroulement est asynchrone.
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
    """Importe une œuvre depuis un fichier (dépôt de fichier de l'écran Import) — **asynchrone**.

    Dépose le fichier sous `artifacts/uploads`, crée un job `ingest` et répond
    202 avec le job : la progression (`parsing` → `building` → `saving` → `done`)
    se lit sur `GET /api/works/{work_id}/jobs` (champ `progress`, flux SSE
    `/works/{work_id}/events`) ; le rapport final est sur
    `GET /api/works/{work_id}/ingestion-report`. Une erreur d'ingestion
    (trous, doublons, encodage) termine le job en `failed` avec le message.

    ``chapter_regex`` (échappatoire E3.5) : regex de titres fournie par
    l'utilisateur — groupes ``(numéro, titre)`` — validée **à la réception**
    (grammaire autorisée) puis compilée par le parser ; elle remplace les
    patterns du profil et est reportée en provenance.

    ``relation`` / ``related_work_id`` (série littéraire) : déclare l'œuvre
    comme ``sequel`` / ``same_universe`` / ``prequel`` de l'œuvre de référence.
    La déclaration est validée **à la réception** par la même autorité qu'à
    l'exécution du job (`validate_relation` : existence, archive, langue cible,
    auto-lien, prédécesseur `sequel` unique, cycle) puis re-vérifiée à
    l'ingestion ; le pré-passe héritera du lexique.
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

    # Délégation à `validate_relation` — la même autorité qu'à l'exécution du
    # job (re-vérifiée dans `ingest_file`) : la réception et l'ingestion doivent
    # accepter et refuser les mêmes déclarations (auto-lien, prédécesseur
    # `sequel` unique, cycle, langue cible — résolution identique à `ingest_file`
    # via `resolve_target_lang`). La fiche enfant n'existe pas encore : langues
    # passées explicitement.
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

    # Dépôt du fichier sous `artifacts/uploads` : pas de chemin fourni par le
    # client, nom régénéré (jamais d'écriture arbitraire sur le serveur).
    uploads_dir = Path(settings.artifacts_dir) / "uploads"
    uploads_dir.mkdir(parents=True, exist_ok=True)
    stored = uploads_dir / f"{uuid.uuid4().hex[:12]}{suffix}"
    stored.write_bytes(raw)

    # Fiche œuvre à la réception (FK `jobs.work_id`) : titre/langues provisoires,
    # remplacés par `persist.save_work` à la fin de l'ingestion. Commise avant le
    # job : le gestionnaire ouvre sa propre session.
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
