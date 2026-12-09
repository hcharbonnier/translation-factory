"""Persistence of the IR in the database (idempotent by stable ID)."""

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
    """Human edit: model ``human``/``human|<model>`` (root before ``|``).

    Single convention shared by persistence, web review, the V-16 merge
    and the JSONL export - a single parse of the mark, never copied.
    """
    return (model or "").split("|", 1)[0] == "human"


async def work_exists(session: AsyncSession, work_id: str) -> bool:
    """Existence of a work - lightweight guard, without rebuilding the IR.

    For the steps that need the IR only conditionally (closed audit
    G-1): the `work not found` check must not pay for the
    full loading of the novel.
    """
    return (await session.get(WorkRow, work_id)) is not None


async def load_work(
    session: AsyncSession,
    work_id: str,
    *,
    chapter_indices: set[int] | None = None,
) -> WorkIR | None:
    """Rebuild the IR of a work from the database (arcs, chapters, segments).

    `chapter_indices` restricts loading to the requested chapters (segments
    included): invalidation does not pay for the whole novel in memory (R7).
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
    """Evidence of a relation: JSON `[{"c": chapter, "q": quote"}]`.

    Legacy fallback: a non-JSON string (old format "quote; quote")
    becomes a single entry dated from the relation's `from_chapter`.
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
    """Record the target form of the title and the author (E-4, append-only).

    Each field is a `(source, target)` pair; the last row per field
    prevails (`latest_work_metadata`). Provenance (model, prompt version)
    is carried by the row (invariant 9).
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
    """Last `work_metadata` row per field (`title`/`author`); `{}` if absent."""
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


#: Final rows of a translation (invariant 9: a single current row).
FINAL_STATUSES = ("accepted", "flagged")
#: Open rows: final **and** pending proposal. Single set
#: shared by all replacement call sites (invariant 9).
OPEN_STATUSES = (*FINAL_STATUSES, "draft")


def _latest_term_rows(
    decision_rows: Iterable[TermDecisionRow], alias_rows: Iterable[AliasRow]
) -> tuple[dict[str, TermDecisionRow], dict[tuple[str, str], AliasRow]]:
    """Last decision per entity, last alias per (entity, form).

    Single rule shared by `load_bible` and `load_bible_terms` (no possible
    drift between the two loadings): append-only, the highest version
    wins; equal version -> `human` row, then the most recent.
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
    """Bible version: decisions, style, facts **and aliases** current.

    Aliases are rendered in the prompt: ignoring them would leave a stale
    translation after their edit (invariant 6). Person markers (C-2) are
    not yet rendered: their `context_hash` ref arrives with the gender
    rendering (J6, `entity_refs` gains `gv`) - nothing to invalidate before.
    """
    version = max((d.version for d in latest_decision.values()), default=0)
    if style_version is not None:
        version = max(version, style_version)
    version = max(version, max(fact_versions, default=0))
    return max(version, max(alias_versions, default=0))


async def load_bible(session: AsyncSession, work_id: str) -> Bible | None:
    """Rebuild the aggregated view of the bible from the database.

    A single decision per entity (the last version), the last style guide,
    all summaries, facts and address rules. Return `None` if the work is absent.
    """
    work_row = await session.get(WorkRow, work_id)
    if work_row is None:
        return None

    # Segment risks: independent of entities (loaded even without an entity).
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

    # Literary series: summary of the reference work **read through** (never
    # copied) - `sequel` first, then `same_universe`; a prequel inherits
    # no summary (anachronistic, profile D3).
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

    # Current facts: rows replaced by an edit (`supersedes_id`)
    # or by a pre-pass fold (`supersedes_ids`, D-5) leave the view
    # (history stays in the database, append-only). Definition shared with the
    # pre-pass fold (`factory.db.orm.current_fact_rows`, D-5).
    current_facts = current_fact_rows(fact_rows)

    # Last summary per (scope, ref_id).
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
    """Lightweight bible: entities, aliases and last terminology decisions.

    Sufficient for expression matching (`web.routers.review`) - which does not
    need the summaries, facts and address rules that `load_bible` loads. Return
    `None` if the work is absent.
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

    # Same notion of version as `load_bible`: the style guide and the facts
    # participate (aggregates only, without loading the rows).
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
    """Next attempt of a set of segments: `max(attempt) + 1`.

    Single rule shared by human editing and re-translation, computed
    over **all** the rows (drafts included): two version numbers can
    never coexist for the same segment.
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
    """Delete the `qa_results` attached to replaced translations.

    Single lifecycle rule: a verdict never outlives the row it
    described. Callers delete the QA **before** republishing a final row
    (or just after superseding it), so that only the verdicts
    of the current final translation stay visible and aggregated. Rows
    kept for provenance (discarded second-chance attempt) keep
    their QA, excluded from reads by `qa_rows_for_translation`.
    """
    ids = sorted({int(translation_id) for translation_id in translation_ids})
    if not ids:
        return 0
    deleted = 0
    # SQLite limits the number of variables in a query: bounding the batches
    # keeps the purge usable on massive chapter invalidations.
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
    """Supersede the open rows of a set of segments and purge their QA.

    A single current row per segment (invariant 9): the replaced rows
    stay consultable with `status="superseded"` (provenance intact) but
    no longer carry a verdict - it described a text that is no longer
    current. Return the number of superseded rows.
    """
    ids = sorted({str(segment_id) for segment_id in segment_ids})
    if not ids:
        return 0
    total = 0
    # Bound the `IN` clause (SQLite variable limit on whole
    # chapters); the QA purge bounds its own batches.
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
    """Supersede each open row of a segment (final **and** draft).

    A single current row per segment (invariant 9): the replaced rows
    stay consultable with `status="superseded"` (provenance intact) and
    lose their `qa_results` (single lifecycle rule).
    """
    return await supersede_open_translations_for_segments(session, (segment_id,))


async def qa_rows_for_translation(
    session: AsyncSession, row: TranslationRow
) -> list[QaResultRow]:
    """Own QA or QA of the **last publication** of the window (BF-10).

    `_persist_qa` convention: one QA pair per window, anchored on the
    first published row. Drafts and human rows keep their
    own results; for a machine row, the retained anchor is that of the
    highest attempt carrying a QA in the chapter and the `context_hash`:
    after a targeted re-translation **under the same context**, all segments
    see the new verdict, not that of the old anchor left open. If
    the context changed (finding w007), the sibling rows left on the old
    hash do not replay a stale verdict: no current anchor corresponds
    to them, they return nothing. The pair `(attempt, id)` breaks ties between
    publications. Shared by web review and the V-16 merge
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
        # `stale` / `superseded` / `rejected`: the text is no longer current,
        # its verdict must never be presented as current (finding w007).
        return []
    # The chapter is resolved by a scalar subquery: a single query per
    # row (no prior loading of the segment - N+1 of the V-16 merge).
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
    """Revoke the orphan proposals: drafts without a judge verdict.

    A restart interrupts in-flight evaluations (background tasks); these
    drafts are no longer promotable (verdict required) - they are folded to
    `superseded`, like an evaluation failure (never a promotable orphan
    proposal). Return the number of revoked rows.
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
    # A revoked draft is a replaced proposal: its QA must not
    # stay aggregated (single lifecycle rule). The effective status is re-read
    # in batches: a concurrently promoted draft stays final and keeps its QA.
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
    """Add a chapter and its dependencies (notes, segments) to the session."""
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
    """Insert or replace the work and its hierarchy (arcs, chapters, segments).

    The `works` row is updated **in place** (never deleted): `jobs`,
    entities and bible reference it (strict FK on PG, provenance invariant 9).
    The segment dependencies (QA, translations, terms, risks, audit
    findings) are purged before recreation - on **all** the existing chapters
    of the work, not only those of the new IR (a truncated file must not
    leave orphans). The bible is kept.

    **Commit boundary (SQLite, single writer).** The purge, the `works`
    row and the arcs are committed first; each chapter (with its notes
    and segments) is then committed in its own short transaction. The
    `source_sha256` is written only at the final commit: an interrupted ingestion
    leaves the hash at `NULL` and only the already committed chapters - it
    therefore cannot pass itself off as a complete work. Re-ingestion is
    idempotent (the purge removes the partial state). The caller's session is
    committed by this function: it must be dedicated to ingestion (no
    unrelated write pending).
    """
    existing = await session.get(WorkRow, work.id)
    if existing is not None:
        # Segment dependencies first (strict FK on PG): QA, risks,
        # segment terms, translations and audit findings - otherwise
        # re-ingestion breaks on `qa_results` then `segment_risks`.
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
        # Incompleteness marker: set at the start, replaced at the final commit.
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
        # The current batch is rolled back; the already committed chapters remain.
        await session.rollback()
        raise

    # Final commit: marks the ingestion complete (source hash + date).
    await session.execute(
        update(WorkRow)
        .where(WorkRow.id == work.id)
        .values(source_sha256=work.source_sha256, ingested_at=utcnow())
    )
    await session.commit()
    # The final hash was written in SQL: refresh the possibly cached
    # object so that the same session does not re-read the old state.
    await session.refresh(work_row)


# --- Relations between works (literary series) ---------------------------------


def _relation_row_to_model(r: WorkRelationRow) -> WorkRelation:
    return WorkRelation(
        id=r.id,
        work_id=r.work_id,
        related_work_id=r.related_work_id,
        kind=RelationKind(r.kind),
    )


async def list_work_relations(session: AsyncSession, work_id: str) -> list[WorkRelation]:
    """Relations declared **by** `work_id` (direct direction), sorted by kind then target."""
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
    """Add the relation if it does not already exist (idempotent); `flush` only.

    No commit here: the addition must be atomic with the invalidation of the
    stale chapters that follows (invariant 6) - the caller commits.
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
    """Delete the relation; `True` if a row actually disappeared.

    `flush` only: the deletion must be atomic with the invalidation
    of the stale chapters that follows (invariant 6) - the caller commits.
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
    """Relations of **other** works that point to `work_id` (dependent children).

    Purging `work_id` would orphan these works: the caller must refuse (or
    require `force`, which cuts the links).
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


# Logs kept by `purge_work`: append-only, outside the scope of the work.
PURGE_KEPT_TABLES = ("audit_log", "llm_calls", "runs")


async def purge_work(session: AsyncSession, work_id: str) -> dict[str, int]:
    """Permanently delete a work and its whole hierarchy (complete cleanup).

    Reserved for **archived** works - the caller checks the state, refuses an
    active job and traces the purge. Ordered deletion (strict FK, children first):
    inter-work relations (`work_relations`, both directions - the caller refuses
    a purge that would orphan a child work, `work_dependents`), IR
    (`segments`, `chapters`, `arcs`), segment dependencies (translations,
    QA, risks, terms, audit findings), bible (`entities` + alias,
    decisions, facts, relations, address matrix), summaries, style guide,
    `jobs` (bench results included), then the `works` row. Return the count
    deleted per table.

    Kept on purpose (see `PURGE_KEPT_TABLES`): `audit_log`
    (append-only - the purge is traced there with its volumes) and `llm_calls`/`runs`
    (cost log: `budgetstate` sums `llm_calls.cost_usd`, deleting these
    rows would cancel an already committed expense).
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
            # G-1: audit findings (FK `works` **and** `segments`).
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
    """Delete `llm_calls` in committed batches (SQLite: a single writer).

    The batch is bounded by the maximum `id` visible at the start of the call:
    the calls inserted concurrently afterwards (higher id) are not pursued and
    stay visible for the budget read that follows. Each batch is committed
    in its own short transaction, which releases the write lock between
    two batches. A failure leaves a deleted prefix; a new call finishes the
    purge (idempotent). The caller's session is committed: it must be
    dedicated to this purge. Return the number of deleted rows.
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
    # Close the read transaction opened by the last empty SELECT (the
    # last batch already has its own commit).
    await session.commit()
    return deleted


def _arc_id_for(work: WorkIR, chapter_index: int) -> str | None:
    for arc in work.arcs:
        if arc.chapter_start <= chapter_index <= arc.chapter_end:
            return f"{work.id}.a{arc.index:02d}"
    return None


def _inline_tags(text: str) -> list[str]:
    return re.findall(r"</?(?:i|b)>|<br/>", text)
