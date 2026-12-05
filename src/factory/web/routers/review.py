"""Webui : relecture des traductions, audit de cohérence, export (W4, écrans §4 5–7)."""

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
from factory.llm.artifacts import artifact_id
from factory.llm.client import LlmError, LlmGateway
from factory.llm.config_store import effective_models, effective_settings
from factory.llm.roles import ModelsConfig, RoleConfig
from factory.models.bible import Bible
from factory.orchestration.manager import InvalidJobState, JobError, JobManager
from factory.qa import routing
from factory.translation import pipeline as translation_pipeline
from factory.web import audit as audit_log
from factory.web.deps import AuthContext, get_auth, get_session, require_csrf, require_role
from factory.web.flag_reasons import build_flag_reasons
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

#: Statuts ouverts/finaux : ensemble unique défini par la persistance
#: (`persist.OPEN_STATUSES`) — jamais réécrit ici (invariant 9).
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


def _proposal_reasoning(
    options: dict[str, Any] | None, base: RoleConfig
) -> tuple[bool | None, str | None, int | None, bool, str | None, bool]:
    """Leviers de raisonnement compatibles avec le profil publie du modele choisi.

    Retourne ``(thinking, effort, budget, fallback, note, allow_escalation)``.
    Le role traducteur stocke garde ses parametres : l'override vit seulement
    pour l'appel de proposition. Si un levier configure n'est pas supporte par
    le profil (`toggle`, `effort`, `budget_tokens`), on ne l'envoie jamais : la
    proposition part **sans raisonnement** et `fallback` le dit dans la reponse.
    `allow_escalation` reste faux hors profil `effort`/libre, pour ne pas
    reintroduire un `reasoning_effort` par l'escalade de fenetre (C2.2).
    """
    if base.thinking is False:
        return False, None, None, False, None, False
    has_levers = (
        base.thinking is not None
        or base.reasoning_effort is not None
        or base.reasoning_budget is not None
    )
    if not isinstance(options, dict) or options.get("type") is None:
        return (
            False,
            None,
            None,
            has_levers,
            (
                "profil de raisonnement non publie, proposition sans raisonnement"
                if has_levers
                else None
            ),
            False,
        )
    profile_type = options.get("type")
    if profile_type == "toggle":
        if base.reasoning_effort is not None or base.reasoning_budget is not None:
            return (
                False,
                None,
                None,
                True,
                "profil toggle : effort/budget incompatibles, proposition sans raisonnement",
                False,
            )
        return base.thinking, None, None, False, None, False
    if profile_type == "effort":
        if base.reasoning_budget is not None:
            return (
                False,
                None,
                None,
                True,
                "profil effort : budget incompatible, proposition sans raisonnement",
                False,
            )
        values = options.get("values")
        if (
            base.reasoning_effort is not None
            and isinstance(values, list)
            and values
            and base.reasoning_effort not in values
        ):
            return (
                False,
                None,
                None,
                True,
                "palier hors profil publie, proposition sans raisonnement",
                False,
            )
        return base.thinking, base.reasoning_effort, None, False, None, True
    if profile_type == "budget_tokens":
        if base.reasoning_effort is not None:
            return (
                False,
                None,
                None,
                True,
                "profil budget_tokens : effort incompatible, proposition sans raisonnement",
                False,
            )
        low = options.get("min")
        high = options.get("max")
        budget = base.reasoning_budget
        if budget is not None and (
            (isinstance(low, int) and budget < low)
            or (isinstance(high, int) and budget > high)
        ):
            return (
                False,
                None,
                None,
                True,
                "budget hors bornes publiees, proposition sans raisonnement",
                False,
            )
        return base.thinking, None, budget, False, None, False
    return (
        False,
        None,
        None,
        has_levers,
        (
            "profil de raisonnement inconnu, proposition sans raisonnement"
            if has_levers
            else None
        ),
        False,
    )


async def _ensure_launch_allowed(
    manager: JobManager, session: AsyncSession, work_id: str, stage: str
) -> None:
    """Garde d'exécution des écritures hors job (BF-06) : mêmes règles que `start()`.

    Re-traduction depuis la relecture, export direct : archivage, budget et jobs
    actifs s'appliquent **quel que soit le bouton** utilisé dans l'UI — aucun
    contournement des gardes de l'orchestrateur.
    """
    try:
        await manager.ensure_launch_allowed(session, work_id, stage)
    except JobError as exc:
        raise _guard_error(exc) from exc


async def _lock_review_write(manager: JobManager, session: AsyncSession, work_id: str) -> None:
    """Sérialise une écriture de relecture avec les jobs et les autres éditions.

    Le même verrou de ligne que `create_job` est acquis avant les gardes et la
    lecture de la traduction courante. Il reste détenu jusqu'au commit : une
    édition concurrente ne peut plus valider un `expected_translation_id`
    périmé entre le contrôle et la supersession (BF-06/BF-12).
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
    """Exécute une re-traduction **dans un vrai job** et attend son résultat.

    Le verrou, l'archivage, le budget, les checkpoints et la récupération sont
    ainsi identiques à ceux du pipeline pendant toute l'opération (BF-06).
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
    """Traduction courante : la proposition en attente (brouillon) si elle existe,
    sinon la plus haute tentative finale, puis la plus récente.

    Le brouillon est repêché où qu'il soit dans l'ordre : une finale insérée en
    parallèle (re-traduction, tentative plus haute) ne peut pas le rendre
    invisible et le laisser orphelin (invariant 9).
    """
    if not rows:
        return None
    draft = next((r for r in rows if r.status == "draft"), None)
    if draft is not None:
        return draft
    finals = [r for r in rows if r.status in FINAL_STATUSES]
    return finals[0] if finals else rows[0]


def _baseline_translation(rows: Sequence[Translation]) -> Translation | None:
    """Traduction **remplacée** par une proposition : la ligne finale ouverte,
    sinon la plus haute tentative non-brouillon (l'historique supplanté).

    Les brouillons sont exclus : la proposition courante ne peut pas être sa
    propre référence de comparaison.
    """
    candidates = [r for r in rows if r.status != "draft"]
    finals = [r for r in candidates if r.status in FINAL_STATUSES]
    return finals[0] if finals else (candidates[0] if candidates else None)


async def _qa_rows_for_translation(session: AsyncSession, row: Translation) -> list[QaResult]:
    """QA de la ligne ou de la fenêtre — déléguée à `persist.qa_rows_for_translation` (BF-10)."""
    return await persist.qa_rows_for_translation(session, row)


async def _qa_outs(
    session: AsyncSession, row: Translation, *, segment_id: str | None = None
) -> list[QaOut]:
    """Résultats QA de la ligne courante, partagés par sa publication.

    `segment_id` (B-3) restreint les issues du juge de l'enveloppe à celles
    localisées sur ce segment — « ses propres issues », **en plus** de la QA
    partagée (contrôles déterministes, score, verdict de fenêtre) qui reste
    entière.
    """
    outs = [QaOut.model_validate(q) for q in await _qa_rows_for_translation(session, row)]
    if segment_id is None:
        return outs
    return [_segment_issues(out, segment_id) for out in outs]


def _segment_issues(out: QaOut, segment_id: str) -> QaOut:
    """Issues du juge d'une QA, restreintes à un segment (B-3, filtrage `segment_id`)."""
    if out.kind != "judge" or not isinstance(out.checks, dict):
        return out
    issues = out.checks.get("issues")
    if not isinstance(issues, list):
        return out
    kept = [i for i in issues if isinstance(i, dict) and i.get("segment_id") == segment_id]
    return out.model_copy(update={"checks": {**out.checks, "issues": kept}})


async def _original_qa_out(
    session: AsyncSession, rows: Sequence[Translation], current: Translation
) -> list[QaOut]:
    """QA de la ligne **remplacée** par la proposition courante (comparaison).

    Vide hors proposition en attente : la comparaison des scores n'existe que
    pour un brouillon, contre la ligne qu'il remplacera à la promotion. Les deux
    côtés sont des évaluations **par segment** (B-3) : un score écrit sous un
    **autre protocole** (`score_version` ≠
    `qa/routing.SEGMENT_SCORE_VERSION`) est masqué (`score=None`) : jamais de
    comparaison entre deux versions de score — la valeur reste en base,
    `score_version` l'explique aux lecteurs de provenance.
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
    """État de l'évaluation juge : `clean`, `unavailable` ou `absent`.

    Un juge **indisponible** (marque bornée `unavailable` dans la charge QA) est
    distinct d'un verdict propre : il compte comme évaluation effectuée (le
    brouillon reste promouvable) mais l'interface doit l'afficher comme tel —
    jamais comme un score `1.0` ou une absence d'issue.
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
    """La publication courante a-t-elle été évaluée par le juge (verdict ou indisponibilité) ?"""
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
    """Vue bilingue : source + dernière traduction + historique + résultats QA.

    J4 (plan §2.3) : chaque ligne porte `prompt_outdated` — « produit par une
    version antérieure du prompt » quand son empreinte de contenu sort des
    empreintes effectives courantes (traduction/réparation)."""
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
                    current.status if current is not None else None, qa_rows
                ),
            )
        )
    return result


async def _current_prompt_fingerprints(
    request: Request, session: AsyncSession, work_id: str
) -> set[str] | None:
    """Empreintes des prompts effectifs courants de l'œuvre (J4).

    `None` = indéterminé (œuvre ou prompt introuvable) : aucun drapeau n'est
    posé — jamais d'invention de provenance."""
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
    """Notes d'auteur du chapitre (E-5) : paratexte retiré à l'ingestion, trace."""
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
    """Édition humaine du texte d'une note d'auteur (la cause reste immuable)."""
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
    """Retrait d'une note d'auteur (décision humaine tracée — E-5)."""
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
    """Sonde légère : propositions (brouillons) du chapitre et leur évaluation.

    La relecture interroge ceci pour attendre le verdict du juge au lieu de
    recharger la vue bilingue entière (segments + historique + QA) en boucle.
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
    """Bible courante de l'œuvre (vide si la pré-passe n'a pas encore tournée).

    Chargement allégé (entités, alias, décisions) : le matching d'expressions n'a
    pas besoin des résumés, faits et règles d'appel de `load_bible`.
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
    """Expressions détectées dans `text` (matching exact, invariant 3), par première apparition."""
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
    """Résout une expression texte vers l'entité de la bible (alias exact ou forme canonique)."""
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
    """Expressions du segment source + décision de terminologie courante (relecture)."""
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
    """Page d'occurrences (ordre stable chapitre/segment) et total exact.

    Le préfiltre SQL reste large (sous-chaîne) ; c'est `keep` qui tranche avec le
    matching exact des expressions — jamais la casse approximative du `LIKE` ni
    une occurrence attribuée à une autre entité. Le filtre s'applique **avant**
    la fenêtre `offset`/`limit` et avant le comptage : le total n'annonce que
    des occurrences réelles et une page ne peut pas revenir trouée tant qu'il en
    reste. Balayage par lots pour borner la mémoire ; le tri par fenêtre ne
    porte que sur les segments de l'œuvre.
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
    """Contexte d'utilisation d'une expression dans l'œuvre (relecture W9).

    - `entity_id` : segments où un alias de l'entité apparaît (index
      `segment_terms`, repli sur le texte source si l'index est vide) ;
    - `q` : segments dont la source contient l'expression (texte libre).

    Résultats plafonnés (`limit`, `offset`) dans un ordre stable (chapitre,
    segment). Le matching reste celui de `segment_expressions` (alias
    Aho-Corasick) : la liste des usages et la liste des expressions d'un segment
    ne peuvent pas diverger.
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
            # Index `segment_terms` vide (chapitre non traduit, édition d'alias) :
            # repli déterministe sur le texte source — préfiltre borné aux formes
            # les plus fréquentes, puis attribution exacte par l'automate.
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
    """Évalue — best effort — le texte original remplacé par une proposition.

    Même protocole que la proposition (`evaluate_candidate` : déterministe +
    juge, même grille) : les deux scores sont comparables en relecture
    (`SegmentOut.original_qa`) — et seulement à **même `score_version`**
    (migration `0021`), la comparaison masquant les autres protocoles.
    Évaluation sautée quand la ligne remplacée a
    déjà un verdict du juge (jamais de double évaluation). Une panne ici
    n'empêche jamais l'évaluation de la proposition et ne révoque rien ;
    l'**annulation**, elle, remonte à l'appelant : `_evaluate_proposal` révoque
    alors le brouillon et ne lance aucun appel LLM derrière l'annulation.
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
    """Évalue une proposition hors requête HTTP (déterministe + juge).

    Les verdicts atterrissent dans `qa_results` sur le brouillon ; toute panne
    **ou annulation** (arrêt du service pendant l'évaluation) révoque celui-ci
    (jamais de proposition orpheline promouvable) et reste journalisée côté
    serveur. Si l'annulation empêche la révocation, `revoke_unevaluated_drafts`
    (au démarrage) replie les brouillons restés sans verdict.

    Le texte original remplacé est évalué **d'abord** (même protocole) : quand
    le verdict de la proposition apparaît — la sonde `proposals` déclenche un
    rechargement — la comparaison des scores est déjà en base. Son évaluation
    n'avale que ses propres fautes (`Exception`) : une annulation pendant cette
    phase remonte au présent bloc et déclenche la même révocation — jamais
    d'appel LLM derrière une annulation.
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
            # Révocation annulée elle aussi (arrêt en cours) : le balayage de
            # démarrage (`revoke_unevaluated_drafts`) s'en charge.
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
    """Édition humaine (`attempt = max + 1`, `model="human"`) ou marquage de la traduction courante.

    Relecture en deux temps (W9) : `texte` + `evaluate=true` crée une
    **proposition** (`status="draft"`) soumise au juge (déterministe + MQM,
    famille différente du traducteur), puis `status="accepted"|"flagged"`
    **promeut** la proposition — l'ancienne finale est remplacée. La promotion
    exige un verdict ; `status="rejected"` écarte la proposition. L'évaluation
    tourne hors requête : la réponse n'attend jamais les appels LLM. Sans
    `evaluate`, l'édition reste directe (acceptée d'emblée).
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
    # Verrou de travail pris **avant** la lecture de la ligne courante : le
    # contrôle d'identifiant et la supersession sont dans la même section critique.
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
    # Verrou optimiste (BF-12) : l'identifiant affiché par l'utilisateur doit
    # être celui de la ligne courante — un conflit est levé **avant** toute
    # supersession, jamais d'écrasement silencieux d'une version plus récente.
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
            # Pré-passe requise (le juge a besoin de la terminologie) : sonde
            # légère sur les entités — jamais un chargement complet de bible.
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
        # Une proposition ne remplace rien : seule une proposition précédente est
        # supplantée (la finale reste courante jusqu'à la promotion). Une édition
        # directe remplace au contraire chaque ligne ouverte (invariant 9).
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
            # Le brouillon est committé avec la requête ; le juge tourne ensuite
            # hors requête (passes en sessions parallèles, coût journalisé) et
            # écrit ses verdicts sur cette même ligne.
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
            # Remplacement atomique : finales et autres brouillons insérés en
            # parallèle ne survivent pas à la promotion (une seule ligne
            # courante, invariant 9).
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
    # La relecture fait partie de l'état réel du chapitre : un chapitre `flagged`
    # repasse `translated` dès que ses segments flaggués sont acceptés (W9).
    await translation_pipeline.sync_chapter_status(session, chapter.work_id, chapter.index)
    await session.commit()
    out = await segment_view(session, segment_id)
    # Transaction de lecture libérée avant la tâche de fond : son écriture ne
    # doit jamais attendre un verrou détenu par la session de la requête.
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
    """Proposition IA d'un segment : texte alternatif **jamais persiste**.

    Le contexte est celui de la production (bible, resumes, continuite, scene),
    le prompt est celui du role traducteur ; seul le modele choisi (instance
    active, backend valide) est substitue, en memoire, pour cet appel. Aucune
    ligne `translations`, aucun brouillon, aucun statut de segment, aucun juge :
    l'utilisateur edite puis clique sur le bouton Propose existant pour
    persister une proposition evaluee (relecture en deux temps, invariant 9).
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
    # Override en memoire uniquement : la configuration stockee du role
    # traducteur n'est jamais modifiee (D-M1/D-M12). L'echelle d'escalade est
    # retiree quand le profil choisi ne porte pas `reasoning_effort` : jamais de
    # levier incompatible, meme via l'escalade de fenetre (C2.2).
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
    # Frontiere d'ecriture : aucune transaction ouverte pendant le ou les
    # appels LLM (le helper commite aussi avant l'analyse de scene).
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
            current.status if current is not None else None, qa_rows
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
    """Re-traduction ciblée d'un segment : nouveau job de traduction borné."""
    seg, chapter = await _segment_or_404(session, segment_id)
    manager = _manager(request)
    # Libère la transaction de lecture avant l'exécution du job dans ses propres
    # sessions ; la vue relue ensuite voit exactement les lignes commitées.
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
    """Re-traduction d'un chapitre : `force` = nouvelles tentatives, sinon seulement le `stale`."""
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
    """Rondes d'audit persistées (G-1), les plus récentes d'abord.

    La vue d'audit en direct (`/audit`) recalcule l'état courant **sans**
    appel LLM ; cette route lit la trace append-only des rondes
    audit → re-traduction ciblée → ré-audit, avec leur gravité (G-4) et leur
    statut (`open`, `reported`, `repaired`, `remaining`). Aucune écriture.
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
    """Marque `stale` les traductions dont le `context_hash` a change (invariant 6).

    Le balayage (relecture des fenetres et recalcul des hash) est **lecture
    seule** et peut etre long : il tourne avant le verrou d'ecriture, puis la
    transaction de lecture est close. La section critique courte acquiert le
    verrou de ligne `works` (meme verrou que la creation de jobs), revalide les
    gardes, puis marque les chapitres par lots commites (`mark_stale`). Une
    interruption laisse un prefixe `stale` : la reprise est idempotente, les
    lignes deja `stale` ne sont plus finales et les autres restent a marquer.
    """
    manager = _manager(request)
    bible, index, translator_cfg, prompt_version = await bible_inputs(
        session, work_id, await effective_settings(session, manager.settings)
    )
    # Scan lecture seule : ne pas tenir le verrou d'ecriture SQLite pendant le
    # replay des hash. Commit pour clore le snapshot avant d'ecrire (evite une
    # mise a niveau de transaction perimee si un autre ecrivain a commite).
    stale = await invalidation.find_stale_chapters(
        session, work_id, bible, index, translator_cfg, prompt_version
    )
    await session.commit()
    # Section critique d'ecriture courte : verrou `works` (re-acquis par lot
    # dans `mark_stale`), gardes revalidees sous le verrou, puis marquage.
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


def encode_artifact_id(path: str | Path, artifacts_dir: str | Path) -> str:
    """Identifiant d'artefact : chemin relatif au dépôt d'artefacts, encodé (pas de lecture arbitraire)."""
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
