"""Webui : analytics de l'instance (W7) - `GET /api/analytics`.

Lecture seule, reservee aux comptes `reader`+ (401 sans session). Aucune
ecriture, aucun appel LLM, aucun acces reseau : uniquement des agregats SQL.

Conventions de mesure :

- **volumes** : totaux **all-time** (oeuvres, chapitres, segments, entites),
  explicitement etiquetes `scope="all-time"` et jamais filtres par `days` ;
- **qualite, cout, debit** : tables horodatees (`translations`, `qa_results`,
  `llm_calls`, `jobs`, `runs`) filtrees par la fenetre `days` (defaut 30,
  `0` = tout l'historique) ;
- `work_id` restreint **toutes** les tables scopees a l'oeuvre (404 si
  inconnue), y compris les appels LLM (jointure sur le prefixe de run) ;
- seuls des agregats sont lus : jamais une ligne par segment, jamais de prompt,
  de cle, d'en-tete ou de texte d'histoire.

Les pourcentages sont calcules serveur, 0.0 quand le denominateur est nul.

`POST /api/analytics/reset` (editeur+, CSRF) supprime l'historique de
`llm_calls` (toute l'instance ou une oeuvre) ; la provenance du pipeline
(runs, jobs, segments, traductions) reste intacte.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from sqlalchemy import distinct, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from factory.db import persist
from factory.db.orm import (
    Alias as AliasRow,
)
from factory.db.orm import (
    Chapter as ChapterRow,
)
from factory.db.orm import (
    Entity as EntityRow,
)
from factory.db.orm import (
    Job as JobRow,
)
from factory.db.orm import (
    LlmCall as LlmCallRow,
)
from factory.db.orm import (
    QaResult as QaResultRow,
)
from factory.db.orm import (
    Run as RunRow,
)
from factory.db.orm import (
    Segment as SegmentRow,
)
from factory.db.orm import (
    TermDecision as TermDecisionRow,
)
from factory.db.orm import (
    Translation as TranslationRow,
)
from factory.db.orm import (
    Work as WorkRow,
)
from factory.db.orm import (
    utcnow,
)
from factory.llm.model_switches import collect_model_switches
from factory.web import audit, budgetstate
from factory.web.deps import AuthContext, get_auth, get_session, require_csrf, require_role
from factory.web.schemas import (
    AnalyticsChapterVolumesOut,
    AnalyticsCostBreakdownOut,
    AnalyticsCostOut,
    AnalyticsCostTotalsOut,
    AnalyticsEntityVolumesOut,
    AnalyticsFailedJobOut,
    AnalyticsJobsOut,
    AnalyticsModelSwitchOut,
    AnalyticsOut,
    AnalyticsQaQualityOut,
    AnalyticsQualityOut,
    AnalyticsResetIn,
    AnalyticsResetOut,
    AnalyticsRunOut,
    AnalyticsRunsOut,
    AnalyticsSecondChanceOut,
    AnalyticsSegmentVolumesOut,
    AnalyticsThroughputOut,
    AnalyticsTranslationQualityOut,
    AnalyticsVolumesOut,
    AnalyticsWindowOut,
    AnalyticsWorkRefOut,
    AnalyticsWorkVolumesOut,
    Role,
)

router = APIRouter(prefix="/api", tags=["analytics"])

Viewer = Annotated[AuthContext, Depends(get_auth)]
EditorUser = Annotated[AuthContext, Depends(require_role(Role.EDITOR))]
DbSession = Annotated[AsyncSession, Depends(get_session)]

DEFAULT_DAYS = 30
MAX_DAYS = 3650
FAILED_JOBS_LIMIT = 5
RECENT_RUNS_LIMIT = 5
ERROR_SUMMARY_MAX = 240
RUN_PREFIXES = ("prepass-", "translate-", "bench-", "retranslate-", "synonyms-")
# Runs attribues a une oeuvre (pipeline, renommage, evaluation).
WORK_RUN_PREFIXES = (
    "prepass-",
    "translate-",
    "seam-",
    "retranslate-",
    "review-",
    "audit-",
    "rename-",
    "bench-",
    "synonyms-",
    "repair-eval-",
)
_SECRET_RE = re.compile(
    r"(?i)\b(?:api[_-]?key|authorization|bearer|password|secret|token)\b"
    r"(?:\s*[:=]\s*|\s+)\S+"
)
_SK_RE = re.compile(r"\bsk-[A-Za-z0-9_\-]{6,}\b")
OPEN_STATUSES = ("accepted", "flagged", "draft")
FINAL_STATUSES = ("accepted", "flagged")
SECOND_CHANCE_ROLE = "second_chance_translator"
JOB_SUCCEEDED = "done"
JOB_FAILED = "failed"
JOB_CANCELED = "canceled"


def _pct(part: int, total: int) -> float:
    """Pourcentage borne, 0.0 quand le denominateur est nul."""
    return (100.0 * part / total) if total else 0.0


def _window(days: int) -> AnalyticsWindowOut:
    until = utcnow()
    if days == 0:
        return AnalyticsWindowOut(days=0, all_time=True, since=None, until=until)
    return AnalyticsWindowOut(days=days, all_time=False, since=until - timedelta(days=days), until=until)


def _run_scope(work_id: str) -> Any:
    return or_(*[RunRow.id.startswith(f"{prefix}{work_id}", autoescape=True) for prefix in RUN_PREFIXES])


def _work_call_scope(work_id: str) -> Any:
    run_clauses: list[Any] = []
    for prefix in WORK_RUN_PREFIXES:
        base = f"{prefix}{work_id}"
        run_clauses.append(LlmCallRow.run_id == base)
        run_clauses.append(LlmCallRow.run_id.startswith(f"{base}#", autoescape=True))
    return or_(
        *run_clauses,
        LlmCallRow.job_id.in_(select(JobRow.id).where(JobRow.work_id == work_id)),
        LlmCallRow.chapter_id.in_(select(ChapterRow.id).where(ChapterRow.work_id == work_id)),
    )


async def _delete_calls(session: AsyncSession, condition: Any | None) -> int:
    """Supprime les `llm_calls` par lots commites (verrou SQLite relache).

    Delegue a `persist.delete_llm_calls` : la session de la requete est commitee
    par lots, puis l'audit du reset est commite par l'appelant.
    """
    return await persist.delete_llm_calls(session, condition)


def _error_summary(raw: str | None) -> str | None:
    """Message d'echec borne, secret-redige et limite a 240 caracteres."""
    if not raw:
        return None
    text = " ".join(raw.split())
    text = _SECRET_RE.sub("[redacted]", text)
    text = _SK_RE.sub("[redacted]", text)
    if len(text) <= ERROR_SUMMARY_MAX:
        return text
    return f"{text[:ERROR_SUMMARY_MAX]}..."


async def _run_out(session: AsyncSession, row: RunRow) -> AnalyticsRunOut:
    report = await collect_model_switches(session, run_id=row.id)
    return AnalyticsRunOut(
        id=row.id,
        started_at=row.started_at,
        finished_at=row.finished_at,
        status=row.status,
        prompts_version=row.prompts_version,
        bible_version=row.bible_version,
        git_commit=row.git_commit,
        effective_model_switches=report.count,
        model_switch_by_phase=report.by_phase(),
        model_switch_events=[
            AnalyticsModelSwitchOut(
                role=event.role,
                from_model=event.from_model,
                to_model=event.to_model,
                call_id=event.call_id,
                run_id=event.run_id,
                phase=event.phase,
                timestamp=event.timestamp,
            )
            for event in report.events
        ],
    )


async def _scalar_int(session: AsyncSession, stmt: Any) -> int:
    return int((await session.execute(stmt)).scalar_one())


def _translation_query(work_id: str | None, since: datetime | None) -> Any:
    stmt = select(TranslationRow.status, func.count(TranslationRow.id))
    if work_id:
        stmt = (
            stmt.join(SegmentRow, SegmentRow.id == TranslationRow.segment_id)
            .join(ChapterRow, ChapterRow.id == SegmentRow.chapter_id)
            .where(ChapterRow.work_id == work_id)
        )
    if since is not None:
        stmt = stmt.where(TranslationRow.created_at >= since)
    return stmt.group_by(TranslationRow.status)


def _current_final_translation_ids() -> Any:
    """Ids de la ligne finale **courante** de chaque segment.

    Plusieurs lignes finales d'un meme segment (anomalie historique ou reprise
    concurrente) ne doivent jamais etre agregees ensemble : la plus recente
    (tentative puis id) est la seule courante.
    """
    ranked = (
        select(
            TranslationRow.id.label("id"),
            func.row_number()
            .over(
                partition_by=TranslationRow.segment_id,
                order_by=(TranslationRow.attempt.desc(), TranslationRow.id.desc()),
            )
            .label("rank"),
        )
        .where(TranslationRow.status.in_(FINAL_STATUSES))
        .subquery()
    )
    return select(ranked.c.id).where(ranked.c.rank == 1)


def _final_translation_query(work_id: str | None, since: datetime | None) -> Any:
    stmt = select(TranslationRow.model, TranslationRow.status, func.count(TranslationRow.id)).where(
        TranslationRow.status.in_(FINAL_STATUSES),
        TranslationRow.id.in_(_current_final_translation_ids()),
    )
    if work_id:
        stmt = (
            stmt.join(SegmentRow, SegmentRow.id == TranslationRow.segment_id)
            .join(ChapterRow, ChapterRow.id == SegmentRow.chapter_id)
            .where(ChapterRow.work_id == work_id)
        )
    if since is not None:
        stmt = stmt.where(TranslationRow.created_at >= since)
    return stmt.group_by(TranslationRow.model, TranslationRow.status)


def _qa_query(column: Any, work_id: str | None, since: datetime | None) -> Any:
    stmt = (
        select(column, func.count(QaResultRow.id))
        .join(TranslationRow, TranslationRow.id == QaResultRow.translation_id)
        # Seuls les verdicts de la traduction finale courante sont agrégés :
        # les QA de lignes `stale` / `superseded` / `draft` décrivent un texte
        # remplacé et ne doivent jamais gonfler le rapport (constat w007).
        .where(
            TranslationRow.status.in_(FINAL_STATUSES),
            TranslationRow.id.in_(_current_final_translation_ids()),
        )
    )
    if work_id:
        stmt = (
            stmt.join(SegmentRow, SegmentRow.id == TranslationRow.segment_id)
            .join(ChapterRow, ChapterRow.id == SegmentRow.chapter_id)
            .where(ChapterRow.work_id == work_id)
        )
    if since is not None:
        stmt = stmt.where(QaResultRow.created_at >= since)
    return stmt.group_by(column)


async def _volumes(session: AsyncSession, work_id: str | None) -> AnalyticsVolumesOut:
    """Volumes all-time : oeuvres, chapitres, segments et entites."""
    work_conditions = [WorkRow.id == work_id] if work_id else []
    works_total = await _scalar_int(session, select(func.count(WorkRow.id)).where(*work_conditions))
    works_archived = await _scalar_int(
        session,
        select(func.count(WorkRow.id)).where(*work_conditions, WorkRow.archived_at.is_not(None)),
    )
    works_active = max(0, works_total - works_archived)

    chapter_conditions = [ChapterRow.work_id == work_id] if work_id else []
    chapter_rows = (
        await session.execute(
            select(ChapterRow.status, func.count(ChapterRow.id))
            .where(*chapter_conditions)
            .group_by(ChapterRow.status)
        )
    ).all()
    chapter_status = {str(k): int(v) for k, v in chapter_rows}
    chapters_total = sum(chapter_status.values())
    chapters_ingested = chapter_status.get("ingested", 0)
    chapters_flagged = chapter_status.get("flagged", 0)
    chapters_stale = chapter_status.get("stale", 0)
    chapters_finalized = chapter_status.get("translated", 0) + chapter_status.get("finalized", 0)
    chapters_translated = chapters_finalized + chapters_flagged

    segment_total_stmt = select(func.count(SegmentRow.id))
    segment_status_stmt = select(
        TranslationRow.status, func.count(distinct(TranslationRow.segment_id))
    ).where(TranslationRow.status.in_(OPEN_STATUSES))
    if work_id:
        segment_total_stmt = segment_total_stmt.join(
            ChapterRow, ChapterRow.id == SegmentRow.chapter_id
        ).where(ChapterRow.work_id == work_id)
        segment_status_stmt = (
            segment_status_stmt.join(SegmentRow, SegmentRow.id == TranslationRow.segment_id)
            .join(ChapterRow, ChapterRow.id == SegmentRow.chapter_id)
            .where(ChapterRow.work_id == work_id)
        )
    segments_total = await _scalar_int(session, segment_total_stmt)
    segment_rows = (await session.execute(segment_status_stmt.group_by(TranslationRow.status))).all()
    segment_status = {str(k): int(v) for k, v in segment_rows}
    segments_finalized = segment_status.get("accepted", 0)
    segments_flagged = segment_status.get("flagged", 0)
    segments_draft = segment_status.get("draft", 0)
    segments_translated = segments_finalized + segments_flagged + segments_draft

    entity_conditions = [EntityRow.work_id == work_id] if work_id else []
    entities_total = await _scalar_int(session, select(func.count(EntityRow.id)).where(*entity_conditions))
    unknown_gender = await _scalar_int(
        session,
        select(func.count(EntityRow.id)).where(
            *entity_conditions,
            or_(
                EntityRow.gender.is_(None),
                EntityRow.gender == "",
                EntityRow.gender == "unknown",
            ),
        ),
    )
    alias_stmt = select(func.count(AliasRow.id))
    decision_stmt = select(func.count(TermDecisionRow.id))
    if work_id:
        alias_stmt = alias_stmt.join(EntityRow, EntityRow.id == AliasRow.entity_id).where(
            EntityRow.work_id == work_id
        )
        decision_stmt = decision_stmt.join(EntityRow, EntityRow.id == TermDecisionRow.entity_id).where(
            EntityRow.work_id == work_id
        )
    aliases_total = await _scalar_int(session, alias_stmt)
    decisions_total = await _scalar_int(session, decision_stmt)

    return AnalyticsVolumesOut(
        works=AnalyticsWorkVolumesOut(total=works_total, archived=works_archived, active=works_active),
        chapters=AnalyticsChapterVolumesOut(
            total=chapters_total,
            ingested=chapters_ingested,
            translated=chapters_translated,
            finalized=chapters_finalized,
            flagged=chapters_flagged,
            stale=chapters_stale,
            translated_pct=_pct(chapters_translated, chapters_total),
            finalized_pct=_pct(chapters_finalized, chapters_total),
        ),
        segments=AnalyticsSegmentVolumesOut(
            total=segments_total,
            translated=segments_translated,
            finalized=segments_finalized,
            flagged=segments_flagged,
            draft=segments_draft,
            coverage_pct=_pct(segments_translated, segments_total),
            finalized_pct=_pct(segments_finalized, segments_total),
        ),
        entities=AnalyticsEntityVolumesOut(
            total=entities_total,
            aliases=aliases_total,
            decisions=decisions_total,
            unknown_gender=unknown_gender,
        ),
    )


async def _second_chance(
    session: AsyncSession, work_id: str | None, since: datetime | None
) -> AnalyticsSecondChanceOut:
    """Taux de reparation de la seconde chance (meme logique que les stats)."""
    call_conditions: list[Any] = [LlmCallRow.role == SECOND_CHANCE_ROLE]
    if since is not None:
        call_conditions.append(LlmCallRow.created_at >= since)
    attempts_stmt = select(func.count(LlmCallRow.id)).where(*call_conditions)
    roots_stmt = select(func.distinct(LlmCallRow.model)).where(*call_conditions)
    if work_id:
        attempts_stmt = attempts_stmt.join(RunRow, RunRow.id == LlmCallRow.run_id).where(_run_scope(work_id))
        roots_stmt = roots_stmt.join(RunRow, RunRow.id == LlmCallRow.run_id).where(_run_scope(work_id))
    attempted = await _scalar_int(session, attempts_stmt)
    sc_roots = {
        str(model).split("|", 1)[0] for model in (await session.execute(roots_stmt)).scalars() if model
    }

    sc_used = sc_repaired = translator_flagged = 0
    for model, row_status, raw in (await session.execute(_final_translation_query(work_id, since))).all():
        n = int(raw)
        is_flagged = row_status == "flagged"
        root = (model or "").split("|", 1)[0]
        if root == "human":
            continue
        if root in sc_roots:
            sc_used += n
            if row_status == "accepted":
                sc_repaired += n
            continue
        if is_flagged:
            translator_flagged += n

    flagged_original = translator_flagged + sc_used
    return AnalyticsSecondChanceOut(
        attempted=attempted,
        repaired=sc_repaired,
        flagged_original=flagged_original,
        repair_pct=_pct(sc_repaired, flagged_original),
    )


async def _quality(session: AsyncSession, work_id: str | None, since: datetime | None) -> AnalyticsQualityOut:
    translation_status = {
        str(k): int(v) for k, v in (await session.execute(_translation_query(work_id, since))).all()
    }
    accepted = translation_status.get("accepted", 0)
    flagged = translation_status.get("flagged", 0)
    draft = translation_status.get("draft", 0)
    rejected = translation_status.get("rejected", 0)
    superseded = translation_status.get("superseded", 0)
    total = sum(translation_status.values())
    performed = accepted + flagged + draft

    verdicts = {
        str(k or "unknown"): int(v)
        for k, v in (await session.execute(_qa_query(QaResultRow.verdict, work_id, since))).all()
    }
    kinds = {
        str(k or "unknown"): int(v)
        for k, v in (await session.execute(_qa_query(QaResultRow.kind, work_id, since))).all()
    }

    return AnalyticsQualityOut(
        translations=AnalyticsTranslationQualityOut(
            total=total,
            accepted=accepted,
            flagged=flagged,
            draft=draft,
            rejected=rejected,
            superseded=superseded,
            performed=performed,
        ),
        flagged_pct=_pct(flagged, performed),
        qa=AnalyticsQaQualityOut(total=sum(kinds.values()), by_verdict=verdicts, by_kind=kinds),
        second_chance=await _second_chance(session, work_id, since),
    )


def _usage_rows(select_columns: list[Any], work_id: str | None, since: datetime | None) -> Any:
    stmt = select(*select_columns)
    if work_id:
        stmt = stmt.join(RunRow, RunRow.id == LlmCallRow.run_id).where(_run_scope(work_id))
    if since is not None:
        stmt = stmt.where(LlmCallRow.created_at >= since)
    return stmt


def _int(value: Any) -> int:
    return int(value or 0)


def _float(value: Any) -> float:
    return float(value or 0.0)


def _usage_breakdown(rows: list[Any]) -> list[AnalyticsCostBreakdownOut]:
    out: list[AnalyticsCostBreakdownOut] = []
    for key, calls, input_tokens, output_tokens, cached, reasoning, cost, avg, peak in rows:
        out.append(
            AnalyticsCostBreakdownOut(
                key=str(key or "unknown"),
                calls=_int(calls),
                input_tokens=_int(input_tokens),
                output_tokens=_int(output_tokens),
                cached_tokens=_int(cached),
                reasoning_tokens=_int(reasoning),
                cost_usd=_float(cost),
                avg_latency_ms=_float(avg),
                max_latency_ms=_int(peak),
            )
        )
    return out


async def _cost(
    session: AsyncSession, settings: Any, work_id: str | None, window: AnalyticsWindowOut
) -> AnalyticsCostOut:
    aggregate_columns = [
        func.count(LlmCallRow.id),
        func.coalesce(func.sum(LlmCallRow.input_tokens), 0),
        func.coalesce(func.sum(LlmCallRow.output_tokens), 0),
        func.coalesce(func.sum(LlmCallRow.cached_tokens), 0),
        func.coalesce(func.sum(LlmCallRow.reasoning_tokens), 0),
        func.coalesce(func.sum(LlmCallRow.cost_usd), 0.0),
        func.coalesce(func.avg(LlmCallRow.latency_ms), 0.0),
        func.coalesce(func.max(LlmCallRow.latency_ms), 0),
    ]
    totals = (await session.execute(_usage_rows(aggregate_columns, work_id, window.since))).one()
    (
        calls,
        input_tokens,
        output_tokens,
        cached_tokens,
        reasoning_tokens,
        cost_usd,
        avg_latency,
        max_latency,
    ) = totals

    async def grouped(column: Any) -> list[AnalyticsCostBreakdownOut]:
        rows = list(
            (
                await session.execute(
                    _usage_rows([column, *aggregate_columns], work_id, window.since)
                    .group_by(column)
                    .order_by(
                        func.coalesce(func.sum(LlmCallRow.cost_usd), 0.0).desc(),
                        func.count(LlmCallRow.id).desc(),
                    )
                )
            ).all()
        )
        return _usage_breakdown(rows)

    budget = await budgetstate.budget_out(session, settings)
    return AnalyticsCostOut(
        window=window,
        totals=AnalyticsCostTotalsOut(
            calls=_int(calls),
            input_tokens=_int(input_tokens),
            output_tokens=_int(output_tokens),
            cached_tokens=_int(cached_tokens),
            reasoning_tokens=_int(reasoning_tokens),
            cost_usd=_float(cost_usd),
            avg_latency_ms=_float(avg_latency),
            max_latency_ms=_int(max_latency),
        ),
        by_role=await grouped(LlmCallRow.role),
        by_model=await grouped(LlmCallRow.model),
        by_backend=await grouped(func.coalesce(LlmCallRow.backend_id, "")),
        budget=budget,
    )


def _duration_seconds(started: datetime, finished: datetime) -> float:
    return max(0.0, (finished - started).total_seconds())


async def _throughput(
    session: AsyncSession, work_id: str | None, window: AnalyticsWindowOut
) -> AnalyticsThroughputOut:
    job_conditions: list[Any] = []
    if window.since is not None:
        job_conditions.append(JobRow.created_at >= window.since)
    if work_id:
        job_conditions.append(JobRow.work_id == work_id)

    job_rows = (
        await session.execute(
            select(JobRow.status, func.count(JobRow.id)).where(*job_conditions).group_by(JobRow.status)
        )
    ).all()
    jobs_by_status = {str(k): int(v) for k, v in job_rows}

    durations = (
        await session.execute(
            select(JobRow.started_at, JobRow.finished_at).where(
                *job_conditions,
                JobRow.started_at.is_not(None),
                JobRow.finished_at.is_not(None),
            )
        )
    ).all()
    duration_values = [
        _duration_seconds(started, finished)
        for started, finished in durations
        if started is not None and finished is not None
    ]

    run_conditions: list[Any] = []
    if work_id:
        run_conditions.append(_run_scope(work_id))
    if window.since is not None:
        run_conditions.append(RunRow.started_at >= window.since)
    runs_total = await _scalar_int(session, select(func.count(RunRow.id)).where(*run_conditions))
    run_items = (
        (
            await session.execute(
                select(RunRow)
                .where(*run_conditions)
                .order_by(RunRow.started_at.desc(), RunRow.id.desc())
                .limit(RECENT_RUNS_LIMIT)
            )
        )
        .scalars()
        .all()
    )

    failed_rows = (
        await session.execute(
            select(JobRow, WorkRow.title)
            .join(WorkRow, WorkRow.id == JobRow.work_id)
            .where(*job_conditions, JobRow.status == JOB_FAILED)
            .order_by(
                func.coalesce(JobRow.finished_at, JobRow.created_at).desc(),
                JobRow.id.desc(),
            )
            .limit(FAILED_JOBS_LIMIT)
        )
    ).all()

    return AnalyticsThroughputOut(
        jobs=AnalyticsJobsOut(
            total=sum(jobs_by_status.values()),
            by_status=jobs_by_status,
            succeeded=jobs_by_status.get(JOB_SUCCEEDED, 0),
            failed=jobs_by_status.get(JOB_FAILED, 0),
            canceled=jobs_by_status.get(JOB_CANCELED, 0),
            avg_duration_s=(sum(duration_values) / len(duration_values) if duration_values else 0.0),
        ),
        runs=AnalyticsRunsOut(
            count=runs_total,
            latest=(await _run_out(session, run_items[0])) if run_items else None,
            items=[await _run_out(session, row) for row in run_items],
        ),
        failed_jobs=[
            AnalyticsFailedJobOut(
                id=job.id,
                work_id=job.work_id,
                work_title=title,
                stage=job.stage,
                status=job.status,
                error=_error_summary(job.error),
                finished_at=job.finished_at,
            )
            for job, title in failed_rows
        ],
    )


async def _resolve_work(session: AsyncSession, work_id: str | None) -> WorkRow | None:
    if work_id is None:
        return None
    row = await session.get(WorkRow, work_id)
    if row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="oeuvre introuvable")
    return row


@router.post(
    "/analytics/reset",
    response_model=AnalyticsResetOut,
    dependencies=[Depends(require_csrf)],
)
async def reset_analytics(
    auth: EditorUser,
    session: DbSession,
    payload: AnalyticsResetIn | None = None,
) -> AnalyticsResetOut:
    """Supprime l'historique des appels LLM (cout et usage), pas la provenance."""
    work_id = payload.work_id if payload else None
    await _resolve_work(session, work_id)
    condition = _work_call_scope(work_id) if work_id else None
    deleted = await _delete_calls(session, condition)
    audit.record(
        session,
        action="analytics.reset",
        user_id=auth.user.id,
        entity_type="analytics",
        entity_id=work_id,
        detail={"deleted": deleted, "work_id": work_id},
    )
    await session.commit()
    return AnalyticsResetOut(deleted=deleted, work_id=work_id)


@router.get("/analytics", response_model=AnalyticsOut)
async def get_analytics(
    request: Request,
    auth: Viewer,
    session: DbSession,
    work_id: Annotated[str | None, Query(max_length=32)] = None,
    days: Annotated[int, Query(ge=0, le=MAX_DAYS)] = DEFAULT_DAYS,
) -> AnalyticsOut:
    """Agregats read-only de l'instance, fenetre `days` et filtre d'oeuvre."""
    del auth
    work = await _resolve_work(session, work_id)
    window = _window(days)

    volumes = await _volumes(session, work_id)
    quality = await _quality(session, work_id, window.since)
    settings = request.app.state.orchestrator.settings
    cost = await _cost(session, settings, work_id, window)
    throughput = await _throughput(session, work_id, window)

    # Commit explicite meme en lecture (SQLite StaticPool) : evite un rollback
    # implicite qui destructurerait les ecritures d'une autre session.
    await session.commit()

    return AnalyticsOut(
        generated_at=window.until,
        window=window,
        work=AnalyticsWorkRefOut(id=work.id, title=work.title) if work else None,
        volumes=volumes,
        quality=quality,
        cost=cost,
        throughput=throughput,
    )
