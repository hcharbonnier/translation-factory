"""Webui : pilotage du pipeline — œuvres, jobs, pause/reprise/relance, SSE (D-W3).

W6.4 : options de stages passent par `params` (concurrency/chapters, force/
only_chapters, glossary/output_dir), archivage d'œuvre (`DELETE /api/works/{id}`),
suppression définitive d'une œuvre archivée (`DELETE /api/works/{id}/purge`, purge
complète en base) et garde-fou budget sur les étapes consommatrices de LLM.
"""

from __future__ import annotations

import asyncio
import json
import shutil
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import StreamingResponse
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from factory.bible.inherit import (
    RelationError,
    declare_relation,
    invalidate_context_change,
    refresh_and_invalidate,
    remove_relation,
)
from factory.db import persist
from factory.db.orm import Chapter, Entity, LlmCall, Segment, TermDecision, Translation, utcnow
from factory.db.orm import Job as JobRow
from factory.db.orm import Work as WorkRow
from factory.db.orm import WorkRelation as WorkRelationRow
from factory.llm.config_store import effective_models
from factory.llm.roles import SECOND_CHANCE_ROLE
from factory.models.relations import RelationKind, WorkRelation
from factory.orchestration.manager import (
    ACTIVE_STATUSES,
    STAGES,
    InvalidJobState,
    JobError,
    JobManager,
    UnknownStage,
)
from factory.translation_policy import (
    DIMENSIONS,
    MEASUREMENT_DIMENSIONS,
    normalize_policy,
)
from factory.web import audit, budgetstate
from factory.web.deps import AuthContext, get_auth, get_session, require_csrf, require_role
from factory.web.schemas import (
    ConfigDriftOut,
    InheritanceRefreshOut,
    InheritanceReportOut,
    JobConflictOut,
    JobCreateRequest,
    JobOut,
    RerunRequest,
    Role,
    StopRequest,
    TranslationPolicyIn,
    TranslationPolicyOut,
    TranslationStatsOut,
    WorkArchiveOut,
    WorkDetailOut,
    WorkOut,
    WorkPurgeOut,
    WorkRelationCreate,
    WorkRelationOut,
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


async def _translation_stats(session: AsyncSession, work_id: str) -> TranslationStatsOut:
    """Statistiques de traduction publiée (ablation, `docs/rapport.md` §6).

    Périmètre : lignes **courantes** publiées (`accepted`/`flagged`, une par
    segment — invariant 9). Le producteur est classé par spec : `second_chance`
    pour les specs du rôle `second_chance_translator` réellement journalisées
    dans `llm_calls` **sur les runs de l'œuvre** (`translate-`/`retranslate-`,
    jamais l'historique global : un modèle de seconde chance utilisé ailleurs
    ne requalifie pas les lignes du traducteur — les lignes portent la spec,
    les appels le nom nu, comparaison sur la racine avant `|`), `human`, sinon
    `translator` (les réparations portent la spec du traducteur : même rôle).
    Les racines de spec doivent rester disjointes entre rôles : cette
    disjointion n'est plus validée par le code (D-M9) — elle est la
    responsabilité de l'admin (choix du modèle de seconde chance).
    « Flaggés originaux » = lignes
    traducteur encore flaggées + segments publiés par la seconde chance (elle
    ne tourne que sur des fenêtres flaggées) ; « réparés » = dont la ligne
    finale est acceptée.
    """
    counts = (
        (
            await session.execute(
                select(Translation.model, Translation.status, func.count(Translation.id))
                .join(Segment, Translation.segment_id == Segment.id)
                .join(Chapter, Segment.chapter_id == Chapter.id)
                .where(Chapter.work_id == work_id, Translation.status.in_(persist.FINAL_STATUSES))
                .group_by(Translation.model, Translation.status)
            )
        )
        .all()
    )
    sc_roots = {
        str(model).split("|", 1)[0]
        for model in (
            await session.execute(
                select(func.distinct(LlmCall.model)).where(
                    LlmCall.role == SECOND_CHANCE_ROLE,
                    LlmCall.run_id.in_((f"translate-{work_id}", f"retranslate-{work_id}")),
                )
            )
        ).scalars()
        if model
    }
    performed = flagged = translator_done = translator_flagged = 0
    sc_used = sc_repaired = 0
    for model, row_status, raw in counts:
        n = int(raw)
        is_flagged = row_status == "flagged"
        performed += n
        if is_flagged:
            flagged += n
        root = (model or "").split("|", 1)[0]
        if persist.is_human_model(model):
            continue
        if root in sc_roots:
            sc_used += n
            if row_status == "accepted":
                sc_repaired += n
            continue
        translator_done += n
        if is_flagged:
            translator_flagged += n
    flagged_original = translator_flagged + sc_used
    return TranslationStatsOut(
        performed=performed,
        flagged=flagged,
        flagged_pct=(100.0 * flagged / performed) if performed else 0.0,
        translator_performed=translator_done,
        translator_flagged=translator_flagged,
        translator_flagged_pct=(
            (100.0 * translator_flagged / translator_done) if translator_done else 0.0
        ),
        second_chance_used=sc_used,
        second_chance_repaired=sc_repaired,
        flagged_original=flagged_original,
        second_chance_repair_pct=(
            (100.0 * sc_repaired / flagged_original) if flagged_original else 0.0
        ),
    )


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
    # Coût par œuvre (BF-15) : périmètre unique des runs de production —
    # pré-passe, traduction, coutures Temporal, re-traductions, relecture
    # **et corrections de la boucle d'audit** (G-1, A-5)
    # (`prepass-`/`translate-`/`seam-`/`retranslate-`/`review-`/`audit-`).
    # Un appel appartient à un seul run : sommer ce périmètre ne double jamais rien.
    cost = (
        await session.execute(
            select(func.coalesce(func.sum(LlmCall.cost_usd), 0.0)).where(
                LlmCall.run_id.in_(
                    [
                        f"prepass-{work.id}",
                        f"translate-{work.id}",
                        f"seam-{work.id}",
                        f"retranslate-{work.id}",
                        f"review-{work.id}",
                        f"audit-{work.id}",
                    ]
                )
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
        "translations": await _translation_stats(session, work.id),
    }


async def _relation_out(session: AsyncSession, relation: WorkRelation) -> WorkRelationOut:
    parent = await session.get(WorkRow, relation.related_work_id)
    return WorkRelationOut(
        id=relation.id,
        work_id=relation.work_id,
        related_work_id=relation.related_work_id,
        kind=relation.kind.value,
        related_title=parent.title if parent is not None else None,
    )


async def _relations_by_work(
    session: AsyncSession, work_ids: list[str]
) -> dict[str, list[WorkRelationOut]]:
    """Relations de toutes les œuvres demandées en **deux** requêtes (pas de N+1)."""
    if not work_ids:
        return {}
    rows = (
        (
            await session.execute(
                select(WorkRelationRow)
                .where(WorkRelationRow.work_id.in_(work_ids))
                .order_by(WorkRelationRow.kind, WorkRelationRow.related_work_id)
            )
        )
        .scalars()
        .all()
    )
    parent_ids = sorted({r.related_work_id for r in rows})
    titles: dict[str, str] = {}
    if parent_ids:
        titles = dict(
            (
                await session.execute(
                    select(WorkRow.id, WorkRow.title).where(WorkRow.id.in_(parent_ids))
                )
            ).all()
        )
    out: dict[str, list[WorkRelationOut]] = {}
    for row in rows:
        out.setdefault(row.work_id, []).append(
            WorkRelationOut(
                id=row.id,
                work_id=row.work_id,
                related_work_id=row.related_work_id,
                kind=row.kind,
                related_title=titles.get(row.related_work_id),
            )
        )
    return out


async def _relations_out(session: AsyncSession, work_id: str) -> list[WorkRelationOut]:
    return (await _relations_by_work(session, [work_id])).get(work_id, [])


async def _translation_policy_out(
    session: AsyncSession, work: WorkRow
) -> TranslationPolicyOut:
    """Politique effective (noms ``auto``, mesures ``original``, heures ``auto`` si NULL)."""
    origin_title: str | None = None
    if work.translation_policy_origin:
        origin_work = await session.get(WorkRow, work.translation_policy_origin)
        origin_title = origin_work.title if origin_work is not None else None
    return TranslationPolicyOut(
        **normalize_policy(work.translation_policy),
        origin=work.translation_policy_origin,
        origin_title=origin_title,
        confirmed_at=work.translation_policy_confirmed_at,
    )


@router.get("/works", response_model=list[WorkOut])
async def list_works(auth: Viewer, session: DbSession) -> list[WorkOut]:
    del auth
    works = (
        (await session.execute(select(WorkRow).order_by(WorkRow.ingested_at.desc()))).scalars().all()
    )
    relations_by_work = await _relations_by_work(session, [w.id for w in works])
    result: list[WorkOut] = []
    for work in works:
        state = await _work_state(session, work)
        active = (
            await session.execute(
                select(func.count(JobRow.id)).where(
                    JobRow.work_id == work.id,
                    JobRow.status.in_(ACTIVE_STATUSES),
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
                archived_at=work.archived_at,
                relations=relations_by_work.get(work.id, []),
                translations=state["translations"],
                translation_policy=await _translation_policy_out(session, work),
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
        active_jobs=sum(1 for j in jobs if j.status in ACTIVE_STATUSES),
        archived_at=work.archived_at,
        relations=await _relations_out(session, work.id),
        translations=state["translations"],
        translation_policy=await _translation_policy_out(session, work),
        jobs=jobs,
        stages=stages,
    )


@router.get(
    "/works/{work_id}/translation-policy", response_model=TranslationPolicyOut
)
async def get_translation_policy(
    work_id: str, auth: Viewer, session: DbSession
) -> TranslationPolicyOut:
    """Politique de traduction des noms (lecture pour tout compte authentifie).

    ``NULL`` en base equivaut a ``auto`` sur les trois categories : une oeuvre
    anterieure ne change pas de comportement sans choix explicite.
    """
    del auth
    work = await session.get(WorkRow, work_id)
    if work is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="œuvre introuvable")
    return await _translation_policy_out(session, work)


@router.put(
    "/works/{work_id}/translation-policy",
    response_model=TranslationPolicyOut,
    dependencies=[Depends(require_csrf)],
)
async def set_translation_policy(
    work_id: str,
    payload: TranslationPolicyIn,
    auth: EditorUser,
    session: DbSession,
) -> TranslationPolicyOut:
    """Enregistre la politique de traduction (noms + mesures + heures), tracee.

    L'ecriture est locale : ``translation_policy_origin`` retombe a ``NULL``.
    Les sections absentes du PUT conservent leur valeur stockee. Les noms
    entrent dans le manifeste de pre-passe et dans la cle d'idempotence du
    nommage : un changement rejoue les entites **encore non decidees** (les
    decisions existantes ne sont jamais re-tranchees, invariant 2). Les mesures
    et la convention horaire entrent dans le ``context_hash`` de traduction :
    un changement invalide les fenetres concernees au prochain rejeu
    (invariant 6).
    """
    work = await session.get(WorkRow, work_id)
    if work is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="œuvre introuvable")
    if work.archived_at is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="œuvre archivée : politique non modifiable",
        )
    before = normalize_policy(work.translation_policy)
    # Fusion section par section : un client legacy qui n'envoie que les noms
    # ne remet pas les mesures a `original` (et inversement). Les valeurs
    # absentes conservent la politique effective.
    effective = normalize_policy(work.translation_policy)
    for dimension in DIMENSIONS:
        value = getattr(payload, dimension.value)
        if value is not None:
            effective[dimension.value] = value.value
    if payload.measurements is not None:
        for measurement_dimension in MEASUREMENT_DIMENSIONS:
            value = getattr(payload.measurements, measurement_dimension.value)
            if value is not None:
                effective["measurements"][measurement_dimension.value] = value
    if payload.times is not None:
        effective["times"] = payload.times
    work.translation_policy = effective
    work.translation_policy_origin = None
    # Action explicite de l'utilisateur : la politique est confirmee, meme si
    # tous les choix sont les valeurs par defaut. Metadonnee hors du JSON et
    # des empreintes (aucune invalidation), jamais heritee par un tome enfant.
    work.translation_policy_confirmed_at = utcnow()
    audit.record(
        session,
        action="work.translation_policy.update",
        user_id=auth.user.id,
        entity_type="work",
        entity_id=work_id,
        detail={
            "before": before,
            "after": work.translation_policy,
            "origin": None,
        },
    )
    await session.commit()
    return await _translation_policy_out(session, work)


@router.get("/works/{work_id}/config-drift", response_model=ConfigDriftOut)
async def get_config_drift(work_id: str, auth: Viewer, session: DbSession) -> ConfigDriftOut:
    """Corpus déprécié (D-M24) : traductions publiées avec un `spec` qui n'est plus
    celui des rôles de traduction actuels.

    Marquage **visuel et facultatif** : rien n'est effacé, rien n'est relancé —
    l'utilisateur arbitre le rythme et le coût du re-traitement. Le même constat
    alimente l'aperçu d'impact des rôles (§7.4).
    """
    del auth
    work = await session.get(WorkRow, work_id)
    if work is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="œuvre introuvable")
    config = await effective_models(session)
    current_specs = sorted(
        {
            cfg.spec
            for name, cfg in config.roles.items()
            if name in ("translator", SECOND_CHANCE_ROLE)
        }
    )
    published = (
        await session.execute(
            select(Translation.model, func.count(func.distinct(Translation.segment_id)))
            .join(Segment, Translation.segment_id == Segment.id)
            .join(Chapter, Segment.chapter_id == Chapter.id)
            .where(Chapter.work_id == work_id, Translation.status.in_(persist.FINAL_STATUSES))
            .group_by(Translation.model)
        )
    ).all()
    stale_specs: list[dict[str, Any]] = [
        {"spec": spec, "segments": count}
        for spec, count in published
        # Une retouche humaine (`model="human"`) n'est jamais « dépréciée » :
        # elle n'est produite par aucun rôle et ne peut être re-traitée (même
        # périmètre que `_translation_stats`, racine de spec avant `|`).
        if spec not in current_specs and not persist.is_human_model(spec)
    ]
    stale_segments = sum(int(entry["segments"]) for entry in stale_specs)
    stale_chapters = 0
    if stale_specs:
        stale_chapters = int(
            (
                await session.execute(
                    select(func.count(func.distinct(Segment.chapter_id)))
                    .select_from(Translation)
                    .join(Segment, Translation.segment_id == Segment.id)
                    .join(Chapter, Segment.chapter_id == Chapter.id)
                    .where(
                        Chapter.work_id == work_id,
                        Translation.status.in_(persist.FINAL_STATUSES),
                        Translation.model.in_([entry["spec"] for entry in stale_specs]),
                    )
                )
            ).scalar_one()
        )
    return ConfigDriftOut(
        deprecated=stale_segments > 0,
        stale_segments=stale_segments,
        stale_chapters=stale_chapters,
        current_specs=current_specs,
        stale_specs=stale_specs,
    )


@router.get("/works/{work_id}/relations", response_model=list[WorkRelationOut])
async def list_relations(work_id: str, auth: Viewer, session: DbSession) -> list[WorkRelationOut]:
    """Relations de série déclarées par l'œuvre (suite / même univers / préquelle)."""
    del auth
    work = await session.get(WorkRow, work_id)
    if work is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="œuvre introuvable")
    return await _relations_out(session, work_id)


@router.post(
    "/works/{work_id}/relations",
    response_model=WorkRelationOut,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_csrf)],
)
async def create_relation(
    work_id: str,
    payload: WorkRelationCreate,
    request: Request,
    auth: EditorUser,
    session: DbSession,
) -> WorkRelationOut:
    """Déclare une relation de série (idempotent) — validée D7 (cycle, langue cible).

    La relation change le contexte effectif (résumé lu à travers par
    `load_bible`) : les empreintes sont recalculées et les chapitres périmés
    marqués `stale` (invariant 6), même sans copie de lexique.
    """
    work = await session.get(WorkRow, work_id)
    if work is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="œuvre introuvable")
    try:
        relation, _warnings = await declare_relation(
            session, work_id, payload.related_work_id, RelationKind(payload.kind)
        )
    except RelationError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    stale = await invalidate_context_change(
        session, work_id, request.app.state.orchestrator.settings
    )
    audit.record(
        session,
        action="work.relation.add",
        user_id=auth.user.id,
        entity_type="work",
        entity_id=work_id,
        detail={"related_work_id": payload.related_work_id, "kind": payload.kind, "stale_chapters": stale},
    )
    await session.commit()
    return await _relation_out(session, relation)


@router.delete(
    "/works/{work_id}/relations/{kind}/{related_work_id}",
    dependencies=[Depends(require_csrf)],
)
async def delete_relation(
    work_id: str,
    kind: str,
    related_work_id: str,
    request: Request,
    auth: EditorUser,
    session: DbSession,
) -> dict[str, bool]:
    """Retire une relation de série (le lexique déjà hérité est conservé).

    Le résumé lu à travers disparaît du contexte : invalidation des chapitres
    périmés, même si les lignes héritées restent en place.
    """
    try:
        relation_kind = RelationKind(kind)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"nature de relation inconnue : {kind}",
        ) from exc
    removed = await remove_relation(session, work_id, related_work_id, relation_kind)
    if not removed:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="relation introuvable")
    stale = await invalidate_context_change(
        session, work_id, request.app.state.orchestrator.settings
    )
    audit.record(
        session,
        action="work.relation.remove",
        user_id=auth.user.id,
        entity_type="work",
        entity_id=work_id,
        detail={"related_work_id": related_work_id, "kind": kind, "stale_chapters": stale},
    )
    await session.commit()
    return {"removed": True}


@router.post(
    "/works/{work_id}/inheritance/refresh",
    response_model=InheritanceRefreshOut,
    dependencies=[Depends(require_csrf)],
)
async def refresh_work_inheritance(
    work_id: str,
    request: Request,
    auth: EditorUser,
    session: DbSession,
) -> InheritanceRefreshOut:
    """Propage le lexique des œuvres de référence non encore hérité (D6).

    Copie idempotente (une divergence locale `human` n'est jamais écrasée) puis
    recalcul des empreintes et marquage `stale` des chapitres dont le contexte
    hérité a changé (invariant 6) — **sans** condition sur les lignes copiées :
    un changement du seul résumé du parent (lu à travers) entre dans le
    `context_hash` et doit invalider.
    """
    work = await session.get(WorkRow, work_id)
    if work is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="œuvre introuvable")
    outcome, stale = await refresh_and_invalidate(
        session, work_id, request.app.state.orchestrator.settings
    )
    copied = outcome.copied
    audit.record(
        session,
        action="work.inheritance.refresh",
        user_id=auth.user.id,
        entity_type="work",
        entity_id=work_id,
        detail={"copied": copied, "stale_chapters": stale},
    )
    await session.commit()
    return InheritanceRefreshOut(
        reports=[InheritanceReportOut(**r.as_dict()) for r in outcome.reports],
        copied=copied,
        stale_chapters=stale,
    )


@router.get("/works/{work_id}/jobs", response_model=list[JobOut])
async def list_jobs(work_id: str, request: Request, auth: Viewer) -> list[JobOut]:
    del auth
    manager = _orchestrator(request)
    return [JobOut.model_validate(j) for j in await manager.list_jobs(work_id)]


@router.get("/works/{work_id}/jobs/conflicts", response_model=list[JobConflictOut])
async def job_conflicts(
    work_id: str, stage: str, request: Request, auth: Viewer
) -> list[JobConflictOut]:
    """Jobs actifs qui verrouillent le lancement de `stage` (source de vérité).

    L'interface construit ses dialogues « arrêter et lancer » depuis cette
    liste — jamais depuis des constantes dupliquées côté client — et renvoie
    les ids confirmés dans `stop_job_ids`.
    """
    del auth
    manager = _orchestrator(request)
    try:
        conflicts = await manager.lock_conflicts_for(work_id, stage)
    except JobError as exc:
        raise _http_error(exc) from exc
    return [
        JobConflictOut(
            id=job.id,
            stage=job.stage,
            status=job.status,
            triggered_by=job.triggered_by,
            hard_stoppable=manager.is_hard_stoppable(job.id),
        )
        for job in conflicts
    ]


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
    if work.archived_at is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="œuvre archivée : aucune nouvelle étape (ré-importer pour relancer)",
        )
    if payload.stage in budgetstate.LLM_STAGES:
        budget_state, _ = await budgetstate.operator_state(session)
        if budget_state != "running":
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"budget en état `{budget_state}` : reprendre le budget avant de lancer",
            )
    manager = _orchestrator(request)
    try:
        if payload.stage == "pipeline":
            # Le pipeline n'est plus un job monolithique : c'est un coordinateur
            # de séquence qui crée les étapes comme des jobs ordinaires (une à
            # la fois), toutes visibles et pilotables dans la liste.
            job = await manager.start_sequence(
                work_id,
                params=payload.params,
                triggered_by=auth.user.username,
                stop_active=payload.stop_active,
                stop_job_ids=payload.stop_job_ids,
            )
        else:
            job = await manager.start(
                work_id,
                payload.stage,
                params=payload.params,
                triggered_by=auth.user.username,
                stop_active=payload.stop_active,
                stop_job_ids=payload.stop_job_ids,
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
    stop_active: bool = False,
    stop_job_ids: list[int] | None = None,
) -> JobOut:
    manager = _orchestrator(request)
    try:
        if action == "pause":
            job = await manager.pause(job_id)
        elif action == "resume":
            job = await manager.resume(job_id)
        elif action == "stop":
            job = await manager.stop(job_id, force=force)
        else:
            job = await manager.rerun(
                job_id,
                force=force,
                triggered_by=auth.user.username,
                stop_active=stop_active,
                stop_job_ids=stop_job_ids,
            )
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
async def stop_job(
    job_id: int,
    request: Request,
    auth: EditorUser,
    session: DbSession,
    payload: StopRequest | None = None,
) -> JobOut:
    return await _job_action(
        request, session, auth, job_id, "stop", force=bool(payload and payload.force)
    )


@router.post("/jobs/{job_id}/rerun", dependencies=[Depends(require_csrf)])
async def rerun_job(
    job_id: int,
    payload: RerunRequest,
    request: Request,
    auth: EditorUser,
    session: DbSession,
) -> JobOut:
    return await _job_action(
        request,
        session,
        auth,
        job_id,
        "rerun",
        force=payload.force,
        stop_active=payload.stop_active,
        stop_job_ids=payload.stop_job_ids,
    )


ARCHIVE_CONSEQUENCES = [
    "l'œuvre est marquée archivée : plus aucune étape n'est déclenchable",
    "le fichier source est copié dans le répertoire d'archivage",
    "les données (chapitres, traductions, appels LLM) restent consultables — provenance intacte",
    "un job actif interdit l'archivage",
]


@router.delete(
    "/works/{work_id}",
    response_model=WorkArchiveOut,
    dependencies=[Depends(require_csrf)],
)
async def archive_work(
    work_id: str,
    request: Request,
    auth: EditorUser,
    session: DbSession,
) -> WorkArchiveOut:
    """Archivage d'œuvre (W6.4) : marquage + copie du fichier source, pas de suppression.

    Refusé si un job est actif. La provenance reste consultable (invariant 9) ;
    les conséquences sont affichées avant confirmation côté UI.
    """
    work = await session.get(WorkRow, work_id)
    if work is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="œuvre introuvable")
    active = (
        await session.execute(
            select(func.count(JobRow.id)).where(
                JobRow.work_id == work_id,
                JobRow.status.in_(ACTIVE_STATUSES),
            )
        )
    ).scalar_one()
    if int(active):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"impossible d'archiver : {active} job(s) actif(s)",
        )
    settings = _orchestrator(request).settings
    archive_dir: Path | None = None
    if work.archived_at is None:
        work.archived_at = utcnow()
        if work.source_file:
            source = Path(work.source_file)
            if source.is_file():
                archive_dir = Path(settings.archive_dir) / work.id
                archive_dir.mkdir(parents=True, exist_ok=True)
                shutil.copy2(source, archive_dir / source.name)
    audit.record(
        session,
        action="work.archive",
        user_id=auth.user.id,
        entity_type="work",
        entity_id=work_id,
        detail={"archive_dir": str(archive_dir) if archive_dir else None},
    )
    await session.flush()
    return WorkArchiveOut(
        work_id=work_id,
        archived=True,
        active_jobs=int(active),
        archive_dir=str(archive_dir) if archive_dir else None,
        consequences=list(ARCHIVE_CONSEQUENCES),
    )


@router.delete(
    "/works/{work_id}/purge",
    response_model=WorkPurgeOut,
    dependencies=[Depends(require_csrf)],
)
async def purge_work(
    work_id: str,
    auth: EditorUser,
    session: DbSession,
) -> WorkPurgeOut:
    """Suppression définitive d'une œuvre **archivée** — purge complète en base.

    Refusé (409) si l'œuvre n'est pas archivée : l'archivage reste l'étape
    préalable (copie du fichier source conservée sous `artifacts/archive`, les
    fichiers ne sont pas touchés). Supprime la hiérarchie de l'œuvre (IR,
    traductions, QA, bible, résumés, style, jobs) ; conservés : `audit_log`
    (append-only — la purge y est tracée) et `llm_calls`/`runs` (journal de
    coût, `budgetstate` en dépend). Irréversible.
    """
    work = await session.get(WorkRow, work_id)
    if work is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="œuvre introuvable")
    if work.archived_at is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="œuvre non archivée : archiver avant de supprimer",
        )
    active = (
        await session.execute(
            select(func.count(JobRow.id)).where(
                JobRow.work_id == work_id,
                JobRow.status.in_(ACTIVE_STATUSES),
            )
        )
    ).scalar_one()
    if int(active):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"impossible de supprimer : {active} job(s) actif(s)",
        )
    dependents = await persist.work_dependents(session, work_id)
    if dependents:
        links = ", ".join(f"{r.work_id} ({r.kind.value})" for r in dependents)
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                f"impossible de supprimer : {len(dependents)} œuvre(s) héritent de celle-ci "
                f"({links}) — retirer d'abord leurs relations"
            ),
        )
    deleted = await persist.purge_work(session, work_id)
    audit.record(
        session,
        action="work.purge",
        user_id=auth.user.id,
        entity_type="work",
        entity_id=work_id,
        detail={"deleted": deleted, "kept": list(persist.PURGE_KEPT_TABLES)},
    )
    await session.commit()
    return WorkPurgeOut(
        work_id=work_id,
        purged=True,
        deleted=deleted,
        kept=list(persist.PURGE_KEPT_TABLES),
    )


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
