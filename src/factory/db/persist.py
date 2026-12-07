"""Persistance de l'IR en base (idempotente par ID stable)."""

from __future__ import annotations

import json
import re
from collections.abc import Iterable
from typing import Any, cast

from sqlalchemy import CursorResult, Delete, delete, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from factory.db.orm import AddressRule as AddressRuleRow
from factory.db.orm import Alias as AliasRow
from factory.db.orm import Arc as ArcRow
from factory.db.orm import AuditFindingRow, current_fact_rows, utcnow
from factory.db.orm import Chapter as ChapterRow
from factory.db.orm import ChapterAuthorNote as ChapterAuthorNoteRow
from factory.db.orm import CharacterFact as CharacterFactRow
from factory.db.orm import Entity as EntityRow
from factory.db.orm import EntityRelation as EntityRelationRow
from factory.db.orm import Job as JobRow
from factory.db.orm import LlmCall as LlmCallRow
from factory.db.orm import PersonMarker as PersonMarkerRow
from factory.db.orm import QaResult as QaResultRow
from factory.db.orm import Segment as SegmentRow
from factory.db.orm import SegmentRisk as SegmentRiskRow
from factory.db.orm import SegmentTerm as SegmentTermRow
from factory.db.orm import StyleGuide as StyleGuideRow
from factory.db.orm import Summary as SummaryRow
from factory.db.orm import TermDecision as TermDecisionRow
from factory.db.orm import Translation as TranslationRow
from factory.db.orm import Work as WorkRow
from factory.db.orm import WorkMetadata as WorkMetadataRow
from factory.db.orm import WorkRelation as WorkRelationRow
from factory.models.bible import (
    AddressRule,
    Alias,
    Bible,
    CharacterFact,
    Entity,
    EntityRelation,
    EntityType,
    PersonMarker,
    RelationEvidence,
    SegmentRisk,
    StyleGuide,
    Summary,
    TermDecision,
)
from factory.models.ir import Arc, AuthorNote, Chapter, Segment, SegmentType
from factory.models.ir import Work as WorkIR
from factory.models.relations import RelationKind, WorkRelation


def is_human_model(model: str | None) -> bool:
    """Retouche humaine : modèle ``human``/``human|<modèle>`` (racine avant ``|``).

    Convention unique partagée par la persistance, la relecture web, la fusion
    V-16 et l'export JSONL — une seule parse de la marque, jamais recopiée.
    """
    return (model or "").split("|", 1)[0] == "human"


async def work_exists(session: AsyncSession, work_id: str) -> bool:
    """Existence d'une œuvre — garde-fou léger, sans reconstruction de l'IR.

    Pour les étapes qui n'ont besoin de l'IR que conditionnellement (audit
    fermé G-1) : le contrôle `œuvre introuvable` ne doit pas payer le
    chargement complet du roman.
    """
    return (await session.get(WorkRow, work_id)) is not None


async def load_work(
    session: AsyncSession,
    work_id: str,
    *,
    chapter_indices: set[int] | None = None,
) -> WorkIR | None:
    """Reconstruit l'IR d'une œuvre depuis la base (arcs, chapitres, segments).

    `chapter_indices` restreint le chargement aux chapitres demandés (segments
    inclus) : l'invalidation ne paie pas le roman entier en mémoire (R7).
    """
    work_row = await session.get(WorkRow, work_id)
    if work_row is None:
        return None
    arcs = (
        (await session.execute(select(ArcRow).where(ArcRow.work_id == work_id).order_by(ArcRow.index)))
        .scalars()
        .all()
    )
    chapter_query = select(ChapterRow).where(ChapterRow.work_id == work_id)
    if chapter_indices is not None:
        chapter_query = chapter_query.where(ChapterRow.index.in_(sorted(chapter_indices)))
    chapters = (
        (await session.execute(chapter_query.order_by(ChapterRow.index))).scalars().all()
    )
    work = WorkIR(
        id=work_row.id,
        title=work_row.title,
        author=work_row.author,
        source_language=work_row.source_language,
        target_language=work_row.target_language,
        source_file=work_row.source_file,
        source_sha256=work_row.source_sha256,
        translation_policy=work_row.translation_policy,
    )
    for arc in arcs:
        work.arcs.append(
            Arc(
                index=arc.index,
                name=arc.name,
                chapter_start=arc.chapter_start,
                chapter_end=arc.chapter_end,
            )
        )
    for ch in chapters:
        segments = (
            (
                await session.execute(
                    select(SegmentRow).where(SegmentRow.chapter_id == ch.id).order_by(SegmentRow.index)
                )
            )
            .scalars()
            .all()
        )
        chapter = Chapter(index=ch.index, title=ch.title, char_count=ch.char_count)
        for s in segments:
            chapter.segments.append(
                Segment(
                    id=s.id,
                    chapter_index=ch.index,
                    index=s.index,
                    source_text=s.source_text,
                    source_hash=s.source_hash,
                    char_count=s.char_count,
                    type=SegmentType(s.type),
                )
            )
        notes = (
            (
                await session.execute(
                    select(ChapterAuthorNoteRow)
                    .where(ChapterAuthorNoteRow.chapter_id == ch.id)
                    .order_by(ChapterAuthorNoteRow.id)
                )
            )
            .scalars()
            .all()
        )
        chapter.author_notes = [
            AuthorNote(chapter_index=ch.index, text=note.text, cause=note.cause)
            for note in notes
        ]
        work.chapters.append(chapter)
    return work


def _parse_evidence(raw: str | None, from_chapter: int | None) -> list[RelationEvidence]:
    """Preuves d'une relation : JSON `[{"c": chapitre, "q": citation"}]`.

    Repli legacy : une chaîne non-JSON (ancien format « citation; citation »)
    devient une entrée unique datée du `from_chapter` de la relation.
    """
    if not raw:
        return []
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return [RelationEvidence(chapter=from_chapter or 1, quote=raw)]
    if not isinstance(data, list):
        return []
    out: list[RelationEvidence] = []
    for item in data:
        if not isinstance(item, dict):
            continue
        chapter, quote = item.get("c"), item.get("q")
        if isinstance(chapter, int) and isinstance(quote, str) and quote:
            out.append(RelationEvidence(chapter=chapter, quote=quote))
    return out


async def save_work_metadata(
    session: AsyncSession,
    work_id: str,
    *,
    title: tuple[str, str],
    author: tuple[str, str],
    model: str,
    prompt_version: str,
) -> None:
    """Enregistre la forme cible du titre et de l'auteur (E-4, append-only).

    Chaque champ est une paire `(source, cible)` ; la dernière ligne par champ
    fait foi (`latest_work_metadata`). La provenance (modèle, version de prompt)
    est portée par la ligne (invariant 9).
    """
    for field, (source_text, target_text) in (("title", title), ("author", author)):
        session.add(
            WorkMetadataRow(
                work_id=work_id,
                field=field,
                source_text=source_text,
                target_text=target_text,
                model=model,
                prompt_version=prompt_version,
            )
        )


async def latest_work_metadata(session: AsyncSession, work_id: str) -> dict[str, WorkMetadataRow]:
    """Dernière ligne `work_metadata` par champ (`title`/`author`) ; `{}` si absente."""
    rows = (
        (
            await session.execute(
                select(WorkMetadataRow)
                .where(WorkMetadataRow.work_id == work_id)
                .order_by(WorkMetadataRow.id)
            )
        )
        .scalars()
        .all()
    )
    out: dict[str, WorkMetadataRow] = {}
    for row in rows:
        out[row.field] = row
    return out


#: Lignes finales d'une traduction (invariant 9 : une seule ligne courante).
FINAL_STATUSES = ("accepted", "flagged")
#: Lignes ouvertes : finales **et** proposition en attente. Ensemble unique
#: partagé par tous les call sites de remplacement (invariant 9).
OPEN_STATUSES = (*FINAL_STATUSES, "draft")


def _latest_term_rows(
    decision_rows: Iterable[TermDecisionRow], alias_rows: Iterable[AliasRow]
) -> tuple[dict[str, TermDecisionRow], dict[tuple[str, str], AliasRow]]:
    """Dernière décision par entité, dernier alias par (entité, forme).

    Règle unique partagée par `load_bible` et `load_bible_terms` (aucune dérive
    possible entre les deux chargements) : append-only, la plus haute version
    gagne ; égalité de version → ligne `human`, puis la plus récente.
    """
    latest_decision: dict[str, TermDecisionRow] = {}
    for d in decision_rows:
        cur = latest_decision.get(d.entity_id)
        if cur is None or d.version > cur.version:
            latest_decision[d.entity_id] = d
    latest_alias: dict[tuple[str, str], AliasRow] = {}
    for a in alias_rows:
        key = (a.entity_id, a.alias_form)
        cur_alias = latest_alias.get(key)
        if cur_alias is None or (a.version, a.auteur == "human", a.id) > (
            cur_alias.version,
            cur_alias.auteur == "human",
            cur_alias.id,
        ):
            latest_alias[key] = a
    return latest_decision, latest_alias


def _bible_version(
    latest_decision: dict[str, TermDecisionRow],
    style_version: int | None,
    fact_versions: Iterable[int],
    alias_versions: Iterable[int] = (),
) -> int:
    """Version de bible : décisions, style, faits **et alias** courants.

    Les alias sont rendus dans le prompt : les ignorer laisserait une traduction
    périmée après leur édition (invariant 6). Les marqueurs de personne (C-2) ne
    sont pas encore rendus : leur ref de `context_hash` arrive avec le rendu de
    genre (J6, `entity_refs` gagne `gv`) — rien à invalider avant.
    """
    version = max((d.version for d in latest_decision.values()), default=0)
    if style_version is not None:
        version = max(version, style_version)
    version = max(version, max(fact_versions, default=0))
    return max(version, max(alias_versions, default=0))


async def load_bible(session: AsyncSession, work_id: str) -> Bible | None:
    """Reconstruit la vue agrégée de la bible depuis la base.

    Une seule décision par entité (la dernière version), le guide de style dernier,
    tous les résumés, faits et règles d'appel. Retourne `None` si l'œuvre est absente.
    """
    work_row = await session.get(WorkRow, work_id)
    if work_row is None:
        return None

    # Risques de segment : indépendants des entités (chargés même sans entité).
    risk_rows = (
        (
            await session.execute(
                select(SegmentRiskRow)
                .join(SegmentRow, SegmentRiskRow.segment_id == SegmentRow.id)
                .join(ChapterRow, SegmentRow.chapter_id == ChapterRow.id)
                .where(ChapterRow.work_id == work_id)
                .order_by(SegmentRiskRow.segment_id, SegmentRiskRow.version)
            )
        )
        .scalars()
        .all()
    )
    risks = [
        SegmentRisk(
            segment_id=r.segment_id,
            note=r.note,
            chapter_index=r.chapter_index,
            version=r.version,
            auteur=r.auteur,
        )
        for r in risk_rows
    ]

    # Série littéraire : résumé de l'œuvre de référence **lu à travers** (jamais
    # copié) — `sequel` en priorité, puis `same_universe` ; une préquelle n'hérite
    # d'aucun résumé (anachronique, profil D3).
    prior_summary: Summary | None = None
    prior_kind: RelationKind | None = None
    work_rel_rows = sorted(
        (
            await session.execute(
                select(WorkRelationRow).where(WorkRelationRow.work_id == work_id)
            )
        )
        .scalars()
        .all(),
        key=lambda r: (0 if r.kind == RelationKind.SEQUEL.value else 1, r.related_work_id),
    )
    for rel in work_rel_rows:
        kind = RelationKind(rel.kind)
        if kind is RelationKind.PREQUEL:
            continue
        parent_row = (
            (
                await session.execute(
                    select(SummaryRow)
                    .where(
                        SummaryRow.work_id == rel.related_work_id,
                        SummaryRow.scope == "work",
                        SummaryRow.ref_id == rel.related_work_id,
                    )
                    .order_by(SummaryRow.version.desc())
                )
            )
            .scalars()
            .first()
        )
        if parent_row is not None:
            prior_summary = Summary(
                work_id=rel.related_work_id,
                scope="work",
                ref_id=parent_row.ref_id,
                text=parent_row.text,
                version=parent_row.version,
            )
            prior_kind = kind
            break

    entity_rows = (
        (await session.execute(select(EntityRow).where(EntityRow.work_id == work_id))).scalars().all()
    )
    if not entity_rows:
        return Bible(
            work_id=work_id,
            version=0,
            risks=risks,
            prior_summary=prior_summary,
            prior_kind=prior_kind,
        )

    entity_ids = [e.id for e in entity_rows]
    alias_rows = (
        (await session.execute(select(AliasRow).where(AliasRow.entity_id.in_(entity_ids)))).scalars().all()
    )
    decision_rows = (
        (await session.execute(select(TermDecisionRow).where(TermDecisionRow.entity_id.in_(entity_ids))))
        .scalars()
        .all()
    )
    fact_rows = (
        (
            await session.execute(
                select(CharacterFactRow).where(CharacterFactRow.entity_id.in_(entity_ids))
            )
        )
        .scalars()
        .all()
    )
    marker_rows = (
        (
            await session.execute(
                select(PersonMarkerRow)
                .where(PersonMarkerRow.entity_id.in_(entity_ids))
                .order_by(PersonMarkerRow.entity_id, PersonMarkerRow.kind, PersonMarkerRow.version)
            )
        )
        .scalars()
        .all()
    )
    address_rows = (
        (
            await session.execute(
                select(AddressRuleRow).where(
                    AddressRuleRow.entity_a.in_(entity_ids), AddressRuleRow.entity_b.in_(entity_ids)
                )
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
                    EntityRelationRow.subject_id.in_(entity_ids),
                    EntityRelationRow.object_id.in_(entity_ids),
                )
                .order_by(
                    EntityRelationRow.subject_id,
                    EntityRelationRow.object_id,
                    EntityRelationRow.version,
                )
            )
        )
        .scalars()
        .all()
    )
    style_row = (
        (
            await session.execute(
                select(StyleGuideRow)
                .where(StyleGuideRow.work_id == work_id)
                .order_by(StyleGuideRow.version.desc())
            )
        )
        .scalars()
        .first()
    )
    summary_rows = (
        (
            await session.execute(
                select(SummaryRow).where(SummaryRow.work_id == work_id).order_by(SummaryRow.version.desc())
            )
        )
        .scalars()
        .all()
    )

    latest_decision, latest_alias = _latest_term_rows(decision_rows, alias_rows)

    # Faits courants : les lignes remplacées par une édition (`supersedes_id`)
    # ou par un fold de la pré-passe (`supersedes_ids`, D-5) sortent de la vue
    # (l'historique reste en base, append-only). Définition partagée avec le
    # fold pré-passe (`factory.db.orm.current_fact_rows`, D-5).
    current_facts = current_fact_rows(fact_rows)

    # Dernier résumé par (scope, ref_id).
    latest_summary: dict[tuple[str, str], SummaryRow] = {}
    for s in summary_rows:
        key = (s.scope, s.ref_id)
        cur_summary = latest_summary.get(key)
        if cur_summary is None or s.version > cur_summary.version:
            latest_summary[key] = s

    bible_version = _bible_version(
        latest_decision,
        style_row.version if style_row is not None else None,
        (f.version for f in current_facts),
        (a.version for a in latest_alias.values()),
    )

    return Bible(
        work_id=work_id,
        version=bible_version,
        entities=[
            Entity(
                id=e.id,
                work_id=work_id,
                type=EntityType(e.type),
                canonical_form=e.canonical_form,
                first_chapter=e.first_chapter,
                revealed_at_chapter=e.revealed_at_chapter,
                gender=e.gender,
                gender_from_chapter=e.gender_from_chapter,
                role=e.role,
                disambiguator=e.disambiguator,
                alias_of=e.alias_of,
                alias_of_from_chapter=e.alias_of_from_chapter,
                origin_work_id=e.origin_work_id,
                origin_ref_id=e.origin_ref_id,
            )
            for e in entity_rows
        ],
        aliases=[
            Alias(
                id=a.id,
                entity_id=a.entity_id,
                alias_form=a.alias_form,
                from_chapter=a.from_chapter,
                to_chapter=a.to_chapter,
                frequency=a.frequency,
                version=a.version,
                auteur=a.auteur,
                origin_work_id=a.origin_work_id,
                origin_ref_id=a.origin_ref_id,
            )
            for a in latest_alias.values()
        ],
        decisions=[
            TermDecision(
                id=str(d.id),
                entity_id=d.entity_id,
                target_form=d.target_form,
                strategie=d.strategie,
                justification=d.justification,
                valid_from_chapter=d.valid_from_chapter,
                valid_to_chapter=d.valid_to_chapter,
                version=d.version,
                auteur=d.auteur,
                confidence=d.confidence,
                origin_work_id=d.origin_work_id,
                origin_ref_id=d.origin_ref_id,
            )
            for d in latest_decision.values()
        ],
        facts=[
            CharacterFact(
                id=f.id,
                entity_id=f.entity_id,
                fact=f.fact,
                revealed_at_chapter=f.revealed_at_chapter,
                version=f.version,
                auteur=f.auteur,
                supersedes_id=f.supersedes_id,
                supersedes_ids=list(f.supersedes_ids or ()),
                statut=f.statut,
                camp=f.camp,
                origin_work_id=f.origin_work_id,
                origin_ref_id=f.origin_ref_id,
            )
            for f in current_facts
        ],
        person_markers=[
            PersonMarker(
                id=m.id,
                entity_id=m.entity_id,
                kind=m.kind,
                form=m.form,
                chapter=m.chapter,
                gender=m.gender,
                register_info=m.register,
                peer_entity_id=m.peer_entity_id,
                evidence=m.evidence,
                version=m.version,
                auteur=m.auteur,
                origin_work_id=m.origin_work_id,
                origin_ref_id=m.origin_ref_id,
            )
            for m in marker_rows
        ],
        address_rules=[
            AddressRule(
                id=r.id,
                entity_a=r.entity_a,
                entity_b=r.entity_b,
                form=r.form,
                niveau=r.niveau,
                from_chapter=r.from_chapter,
                to_chapter=r.to_chapter,
                version=r.version,
                auteur=r.auteur,
                origin_work_id=r.origin_work_id,
                origin_ref_id=r.origin_ref_id,
            )
            for r in address_rows
        ],
        relations=[
            EntityRelation(
                id=r.id,
                subject_id=r.subject_id,
                object_id=r.object_id,
                relation=r.relation,
                evidence=_parse_evidence(r.evidence, r.from_chapter),
                from_chapter=r.from_chapter,
                version=r.version,
                auteur=r.auteur,
                origin_work_id=r.origin_work_id,
                origin_ref_id=r.origin_ref_id,
            )
            for r in relation_rows
        ],
        risks=risks,
        style_guide=(
            StyleGuide(
                work_id=work_id,
                version=style_row.version,
                content=dict(style_row.content),
                auteur=style_row.auteur,
                origin_work_id=style_row.origin_work_id,
                origin_ref_id=style_row.origin_ref_id,
            )
            if style_row is not None
            else None
        ),
        summaries=[
            Summary(work_id=work_id, scope=s.scope, ref_id=s.ref_id, text=s.text, version=s.version)
            for s in latest_summary.values()
        ],
        prior_summary=prior_summary,
        prior_kind=prior_kind,
    )


async def load_bible_terms(session: AsyncSession, work_id: str) -> Bible | None:
    """Bible allégée : entités, alias et dernières décisions de terminologie.

    Suffisante au matching d'expressions (`web.routers.review`) — qui n'a pas
    besoin des résumés, faits et règles d'appel que charge `load_bible`. Retourne
    `None` si l'œuvre est absente.
    """
    work_row = await session.get(WorkRow, work_id)
    if work_row is None:
        return None
    entity_rows = (
        (await session.execute(select(EntityRow).where(EntityRow.work_id == work_id))).scalars().all()
    )
    if not entity_rows:
        return Bible(work_id=work_id, version=0)
    entity_ids = [e.id for e in entity_rows]
    alias_rows = (
        (await session.execute(select(AliasRow).where(AliasRow.entity_id.in_(entity_ids)))).scalars().all()
    )
    decision_rows = (
        (await session.execute(select(TermDecisionRow).where(TermDecisionRow.entity_id.in_(entity_ids))))
        .scalars()
        .all()
    )

    latest_decision, latest_alias = _latest_term_rows(decision_rows, alias_rows)

    # Même notion de version que `load_bible` : le guide de style et les faits
    # participent (agrégats seuls, sans charger les lignes).
    style_version = (
        (
            await session.execute(
                select(StyleGuideRow.version)
                .where(StyleGuideRow.work_id == work_id)
                .order_by(StyleGuideRow.version.desc())
                .limit(1)
            )
        )
        .scalars()
        .first()
    )
    superseded_fact_ids = select(CharacterFactRow.supersedes_id).where(
        CharacterFactRow.supersedes_id.is_not(None)
    )
    fact_version = (
        await session.execute(
            select(func.max(CharacterFactRow.version)).where(
                CharacterFactRow.entity_id.in_(entity_ids),
                CharacterFactRow.id.notin_(superseded_fact_ids),
            )
        )
    ).scalar_one_or_none()
    bible_version = _bible_version(
        latest_decision,
        style_version,
        [fact_version] if fact_version is not None else [],
        (a.version for a in latest_alias.values()),
    )

    return Bible(
        work_id=work_id,
        version=bible_version,
        entities=[
            Entity(
                id=e.id,
                work_id=work_id,
                type=EntityType(e.type),
                canonical_form=e.canonical_form,
                first_chapter=e.first_chapter,
                revealed_at_chapter=e.revealed_at_chapter,
                origin_work_id=e.origin_work_id,
                origin_ref_id=e.origin_ref_id,
            )
            for e in entity_rows
        ],
        aliases=[
            Alias(
                id=a.id,
                entity_id=a.entity_id,
                alias_form=a.alias_form,
                from_chapter=a.from_chapter,
                to_chapter=a.to_chapter,
                frequency=a.frequency,
                version=a.version,
                auteur=a.auteur,
                origin_work_id=a.origin_work_id,
                origin_ref_id=a.origin_ref_id,
            )
            for a in latest_alias.values()
        ],
        decisions=[
            TermDecision(
                id=str(d.id),
                entity_id=d.entity_id,
                target_form=d.target_form,
                strategie=d.strategie,
                justification=d.justification,
                valid_from_chapter=d.valid_from_chapter,
                valid_to_chapter=d.valid_to_chapter,
                version=d.version,
                auteur=d.auteur,
                confidence=d.confidence,
                origin_work_id=d.origin_work_id,
                origin_ref_id=d.origin_ref_id,
            )
            for d in latest_decision.values()
        ],
    )


async def next_attempt(session: AsyncSession, segment_ids: list[str]) -> int:
    """Prochaine tentative d'un ensemble de segments : `max(attempt) + 1`.

    Règle unique partagée par l'édition humaine et la re-traduction, calculée
    sur **toutes** les lignes (brouillons compris) : deux numéros de version ne
    peuvent jamais coexister pour un même segment.
    """
    if not segment_ids:
        return 1
    current = (
        await session.execute(
            select(func.max(TranslationRow.attempt)).where(TranslationRow.segment_id.in_(segment_ids))
        )
    ).scalar()
    return int(current or 0) + 1


async def delete_qa_for_translations(
    session: AsyncSession, translation_ids: Iterable[int]
) -> int:
    """Supprime les `qa_results` rattachés aux traductions remplacées.

    Règle unique de cycle de vie : un verdict ne survit jamais à la ligne qu'il
    décrivait. Les appelants suppriment les QA **avant** de republier une ligne
    finale (ou juste après l'avoir supplantée), de sorte que seuls les verdicts
    de la traduction finale courante restent visibles et agrégés. Les lignes
    conservées pour la provenance (tentative de seconde chance écartée) gardent
    leurs QA, exclues des lectures par `qa_rows_for_translation`.
    """
    ids = sorted({int(translation_id) for translation_id in translation_ids})
    if not ids:
        return 0
    deleted = 0
    # SQLite limite le nombre de variables d'une requete : borner les lots
    # garde la purge utilisable sur les invalidations de chapitre massives.
    for start in range(0, len(ids), 500):
        batch = ids[start : start + 500]
        result = cast(
            "CursorResult[Any]",
            await session.execute(
                delete(QaResultRow).where(QaResultRow.translation_id.in_(batch))
            ),
        )
        deleted += int(result.rowcount or 0)
    return deleted


async def supersede_open_translations_for_segments(
    session: AsyncSession, segment_ids: Iterable[str]
) -> int:
    """Supplante les lignes ouvertes d'un ensemble de segments et purge leur QA.

    Une seule ligne courante par segment (invariant 9) : les lignes remplacées
    restent consultables avec `status="superseded"` (provenance intacte) mais
    ne portent plus de verdict — celui-ci décrivait un texte qui n'est plus
    courant. Retourne le nombre de lignes supplantées.
    """
    ids = sorted({str(segment_id) for segment_id in segment_ids})
    if not ids:
        return 0
    total = 0
    # Borner la clause `IN` (limite de variables SQLite sur les chapitres
    # entiers) ; la purge QA borne elle-meme ses lots.
    for start in range(0, len(ids), 500):
        batch = ids[start : start + 500]
        row_ids = (
            (
                await session.execute(
                    select(TranslationRow.id).where(
                        TranslationRow.segment_id.in_(batch),
                        TranslationRow.status.in_(OPEN_STATUSES),
                    )
                )
            )
            .scalars()
            .all()
        )
        if not row_ids:
            continue
        await session.execute(
            update(TranslationRow)
            .where(
                TranslationRow.segment_id.in_(batch),
                TranslationRow.status.in_(OPEN_STATUSES),
            )
            .values(status="superseded")
        )
        await delete_qa_for_translations(session, row_ids)
        total += len(row_ids)
    return total


async def supersede_open_translations(session: AsyncSession, segment_id: str) -> int:
    """Supplante chaque ligne ouverte d'un segment (finales **et** brouillons).

    Une seule ligne courante par segment (invariant 9) : les lignes remplacées
    restent consultables avec `status="superseded"` (provenance intacte) et
    perdent leurs `qa_results` (règle unique de cycle de vie).
    """
    return await supersede_open_translations_for_segments(session, (segment_id,))


async def qa_rows_for_translation(
    session: AsyncSession, row: TranslationRow
) -> list[QaResultRow]:
    """QA propre ou QA de la **dernière publication** de la fenêtre (BF-10).

    Convention de `_persist_qa` : une paire QA par fenêtre, ancrée sur la
    première ligne publiée. Les brouillons et lignes humaines gardent leurs
    propres résultats ; pour une ligne machine, l'ancre retenue est celle de la
    plus haute tentative portant une QA dans le chapitre et le `context_hash` :
    après une re-traduction ciblée **sous le même contexte**, tous les segments
    voient le nouveau verdict, pas celui de l'ancienne ancre restée ouverte. Si
    le contexte a changé (constat w007), les lignes sœurs restées sur l'ancien
    hash ne rejouent pas un verdict périmé : aucune ancre courante ne leur
    correspond, elles ne renvoient rien. Le couple `(attempt, id)` départage les
    publications. Partagée par la relecture web et la fusion V-16
    (`evaluation/annotation.py`).
    """
    if row.status == "draft" or is_human_model(row.model):
        return list(
            (
                await session.execute(
                    select(QaResultRow).where(QaResultRow.translation_id == row.id)
                )
            )
            .scalars()
            .all()
        )
    if row.status not in FINAL_STATUSES:
        # `stale` / `superseded` / `rejected` : le texte n'est plus courant,
        # son verdict ne doit jamais être présenté comme actuel (constat w007).
        return []
    # Le chapitre est résolu par sous-requête scalaire : une seule requête par
    # ligne (pas de chargement préalable du segment — N+1 de la fusion V-16).
    chapter_of_row = (
        select(SegmentRow.chapter_id)
        .where(SegmentRow.id == row.segment_id)
        .scalar_subquery()
    )
    anchor = (
        (
            await session.execute(
                select(TranslationRow)
                .join(SegmentRow, SegmentRow.id == TranslationRow.segment_id)
                .where(
                    SegmentRow.chapter_id == chapter_of_row,
                    TranslationRow.context_hash == row.context_hash,
                    TranslationRow.status.in_(FINAL_STATUSES),
                    TranslationRow.model != "human",
                    TranslationRow.model.not_like("human|%"),
                    TranslationRow.id.in_(select(QaResultRow.translation_id)),
                )
                .order_by(TranslationRow.attempt.desc(), TranslationRow.id.desc())
                .limit(1)
            )
        )
        .scalars()
        .first()
    )
    if anchor is None:
        return []
    return list(
        (
            await session.execute(
                select(QaResultRow).where(QaResultRow.translation_id == anchor.id)
            )
        )
        .scalars()
        .all()
    )


async def revoke_unevaluated_drafts(session: AsyncSession) -> int:
    """Révoque les propositions orphelines : brouillons sans verdict du juge.

    Un redémarrage interrompt les évaluations en vol (tâches de fond) ; ces
    brouillons ne sont plus promouvables (verdict exigé) — on les replie en
    `superseded`, comme une panne d'évaluation (jamais de proposition orpheline
    promouvable). Retourne le nombre de lignes révoquées.
    """
    judged = select(QaResultRow.translation_id).where(
        QaResultRow.kind == "judge", QaResultRow.translation_id.is_not(None)
    )
    ids = (
        (
            await session.execute(
                select(TranslationRow.id).where(
                    TranslationRow.status == "draft", TranslationRow.id.notin_(judged)
                )
            )
        )
        .scalars()
        .all()
    )
    if not ids:
        return 0
    await session.execute(
        update(TranslationRow)
        .where(TranslationRow.status == "draft", TranslationRow.id.notin_(judged))
        .values(status="superseded")
    )
    # Un brouillon révoqué est une proposition remplacée : sa QA ne doit pas
    # rester agrégée (règle unique de cycle de vie). On relit le statut effectif
    # par lots : un brouillon promu concurremment reste final et garde sa QA.
    revoked: list[int] = []
    for start in range(0, len(ids), 500):
        batch = ids[start : start + 500]
        revoked.extend(
            (
                await session.execute(
                    select(TranslationRow.id).where(
                        TranslationRow.id.in_(batch),
                        TranslationRow.status == "superseded",
                    )
                )
            )
            .scalars()
            .all()
        )
    await delete_qa_for_translations(session, revoked)
    return len(revoked)


def _add_chapter(session: AsyncSession, work: WorkIR, chapter: Chapter) -> None:
    """Ajoute un chapitre et ses dependances (notes, segments) a la session."""
    chapter_id = f"{work.id}.c{chapter.index:04d}"
    arc_id = _arc_id_for(work, chapter.index)
    session.add(
        ChapterRow(
            id=chapter_id,
            work_id=work.id,
            arc_id=arc_id,
            index=chapter.index,
            title=chapter.title,
            char_count=chapter.char_count,
            segment_count=len(chapter.segments),
            status="ingested",
        )
    )
    for note in chapter.author_notes:
        session.add(
            ChapterAuthorNoteRow(
                chapter_id=chapter_id,
                text=note.text,
                cause=note.cause,
            )
        )
    for segment in chapter.segments:
        tags = _inline_tags(segment.source_text)
        session.add(
            SegmentRow(
                id=segment.id,
                chapter_id=chapter_id,
                index=segment.index,
                source_text=segment.source_text,
                source_hash=segment.source_hash,
                char_count=segment.char_count,
                type=segment.type.value,
                inline_tags=json.dumps(tags, ensure_ascii=False) if tags else None,
            )
        )


async def save_work(session: AsyncSession, work: WorkIR) -> None:
    """Insere ou remplace l'oeuvre et sa hierarchie (arcs, chapitres, segments).

    La ligne `works` est mise a jour **en place** (jamais supprimee) : `jobs`,
    entites et bible la referencent (FK stricte sur PG, provenance invariant 9).
    Les dependances des segments (QA, traductions, termes, risques, signalements
    d'audit) sont purgees avant recreation - sur **tous** les chapitres existants
    de l'oeuvre, pas seulement ceux de la nouvelle IR (un fichier tronque ne doit
    pas laisser d'orphelins). La bible est conservee.

    **Frontiere de commit (SQLite, un seul ecrivain).** La purge, la fiche
    `works` et les arcs sont commites d'abord ; chaque chapitre (avec ses notes
    et segments) est ensuite commite dans sa propre transaction courte. Le
    `source_sha256` n'est ecrit qu'au commit final : une ingestion interrompue
    laisse le hash a `NULL` et seulement les chapitres deja commites - elle ne
    peut donc pas se faire passer pour une oeuvre complete. La re-ingestion est
    idempotente (la purge retire l'etat partiel). La session de l'appelant est
    commitee par cette fonction : elle doit etre dediee a l'ingestion (aucune
    ecriture sans rapport en attente).
    """
    existing = await session.get(WorkRow, work.id)
    if existing is not None:
        # Dependances des segments d'abord (FK stricte sur PG) : QA, risques,
        # termes de segment, traductions et signalements d'audit — sinon la
        # re-ingestion casse sur `qa_results` puis `segment_risks`.
        chapter_ids = select(ChapterRow.id).where(ChapterRow.work_id == work.id)
        segment_ids = select(SegmentRow.id).where(SegmentRow.chapter_id.in_(chapter_ids))
        translation_ids = select(TranslationRow.id).where(
            TranslationRow.segment_id.in_(segment_ids)
        )
        await session.execute(
            delete(QaResultRow).where(QaResultRow.translation_id.in_(translation_ids))
        )
        await session.execute(
            delete(AuditFindingRow).where(AuditFindingRow.work_id == work.id)
        )
        for model in (SegmentRiskRow, SegmentTermRow, TranslationRow):
            await session.execute(delete(model).where(model.segment_id.in_(segment_ids)))
        await session.execute(
            delete(ChapterAuthorNoteRow).where(ChapterAuthorNoteRow.chapter_id.in_(chapter_ids))
        )
        await session.execute(delete(SegmentRow).where(SegmentRow.chapter_id.in_(chapter_ids)))
        await session.execute(delete(ChapterRow).where(ChapterRow.work_id == work.id))
        await session.execute(delete(ArcRow).where(ArcRow.work_id == work.id))
        existing.title = work.title
        existing.author = work.author
        existing.source_language = work.source_language
        existing.target_language = work.target_language
        existing.source_file = work.source_file
        # Marqueur d'incompletude : pose au debut, remplace au commit final.
        existing.source_sha256 = None
        work_row = existing
    else:
        work_row = WorkRow(
            id=work.id,
            title=work.title,
            author=work.author,
            source_language=work.source_language,
            target_language=work.target_language,
            source_file=work.source_file,
            source_sha256=None,
            translation_policy=work.translation_policy,
        )
        session.add(work_row)
    for arc in work.arcs:
        session.add(
            ArcRow(
                id=f"{work.id}.a{arc.index:02d}",
                work_id=work.id,
                index=arc.index,
                name=arc.name,
                chapter_start=arc.chapter_start,
                chapter_end=arc.chapter_end,
            )
        )
    await session.commit()

    try:
        for chapter in work.chapters:
            _add_chapter(session, work, chapter)
            await session.commit()
    except Exception:
        # Le lot courant est annule ; les chapitres deja commites restent.
        await session.rollback()
        raise

    # Commit final : marque l'ingestion complete (hash source + date).
    await session.execute(
        update(WorkRow)
        .where(WorkRow.id == work.id)
        .values(source_sha256=work.source_sha256, ingested_at=utcnow())
    )
    await session.commit()
    # Le hash final a ete ecrit en SQL : rafraichit l'objet eventuellement en
    # cache pour que la meme session ne relise pas l'ancien etat.
    await session.refresh(work_row)


# --- Relations entre œuvres (série littéraire) ---------------------------------


def _relation_row_to_model(r: WorkRelationRow) -> WorkRelation:
    return WorkRelation(
        id=r.id,
        work_id=r.work_id,
        related_work_id=r.related_work_id,
        kind=RelationKind(r.kind),
    )


async def list_work_relations(session: AsyncSession, work_id: str) -> list[WorkRelation]:
    """Relations déclarées **par** `work_id` (sens direct), triées par nature puis cible."""
    rows = (
        (
            await session.execute(
                select(WorkRelationRow)
                .where(WorkRelationRow.work_id == work_id)
                .order_by(WorkRelationRow.kind, WorkRelationRow.related_work_id)
            )
        )
        .scalars()
        .all()
    )
    return [_relation_row_to_model(r) for r in rows]


async def get_work_relation(
    session: AsyncSession, work_id: str, related_work_id: str, kind: RelationKind
) -> WorkRelation | None:
    row = (
        await session.execute(
            select(WorkRelationRow).where(
                WorkRelationRow.work_id == work_id,
                WorkRelationRow.related_work_id == related_work_id,
                WorkRelationRow.kind == kind.value,
            )
        )
    ).scalar_one_or_none()
    return _relation_row_to_model(row) if row is not None else None


async def add_work_relation(
    session: AsyncSession, work_id: str, related_work_id: str, kind: RelationKind
) -> WorkRelation:
    """Ajoute la relation si elle n'existe pas déjà (idempotent) ; `flush` seulement.

    Pas de commit ici : l'ajout doit être atomique avec l'invalidation des
    chapitres périmés qui suit (invariant 6) — c'est l'appelant qui commit.
    """
    existing = await get_work_relation(session, work_id, related_work_id, kind)
    if existing is not None:
        return existing
    row = WorkRelationRow(
        work_id=work_id, related_work_id=related_work_id, kind=kind.value, created_at=utcnow()
    )
    session.add(row)
    await session.flush()
    return _relation_row_to_model(row)


async def remove_work_relation(
    session: AsyncSession, work_id: str, related_work_id: str, kind: RelationKind
) -> bool:
    """Supprime la relation ; `True` si une ligne a effectivement disparu.

    `flush` seulement : la suppression doit être atomique avec l'invalidation
    des chapitres périmés qui suit (invariant 6) — c'est l'appelant qui commit.
    """
    result = cast(
        "CursorResult[Any]",
        await session.execute(
            delete(WorkRelationRow).where(
                WorkRelationRow.work_id == work_id,
                WorkRelationRow.related_work_id == related_work_id,
                WorkRelationRow.kind == kind.value,
            )
        ),
    )
    await session.flush()
    return bool(result.rowcount)


async def work_dependents(session: AsyncSession, work_id: str) -> list[WorkRelation]:
    """Relations d'**autres** œuvres qui pointent vers `work_id` (enfants à charge).

    Purger `work_id` orphelinerait ces œuvres : l'appelant doit refuser (ou
    exiger `force`, qui coupe les liens).
    """
    rows = (
        (
            await session.execute(
                select(WorkRelationRow)
                .where(WorkRelationRow.related_work_id == work_id)
                .order_by(WorkRelationRow.work_id, WorkRelationRow.kind)
            )
        )
        .scalars()
        .all()
    )
    return [_relation_row_to_model(r) for r in rows if r.work_id != work_id]


# Journaux conservés par `purge_work` : append-only, hors périmètre de l'œuvre.
PURGE_KEPT_TABLES = ("audit_log", "llm_calls", "runs")


async def purge_work(session: AsyncSession, work_id: str) -> dict[str, int]:
    """Supprime définitivement une œuvre et toute sa hiérarchie (nettoyage complet).

    Réservé aux œuvres **archivées** — l'appelant vérifie l'état, refuse un job
    actif et trace la purge. Suppression ordonnée (FK stricte, enfants d'abord) :
    relations inter-œuvres (`work_relations`, les deux sens — l'appelant refuse
    une purge qui orphelinerait une œuvre fille, `work_dependents`), IR
    (`segments`, `chapitres`, `arcs`), dépendances des segments (traductions,
    QA, risques, termes, signalements d'audit), bible (`entities` + alias,
    décisions, faits, relations, matrice d'adressage), résumés, style guide,
    `jobs` (résultats de bench inclus), puis la fiche `works`. Renvoie le compte
    supprimé par table.

    Conservés volontairement (voir `PURGE_KEPT_TABLES`) : `audit_log`
    (append-only — la purge y est tracée avec ses volumes) et `llm_calls`/`runs`
    (journal de coût : `budgetstate` somme `llm_calls.cost_usd`, supprimer ces
    lignes annulerait une dépense déjà engagée).
    """
    deleted: dict[str, int] = {}
    chapter_ids = select(ChapterRow.id).where(ChapterRow.work_id == work_id)
    segment_ids = select(SegmentRow.id).where(SegmentRow.chapter_id.in_(chapter_ids))
    translation_ids = select(TranslationRow.id).where(TranslationRow.segment_id.in_(segment_ids))
    entity_ids = select(EntityRow.id).where(EntityRow.work_id == work_id)

    statements: tuple[tuple[str, Delete], ...] = (
        (
            "work_relations",
            delete(WorkRelationRow).where(
                or_(
                    WorkRelationRow.work_id == work_id,
                    WorkRelationRow.related_work_id == work_id,
                )
            ),
        ),
        (
            "qa_results",
            delete(QaResultRow).where(QaResultRow.translation_id.in_(translation_ids)),
        ),
        (
            "translations",
            delete(TranslationRow).where(TranslationRow.segment_id.in_(segment_ids)),
        ),
        (
            "segment_risks",
            delete(SegmentRiskRow).where(SegmentRiskRow.segment_id.in_(segment_ids)),
        ),
        (
            "segment_terms",
            delete(SegmentTermRow).where(
                or_(
                    SegmentTermRow.segment_id.in_(segment_ids),
                    SegmentTermRow.entity_id.in_(entity_ids),
                )
            ),
        ),
        (
            # G-1 : signalements d'audit (FK `works` **et** `segments`).
            "audit_findings",
            delete(AuditFindingRow).where(AuditFindingRow.work_id == work_id),
        ),
        ("segments", delete(SegmentRow).where(SegmentRow.chapter_id.in_(chapter_ids))),
        ("chapters", delete(ChapterRow).where(ChapterRow.work_id == work_id)),
        ("arcs", delete(ArcRow).where(ArcRow.work_id == work_id)),
        ("aliases", delete(AliasRow).where(AliasRow.entity_id.in_(entity_ids))),
        ("term_decisions", delete(TermDecisionRow).where(TermDecisionRow.entity_id.in_(entity_ids))),
        (
            "character_facts",
            delete(CharacterFactRow).where(CharacterFactRow.entity_id.in_(entity_ids)),
        ),
        (
            "entity_relations",
            delete(EntityRelationRow).where(
                or_(
                    EntityRelationRow.subject_id.in_(entity_ids),
                    EntityRelationRow.object_id.in_(entity_ids),
                )
            ),
        ),
        (
            "address_matrix",
            delete(AddressRuleRow).where(
                or_(
                    AddressRuleRow.entity_a.in_(entity_ids),
                    AddressRuleRow.entity_b.in_(entity_ids),
                )
            ),
        ),
        ("entities", delete(EntityRow).where(EntityRow.work_id == work_id)),
        ("style_guide", delete(StyleGuideRow).where(StyleGuideRow.work_id == work_id)),
        ("summaries", delete(SummaryRow).where(SummaryRow.work_id == work_id)),
        ("jobs", delete(JobRow).where(JobRow.work_id == work_id)),
        ("works", delete(WorkRow).where(WorkRow.id == work_id)),
    )
    for label, stmt in statements:
        result = cast("CursorResult[Any]", await session.execute(stmt))
        deleted[label] = int(result.rowcount or 0)
    return deleted


LLM_CALL_DELETE_BATCH = 500


async def delete_llm_calls(
    session: AsyncSession,
    condition: Any | None = None,
    *,
    batch_size: int = LLM_CALL_DELETE_BATCH,
) -> int:
    """Supprime des `llm_calls` par lots commites (SQLite : un seul ecrivain).

    Le lot est borne a l'`id` maximal visible au debut de l'appel : les appels
    inseres concurremment ensuite (id superieur) ne sont pas poursuivis et
    restent visibles pour la lecture de budget qui suit. Chaque lot est commite
    dans sa propre transaction courte, ce qui relache le verrou d'ecriture entre
    deux lots. Une panne laisse un prefixe supprime ; un nouvel appel termine la
    purge (idempotent). La session de l'appelant est commitee : elle doit etre
    dediee a cette purge. Retourne le nombre de lignes supprimees.
    """
    if batch_size < 1:
        raise ValueError("batch_size doit etre >= 1")
    max_stmt = select(func.max(LlmCallRow.id))
    if condition is not None:
        max_stmt = max_stmt.where(condition)
    max_id = (await session.execute(max_stmt)).scalar_one_or_none()
    if max_id is None:
        await session.commit()
        return 0

    deleted = 0
    while True:
        ids_stmt = (
            select(LlmCallRow.id)
            .where(LlmCallRow.id <= int(max_id))
            .order_by(LlmCallRow.id)
            .limit(batch_size)
        )
        if condition is not None:
            ids_stmt = ids_stmt.where(condition)
        ids = (await session.execute(ids_stmt)).scalars().all()
        if not ids:
            break
        result = cast(
            "CursorResult[Any]",
            await session.execute(
                delete(LlmCallRow)
                .where(LlmCallRow.id.in_(ids))
                .execution_options(synchronize_session=False)
            ),
        )
        rowcount = result.rowcount
        deleted += int(rowcount) if rowcount is not None and rowcount >= 0 else len(ids)
        await session.commit()
    # Ferme la transaction de lecture ouverte par le dernier SELECT vide (le
    # dernier lot a deja son propre commit).
    await session.commit()
    return deleted


def _arc_id_for(work: WorkIR, chapter_index: int) -> str | None:
    for arc in work.arcs:
        if arc.chapter_start <= chapter_index <= arc.chapter_end:
            return f"{work.id}.a{arc.index:02d}"
    return None


def _inline_tags(text: str) -> list[str]:
    return re.findall(r"</?(?:i|b)>|<br/>", text)
