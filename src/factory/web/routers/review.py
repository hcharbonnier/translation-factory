"""Webui: translation review, consistency audit, export (W4, screens section 4 5-7)."""

from __future__ import annotations

import base64
import logging
import uuid
from collections.abc import Callable, Sequence
from dataclasses import replace
from pathlib import Path
from typing import Annotated, Any

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request, status
from fastapi.responses import FileResponse
from sqlalchemy import ColumnElement, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from factory.audit import arc_audit, invalidation
from factory.bible.edit import alias_index_of
from factory.config import Settings
from factory.context.alias_index import AliasIndex
from factory.db import persist
from factory.db.orm import (
    AuditFindingRow,
    Chapter,
    ChapterAuthorNote,
    Entity,
    LlmBackend,
    LlmCall,
    LlmModel,
    QaResult,
    Segment,
    SegmentTerm,
    Translation,
    Work,
)
from factory.export.glossary import build_glossary
from factory.llm.artifacts import artifact_id
from factory.llm.client import LlmError, LlmGateway
from factory.llm.config_store import effective_models, effective_settings
from factory.llm.proposals import proposal_reasoning as _proposal_reasoning
from factory.llm.roles import ModelsConfig
from factory.models.bible import Bible
from factory.orchestration.manager import InvalidJobState, JobError, JobManager
from factory.qa import routing
from factory.translation import pipeline as translation_pipeline
from factory.web import audit as audit_log
from factory.web.deps import AuthContext, get_auth, get_session, require_csrf, require_role
from factory.web.flag_reasons import build_flag_reasons, derive_flag_severity
from factory.web.routers.bible import bible_inputs
from factory.web.schemas import (
    AiProposalOut,
    AiProposalRequest,
    AuditFindingOut,
    AuditFindingRecordOut,
    AuthorNoteEditRequest,
    AuthorNoteOut,
    ChapterOut,
    ChapterRetranslateRequest,
    ExportRequest,
    ExpressionOut,
    ExpressionUsageOut,
    ExpressionUsagesOut,
    GlossaryExportOut,
    InvalidateOut,
    JobOut,
    LlmCallsOut,
    LlmRoleCostOut,
    ProposalStatusOut,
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

#: Open/final statuses: single set defined by persistence
#: (`persist.OPEN_STATUSES`) - never rewritten here (invariant 9).
FINAL_STATUSES = persist.FINAL_STATUSES
OPEN_STATUSES = persist.OPEN_STATUSES

logger = logging.getLogger(__name__)


def _manager(request: Request) -> JobManager:
    manager: JobManager = request.app.state.orchestrator
    return manager


def _guard_error(exc: JobError) -> HTTPException:
    if isinstance(exc, InvalidJobState):
        return HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc))
    return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))


async def _ensure_launch_allowed(
    manager: JobManager, session: AsyncSession, work_id: str, stage: str
) -> None:
    """Execution guard of out-of-job writes (BF-06): same rules as `start()`.

    Re-translation from review, direct export: archiving, budget and active jobs
    apply **whatever the button** used in the UI - no bypass
    of the orchestrator guards.
    """
    try:
        await manager.ensure_launch_allowed(session, work_id, stage)
    except JobError as exc:
        raise _guard_error(exc) from exc


async def _lock_review_write(manager: JobManager, session: AsyncSession, work_id: str) -> None:
    """Serialize a review write with the jobs and the other edits.

    The same row lock as `create_job` is acquired before the guards and the
    read of the current translation. It stays held until commit: a concurrent
    edit can no longer validate a stale `expected_translation_id`
    between the check and the supersession (BF-06/BF-12).
    """
    await session.execute(
        update(Work)
        .where(Work.id == work_id)
        .values(job_lock_seq=Work.job_lock_seq + 1)
    )
    await _ensure_launch_allowed(manager, session, work_id, "translate")


async def _run_translation_job(
    manager: JobManager, work_id: str, params: dict[str, object], triggered_by: str
) -> JobOut:
    """Run a re-translation **in a real job** and wait for its result.

    The lock, archiving, budget, checkpoints and recovery are
    thus identical to those of the pipeline during the whole operation (BF-06).
    """
    try:
        job = await manager.start(work_id, "translate", params=params, triggered_by=triggered_by)
    except JobError as exc:
        raise _guard_error(exc) from exc
    await manager.wait(job.id)
    finished = await manager.get(job.id)
    if finished.status == "failed":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=finished.error or "échec de la re-traduction",
        )
    if finished.status != "done":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"re-traduction interrompue (job {finished.status})",
        )
    return JobOut.model_validate(finished)


def _translation_out(row: Translation, prompt_fingerprints: set[str] | None = None) -> TranslationOut:
    out = TranslationOut.model_validate(row)
    if prompt_fingerprints is not None and row.prompt_fingerprint is not None:
        out.prompt_outdated = row.prompt_fingerprint not in prompt_fingerprints
    return out


def _current_translation(rows: Sequence[Translation]) -> Translation | None:
    """Current translation: the pending proposal (draft) if it exists,
    otherwise the highest final attempt, otherwise the last `stale` row.

    The draft is picked up wherever it is in the order: a final inserted in
    parallel (re-translation, higher attempt) cannot make it
    invisible and leave it orphaned (invariant 9).

    A `superseded` row (outdated attempt, discarded proposal) is
    **never** current: it stays in the history, but carries neither the
    displayed status nor the flag reasons of the segment. A `stale` row stays
    displayable (invalidated text to re-translate, visible status), without current
    flag: `build_flag_reasons("stale", ...)` is empty. Without a displayable row,
    there is no current translation - rather than an old flag presented
    as current.
    """
    if not rows:
        return None
    draft = next((r for r in rows if r.status == "draft"), None)
    if draft is not None:
        return draft
    finals = [r for r in rows if r.status in FINAL_STATUSES]
    if finals:
        return finals[0]
    stale = [r for r in rows if r.status == "stale"]
    return stale[0] if stale else None


def _baseline_translation(rows: Sequence[Translation]) -> Translation | None:
    """Translation **replaced** by a proposal: the open final row,
    otherwise the highest non-draft attempt (the superseded history).

    Drafts are excluded: the current proposal cannot be its
    own comparison reference.
    """
    candidates = [r for r in rows if r.status != "draft"]
    finals = [r for r in candidates if r.status in FINAL_STATUSES]
    return finals[0] if finals else (candidates[0] if candidates else None)


async def _qa_rows_for_translation(session: AsyncSession, row: Translation) -> list[QaResult]:
    """QA of the row or of the window - delegated to `persist.qa_rows_for_translation` (BF-10)."""
    return await persist.qa_rows_for_translation(session, row)


async def _qa_outs(
    session: AsyncSession, row: Translation, *, segment_id: str | None = None
) -> list[QaOut]:
    """QA results of the current row, shared by its publication.

    `segment_id` (B-3) restricts the judge issues of the envelope to those
    localized on this segment - "its own issues", **in addition** to the shared
    QA (deterministic checks, score, window verdict) which stays
    whole.

    A historical judge payload with `confidence <= 0.0` without issue (empty pass
    persisted before the unavailability rule) is normalized into
    `unavailable="empty"`: the interface and the flag reasons read it as
    a missing evaluation, never as a clean verdict with a score 0.
    """
    outs = [
        _normalize_judge_unavailable(QaOut.model_validate(q))
        for q in await _qa_rows_for_translation(session, row)
    ]
    if segment_id is None:
        return outs
    return [_segment_issues(out, segment_id) for out in outs]


def _normalize_judge_unavailable(out: QaOut) -> QaOut:
    """Mark a historical empty judge pass as unavailable (`empty`)."""
    if out.kind != "judge" or not isinstance(out.checks, dict):
        return out
    if out.checks.get("unavailable"):
        return out
    issues = out.checks.get("issues")
    confidence = out.checks.get("confidence")
    real_issues = (
        [
            issue
            for issue in issues
            if isinstance(issue, dict) and issue.get("is_defect") is not False
        ]
        if isinstance(issues, list)
        else []
    )
    if (
        not real_issues
        and isinstance(confidence, (int, float))
        and not isinstance(confidence, bool)
        and float(confidence) <= 0.0
    ):
        return out.model_copy(
            update={"checks": {**out.checks, "unavailable": "empty"}}
        )
    return out


def _segment_issues(out: QaOut, segment_id: str) -> QaOut:
    """Judge issues of a QA, restricted to a segment (B-3, `segment_id` filtering)."""
    if out.kind != "judge" or not isinstance(out.checks, dict):
        return out
    issues = out.checks.get("issues")
    if not isinstance(issues, list):
        return out
    kept = [
        i
        for i in issues
        if isinstance(i, dict)
        and i.get("segment_id") == segment_id
        and i.get("is_defect") is not False
    ]
    return out.model_copy(update={"checks": {**out.checks, "issues": kept}})


async def _original_qa_out(
    session: AsyncSession, rows: Sequence[Translation], current: Translation
) -> list[QaOut]:
    """QA of the row **replaced** by the current proposal (comparison).

    Empty outside a pending proposal: the score comparison only exists
    for a draft, against the row it will replace on promotion. Both
    sides are **per-segment** evaluations (B-3): a score written under another
    **protocol** (`score_version` !=
    `qa/routing.SEGMENT_SCORE_VERSION`) is masked (`score=None`): never a
    comparison between two score versions - the value stays in the database,
    `score_version` explains it to provenance readers.
    """
    if current.status != "draft":
        return []
    baseline = _baseline_translation(rows)
    if baseline is None or baseline.id == current.id:
        return []
    return [
        out
        if out.score_version == routing.SEGMENT_SCORE_VERSION
        else out.model_copy(update={"score": None})
        for out in await _qa_outs(session, baseline, segment_id=current.segment_id)
    ]


async def _judge_qa_state(session: AsyncSession, row: Translation) -> str:
    """Judge evaluation state: `clean`, `unavailable` or `absent`.

    An **unavailable** judge (bounded `unavailable` mark in the QA payload,
    including the historical empty pass normalized to `empty`) is distinct from a
    clean verdict: it counts as an evaluation performed (the draft stays
    promotable) but the interface must display it as such - never as a
    score `1.0` or a lack of issue.
    """
    for out in await _qa_outs(session, row):
        if out.kind != "judge":
            continue
        if isinstance(out.checks, dict) and out.checks.get("unavailable"):
            return "unavailable"
        if out.verdict is not None:
            return "clean"
    return "absent"


async def _has_judge_qa(session: AsyncSession, row: Translation) -> bool:
    """Has the current publication been evaluated by the judge (verdict or unavailability)?"""
    return await _judge_qa_state(session, row) != "absent"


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
    request: Request,
    work_id: str,
    chapter_index: int,
    auth: Viewer,
    session: DbSession,
) -> list[SegmentOut]:
    """Bilingual view: source + latest translation + history + QA results.

    J4 (plan section 2.3): each row carries `prompt_outdated` - "produced by an
    earlier version of the prompt" when its content fingerprint is outside the
    current effective fingerprints (translation/repair)."""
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
    current_fps = await _current_prompt_fingerprints(request, session, work_id)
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
        current = _current_translation(rows)
        qa_rows: list[QaOut] = []
        original_qa: list[QaOut] = []
        if current is not None:
            qa_rows = await _qa_outs(session, current, segment_id=seg.id)
            original_qa = await _original_qa_out(session, rows, current)
        result.append(
            SegmentOut(
                id=seg.id,
                index=seg.index,
                type=seg.type,
                source_text=seg.source_text,
                char_count=seg.char_count,
                translation=_translation_out(current, current_fps) if current is not None else None,
                history=[_translation_out(r, current_fps) for r in rows],
                qa=qa_rows,
                original_qa=original_qa,
                flag_reasons=build_flag_reasons(
                    current.status if current is not None else None,
                    qa_rows,
                    segment_id=seg.id,
                ),
                flag_severity=derive_flag_severity(
                    current.status if current is not None else None,
                    qa_rows,
                    segment_id=seg.id,
                ),
            )
        )
    return result


async def _current_prompt_fingerprints(
    request: Request, session: AsyncSession, work_id: str
) -> set[str] | None:
    """Fingerprints of the current effective prompts of the work (J4).

    `None` = undetermined (work or prompt not found): no flag is
    set - never invent provenance."""
    settings = await effective_settings(session, _manager(request).settings)
    work = (
        await session.execute(select(Work).where(Work.id == work_id))
    ).scalar_one_or_none()
    if work is None:
        return None
    try:
        return translation_pipeline.production_prompt_fingerprints(
            settings.prompts_dir,
            settings.prompts_version,
            source_language=work.source_language,
            target_language=work.target_language,
        )
    except (OSError, ValueError):
        return None


async def _author_note_or_404(session: AsyncSession, note_id: int) -> ChapterAuthorNote:
    row = (
        await session.execute(
            select(ChapterAuthorNote).where(ChapterAuthorNote.id == note_id)
        )
    ).scalar_one_or_none()
    if row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="note introuvable")
    return row


@router.get(
    "/works/{work_id}/chapters/{chapter_index}/author-notes",
    response_model=list[AuthorNoteOut],
)
async def list_author_notes(
    work_id: str,
    chapter_index: int,
    auth: Viewer,
    session: DbSession,
) -> list[AuthorNoteOut]:
    """Author notes of the chapter (E-5): paratext removed at ingestion, trace."""
    del auth
    rows = (
        (
            await session.execute(
                select(ChapterAuthorNote)
                .join(Chapter, ChapterAuthorNote.chapter_id == Chapter.id)
                .where(Chapter.work_id == work_id, Chapter.index == chapter_index)
                .order_by(ChapterAuthorNote.id)
            )
        )
        .scalars()
        .all()
    )
    return [
        AuthorNoteOut(id=row.id, chapter_index=chapter_index, text=row.text, cause=row.cause)
        for row in rows
    ]


@router.patch(
    "/author-notes/{note_id}",
    response_model=AuthorNoteOut,
    dependencies=[Depends(require_csrf)],
)
async def edit_author_note(
    note_id: int,
    payload: AuthorNoteEditRequest,
    auth: EditorUser,
    session: DbSession,
) -> AuthorNoteOut:
    """Human edit of the text of an author note (the cause stays immutable)."""
    row = await _author_note_or_404(session, note_id)
    row.text = payload.text
    chapter = (
        await session.execute(select(Chapter).where(Chapter.id == row.chapter_id))
    ).scalar_one()
    audit_log.record(
        session,
        action="author_note.edit",
        user_id=auth.user.id,
        entity_type="chapter_author_note",
        entity_id=str(note_id),
        detail={"chapter_id": row.chapter_id},
    )
    await session.commit()
    return AuthorNoteOut(
        id=row.id, chapter_index=chapter.index, text=row.text, cause=row.cause
    )


@router.delete(
    "/author-notes/{note_id}",
    dependencies=[Depends(require_csrf)],
)
async def delete_author_note(
    note_id: int,
    auth: EditorUser,
    session: DbSession,
) -> dict[str, bool]:
    """Removal of an author note (traced human decision - E-5)."""
    row = await _author_note_or_404(session, note_id)
    audit_log.record(
        session,
        action="author_note.delete",
        user_id=auth.user.id,
        entity_type="chapter_author_note",
        entity_id=str(note_id),
        detail={"chapter_id": row.chapter_id, "cause": row.cause},
    )
    await session.delete(row)
    await session.commit()
    return {"ok": True}


@router.get(
    "/works/{work_id}/chapters/{chapter_index}/proposals",
    response_model=list[ProposalStatusOut],
)
async def chapter_proposals(
    work_id: str,
    chapter_index: int,
    auth: Viewer,
    session: DbSession,
) -> list[ProposalStatusOut]:
    """Lightweight probe: proposals (drafts) of the chapter and their evaluation.

    The review queries this to wait for the judge verdict instead of
    reloading the entire bilingual view (segments + history + QA) in a loop.
    """
    del auth
    chapter_id = f"{work_id}.c{chapter_index:04d}"
    rows = (
        await session.execute(
            select(Translation.id, Translation.segment_id)
            .join(Segment, Translation.segment_id == Segment.id)
            .where(Segment.chapter_id == chapter_id, Translation.status == "draft")
            .order_by(Translation.segment_id, Translation.id)
        )
    ).all()
    if not rows:
        return []
    evaluated_ids = set(
        (
            await session.execute(
                select(QaResult.translation_id).where(
                    QaResult.translation_id.in_([r.id for r in rows]),
                    QaResult.kind == "judge",
                )
            )
        )
        .scalars()
        .all()
    )
    return [
        ProposalStatusOut(segment_id=str(r.segment_id), evaluated=int(r.id) in evaluated_ids)
        for r in rows
    ]


async def _bible_or_empty(session: AsyncSession, work_id: str) -> tuple[Bible, AliasIndex]:
    """Current bible of the work (empty if the pre-pass has not run yet).

    Lightweight loading (entities, aliases, decisions): expression matching does
    not need the summaries, facts and address rules of `load_bible`.
    """
    bible = await persist.load_bible_terms(session, work_id)
    if bible is None:
        empty = Bible(work_id=work_id, version=0)
        return empty, alias_index_of(empty)
    return bible, alias_index_of(bible)


def _expression_out(bible: Bible, entity_id: str, form: str, occurrences: int) -> ExpressionOut:
    entity = next((e for e in bible.entities if e.id == entity_id), None)
    decision = next((d for d in bible.decisions if d.entity_id == entity_id), None)
    return ExpressionOut(
        entity_id=entity_id,
        canonical_form=entity.canonical_form if entity is not None else None,
        form=form,
        occurrences=occurrences,
        target_form=decision.target_form if decision is not None else None,
        decision_version=decision.version if decision is not None else None,
        auteur=decision.auteur if decision is not None else None,
    )


def _expressions_out(bible: Bible, index: AliasIndex, text: str) -> list[ExpressionOut]:
    """Expressions detected in `text` (exact matching, invariant 3), by first appearance."""
    grouped: dict[tuple[str, str], int] = {}
    order: list[tuple[str, str]] = []
    for match in index.detect(text):
        key = (match.entity_id, match.form)
        if key not in grouped:
            grouped[key] = 0
            order.append(key)
        grouped[key] += 1
    return [
        _expression_out(bible, entity_id, form, grouped[(entity_id, form)])
        for entity_id, form in order
    ]


def _resolve_expression(bible: Bible, text: str) -> ExpressionOut | None:
    """Resolve a text expression to the bible entity (exact alias or canonical form)."""
    alias = next((a for a in bible.aliases if a.alias_form == text), None)
    if alias is not None:
        return _expression_out(bible, alias.entity_id, alias.alias_form, 1)
    entity = next((e for e in bible.entities if e.canonical_form == text), None)
    if entity is not None:
        return _expression_out(bible, entity.id, entity.canonical_form, 1)
    return None


@router.get(
    "/works/{work_id}/segments/{segment_id}/expressions",
    response_model=list[ExpressionOut],
)
async def segment_expressions(
    work_id: str,
    segment_id: str,
    auth: Viewer,
    session: DbSession,
) -> list[ExpressionOut]:
    """Expressions of the source segment + current terminology decision (review)."""
    seg, chapter = await _segment_or_404(session, segment_id)
    if chapter.work_id != work_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="segment introuvable")
    del auth
    bible, index = await _bible_or_empty(session, work_id)
    return _expressions_out(bible, index, seg.source_text)


_MAX_SCAN_FORMS = 32


async def _usage_page(
    session: AsyncSession,
    work_id: str,
    criterion: ColumnElement[bool],
    *,
    keep: Callable[[str], bool] | None,
    limit: int,
    offset: int,
) -> tuple[list[ExpressionUsageOut], int]:
    """Page of occurrences (stable chapter/segment order) and exact total.

    The SQL prefilter stays broad (substring); it is `keep` that decides with the
    exact matching of the expressions - never the approximate case of the `LIKE` nor
    an occurrence attributed to another entity. The filter applies **before**
    the `offset`/`limit` window and before counting: the total only announces
    real occurrences and a page cannot come back with holes while any
    remain. Batch scanning to bound memory; the window sort only
    bears on the segments of the work.
    """
    work_segments = (
        select(Segment.id).join(Chapter, Segment.chapter_id == Chapter.id).where(Chapter.work_id == work_id)
    )
    current_tr = (
        select(
            Translation.segment_id,
            Translation.texte,
            Translation.status,
            func.row_number()
            .over(
                partition_by=Translation.segment_id,
                order_by=(Translation.attempt.desc(), Translation.id.desc()),
            )
            .label("rn"),
        )
        .where(Translation.status.in_(FINAL_STATUSES), Translation.segment_id.in_(work_segments))
        .subquery()
    )
    latest_tr = (
        select(
            current_tr.c.segment_id.label("tr_segment_id"),
            current_tr.c.texte.label("tr_texte"),
            current_tr.c.status.label("tr_status"),
        )
        .where(current_tr.c.rn == 1)
        .subquery()
    )
    base = (
        select(
            Segment.id.label("segment_id"),
            Segment.index.label("segment_index"),
            Segment.source_text.label("source_text"),
            Chapter.index.label("chapter_index"),
            latest_tr.c.tr_texte.label("tr_texte"),
            latest_tr.c.tr_status.label("tr_status"),
        )
        .select_from(Segment)
        .join(Chapter, Segment.chapter_id == Chapter.id)
        .outerjoin(latest_tr, latest_tr.c.tr_segment_id == Segment.id)
        .where(Chapter.work_id == work_id, criterion)
        .order_by(Chapter.index, Segment.index)
    )
    items: list[ExpressionUsageOut] = []
    total = 0
    scanned = 0
    batch_size = max(limit, 200)
    while True:
        rows = (await session.execute(base.limit(batch_size).offset(scanned))).all()
        if not rows:
            break
        scanned += len(rows)
        for row in rows:
            source_text = str(row.source_text)
            if keep is not None and not keep(source_text):
                continue
            total += 1
            if total <= offset or len(items) >= limit:
                continue
            items.append(
                ExpressionUsageOut(
                    segment_id=str(row.segment_id),
                    chapter_index=int(row.chapter_index),
                    segment_index=int(row.segment_index),
                    source_text=source_text,
                    translation_text=row.tr_texte if row.tr_texte is not None else None,
                    translation_status=row.tr_status if row.tr_status is not None else None,
                    flagged=bool(row.tr_status == "flagged"),
                )
            )
        if len(rows) < batch_size:
            break
    return items, total


@router.get("/works/{work_id}/expression-usages", response_model=ExpressionUsagesOut)
async def expression_usages(
    work_id: str,
    auth: Viewer,
    session: DbSession,
    entity_id: str | None = None,
    q: str | None = None,
    limit: int = 50,
    offset: int = 0,
) -> ExpressionUsagesOut:
    """Usage context of an expression in the work (review W9).

    - `entity_id`: segments where an alias of the entity appears (index
      `segment_terms`, fallback on the source text if the index is empty);
    - `q`: segments whose source contains the expression (free text).

    Results capped (`limit`, `offset`) in a stable order (chapter,
    segment). The matching remains that of `segment_expressions` (alias
    Aho-Corasick): the list of usages and the list of expressions of a segment
    cannot diverge.
    """
    del auth
    if not entity_id and not (q and q.strip()):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="`entity_id` ou `q` requis",
        )
    limit = max(1, min(int(limit), 200))
    offset = max(0, int(offset))
    bible, index = await _bible_or_empty(session, work_id)

    entity_out: ExpressionOut | None = None
    items: list[ExpressionUsageOut]
    total: int
    if entity_id:
        entity_out = _expression_out(bible, entity_id, entity_id, 1)
        expression_text = entity_out.canonical_form or entity_id
        indexed = (
            await session.execute(
                select(SegmentTerm.segment_id).where(SegmentTerm.entity_id == entity_id).limit(1)
            )
        ).first()
        if indexed is not None:
            criterion: ColumnElement[bool] = Segment.id.in_(
                select(SegmentTerm.segment_id).where(SegmentTerm.entity_id == entity_id)
            )
            items, total = await _usage_page(
                session, work_id, criterion, keep=None, limit=limit, offset=offset
            )
        else:
            # `segment_terms` index empty (untranslated chapter, alias edit):
            # deterministic fallback on the source text - prefilter bounded to the most
            # frequent forms, then exact attribution by the automaton.
            forms = [
                form
                for form, _ in sorted(
                    ((a.alias_form, a.frequency) for a in bible.aliases if a.entity_id == entity_id),
                    key=lambda item: (-item[1], item[0]),
                )[:_MAX_SCAN_FORMS]
            ]
            if forms:
                criterion = or_(
                    *(Segment.source_text.contains(form, autoescape=True) for form in forms)
                )
                items, total = await _usage_page(
                    session,
                    work_id,
                    criterion,
                    keep=lambda text: entity_id in index.entities_in(text),
                    limit=limit,
                    offset=offset,
                )
            else:
                items, total = [], 0
    else:
        expression_text = (q or "").strip()
        entity_out = _resolve_expression(bible, expression_text)
        criterion = Segment.source_text.contains(expression_text, autoescape=True)
        items, total = await _usage_page(
            session,
            work_id,
            criterion,
            keep=lambda text: expression_text in text,
            limit=limit,
            offset=offset,
        )
    return ExpressionUsagesOut(
        expression=expression_text,
        entity=entity_out,
        total=total,
        limit=limit,
        offset=offset,
        items=items,
    )


async def _segment_or_404(session: AsyncSession, segment_id: str) -> tuple[Segment, Chapter]:
    seg = await session.get(Segment, segment_id)
    if seg is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="segment introuvable")
    chapter = await session.get(Chapter, seg.chapter_id)
    if chapter is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="segment introuvable")
    return seg, chapter


async def _evaluate_baseline_if_needed(
    *,
    session_factory: async_sessionmaker[AsyncSession],
    settings: Settings,
    models: ModelsConfig,
    gateway: LlmGateway,
    work_id: str,
    chapter_index: int,
    segment_id: str,
    exclude_id: int,
) -> None:
    """Evaluate - best effort - the original text replaced by a proposal.

    Same protocol as the proposal (`evaluate_candidate`: deterministic +
    judge, same grid): the two scores are comparable in review
    (`SegmentOut.original_qa`) - and only at **same `score_version`**
    (migration `0021`), the comparison masking the other protocols.
    Evaluation skipped when the replaced row already has
    a judge verdict (never double evaluation). A failure here
    never prevents the evaluation of the proposal and revokes nothing;
    **cancellation**, however, propagates to the caller: `_evaluate_proposal` then
    revokes the draft and starts no LLM call behind the cancellation.
    """
    try:
        async with session_factory() as lookup:
            rows = (
                (
                    await lookup.execute(
                        select(Translation)
                        .where(Translation.segment_id == segment_id)
                        .order_by(Translation.attempt.desc(), Translation.id.desc())
                    )
                )
                .scalars()
                .all()
            )
            baseline = _baseline_translation([r for r in rows if r.id != exclude_id])
            if baseline is None or await _has_judge_qa(lookup, baseline):
                return
            texte, baseline_id = baseline.texte, baseline.id
        async with session_factory() as eval_session:
            work = await persist.load_work(eval_session, work_id, chapter_indices={chapter_index})
            if work is None:
                return
            await translation_pipeline.evaluate_candidate(
                eval_session,
                session_factory,
                work,
                gateway,
                settings,
                models,
                segment_id=segment_id,
                texte=texte,
                translation_id=baseline_id,
            )
            await eval_session.commit()
    except Exception:
        logger.exception(
            "évaluation du texte original (segment %s) impossible — comparaison absente",
            segment_id,
        )


async def _evaluate_proposal(
    *,
    session_factory: async_sessionmaker[AsyncSession],
    settings: Settings,
    models: ModelsConfig,
    gateway: LlmGateway,
    work_id: str,
    chapter_index: int,
    segment_id: str,
    texte: str,
    translation_id: int,
) -> None:
    """Evaluate a proposal outside the HTTP request (deterministic + judge).

    The verdicts land in `qa_results` on the draft; any failure
    **or cancellation** (service stop during evaluation) revokes it
    (never an orphan promotable proposal) and stays logged on the
    server. If the cancellation prevents the revocation, `revoke_unevaluated_drafts`
    (at startup) folds the drafts left without a verdict.

    The original replaced text is evaluated **first** (same protocol): when
    the verdict of the proposal appears - the `proposals` probe triggers a
    reload - the score comparison is already in the database. Its evaluation
    only swallows its own faults (`Exception`): a cancellation during this
    phase propagates to the present block and triggers the same revocation - never
    an LLM call behind a cancellation.
    """
    try:
        await _evaluate_baseline_if_needed(
            session_factory=session_factory,
            settings=settings,
            models=models,
            gateway=gateway,
            work_id=work_id,
            chapter_index=chapter_index,
            segment_id=segment_id,
            exclude_id=translation_id,
        )
        async with session_factory() as eval_session:
            work = await persist.load_work(eval_session, work_id, chapter_indices={chapter_index})
            if work is None:
                raise ValueError(f"œuvre introuvable : {work_id}")
            await translation_pipeline.evaluate_candidate(
                eval_session,
                session_factory,
                work,
                gateway,
                settings,
                models,
                segment_id=segment_id,
                texte=texte,
                translation_id=translation_id,
            )
            await eval_session.commit()
    except BaseException:
        logger.exception(
            "évaluation de la proposition %s (segment %s) échouée", translation_id, segment_id
        )
        try:
            async with session_factory() as revoke_session:
                await revoke_session.execute(
                    update(Translation)
                    .where(Translation.id == translation_id, Translation.status == "draft")
                    .values(status="superseded")
                )
                await revoke_session.commit()
        except BaseException:
            # Revocation also cancelled (shutdown in progress): the startup
            # sweep (`revoke_unevaluated_drafts`) takes care of it.
            logger.exception("révocation de la proposition %s impossible", translation_id)


@router.patch(
    "/segments/{segment_id}",
    response_model=SegmentOut,
    dependencies=[Depends(require_csrf)],
)
async def edit_segment(
    segment_id: str,
    payload: SegmentEditRequest,
    request: Request,
    auth: EditorUser,
    session: DbSession,
    background_tasks: BackgroundTasks,
) -> SegmentOut:
    """Human edit (`attempt = max + 1`, `model="human"`) or marking of the current translation.

    Two-step review (W9): `texte` + `evaluate=true` creates a
    **proposal** (`status="draft"`) submitted to the judge (deterministic + MQM,
    different family from the translator), then `status="accepted"|"flagged"`
    **promotes** the proposal - the old final is replaced. Promotion
    requires a verdict; `status="rejected"` discards the proposal. The evaluation
    runs outside the request: the response never waits for the LLM calls. Without
    `evaluate`, the edit stays direct (accepted from the start).
    """
    if payload.evaluate and payload.texte is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="`evaluate` requiert `texte`",
        )
    if payload.evaluate and payload.status is not None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="`status` incompatible avec `evaluate` : la promotion est une requête séparée",
        )
    if payload.status == "rejected" and payload.texte is not None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="`rejected` n'écarte qu'une proposition existante",
        )
    if payload.texte is None and payload.status is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="ni `texte` ni `status` fourni",
        )
    _seg, chapter = await _segment_or_404(session, segment_id)
    # Work lock taken **before** reading the current row: the
    # identifier check and the supersession are in the same critical section.
    await _lock_review_write(_manager(request), session, chapter.work_id)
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
    # Optimistic lock (BF-12): the identifier displayed by the user must
    # be that of the current row - a conflict is raised **before** any
    # supersession, never a silent overwrite of a newer version.
    displayed = _current_translation(rows)
    if payload.expected_translation_id is not None and (
        displayed is None or displayed.id != payload.expected_translation_id
    ):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                "traduction obsolète : la ligne courante a changé depuis l'affichage "
                "(re-traduction ou édition concurrente) — recharger avant d'enregistrer"
            ),
        )
    if payload.texte is not None:
        texte = payload.texte
        previous = rows[0] if rows else None
        if payload.evaluate:
            # Pre-pass required (the judge needs the terminology): lightweight
            # probe on the entities - never a full bible load.
            entity_count = (
                await session.execute(
                    select(func.count()).select_from(Entity).where(Entity.work_id == chapter.work_id)
                )
            ).scalar_one()
            if int(entity_count) == 0:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail=f"bible introuvable pour l'œuvre {chapter.work_id} (pré-passe requis)",
                )
        # A proposal replaces nothing: only a previous proposal is
        # superseded (the final stays current until promotion). A direct
        # edit, on the contrary, replaces each open row (invariant 9).
        if payload.evaluate:
            await session.execute(
                update(Translation)
                .where(Translation.segment_id == segment_id, Translation.status == "draft")
                .values(status="superseded")
            )
        else:
            await persist.supersede_open_translations(session, segment_id)
        attempt = await persist.next_attempt(session, [segment_id])
        audit_log.record(
            session,
            action="segment.edit",
            user_id=auth.user.id,
            entity_type="segment",
            entity_id=segment_id,
            detail={
                "attempt": attempt,
                "reason": payload.reason,
                "evaluate": payload.evaluate,
            },
        )
        draft = Translation(
            segment_id=segment_id,
            attempt=attempt,
            texte=texte,
            context_hash=previous.context_hash if previous is not None else "",
            idempotency_key=f"human:{segment_id}:{attempt}",
            model="human",
            prompt_version=previous.prompt_version if previous is not None else None,
            bible_version=previous.bible_version if previous is not None else None,
            status="draft" if payload.evaluate else (payload.status or "accepted"),
        )
        session.add(draft)
        await session.flush()
        if payload.evaluate:
            # The draft is committed with the request; the judge then runs
            # outside the request (passes in parallel sessions, logged cost) and
            # writes its verdicts on this same row.
            manager = _manager(request)
            settings = await effective_settings(session, manager.settings)
            gateway = await manager.gateway(f"review-{chapter.work_id}")
            background_tasks.add_task(
                _evaluate_proposal,
                session_factory=request.app.state.session_factory,
                settings=settings,
                models=gateway.models,
                gateway=gateway,
                work_id=chapter.work_id,
                chapter_index=chapter.index,
                segment_id=segment_id,
                texte=texte,
                translation_id=draft.id,
            )
    elif payload.status is not None:
        current = _current_translation(rows)
        if current is None or current.status not in OPEN_STATUSES:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="aucune traduction finale à marquer",
            )
        if payload.status == "rejected":
            if current.status != "draft":
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="aucune proposition en attente à écarter",
                )
            current.status = "superseded"
        elif current.status == "draft":
            if not await _has_judge_qa(session, current):
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="proposition non évaluée : verdict du juge absent",
                )
            # Atomic replacement: finals and other drafts inserted in
            # parallel do not survive the promotion (a single current
            # row, invariant 9).
            await session.execute(
                update(Translation)
                .where(
                    Translation.segment_id == segment_id,
                    Translation.status.in_(OPEN_STATUSES),
                    Translation.id != current.id,
                )
                .values(status="superseded")
            )
            current.status = payload.status
        else:
            current.status = payload.status
        audit_log.record(
            session,
            action="segment.mark",
            user_id=auth.user.id,
            entity_type="segment",
            entity_id=segment_id,
            detail={"status": payload.status, "reason": payload.reason},
        )
    await session.flush()
    # The review is part of the real state of the chapter: a `flagged` chapter
    # goes back to `translated` as soon as its flagged segments are accepted (W9).
    await translation_pipeline.sync_chapter_status(session, chapter.work_id, chapter.index)
    await session.commit()
    out = await segment_view(session, segment_id)
    # Read transaction released before the background task: its write must
    # never wait for a lock held by the request session.
    await session.commit()
    return out


@router.post(
    "/segments/{segment_id}/ai-proposal",
    response_model=AiProposalOut,
    dependencies=[Depends(require_csrf)],
)
async def ai_proposal(
    segment_id: str,
    payload: AiProposalRequest,
    request: Request,
    auth: EditorUser,
    session: DbSession,
) -> AiProposalOut:
    """AI proposal of a segment: alternative text **never persisted**.

    The context is that of production (bible, summaries, continuity, scene),
    the prompt is that of the translator role; only the chosen model (active
    instance, valid backend) is substituted, in memory, for this call. No
    `translations` row, no draft, no segment status, no judge:
    the user edits then clicks the existing Propose button to
    persist an evaluated proposal (two-step review, invariant 9).
    """
    _segment, chapter = await _segment_or_404(session, segment_id)
    model_row = await session.get(LlmModel, payload.model)
    if model_row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="modele introuvable")
    if not model_row.active:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="modele inactif : ajoutez-le a l'instance dans l'ecran Modeles",
        )
    backend = await session.get(LlmBackend, model_row.backend_id)
    if backend is None or not backend.enabled:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="backend indisponible pour ce modele",
        )
    manager = _manager(request)
    models = await effective_models(session)
    base_cfg = models.get("translator")
    thinking, effort, budget, fallback, note, allow_escalation = _proposal_reasoning(
        model_row.reasoning_options, base_cfg
    )
    # Override in memory only: the stored configuration of the translator
    # role is never modified (D-M1/D-M12). The escalation ladder is
    # removed when the chosen profile does not carry `reasoning_effort`: never an
    # incompatible lever, even via window escalation (C2.2).
    translator_cfg = replace(
        base_cfg,
        model=model_row.model_name,
        backend_id=model_row.backend_id,
        thinking=thinking,
        reasoning_effort=effort,
        reasoning_budget=budget,
        effort_ladder=base_cfg.effort_ladder if allow_escalation else (),
    )
    work = await persist.load_work(session, chapter.work_id)
    if work is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="oeuvre introuvable")
    bible = await persist.load_bible(session, work.id)
    if bible is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"bible introuvable pour l'oeuvre {work.id} (pre-passe requis)",
        )
    alias_index = AliasIndex([(a.alias_form, a.entity_id) for a in bible.aliases])
    chapter_ir = next(c for c in work.chapters if c.index == chapter.index)
    segment_ir = next(s for s in chapter_ir.segments if s.id == segment_id)
    settings = await effective_settings(session, manager.settings)
    # Write boundary: no transaction open during the LLM
    # call(s) (the helper also commits before the scene analysis).
    await session.commit()
    gateway = await manager.gateway(
        f"review-ai-proposal-{segment_id}-{uuid.uuid4().hex[:12]}"
    )
    try:
        proposal = await translation_pipeline.propose_segment(
            session,
            work,
            bible,
            alias_index,
            chapter_ir,
            segment_ir,
            gateway=gateway,
            settings=settings,
            translator_cfg=translator_cfg,
            model_id=model_row.id,
            model_label=f"{backend.name} - {model_row.model_name}",
            prompt_version=settings.prompts_version,
            reasoning_fallback=fallback,
            reasoning_note=note,
        )
    except LlmError as exc:
        await session.rollback()
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc
    audit_log.record(
        session,
        action="segment.ai_proposal",
        user_id=auth.user.id,
        entity_type="segment",
        entity_id=segment_id,
        detail={
            "model": model_row.model_name,
            "model_id": model_row.id,
            "thinking": proposal.thinking,
            "reasoning_fallback": proposal.reasoning_fallback,
            "cached": proposal.cached,
        },
    )
    await session.commit()
    return AiProposalOut(
        text=proposal.text,
        model=proposal.model,
        model_label=proposal.model_label,
        latency_ms=proposal.latency_ms,
        cost_usd=proposal.cost_usd,
        thinking=proposal.thinking,
        cached=proposal.cached,
        reasoning_fallback=proposal.reasoning_fallback,
        reasoning_note=proposal.reasoning_note,
    )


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
    current = _current_translation(rows)
    qa_rows: list[QaOut] = []
    original_qa: list[QaOut] = []
    if current is not None:
        qa_rows = await _qa_outs(session, current, segment_id=seg.id)
        original_qa = await _original_qa_out(session, rows, current)
    return SegmentOut(
        id=seg.id,
        index=seg.index,
        type=seg.type,
        source_text=seg.source_text,
        char_count=seg.char_count,
        translation=_translation_out(current) if current is not None else None,
        history=[_translation_out(r) for r in rows],
        qa=qa_rows,
        original_qa=original_qa,
        flag_reasons=build_flag_reasons(
            current.status if current is not None else None,
            qa_rows,
            segment_id=seg.id,
        ),
        flag_severity=derive_flag_severity(
            current.status if current is not None else None,
            qa_rows,
            segment_id=seg.id,
        ),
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
    """Targeted re-translation of a segment: new bounded translation job."""
    seg, chapter = await _segment_or_404(session, segment_id)
    manager = _manager(request)
    # Release the read transaction before executing the job in its own
    # sessions; the view re-read afterwards sees exactly the committed rows.
    await session.commit()
    job = await _run_translation_job(
        manager,
        chapter.work_id,
        {"force": True, "only_chapters": [chapter.index], "segment_ids": [seg.id]},
        auth.user.username,
    )
    if (job.result or {}).get("missing"):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail="segment hors IR (re-traduction impossible)"
        )
    audit_log.record(
        session,
        action="segment.retranslate",
        user_id=auth.user.id,
        entity_type="segment",
        entity_id=segment_id,
        detail={"job_id": job.id},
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
    """Re-translation of a chapter: `force` = new attempts, otherwise only the `stale` ones."""
    manager = _manager(request)
    work = await persist.load_work(session, work_id)
    if work is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="œuvre introuvable")
    chapter = next((c for c in work.chapters if c.index == chapter_index), None)
    if chapter is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="chapitre introuvable")

    await session.commit()
    if payload.force:
        forced_job = await _run_translation_job(
            manager,
            work_id,
            {"force": True, "only_chapters": [chapter_index]},
            auth.user.username,
        )
        audit_log.record(
            session,
            action="chapter.retranslate",
            user_id=auth.user.id,
            entity_type="chapter",
            entity_id=f"{work_id}.c{chapter_index:04d}",
            detail={"force": True, "job_id": forced_job.id},
        )
        await session.commit()
        return await list_segments(request, work_id, chapter_index, auth, session)
    try:
        job = await manager.start(
            work_id,
            "translate",
            params={"only_chapters": [chapter_index]},
            triggered_by=auth.user.username,
        )
    except JobError as exc:
        raise _guard_error(exc) from exc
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
    bible, index, _, _ = await bible_inputs(
        session, work_id, await effective_settings(session, _manager(request).settings)
    )
    result = await arc_audit.audit_work(session, work_id, bible, index)
    return [
        AuditFindingOut(
            kind=f.kind,
            severity=f.severity,
            entity_id=f.entity_id,
            segment_id=f.segment_id,
            details=f.details,
        )
        for f in result.findings
    ]


@router.get(
    "/works/{work_id}/audit/history",
    response_model=list[AuditFindingRecordOut],
)
async def get_audit_history(
    work_id: str,
    auth: Viewer,
    session: DbSession,
    limit: int = 500,
) -> list[AuditFindingRecordOut]:
    """Persisted audit rounds (G-1), most recent first.

    The live audit view (`/audit`) recomputes the current state **without**
    LLM call; this route reads the append-only trace of the rounds
    audit -> targeted re-translation -> re-audit, with their severity (G-4) and their
    status (`open`, `reported`, `repaired`, `remaining`). No write.
    """
    del auth
    if await session.get(Work, work_id) is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="œuvre introuvable")
    bounded = max(1, min(int(limit), 2000))
    rows = (
        (
            await session.execute(
                select(AuditFindingRow)
                .where(AuditFindingRow.work_id == work_id)
                .order_by(AuditFindingRow.round.desc(), AuditFindingRow.id)
                .limit(bounded)
            )
        )
        .scalars()
        .all()
    )
    return [AuditFindingRecordOut.model_validate(row) for row in rows]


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
    """Mark `stale` the translations whose `context_hash` changed (invariant 6).

    The scan (re-reading the windows and recomputing the hash) is **read
    only** and can be long: it runs before the write lock, then the
    read transaction is closed. The short critical section acquires the
    `works` row lock (same lock as job creation), revalidates the
    guards, then marks the chapters in committed batches (`mark_stale`). An
    interruption leaves a `stale` prefix: the resume is idempotent, the
    already `stale` rows are no longer final and the others remain to be marked.
    """
    manager = _manager(request)
    bible, index, translator_cfg, prompt_version = await bible_inputs(
        session, work_id, await effective_settings(session, manager.settings)
    )
    # Read-only scan: do not hold the SQLite write lock during the
    # hash replay. Commit to close the snapshot before writing (avoids a
    # stale transaction upgrade if another writer committed).
    stale = await invalidation.find_stale_chapters(
        session, work_id, bible, index, translator_cfg, prompt_version
    )
    await session.commit()
    # Short write critical section: `works` lock (re-acquired per batch
    # in `mark_stale`), guards revalidated under the lock, then marking.
    await _lock_review_write(manager, session, work_id)
    count = 0
    if stale:
        await invalidation.mark_stale(
            session,
            work_id,
            stale,
            batch_commit=True,
            lock_work=True,
        )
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
    try:
        job = await manager.start(
            work_id,
            "export",
            params={
                "glossary": payload.glossary,
                "notes": payload.notes,
                "output_dir": payload.output_dir,
            },
            triggered_by=auth.user.username,
        )
    except JobError as exc:
        raise _guard_error(exc) from exc
    audit_log.record(
        session,
        action="work.export",
        user_id=auth.user.id,
        entity_type="job",
        entity_id=str(job.id),
        detail={"work_id": work_id},
    )
    return JobOut.model_validate(job)


@router.get(
    "/works/{work_id}/glossary-export",
    response_model=GlossaryExportOut,
)
async def glossary_export(
    work_id: str,
    auth: Viewer,
    session: DbSession,
) -> dict[str, Any]:
    """Export (S12.2): inherited glossary, read-only, no impact on the hashes."""
    del auth
    try:
        export = await build_glossary(session, work_id)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)
        ) from exc
    return export.as_dict()


def encode_artifact_id(path: str | Path, artifacts_dir: str | Path) -> str:
    """Artifact identifier: path relative to the artifact store, encoded (no arbitrary read)."""
    return artifact_id(path, artifacts_dir)


@router.get("/artifacts/{artifact_id}")
async def download_artifact(
    artifact_id: str,
    request: Request,
    auth: Viewer,
    session: DbSession,
) -> FileResponse:
    del auth
    settings = await effective_settings(session, _manager(request).settings)
    artifacts_dir = Path(settings.artifacts_dir).resolve()
    try:
        rel = Path(base64.urlsafe_b64decode(artifact_id.encode("ascii")).decode("utf-8"))
        target = (artifacts_dir / rel).resolve()
        target.relative_to(artifacts_dir)
    except Exception as exc:  # noqa: BLE001 - invalid identifier or path outside the store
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
