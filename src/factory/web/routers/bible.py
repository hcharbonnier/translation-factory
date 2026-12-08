"""Webui : éditeur de bible — entités, familles versionnées, impact, synonymes (W3/W6).

Décisions de terminologie (W3) + familles complètes (W6, rapport de parité §4.3) :
alias, faits personnages, matrice d'appel, relations, guide de style — même
régime versionné partagé (`factory/bible/edit.py` : verrou optimiste, nouvelle
version `auteur="human"`, append-only + `invalidate_stale`).
"""

from __future__ import annotations

import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from sqlalchemy import and_, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from factory.bible import edit as edit_mod
from factory.bible import occurrences as occurrences_mod
from factory.bible import quality as quality_mod
from factory.bible import rename as rename_mod
from factory.bible import synonyms as synonyms_mod
from factory.bible.edit import EntityNotFound, InvalidEdit, RowNotFound, VersionConflict, alias_index_of
from factory.bible.inherit import INHERITED_AUTHOR
from factory.bible.series import load_series_graph
from factory.context.alias_index import AliasIndex
from factory.db import persist
from factory.db.orm import AddressRule as AddressRuleRow
from factory.db.orm import Alias as AliasRow
from factory.db.orm import Chapter as ChapterRow
from factory.db.orm import Entity as EntityRow
from factory.db.orm import EntityRelation as EntityRelationRow
from factory.db.orm import TermDecision as TermDecisionRow
from factory.db.orm import Work as WorkRow
from factory.llm import config_store as cs
from factory.llm.config_store import effective_models
from factory.llm.roles import RoleConfig, RoleConfigError
from factory.models.bible import Bible
from factory.models.ir import Work
from factory.orchestration.errors import JobCanceled
from factory.orchestration.manager import ACTIVE_STATUSES
from factory.prepass import nomenclature as nomenclature_mod
from factory.prepass import review as review_mod
from factory.prepass.nomenclature import NomenclatureDecision
from factory.prepass.reduce import ResolvedEntity
from factory.web import audit
from factory.web.deps import AuthContext, get_auth, get_session, require_csrf, require_role
from factory.web.schemas import (
    AddressRuleCreateRequest,
    AddressRuleEditRequest,
    AddressRuleOut,
    AliasCreateRequest,
    AliasEditRequest,
    AliasOut,
    BibleEditOut,
    BibleOut,
    BibleQualityIssueOut,
    BibleQualityOut,
    DecisionDiffOut,
    DecisionEditOut,
    DecisionEditRequest,
    DecisionVersionOut,
    EntityDetailOut,
    EntityOccurrenceOut,
    EntityOccurrencesOut,
    EntityOut,
    FactCreateRequest,
    FactEditRequest,
    FactOut,
    GenderEditRequest,
    ImpactOut,
    ProposalsApplyOut,
    ProposalsApplyRequest,
    RelationCreateRequest,
    RelationEditRequest,
    RelationOut,
    RenameEntityOut,
    RenamePreviewOut,
    Role,
    SeriesBibleEntryOut,
    SeriesBibleOut,
    SeriesBibleRelationOut,
    SeriesBibleWorkOut,
    StyleEditRequest,
    SynonymCandidateOut,
    SynonymMultiRequest,
    SynonymProposalOut,
    SynonymRequest,
    SynonymsMultiOut,
    SynonymsOut,
    TermReviewOut,
    TermReviewRequest,
)

router = APIRouter(prefix="/api", tags=["bible"])

Viewer = Annotated[AuthContext, Depends(get_auth)]
EditorUser = Annotated[AuthContext, Depends(require_role(Role.EDITOR))]
DbSession = Annotated[AsyncSession, Depends(get_session)]


def _settings_of(request: Request) -> Any:
    return request.app.state.orchestrator.settings


async def bible_inputs(
    session: AsyncSession, work_id: str, settings: Any
) -> tuple[Bible, AliasIndex, RoleConfig, str]:
    bible = await persist.load_bible(session, work_id)
    if bible is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="œuvre introuvable")
    translator_cfg = (await effective_models(session)).get("translator")
    return bible, alias_index_of(bible), translator_cfg, settings.prompts_version


async def bible_for_proposals(
    session: AsyncSession, work_id: str, settings: Any
) -> tuple[Bible, str]:
    """Bible + version de prompt, **sans** exiger le rôle `translator`.

    L'assistant synonymes multi-modèles interroge des modèles choisis par
    l'admin, indépendamment de leur affectation à un rôle ; exiger `translator`
    pour charger l'œuvre bloquerait l'action dans une configuration où seuls
    l'analyste et les modèles ad hoc sont présents.
    """
    bible = await persist.load_bible(session, work_id)
    if bible is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="œuvre introuvable")
    return bible, settings.prompts_version


def _target_of(
    row: Any, backend: Any
) -> synonyms_mod.SynonymModelTarget:
    return synonyms_mod.SynonymModelTarget(
        model_id=row.id,
        model_name=row.model_name,
        backend_id=row.backend_id,
        backend_name=backend.name,
        reasoning_options=row.reasoning_options,
    )


async def _synonym_targets(
    session: AsyncSession, model_ids: list[int] | None
) -> list[synonyms_mod.SynonymModelTarget]:
    """Modèles interrogés par l'assistant multi-modèles (actifs + backend ouvert).

    Sans sélection explicite, tous les modèles **ajoutés à l'instance**
    (`active=True`) d'un backend **activé** sont retenus — jamais les candidats
    de catalogue, jamais un backend désactivé. Une sélection explicite est
    validée : modèle inconnu (404), inactif ou backend indisponible (409).
    """
    backends = {row.id: row for row in await cs.list_backends(session)}
    if model_ids is None:
        rows = await cs.list_models(session, active=True)
        targets = [
            _target_of(row, backends[row.backend_id])
            for row in rows
            if row.backend_id in backends and backends[row.backend_id].enabled
        ]
        if not targets:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="aucun modele actif sur un backend disponible",
            )
        # Ordre stable de l'affichage et des tests, y compris quand deux backends
        # servent le même nom de modèle (l'id de ligne départage).
        targets.sort(key=lambda target: (target.backend_name, target.model_name, target.model_id))
        return targets
    wanted = list(dict.fromkeys(model_ids))
    if not wanted:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="aucun modele selectionne",
        )
    rows_by_id = {row.id: row for row in await cs.list_models(session)}
    targets = []
    for model_id in wanted:
        row = rows_by_id.get(model_id)
        if row is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"modele introuvable : {model_id}",
            )
        if not row.active:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"modele inactif : {model_id}",
            )
        backend = backends.get(row.backend_id)
        if backend is None or not backend.enabled:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"backend indisponible pour le modele {model_id}",
            )
        targets.append(_target_of(row, backend))
    return targets


def _decision_out(row: Any) -> DecisionVersionOut:
    return DecisionVersionOut.model_validate(row)


def _entity_out(bible: Bible, entity: Any) -> EntityOut:
    aliases = [a for a in bible.aliases if a.entity_id == entity.id]
    current = next((d for d in bible.decisions if d.entity_id == entity.id), None)
    current_out = (
        DecisionVersionOut(
            version=current.version,
            target_form=current.target_form,
            strategie=current.strategie,
            justification=current.justification,
            valid_from_chapter=current.valid_from_chapter,
            valid_to_chapter=current.valid_to_chapter,
            auteur=current.auteur,
            confidence=current.confidence,
        )
        if current is not None
        else None
    )
    return EntityOut(
        id=entity.id,
        type=str(entity.type),
        canonical_form=entity.canonical_form,
        first_chapter=entity.first_chapter,
        revealed_at_chapter=entity.revealed_at_chapter,
        frequency=max((a.frequency for a in aliases), default=0),
        gender=entity.gender,
        gender_from_chapter=entity.gender_from_chapter,
        role=entity.role,
        aliases=[AliasOut.model_validate(a) for a in aliases],
        current_decision=current_out,
    )


def _impact_out(impact: edit_mod.Impact | None) -> ImpactOut | None:
    if impact is None:
        return None
    return ImpactOut(
        stale_chapters=impact.stale_chapters,
        chapter_count=impact.chapter_count,
        segment_count=impact.segment_count,
    )


def _relation_out(row: EntityRelationRow, evidence: list[dict[str, Any]]) -> RelationOut:
    return RelationOut(
        id=row.id,
        subject_id=row.subject_id,
        object_id=row.object_id,
        relation=row.relation,
        evidence=evidence,
        from_chapter=row.from_chapter,
        version=row.version,
        auteur=row.auteur,
    )


def _evidence_dicts(bible: Bible, row: EntityRelationRow) -> list[dict[str, Any]]:
    for rel in bible.relations:
        if (
            rel.subject_id == row.subject_id
            and rel.object_id == row.object_id
            and rel.relation == row.relation
            and rel.version == row.version
        ):
            return [{"chapter": e.chapter, "quote": e.quote} for e in rel.evidence]
    return []


def _resolved_for_review(bible: Bible, entity: Any) -> ResolvedEntity:
    """`ResolvedEntity` de l'aperçu de relecture, reconstruite depuis la bible.

    La fréquence (proxy d'ordonnancement), les chapitres et la table d'alias
    viennent de la base : le relecteur reçoit la même matière que la pré-passe
    (invariant 3), sans relancer le reduce.
    """
    aliases = [a for a in bible.aliases if a.entity_id == entity.id]
    first = entity.first_chapter or 1
    frequency = max((a.frequency for a in aliases), default=0)
    by_form: dict[str, list[int]] = {}
    for alias in aliases:
        by_form.setdefault(alias.alias_form, []).append(alias.from_chapter or first)
    return ResolvedEntity(
        canonical_form=entity.canonical_form,
        type=entity.type,
        first_chapter=first,
        revealed_at_chapter=entity.revealed_at_chapter or first,
        frequency=frequency,
        chapters=[first],
        aliases={form: sorted(set(chapters)) for form, chapters in by_form.items()},
    )


def _review_table(
    bible: Bible,
    entity_id: str,
    target_form: str,
    strategie: str,
    justification: str,
    confidence: float | None,
    mechanical_form: str | None,
) -> tuple[NomenclatureDecision, list[NomenclatureDecision]]:
    """Décision modifiée + table complète des décisions courantes.

    La table entière alimente la détection de collision (une forme cible peut
    déjà appartenir à une autre entité, hors du périmètre transmis à la revue
    ciblée du re-nommage). Les entités sans décision courante sont ignorées :
    il n'y a pas encore de forme cible à comparer.

    `mechanical_form` n'est renseigné que pour une décision **mécanique**
    courante non modifiée (`auteur="nomenclature"`) : le relecteur retrouve
    alors le candidat que la pré-passe lui fournissait. Une décision éditée à
    la main ou issue du namer/du conseil reste éditoriale (`None`).
    """
    current = {d.entity_id: d for d in bible.decisions}
    target: NomenclatureDecision | None = None
    table: list[NomenclatureDecision] = []
    for entity in bible.entities:
        decision = current.get(entity.id)
        if decision is None:
            continue
        resolved = _resolved_for_review(bible, entity)
        if entity.id == entity_id:
            target = NomenclatureDecision(
                entity=resolved,
                target_form=target_form,
                strategie=strategie,
                justification=justification,
                confidence=confidence,
                mechanical_form=mechanical_form,
            )
            table.append(target)
        else:
            table.append(
                NomenclatureDecision(
                    entity=resolved,
                    target_form=decision.target_form,
                    strategie=decision.strategie or "",
                    justification=decision.justification or "",
                    confidence=decision.confidence,
                    mechanical_form=None,
                )
            )
    if target is None:
        raise EntityNotFound(f"entité introuvable dans la bible : {entity_id}")
    return target, table


def _work_for_review(row: WorkRow) -> Work:
    """Projection IR de l'œuvre (langues + politique) pour la relecture."""
    return Work(
        id=row.id,
        title=row.title,
        source_language=row.source_language,
        target_language=row.target_language,
        translation_policy=row.translation_policy,
    )


@router.get("/works/{work_id}/bible", response_model=BibleOut)
async def get_bible(
    work_id: str, request: Request, auth: Viewer, session: DbSession
) -> BibleOut:
    del auth
    bible, _, _, _ = await bible_inputs(session, work_id, _settings_of(request))
    entities = sorted(
        bible.entities,
        key=lambda e: (
            -max((a.frequency for a in bible.aliases if a.entity_id == e.id), default=0),
            e.canonical_form,
        ),
    )
    address_rows = (
        (
            await session.execute(
                select(AddressRuleRow)
                .where(
                    AddressRuleRow.entity_a.in_([e.id for e in bible.entities]),
                    AddressRuleRow.entity_b.in_([e.id for e in bible.entities]),
                )
                .order_by(AddressRuleRow.entity_a, AddressRuleRow.entity_b, AddressRuleRow.version)
            )
        )
        .scalars()
        .all()
    )
    relation_rows = (
        (
            await session.execute(
                select(EntityRelationRow)
                .where(
                    EntityRelationRow.subject_id.in_([e.id for e in bible.entities]),
                    EntityRelationRow.object_id.in_([e.id for e in bible.entities]),
                )
                .order_by(
                    EntityRelationRow.subject_id,
                    EntityRelationRow.object_id,
                    EntityRelationRow.relation,
                    EntityRelationRow.version,
                )
            )
        )
        .scalars()
        .all()
    )
    return BibleOut(
        work_id=bible.work_id,
        version=bible.version,
        entities=[_entity_out(bible, e) for e in entities],
        style_guide=bible.style_guide.content if bible.style_guide else None,
        style_version=bible.style_guide.version if bible.style_guide else None,
        style_auteur=bible.style_guide.auteur if bible.style_guide else None,
        address_rules=[AddressRuleOut.model_validate(r) for r in address_rows],
        relations=[_relation_out(r, _evidence_dicts(bible, r)) for r in relation_rows],
        # C-5 : sans régime de genre décidé, l'entité reste à qualifier —
        # jamais devinée.
        unknown_gender_count=sum(
            1 for e in bible.entities if e.gender in (None, "unknown")
        ),
    )


@router.get("/works/{work_id}/bible/series", response_model=SeriesBibleOut)
async def get_bible_series(
    work_id: str,
    auth: Viewer,
    session: DbSession,
    limit: int = Query(default=500, ge=1, le=2000),
    offset: int = Query(default=0, ge=0),
) -> SeriesBibleOut:
    """Read-only grouped bible view of the series containing `work_id` (S12.3).

    The group is the connected component of `work_relations` (sequel,
    same_universe, prequel). Each work exposes its progress and the current
    decisions of its entities, with the stable provenance of inherited rows
    (`auteur="inherited"`, `origin_work_id`/`origin_ref_id`). No write, no
    re-decision and no invalidation: the view never changes translation hashes.

    The entity rows are bounded by `limit`/`offset`; counts and `total_entries`
    still cover the whole component. Queries are bulk (no per-work loop).
    """
    del auth
    if await session.get(WorkRow, work_id) is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="oeuvre introuvable")

    graph = await load_series_graph(session, work_id)
    rows = (
        (await session.execute(select(WorkRow).where(WorkRow.id.in_(graph.work_ids))))
        .scalars()
        .all()
    )
    works_by_id = {str(row.id): row for row in rows}
    ordered_ids = [wid for wid in graph.work_ids if wid in works_by_id]

    statuses: dict[str, dict[str, int]] = {wid: {} for wid in ordered_ids}
    if ordered_ids:
        status_rows = (
            await session.execute(
                select(ChapterRow.work_id, ChapterRow.status, func.count(ChapterRow.id))
                .where(ChapterRow.work_id.in_(ordered_ids))
                .group_by(ChapterRow.work_id, ChapterRow.status)
            )
        ).all()
        for status_work_id, status_value, count in status_rows:
            statuses.setdefault(str(status_work_id), {})[str(status_value)] = int(count)

    entity_rows = (
        (
            await session.execute(
                select(EntityRow)
                .where(EntityRow.work_id.in_(ordered_ids))
                .order_by(EntityRow.work_id, EntityRow.canonical_form, EntityRow.id)
            )
        )
        .scalars()
        .all()
    )
    entities_by_work: dict[str, list[EntityRow]] = {wid: [] for wid in ordered_ids}
    for entity in entity_rows:
        entities_by_work.setdefault(str(entity.work_id), []).append(entity)

    decisions_by_entity: dict[str, TermDecisionRow] = {}
    if entity_rows:
        latest_versions = (
            select(
                TermDecisionRow.entity_id.label("entity_id"),
                func.max(TermDecisionRow.version).label("version"),
            )
            .join(EntityRow, EntityRow.id == TermDecisionRow.entity_id)
            .where(EntityRow.work_id.in_(ordered_ids))
            .group_by(TermDecisionRow.entity_id)
            .subquery()
        )
        decision_rows = (
            await session.execute(
                select(TermDecisionRow).join(
                    latest_versions,
                    and_(
                        TermDecisionRow.entity_id == latest_versions.c.entity_id,
                        TermDecisionRow.version == latest_versions.c.version,
                    ),
                )
            )
        ).scalars().all()
        decisions_by_entity = {str(decision.entity_id): decision for decision in decision_rows}

    counts: dict[str, dict[str, int]] = {
        wid: {"inherited": 0, "local": 0, "undecided": 0} for wid in ordered_ids
    }
    bible_versions: dict[str, int] = {}
    entries: list[SeriesBibleEntryOut] = []
    for wid in ordered_ids:
        for entity in entities_by_work.get(wid, ()):
            decision = decisions_by_entity.get(str(entity.id))
            inherited = decision is not None and decision.auteur == INHERITED_AUTHOR
            if decision is None:
                counts[wid]["undecided"] += 1
            elif inherited:
                counts[wid]["inherited"] += 1
            else:
                counts[wid]["local"] += 1
            if decision is not None:
                version = int(decision.version)
                if version > bible_versions.get(wid, 0):
                    bible_versions[wid] = version
            origin_work_id = decision.origin_work_id if decision is not None else None
            origin_ref_id = decision.origin_ref_id if decision is not None else None
            if inherited and origin_work_id is None:
                origin_work_id = entity.origin_work_id
                origin_ref_id = entity.origin_ref_id
            entries.append(
                SeriesBibleEntryOut(
                    work_id=wid,
                    entity_id=str(entity.id),
                    canonical_form=entity.canonical_form,
                    type=str(entity.type),
                    target_form=decision.target_form if decision is not None else None,
                    strategie=decision.strategie if decision is not None else None,
                    auteur=decision.auteur if decision is not None else None,
                    inherited=inherited,
                    origin_work_id=origin_work_id,
                    origin_ref_id=origin_ref_id,
                    version=decision.version if decision is not None else None,
                )
            )

    total_entries = len(entries)
    page = entries[offset : offset + limit]
    truncated = offset + len(page) < total_entries
    origin_ids = {entry.origin_work_id for entry in page if entry.origin_work_id is not None}
    origin_titles: dict[str, str] = {}
    if origin_ids:
        origin_rows = (
            await session.execute(
                select(WorkRow.id, WorkRow.title).where(WorkRow.id.in_(origin_ids))
            )
        ).all()
        origin_titles = {str(origin_work_id): str(title) for origin_work_id, title in origin_rows}
    for entry in page:
        if entry.origin_work_id is not None:
            entry.origin_work_title = origin_titles.get(entry.origin_work_id)

    works: list[SeriesBibleWorkOut] = []
    for wid in ordered_ids:
        row = works_by_id[wid]
        chapter_status = statuses.get(wid, {})
        works.append(
            SeriesBibleWorkOut(
                id=wid,
                title=row.title,
                source_language=row.source_language,
                target_language=row.target_language,
                chapter_count=sum(chapter_status.values()),
                chapter_status=chapter_status,
                bible_version=bible_versions.get(wid),
                archived_at=row.archived_at,
                inherited_decisions=counts[wid]["inherited"],
                local_decisions=counts[wid]["local"],
                undecided_entities=counts[wid]["undecided"],
            )
        )

    return SeriesBibleOut(
        series_key=min(ordered_ids) if ordered_ids else work_id,
        focus_work_id=work_id,
        works=works,
        entries=page,
        relations=[
            SeriesBibleRelationOut(
                work_id=edge.work_id,
                related_work_id=edge.related_work_id,
                kind=edge.kind.value,
            )
            for edge in graph.edges
        ],
        total_entries=total_entries,
        limit=limit,
        offset=offset,
        truncated=truncated,
    )


@router.get("/works/{work_id}/bible/quality", response_model=BibleQualityOut)
async def get_bible_quality(
    work_id: str, request: Request, auth: Viewer, session: DbSession
) -> BibleQualityOut:
    """Audit de qualité des données de bible (lecture seule, borné).

    Signale les alias inutilisés ou hors plage, les décisions qui commencent
    après la première occurrence, les formes cibles d'un script étranger au
    profil cible et les alias toujours imbriqués dans un mot plus long. Aucune
    écriture, aucune correction automatique : le rapport est une donnée de
    comparaison. Un profil de langue inconnu rend les contrôles correspondants
    inertes.
    """
    del auth
    bible, _ = await bible_for_proposals(session, work_id, _settings_of(request))
    work_row = await session.get(WorkRow, work_id)
    if work_row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="œuvre introuvable")
    report = await quality_mod.audit_bible_quality(
        session,
        work_id,
        work_row.source_language,
        work_row.target_language,
        bible,
    )
    return BibleQualityOut(
        work_id=report.work_id,
        issues=[
            BibleQualityIssueOut(
                code=issue.code,
                severity=issue.severity,
                entity_id=issue.entity_id,
                canonical_form=issue.canonical_form,
                target_form=issue.target_form,
                alias_form=issue.alias_form,
                chapter_from=issue.chapter_from,
                chapter_to=issue.chapter_to,
                occurrence_count=issue.occurrence_count,
                sample_chapters=list(issue.sample_chapters),
                message=issue.message,
            )
            for issue in report.issues
        ],
        counts_by_code=report.counts_by_code,
        counts_by_severity=report.counts_by_severity,
        truncated=report.truncated,
    )


@router.get("/works/{work_id}/bible/entities/{entity_id}", response_model=EntityDetailOut)
async def get_entity(
    work_id: str,
    entity_id: str,
    request: Request,
    auth: Viewer,
    session: DbSession,
) -> EntityDetailOut:
    del auth
    bible, _, _, _ = await bible_inputs(session, work_id, _settings_of(request))
    try:
        await edit_mod.entity_or_404(session, work_id, entity_id)
    except EntityNotFound as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc

    history = await edit_mod.decision_history(session, entity_id)
    diffs = [
        DecisionDiffOut(
            from_version=history[i - 1].version,
            to_version=history[i].version,
            changes=edit_mod.decision_diff(history[i - 1], history[i]),
        )
        for i in range(1, len(history))
    ]
    base = _entity_out(bible, next(e for e in bible.entities if e.id == entity_id))
    facts = [FactOut.model_validate(f) for f in bible.facts if f.entity_id == entity_id]
    address_rules = [
        AddressRuleOut.model_validate(r)
        for r in bible.address_rules
        if entity_id in (r.entity_a, r.entity_b)
    ]
    return EntityDetailOut(
        **base.model_dump(),
        decision_history=[_decision_out(row) for row in history],
        diffs=diffs,
        facts=facts,
        address_rules=address_rules,
    )


@router.get(
    "/works/{work_id}/bible/entities/{entity_id}/occurrences",
    response_model=EntityOccurrencesOut,
)
async def get_entity_occurrences(
    work_id: str,
    entity_id: str,
    request: Request,
    auth: Viewer,
    session: DbSession,
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    per_chapter: int = Query(default=3, ge=1, le=10),
    max_chars: int = Query(default=240, ge=1, le=500),
) -> EntityOccurrencesOut:
    """Exemples d'usage **source** d'une entité (lecture seule, borné, W3/W6).

    Le balayage porte sur `segments.source_text` de l'œuvre (jamais sur
    `segment_terms`, qui ne couvre que les fenêtres déjà traduites) ; le
    préfiltre SQL est borné aux formes les plus fréquentes, la confirmation est
    l'automate d'alias de l'invariant 3. Les plages d'alias datées s'appliquent
    (un exemple ne peut pas précéder la forme dans le récit). L'extrait est
    ancré : `excerpt[match_start:match_end] == form`. Si la forme dépasse
    `max_chars`, l'extrait vaut la forme seule : l'ancre prime sur la borne de
    contexte.
    """
    del auth
    bible, _ = await bible_for_proposals(session, work_id, _settings_of(request))
    try:
        await edit_mod.entity_or_404(session, work_id, entity_id)
    except EntityNotFound as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    work_row = await session.get(WorkRow, work_id)
    if work_row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="œuvre introuvable")
    page = await occurrences_mod.find_occurrences(
        session,
        work_id,
        work_row.source_language,
        bible,
        entity_id,
        limit=limit,
        offset=offset,
        per_chapter=per_chapter,
        max_chars=max_chars,
    )
    return EntityOccurrencesOut(
        entity_id=page.entity_id,
        canonical_form=page.canonical_form,
        total=page.total,
        truncated=page.truncated,
        limit=page.limit,
        offset=page.offset,
        items=[
            EntityOccurrenceOut(
                segment_id=item.segment_id,
                chapter_index=item.chapter_index,
                chapter_title=item.chapter_title,
                segment_index=item.segment_index,
                form=item.form,
                excerpt=item.excerpt,
                match_start=item.match_start,
                match_end=item.match_end,
                translation_text=item.translation_text,
                translation_status=item.translation_status,
            )
            for item in page.items
        ],
    )


def _fields_from(payload: DecisionEditRequest) -> dict[str, Any]:
    return {
        "target_form": payload.target_form,
        "strategie": payload.strategie,
        "justification": payload.justification,
        "valid_from_chapter": payload.valid_from_chapter,
        "valid_to_chapter": payload.valid_to_chapter,
    }


@router.post(
    "/works/{work_id}/bible/entities/{entity_id}/impact",
    response_model=ImpactOut,
    dependencies=[Depends(require_csrf)],
)
async def preview_impact(
    work_id: str,
    entity_id: str,
    payload: DecisionEditRequest,
    request: Request,
    auth: EditorUser,
    session: DbSession,
) -> ImpactOut:
    del auth
    bible, index, translator_cfg, prompt_version = await bible_inputs(
        session, work_id, _settings_of(request)
    )
    try:
        await edit_mod.entity_or_404(session, work_id, entity_id)
    except EntityNotFound as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    impact = await edit_mod.impact_preview(
        session,
        work_id,
        bible,
        index,
        translator_cfg,
        prompt_version,
        entity_id,
        _fields_from(payload),
    )
    return ImpactOut(
        stale_chapters=impact.stale_chapters,
        chapter_count=impact.chapter_count,
        segment_count=impact.segment_count,
    )


@router.get(
    "/works/{work_id}/bible/rename-preview", response_model=RenamePreviewOut
)
async def get_rename_preview(
    work_id: str,
    request: Request,
    auth: Viewer,
    session: DbSession,
    scope: str = "identity",
) -> RenamePreviewOut:
    """Aperçu du re-nommage (N7 identité, N6 non décidées).

    `scope=identity` : replis « identité » de repli courants ; `scope=undecided`
    : entités sans décision courante (« relancer le nommage »). Sélection +
    impact en **borne haute** (les nouvelles formes cibles ne sont pas encore
    connues), **sans écriture** : la confirmation du bouton webui démarre le
    job `rename` (même file que les autres étapes, pause/arrêt ; le périmètre
    voyage dans les options du job, `params.scope`). Une entité déjà re-tranchée
    (`namer`, `council`, `human`, `inherited`) n'est jamais re-sélectionnée
    (idempotent, D-N8).
    """
    del auth
    if scope not in rename_mod.RENAME_SCOPES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"périmètre de re-nommage inconnu : {scope}",
        )
    preview = await rename_mod.rename_preview(
        session, work_id, _settings_of(request), scope=scope
    )
    if preview is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="œuvre introuvable")
    return RenamePreviewOut(
        selected=preview.selected,
        entities=[RenameEntityOut(**item) for item in preview.entities],
        chapter_count=preview.chapter_count,
        segment_count=preview.segment_count,
        stale_chapters=preview.stale_chapters,
    )


@router.get("/works/{work_id}/bible/proposals", response_model=RenamePreviewOut)
async def get_proposals_preview(
    work_id: str,
    request: Request,
    auth: Viewer,
    session: DbSession,
) -> RenamePreviewOut:
    """Aperçu de la ratification en masse des propositions namer (N6).

    Sélection (décisions courantes `auteur="namer"` — le namer propose et
    justifie, D-N3) + impact de l'invalidation, **sans écriture**. Les formes
    ne changent pas : seule la version de chaque décision avance (v+1,
    `auteur="human"`), l'empreinte des chapitres mentionnant une entité
    ratifiée bifurque (invariant 6). La confirmation appelle le `apply`
    ci-dessous.
    """
    del auth
    bible, index, translator_cfg, prompt_version = await bible_inputs(
        session, work_id, _settings_of(request)
    )
    selected, impact = await edit_mod.proposals_preview(
        session, work_id, bible, index, translator_cfg, prompt_version
    )
    return RenamePreviewOut(
        selected=selected,
        entities=[
            RenameEntityOut(
                entity_id=d.entity_id,
                canonical_form=next(
                    (e.canonical_form for e in bible.entities if e.id == d.entity_id),
                    d.entity_id,
                ),
                target_form=d.target_form,
                version=d.version,
            )
            for d in edit_mod.proposal_snapshot(bible)
        ],
        chapter_count=impact.chapter_count,
        segment_count=impact.segment_count,
        stale_chapters=impact.stale_chapters,
    )


@router.post(
    "/works/{work_id}/bible/proposals/apply",
    response_model=ProposalsApplyOut,
    dependencies=[Depends(require_csrf)],
)
async def apply_proposals(
    work_id: str,
    payload: ProposalsApplyRequest,
    request: Request,
    auth: EditorUser,
    session: DbSession,
) -> ProposalsApplyOut:
    """Ratifie les propositions namer courantes : v+1 `auteur="human"` (N6).

    Même chemin que l'édition manuelle (`bible/edit.py`) : le verrou optimiste
    par entité est **ancré sur l'aperçu** — le client renvoie les versions
    prévisualisées (`expected_versions`), une proposition apparue ou changée
    depuis est écartée, le reste du lot est ratifié. Une décision ratifiée
    n'est jamais re-tranchée (D-N8).

    Refusé (409) tant qu'un job qui écrit des décisions namer est actif
    (pré-passe, re-nommage ou pipeline — le pipeline enchaîne la pré-passe) :
    les propositions bougent pendant le run et la revue ciblée peut ne pas
    encore les avoir relues — rien ne doit être gelé `human` à l'insu du
    relecteur.
    """
    manager = request.app.state.orchestrator
    writers = [
        job
        for job in await manager.list_jobs(work_id)
        if job.status in ACTIVE_STATUSES
        and job.stage in ("prepass", "rename", "pipeline")
    ]
    if writers:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                f"job de nommage en cours (job {writers[0].id}, étape "
                f"{writers[0].stage}) : les propositions peuvent changer pendant "
                "le run — attendre sa fin ou l'arrêter avant de ratifier"
            ),
        )
    bible, index, translator_cfg, prompt_version = await bible_inputs(
        session, work_id, _settings_of(request)
    )
    applied, skipped, impact = await edit_mod.apply_proposals(
        session,
        work_id,
        bible,
        index,
        translator_cfg,
        prompt_version,
        entity_ids=payload.entity_ids,
        expected_versions=payload.expected_versions,
        invalidate=payload.invalidate,
    )
    audit.record(
        session,
        action="bible.proposals_apply",
        user_id=auth.user.id,
        entity_type="term_decision",
        entity_id=work_id,
        detail={
            "work_id": work_id,
            "applied": applied,
            "skipped": skipped,
            "expected_versions": len(payload.expected_versions or {}),
            "invalidate": payload.invalidate,
            "reason": payload.reason,
        },
    )
    return ProposalsApplyOut(
        applied=applied,
        skipped=skipped,
        impact=_impact_out(impact),
    )


@router.patch(
    "/works/{work_id}/bible/entities/{entity_id}",
    response_model=DecisionEditOut,
    dependencies=[Depends(require_csrf)],
)
async def patch_decision(
    work_id: str,
    entity_id: str,
    payload: DecisionEditRequest,
    request: Request,
    auth: EditorUser,
    session: DbSession,
) -> DecisionEditOut:
    bible, index, translator_cfg, prompt_version = await bible_inputs(
        session, work_id, _settings_of(request)
    )
    try:
        await edit_mod.entity_or_404(session, work_id, entity_id)
        row, impact = await edit_mod.edit_decision(
            session,
            work_id,
            bible,
            index,
            translator_cfg,
            prompt_version,
            entity_id,
            _fields_from(payload),
            expected_version=payload.expected_version,
            invalidate=payload.invalidate,
        )
    except EntityNotFound as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except VersionConflict as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    audit.record(
        session,
        action="bible.decision_edit",
        user_id=auth.user.id,
        entity_type="term_decision",
        entity_id=entity_id,
        detail={
            "version": row.version,
            "work_id": work_id,
            "invalidate": payload.invalidate,
            "reason": payload.reason,
        },
    )
    return DecisionEditOut(decision=_decision_out(row), impact=_impact_out(impact))


@router.post(
    "/works/{work_id}/bible/entities/{entity_id}/synonyms",
    response_model=SynonymsOut,
    dependencies=[Depends(require_csrf)],
)
async def propose_synonyms(
    work_id: str,
    entity_id: str,
    payload: SynonymRequest,
    request: Request,
    auth: EditorUser,
    session: DbSession,
) -> SynonymsOut:
    settings = _settings_of(request)
    bible, _, _, prompt_version = await bible_inputs(session, work_id, settings)
    try:
        entity = await edit_mod.entity_or_404(session, work_id, entity_id)
    except EntityNotFound as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc

    decision = await edit_mod.latest_decision(session, entity_id)
    aliases = (
        (
            await session.execute(select(AliasRow).where(AliasRow.entity_id == entity_id))
        )
        .scalars()
        .all()
    )
    gateway = await request.app.state.orchestrator.gateway(f"synonyms-{work_id}")
    try:
        suggestions, call = await synonyms_mod.suggest_synonyms(
            session,
            gateway,
            entity_id=entity_id,
            canonical_form=entity.canonical_form,
            entity_type=entity.type,
            aliases=[a.alias_form for a in aliases],
            target_form=decision.target_form if decision else entity.canonical_form,
            strategie=decision.strategie if decision else None,
            decision_version=decision.version if decision else 0,
            context=payload.context,
            prompts_dir=settings.prompts_dir,
            prompt_version=prompt_version,
            bible_version=bible.version,
        )
    except Exception as exc:  # noqa: BLE001 — toute erreur LLM est visible, jamais muette
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"assistant synonymes indisponible : {exc}",
        ) from exc
    audit.record(
        session,
        action="bible.synonyms",
        user_id=auth.user.id,
        entity_type="entity",
        entity_id=entity_id,
        detail={"llm_call_id": call.id, "model": call.model},
    )
    return SynonymsOut(
        candidates=[
            SynonymCandidateOut(form=c.form, justification=c.justification)
            for c in suggestions.candidates
        ],
        model=call.model,
    )


@router.post(
    "/works/{work_id}/bible/entities/{entity_id}/review",
    response_model=TermReviewOut,
    dependencies=[Depends(require_csrf)],
)
async def review_term(
    work_id: str,
    entity_id: str,
    request: Request,
    auth: EditorUser,
    session: DbSession,
    payload: TermReviewRequest | None = None,
) -> TermReviewOut:
    """Aperçu **rapport seul** du relecteur sur une décision modifiée (D-N8).

    Même relecteur (`reviewer`, repli `judge`) et même routage par risque que la
    pré-passe ; le conseil peut trancher, mais **aucune décision n'est écrite** :
    une édition humaine n'est pas re-décidée par la machine. La décision
    courante sert de base, les champs fournis la remplacent. La table complète
    des formes cibles de la bible entre dans la détection de collision.

    Erreurs : 404 (entité/œuvre inconnue), 400 (aucune décision courante),
    409 (rôle de relecture non configuré), 502 (échec LLM).
    """
    settings = _settings_of(request)
    bible, prompt_version = await bible_for_proposals(session, work_id, settings)
    try:
        await edit_mod.entity_or_404(session, work_id, entity_id)
    except EntityNotFound as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    current = next((d for d in bible.decisions if d.entity_id == entity_id), None)
    if current is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="aucune décision courante à relire pour cette entité",
        )
    work_row = await session.get(WorkRow, work_id)
    if work_row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="œuvre introuvable")

    overrides = payload or TermReviewRequest()
    target_form = overrides.target_form if overrides.target_form is not None else current.target_form
    strategie = (
        overrides.strategie if overrides.strategie is not None else (current.strategie or "")
    )
    justification = (
        overrides.justification
        if overrides.justification is not None
        else (current.justification or "")
    )
    # Une forme/stratégie remplacée par l'éditeur invalide la confiance déclarée
    # par le namer sur l'ancienne décision : ne pas router l'aperçu sur une
    # confiance qui ne porte plus sur la décision soumise (D-N8).
    overridden = overrides.target_form is not None or overrides.strategie is not None
    confidence = None if overridden else current.confidence
    # Une décision mécanique courante non modifiée retrouve son candidat
    # mécanique (le relecteur pré-passe l'a reçu) ; une édition humaine/namer
    # n'en a pas.
    mechanical_form: str | None = None
    if not overridden and current.auteur == "nomenclature":
        entity = next((e for e in bible.entities if e.id == entity_id), None)
        if entity is not None:
            try:
                mechanical_form = nomenclature_mod.decide(
                    _resolved_for_review(bible, entity), work_row.source_language
                ).mechanical_form
            except Exception:  # noqa: BLE001 — candidat indicatif, jamais bloquant
                mechanical_form = None
    try:
        decision, table = _review_table(
            bible,
            entity_id,
            target_form,
            strategie,
            justification,
            confidence,
            mechanical_form,
        )
    except EntityNotFound as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc

    try:
        models = await effective_models(session)
        reviewer_role = "reviewer" if "reviewer" in models.roles else "judge"
        reviewer_model = models.get(reviewer_role).spec
        council_model = models.get("council").spec
        gateway = await request.app.state.orchestrator.gateway(f"bible-review-{work_id}")
        review = await review_mod.review_decision(
            gateway,
            session,
            _work_for_review(work_row),
            decision,
            all_decisions=table,
            prompt_version=prompt_version,
            reviewer_model=reviewer_model,
            reviewer_role=reviewer_role,
            council_model=council_model,
            confidence_threshold=settings.naming_confidence_threshold,
        )
    except RoleConfigError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"relecture indisponible : {exc}",
        ) from exc
    except JobCanceled:
        raise
    except Exception as exc:  # noqa: BLE001 — toute erreur LLM est visible, jamais muette
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"relecture indisponible : {exc}",
        ) from exc

    audit.record(
        session,
        action="bible.term_review",
        user_id=auth.user.id,
        entity_type="entity",
        entity_id=entity_id,
        detail={
            "work_id": work_id,
            "reviewer_model": review.reviewer_model,
            "llm_call_id": review.llm_call_id,
            "council": review.council_target_form is not None,
        },
    )
    return TermReviewOut(
        entity_id=entity_id,
        agree=review.agree,
        proposed_target_form=review.proposed_target_form,
        reason=review.reason,
        confirm_keep=review.confirm_keep,
        council_target_form=review.council_target_form,
        council_justification=review.council_justification,
        reviewer_model=review.reviewer_model,
        llm_call_id=review.llm_call_id,
    )


@router.post(
    "/works/{work_id}/bible/entities/{entity_id}/synonyms/multi",
    response_model=SynonymsMultiOut,
    dependencies=[Depends(require_csrf)],
)
async def propose_synonyms_multi(
    work_id: str,
    entity_id: str,
    payload: SynonymMultiRequest,
    request: Request,
    auth: EditorUser,
    session: DbSession,
) -> SynonymsMultiOut:
    """Propositions de variantes par **chaque** modèle actif sélectionné.

    Le prompt et le schéma sont ceux de l'assistant `analyst` ; seul le modèle
    (et son backend) change, en mémoire, par appel. Les propositions restent
    éphémères (aucune décision de bible). Un échec isolé (budget, schéma,
    troncature, transport) est rapporté pour son modèle, les autres résultats
    sont rendus ; l'erreur HTTP n'arrive que si **tous** les modèles échouent.
    """
    settings = _settings_of(request)
    bible, prompt_version = await bible_for_proposals(session, work_id, settings)
    try:
        entity = await edit_mod.entity_or_404(session, work_id, entity_id)
    except EntityNotFound as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc

    decision = await edit_mod.latest_decision(session, entity_id)
    aliases = (
        (await session.execute(select(AliasRow).where(AliasRow.entity_id == entity_id)))
        .scalars()
        .all()
    )
    targets = await _synonym_targets(session, payload.model_ids)
    try:
        analyst_cfg = (await effective_models(session)).get(synonyms_mod.SYNONYMS_ROLE)
    except RoleConfigError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"role analyst non configure : {exc}",
        ) from exc
    # Valeurs figées avant la frontière de transaction : aucune écriture du
    # endpoint ne reste ouverte pendant les appels LLM concurrents.
    canonical_form = entity.canonical_form
    entity_type = entity.type
    target_form = decision.target_form if decision else canonical_form
    strategie = decision.strategie if decision else None
    decision_version = decision.version if decision else 0
    alias_forms = [a.alias_form for a in aliases]
    bible_version = bible.version
    await session.commit()

    manager = request.app.state.orchestrator
    try:
        proposals = await synonyms_mod.suggest_synonyms_multi(
            session,
            gateway_factory=manager.gateway,
            targets=targets,
            analyst_cfg=analyst_cfg,
            entity_id=entity_id,
            canonical_form=canonical_form,
            entity_type=entity_type,
            aliases=alias_forms,
            target_form=target_form,
            strategie=strategie,
            decision_version=decision_version,
            context=payload.context,
            prompts_dir=settings.prompts_dir,
            prompt_version=prompt_version,
            bible_version=bible_version,
            concurrency=settings.llm_phase_concurrency,
            # Run propre à la requête : le budget est un plafond **par run**, donc un
            # run stable par œuvre ferait s'accumuler tous les clics passés jusqu'à
            # bloquer l'assistant. Les modèles d'un même clic partagent ce run (le
            # plafond couvre l'ensemble des appels de l'action).
            run_id=f"synonyms-multi-{work_id}-{uuid.uuid4().hex[:8]}",
            session_factory=request.app.state.session_factory,
        )
    except JobCanceled:
        raise
    except Exception as exc:  # noqa: BLE001 — erreur hors isolation (prompt, fan-out)
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"assistant synonymes indisponible : {exc}",
        ) from exc
    successes = [p for p in proposals if p.error is None]
    audit.record(
        session,
        action="bible.synonyms_multi",
        user_id=auth.user.id,
        entity_type="entity",
        entity_id=entity_id,
        detail={
            "models": [
                {
                    "model_id": p.model_id,
                    "model_name": p.model_name,
                    "backend_id": p.backend_id,
                    "backend_name": p.backend_name,
                }
                for p in proposals
            ],
            "llm_call_ids": [p.llm_call_id for p in proposals if p.llm_call_id is not None],
            "ok": len(successes),
            "errors": len(proposals) - len(successes),
        },
    )
    await session.commit()
    if not successes:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail={
                "message": "assistant synonymes indisponible pour tous les modeles",
                "errors": [
                    {"model_id": p.model_id, "model_name": p.model_name, "error": p.error}
                    for p in proposals
                ],
            },
        )
    return SynonymsMultiOut(
        proposals=[
            SynonymProposalOut(
                model_id=p.model_id,
                model_name=p.model_name,
                backend_id=p.backend_id,
                backend_name=p.backend_name,
                candidates=[
                    SynonymCandidateOut(form=c.form, justification=c.justification)
                    for c in p.candidates
                ],
                cost_usd=p.cost_usd,
                latency_ms=p.latency_ms,
                cached=p.cached,
                error=p.error,
            )
            for p in proposals
        ]
    )


# --------------------------------------------------------------- W6 : familles


def _edit_http_error(exc: Exception) -> HTTPException:
    if isinstance(exc, VersionConflict):
        return HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc))
    if isinstance(exc, InvalidEdit):
        return HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))
    return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))


def _family_out(family: str, row: Any, impact: edit_mod.Impact | None) -> BibleEditOut:
    return BibleEditOut(
        family=family,
        row={
            "id": row.id,
            "version": row.version,
            "auteur": row.auteur,
        },
        impact=_impact_out(impact),
    )


@router.post(
    "/works/{work_id}/bible/aliases",
    response_model=BibleEditOut,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_csrf)],
)
async def add_bible_alias(
    work_id: str,
    payload: AliasCreateRequest,
    request: Request,
    auth: EditorUser,
    session: DbSession,
) -> BibleEditOut:
    bible, index, translator_cfg, prompt_version = await bible_inputs(
        session, work_id, _settings_of(request)
    )
    try:
        row, impact = await edit_mod.add_alias(
            session,
            work_id,
            bible,
            index,
            translator_cfg,
            prompt_version,
            payload.entity_id,
            {
                "alias_form": payload.alias_form,
                "from_chapter": payload.from_chapter,
                "to_chapter": payload.to_chapter,
                "frequency": payload.frequency,
            },
            invalidate=payload.invalidate,
        )
    except (EntityNotFound, RowNotFound, InvalidEdit) as exc:
        raise _edit_http_error(exc) from exc
    audit.record(
        session,
        action="bible.alias_add",
        user_id=auth.user.id,
        entity_type="alias",
        entity_id=str(row.id),
        detail={"work_id": work_id, "entity_id": payload.entity_id, "reason": payload.reason},
    )
    return _family_out("alias", row, impact)


def _edit_fields(payload: Any) -> dict[str, Any]:
    """Champs explicitement fournis par l'édition (les absents gardent l'actuel)."""
    fields: dict[str, Any] = payload.model_dump(exclude_unset=True)
    for key in ("expected_version", "invalidate", "reason"):
        fields.pop(key, None)
    return fields


@router.patch(
    "/works/{work_id}/bible/aliases/{alias_id}",
    response_model=BibleEditOut,
    dependencies=[Depends(require_csrf)],
)
async def patch_bible_alias(
    work_id: str,
    alias_id: int,
    payload: AliasEditRequest,
    request: Request,
    auth: EditorUser,
    session: DbSession,
) -> BibleEditOut:
    bible, index, translator_cfg, prompt_version = await bible_inputs(
        session, work_id, _settings_of(request)
    )
    try:
        row, impact = await edit_mod.edit_alias(
            session,
            work_id,
            bible,
            index,
            translator_cfg,
            prompt_version,
            alias_id,
            _edit_fields(payload),
            expected_version=payload.expected_version,
            invalidate=payload.invalidate,
        )
    except (EntityNotFound, RowNotFound, InvalidEdit, VersionConflict) as exc:
        raise _edit_http_error(exc) from exc
    audit.record(
        session,
        action="bible.alias_edit",
        user_id=auth.user.id,
        entity_type="alias",
        entity_id=str(alias_id),
        detail={"work_id": work_id, "version": row.version, "reason": payload.reason},
    )
    return _family_out("alias", row, impact)


@router.post(
    "/works/{work_id}/bible/facts",
    response_model=BibleEditOut,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_csrf)],
)
async def add_bible_fact(
    work_id: str,
    payload: FactCreateRequest,
    request: Request,
    auth: EditorUser,
    session: DbSession,
) -> BibleEditOut:
    bible, index, translator_cfg, prompt_version = await bible_inputs(
        session, work_id, _settings_of(request)
    )
    try:
        row, impact = await edit_mod.add_fact(
            session,
            work_id,
            bible,
            index,
            translator_cfg,
            prompt_version,
            payload.entity_id,
            {
                "fact": payload.fact,
                "revealed_at_chapter": payload.revealed_at_chapter,
            },
            invalidate=payload.invalidate,
        )
    except (EntityNotFound, RowNotFound, InvalidEdit) as exc:
        raise _edit_http_error(exc) from exc
    audit.record(
        session,
        action="bible.fact_add",
        user_id=auth.user.id,
        entity_type="character_fact",
        entity_id=str(row.id),
        detail={"work_id": work_id, "entity_id": payload.entity_id, "reason": payload.reason},
    )
    return _family_out("fact", row, impact)


@router.patch(
    "/works/{work_id}/bible/facts/{fact_id}",
    response_model=BibleEditOut,
    dependencies=[Depends(require_csrf)],
)
async def patch_bible_fact(
    work_id: str,
    fact_id: int,
    payload: FactEditRequest,
    request: Request,
    auth: EditorUser,
    session: DbSession,
) -> BibleEditOut:
    bible, index, translator_cfg, prompt_version = await bible_inputs(
        session, work_id, _settings_of(request)
    )
    try:
        row, impact = await edit_mod.edit_fact(
            session,
            work_id,
            bible,
            index,
            translator_cfg,
            prompt_version,
            fact_id,
            _edit_fields(payload),
            expected_version=payload.expected_version,
            invalidate=payload.invalidate,
        )
    except (EntityNotFound, RowNotFound, InvalidEdit, VersionConflict) as exc:
        raise _edit_http_error(exc) from exc
    audit.record(
        session,
        action="bible.fact_edit",
        user_id=auth.user.id,
        entity_type="character_fact",
        entity_id=str(fact_id),
        detail={"work_id": work_id, "version": row.version, "reason": payload.reason},
    )
    return _family_out("fact", row, impact)


@router.patch(
    "/works/{work_id}/bible/entities/{entity_id}/gender",
    response_model=BibleEditOut,
    dependencies=[Depends(require_csrf)],
)
async def patch_entity_gender(
    work_id: str,
    entity_id: str,
    payload: GenderEditRequest,
    request: Request,
    auth: EditorUser,
    session: DbSession,
) -> BibleEditOut:
    bible, index, translator_cfg, prompt_version = await bible_inputs(
        session, work_id, _settings_of(request)
    )
    try:
        row, impact = await edit_mod.edit_gender(
            session,
            work_id,
            bible,
            index,
            translator_cfg,
            prompt_version,
            entity_id,
            payload.gender,
            from_chapter=payload.from_chapter,
            invalidate=payload.invalidate,
        )
    except (EntityNotFound, RowNotFound, InvalidEdit) as exc:
        raise _edit_http_error(exc) from exc
    audit.record(
        session,
        action="bible.gender_edit",
        user_id=auth.user.id,
        entity_type="person_marker",
        entity_id=str(row.id),
        detail={
            "work_id": work_id,
            "entity_id": entity_id,
            "gender": payload.gender,
            "reason": payload.reason,
        },
    )
    return _family_out("gender", row, impact)


@router.post(
    "/works/{work_id}/bible/address-rules",
    response_model=BibleEditOut,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_csrf)],
)
async def add_bible_address_rule(
    work_id: str,
    payload: AddressRuleCreateRequest,
    request: Request,
    auth: EditorUser,
    session: DbSession,
) -> BibleEditOut:
    bible, index, translator_cfg, prompt_version = await bible_inputs(
        session, work_id, _settings_of(request)
    )
    try:
        row, impact = await edit_mod.add_address_rule(
            session,
            work_id,
            bible,
            index,
            translator_cfg,
            prompt_version,
            {
                "entity_a": payload.entity_a,
                "entity_b": payload.entity_b,
                "form": payload.form,
                "from_chapter": payload.from_chapter,
                "to_chapter": payload.to_chapter,
            },
            invalidate=payload.invalidate,
        )
    except (EntityNotFound, RowNotFound, InvalidEdit) as exc:
        raise _edit_http_error(exc) from exc
    audit.record(
        session,
        action="bible.address_add",
        user_id=auth.user.id,
        entity_type="address_rule",
        entity_id=str(row.id),
        detail={"work_id": work_id, "reason": payload.reason},
    )
    return _family_out("address-rule", row, impact)


@router.patch(
    "/works/{work_id}/bible/address-rules/{rule_id}",
    response_model=BibleEditOut,
    dependencies=[Depends(require_csrf)],
)
async def patch_bible_address_rule(
    work_id: str,
    rule_id: int,
    payload: AddressRuleEditRequest,
    request: Request,
    auth: EditorUser,
    session: DbSession,
) -> BibleEditOut:
    bible, index, translator_cfg, prompt_version = await bible_inputs(
        session, work_id, _settings_of(request)
    )
    try:
        row, impact = await edit_mod.edit_address_rule(
            session,
            work_id,
            bible,
            index,
            translator_cfg,
            prompt_version,
            rule_id,
            _edit_fields(payload),
            expected_version=payload.expected_version,
            invalidate=payload.invalidate,
        )
    except (EntityNotFound, RowNotFound, InvalidEdit, VersionConflict) as exc:
        raise _edit_http_error(exc) from exc
    audit.record(
        session,
        action="bible.address_edit",
        user_id=auth.user.id,
        entity_type="address_rule",
        entity_id=str(rule_id),
        detail={"work_id": work_id, "version": row.version, "reason": payload.reason},
    )
    return _family_out("address-rule", row, impact)


@router.post(
    "/works/{work_id}/bible/relations",
    response_model=BibleEditOut,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_csrf)],
)
async def add_bible_relation(
    work_id: str,
    payload: RelationCreateRequest,
    request: Request,
    auth: EditorUser,
    session: DbSession,
) -> BibleEditOut:
    bible, index, translator_cfg, prompt_version = await bible_inputs(
        session, work_id, _settings_of(request)
    )
    try:
        row, impact = await edit_mod.add_relation(
            session,
            work_id,
            bible,
            index,
            translator_cfg,
            prompt_version,
            {
                "subject_id": payload.subject_id,
                "object_id": payload.object_id,
                "relation": payload.relation,
                "evidence": [e.model_dump() for e in payload.evidence],
                "from_chapter": payload.from_chapter,
            },
            invalidate=payload.invalidate,
        )
    except (EntityNotFound, RowNotFound, InvalidEdit) as exc:
        raise _edit_http_error(exc) from exc
    audit.record(
        session,
        action="bible.relation_add",
        user_id=auth.user.id,
        entity_type="entity_relation",
        entity_id=str(row.id),
        detail={"work_id": work_id, "reason": payload.reason},
    )
    return _family_out("relation", row, impact)


@router.patch(
    "/works/{work_id}/bible/relations/{relation_id}",
    response_model=BibleEditOut,
    dependencies=[Depends(require_csrf)],
)
async def patch_bible_relation(
    work_id: str,
    relation_id: int,
    payload: RelationEditRequest,
    request: Request,
    auth: EditorUser,
    session: DbSession,
) -> BibleEditOut:
    bible, index, translator_cfg, prompt_version = await bible_inputs(
        session, work_id, _settings_of(request)
    )
    fields = _edit_fields(payload)
    if "evidence" in fields:
        fields["evidence"] = [dict(e) for e in fields["evidence"]]
    try:
        row, impact = await edit_mod.edit_relation(
            session,
            work_id,
            bible,
            index,
            translator_cfg,
            prompt_version,
            relation_id,
            fields,
            expected_version=payload.expected_version,
            invalidate=payload.invalidate,
        )
    except (EntityNotFound, RowNotFound, InvalidEdit, VersionConflict) as exc:
        raise _edit_http_error(exc) from exc
    audit.record(
        session,
        action="bible.relation_edit",
        user_id=auth.user.id,
        entity_type="entity_relation",
        entity_id=str(relation_id),
        detail={"work_id": work_id, "version": row.version, "reason": payload.reason},
    )
    return _family_out("relation", row, impact)


@router.patch(
    "/works/{work_id}/bible/style",
    response_model=BibleEditOut,
    dependencies=[Depends(require_csrf)],
)
async def patch_bible_style(
    work_id: str,
    payload: StyleEditRequest,
    request: Request,
    auth: EditorUser,
    session: DbSession,
) -> BibleEditOut:
    bible, index, translator_cfg, prompt_version = await bible_inputs(
        session, work_id, _settings_of(request)
    )
    try:
        row, impact = await edit_mod.edit_style(
            session,
            work_id,
            bible,
            index,
            translator_cfg,
            prompt_version,
            payload.content,
            expected_version=payload.expected_version,
            invalidate=payload.invalidate,
        )
    except (EntityNotFound, RowNotFound, InvalidEdit, VersionConflict) as exc:
        raise _edit_http_error(exc) from exc
    audit.record(
        session,
        action="bible.style_edit",
        user_id=auth.user.id,
        entity_type="style_guide",
        entity_id=work_id,
        detail={"work_id": work_id, "version": row.version, "reason": payload.reason},
    )
    return BibleEditOut(
        family="style",
        row={"id": row.id, "version": row.version, "auteur": row.auteur},
        impact=_impact_out(impact),
    )
