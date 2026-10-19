"""Tests C2.2 : relations d'entités et notes de risque persistées (écart B3).

Extraction → `entity_relations` / `segment_risks` (append-only, versions 1..n) →
bible (`load_bible`) qui alimente le bloc REPÈRES DE TRADUCTION et les refs du
`context_hash` (invariant 6).
"""

from __future__ import annotations

from pathlib import Path

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from factory.db.orm import EntityRelation, SegmentRisk
from factory.db.persist import load_bible, save_work
from factory.models.bible import EntityType
from factory.models.ir import Chapter, Segment, SegmentType, Work, source_hash
from factory.models.prepass import (
    ChapterExtraction,
    ExtractedEntity,
    ExtractedRelation,
    RegisterInfo,
    RiskNote,
)
from factory.prepass import reduce as reduce_mod
from tests.helpers import build_stub_gateway, never_called


def _ext(
    entities: list[ExtractedEntity],
    *,
    relations: list[ExtractedRelation] = (),
    risks: list[RiskNote] = (),
) -> ChapterExtraction:
    return ChapterExtraction(
        entities=entities,
        relations=list(relations),
        risks=list(risks),
        register_info=RegisterInfo(dominant="martial"),
        summary="Résumé.",
    )


def _char(form: str) -> ExtractedEntity:
    return ExtractedEntity(form=form, type=EntityType.CHARACTER, role="protagonist")


def _work() -> Work:
    segments = [
        Segment(
            id="w1.c0001.p00001",
            chapter_index=1,
            index=1,
            source_text="甲对乙说。",
            source_hash=source_hash("甲对乙说。"),
            char_count=5,
            type=SegmentType.NARRATION,
        ),
        Segment(
            id="w1.c0002.p00001",
            chapter_index=2,
            index=1,
            source_text="乙回答。",
            source_hash=source_hash("乙回答。"),
            char_count=4,
            type=SegmentType.NARRATION,
        ),
    ]
    return Work(
        id="w1",
        title="T",
        chapters=[
            Chapter(index=1, segments=[segments[0]]),
            Chapter(index=2, segments=[segments[1]]),
        ],
    )


async def _resolved(session: AsyncSession, tmp_path: Path, work: Work, extractions) -> list:
    # IR persistée d'abord (comme en prod, après ingestion) : `entities` et
    # `segment_risks` ont des FK strictes vers `works`/`segments`.
    await save_work(session, work)
    gateway = build_stub_gateway(session, never_called(), tmp_path)
    return await reduce_mod.resolve_entities(
        gateway, session, work, extractions, prompt_version="v1", model="m"
    )


async def test_relations_persisted(session: AsyncSession, tmp_path: Path) -> None:
    """Relation extraite → couple d'entités résolu, versions, preuve, auteur."""
    work = _work()
    extractions = {
        1: _ext(
            [_char("甲"), _char("乙")],
            relations=[
                ExtractedRelation(subject="甲", object="乙", relation="maître", evidence="« son maître »")
            ],
        ),
        2: _ext(
            [_char("甲"), _char("乙")],
            relations=[
                ExtractedRelation(subject="甲", object="乙", relation="ami", evidence="« vieil ami »")
            ],
        ),
    }
    entities = await _resolved(session, tmp_path, work, extractions)
    await reduce_mod.persist_entities(session, work, entities)
    n = await reduce_mod.persist_relations(session, work, extractions, entities)
    await session.commit()
    assert n == 2
    rows = (
        await session.execute(select(EntityRelation).order_by(EntityRelation.version))
    ).scalars().all()
    # Versions 1..n par couple, ordonnées par première apparition.
    assert [(r.relation, r.from_chapter, r.version) for r in rows] == [
        ("maître", 1, 1),
        ("ami", 2, 2),
    ]
    for row in rows:
        assert row.subject_id == reduce_mod.entity_id("w1", "甲")
        assert row.object_id == reduce_mod.entity_id("w1", "乙")
        assert row.auteur == "prepass"
        assert row.evidence


async def test_relations_attached_to_merged_variants(
    session: AsyncSession, tmp_path: Path
) -> None:
    """Les formes extraites rattachent l'entité par sa variante (canonique)."""
    work = _work()
    extractions = {
        1: _ext(
            [_char("甲"), _char("乙")],
            relations=[ExtractedRelation(subject="甲 ", object="乙", relation="maître", evidence="")],
        )
    }
    entities = await _resolved(session, tmp_path, work, extractions)
    await reduce_mod.persist_entities(session, work, entities)
    n = await reduce_mod.persist_relations(session, work, extractions, entities)
    await session.commit()
    assert n == 1
    rows = (await session.execute(select(EntityRelation))).scalars().all()
    assert rows[0].subject_id == reduce_mod.entity_id("w1", "甲"), "« 甲 » ≡ « 甲  »"


async def test_relations_idempotent(session: AsyncSession, tmp_path: Path) -> None:
    """Un couple déjà présent n'est pas réécrit (re-persistance sans doublon)."""
    work = _work()
    extractions = {
        1: _ext(
            [_char("甲"), _char("乙")],
            relations=[ExtractedRelation(subject="甲", object="乙", relation="maître", evidence="")],
        )
    }
    entities = await _resolved(session, tmp_path, work, extractions)
    await reduce_mod.persist_entities(session, work, entities)
    await reduce_mod.persist_relations(session, work, extractions, entities)
    n2 = await reduce_mod.persist_relations(session, work, extractions, entities)
    await session.commit()
    assert n2 == 0
    assert len((await session.execute(select(EntityRelation))).scalars().all()) == 1


async def test_relations_unknown_forms_skipped(session: AsyncSession, tmp_path: Path) -> None:
    """Une relation dont une forme ne rattache à aucune entité est ignorée."""
    work = _work()
    extractions = {
        1: _ext(
            [_char("甲")],
            relations=[ExtractedRelation(subject="甲", object="丙", relation="maître", evidence="")],
        )
    }
    entities = await _resolved(session, tmp_path, work, extractions)
    await reduce_mod.persist_entities(session, work, entities)
    n = await reduce_mod.persist_relations(session, work, extractions, entities)
    await session.commit()
    assert n == 0


async def test_risks_persisted(session: AsyncSession, tmp_path: Path) -> None:
    """Notes de risque → segment_id stable, versions 1..n par segment, auteur."""
    work = _work()
    await save_work(session, work)
    extractions = {
        1: _ext(
            [_char("甲")],
            risks=[
                RiskNote(segment_id="w1.c0001.p00001", note="jeu de mots sur « jade »"),
                RiskNote(segment_id="w1.c0001.p00001", note="citation classique"),
            ],
        ),
        2: _ext(
            [_char("乙")],
            risks=[RiskNote(segment_id="w1.c0002.p00001", note="onomatopée")],
        ),
    }
    n = await reduce_mod.persist_risks(session, work, extractions)
    await session.commit()
    assert n == 3
    rows = (
        await session.execute(select(SegmentRisk).order_by(SegmentRisk.segment_id, SegmentRisk.version))
    ).scalars().all()
    by_segment = [(r.segment_id, r.note, r.version, r.chapter_index) for r in rows]
    assert by_segment == [
        ("w1.c0001.p00001", "jeu de mots sur « jade »", 1, 1),
        ("w1.c0001.p00001", "citation classique", 2, 1),
        ("w1.c0002.p00001", "onomatopée", 1, 2),
    ]
    assert all(r.auteur == "prepass" for r in rows)


async def test_risks_skip_unknown_segments(session: AsyncSession, tmp_path: Path) -> None:
    """Un `segment_id` halluciné par l'extraction est ignoré (ID stable requis)."""
    work = _work()
    extractions = {
        1: _ext([_char("甲")], risks=[RiskNote(segment_id="w1.c0009.p00001", note="x")]),
    }
    n = await reduce_mod.persist_risks(session, work, extractions)
    await session.commit()
    assert n == 0


async def test_risks_idempotent(session: AsyncSession, tmp_path: Path) -> None:
    """Un segment déjà noté n'est pas réécrit (re-persistance sans doublon)."""
    work = _work()
    await save_work(session, work)
    extractions = {
        1: _ext([_char("甲")], risks=[RiskNote(segment_id="w1.c0001.p00001", note="x")]),
    }
    await reduce_mod.persist_risks(session, work, extractions)
    n2 = await reduce_mod.persist_risks(session, work, extractions)
    await session.commit()
    assert n2 == 0
    assert len((await session.execute(select(SegmentRisk))).scalars().all()) == 1


async def test_load_bible_carries_relations_and_risks(
    session: AsyncSession, tmp_path: Path
) -> None:
    """`load_bible` (voie unique) charge relations et risques pour le contexte."""
    work = _work()
    await save_work(session, work)
    extractions = {
        1: _ext(
            [_char("甲"), _char("乙")],
            relations=[
                ExtractedRelation(subject="甲", object="乙", relation="maître", evidence="e")
            ],
            risks=[RiskNote(segment_id="w1.c0001.p00001", note="jeu de mots")],
        )
    }
    entities = await _resolved(session, tmp_path, work, extractions)
    await reduce_mod.persist_entities(session, work, entities)
    await reduce_mod.persist_relations(session, work, extractions, entities)
    await reduce_mod.persist_risks(session, work, extractions)
    await session.commit()

    bible = await load_bible(session, "w1")
    assert bible is not None
    assert len(bible.relations) == 1
    assert bible.relations[0].relation == "maître"
    assert bible.relations[0].subject_id == reduce_mod.entity_id("w1", "甲")
    assert len(bible.risks) == 1
    assert bible.risks[0].segment_id == "w1.c0001.p00001"
    assert bible.risks[0].note == "jeu de mots"


async def test_relation_evidence_stored_per_chapter(
    session: AsyncSession, tmp_path: Path
) -> None:
    """Les preuves sont datées (chapitre de la citation) — invariant 3 côté lecture."""
    work = _work()
    extractions = {
        1: _ext(
            [_char("甲"), _char("乙")],
            relations=[
                ExtractedRelation(subject="甲", object="乙", relation="maître", evidence="« son maître »")
            ],
        ),
        2: _ext(
            [_char("甲"), _char("乙")],
            relations=[
                ExtractedRelation(subject="甲", object="乙", relation="maître", evidence="« le même maître »")
            ],
        ),
    }
    entities = await _resolved(session, tmp_path, work, extractions)
    await reduce_mod.persist_entities(session, work, entities)
    await reduce_mod.persist_relations(session, work, extractions, entities)
    await session.commit()

    await save_work(session, work)
    bible = await load_bible(session, "w1")
    assert bible is not None
    rel = bible.relations[0]
    assert [(ev.chapter, ev.quote) for ev in rel.evidence] == [
        (1, "« son maître »"),
        (2, "« le même maître »"),
    ]


async def test_relation_evolution_appends_new_version(
    session: AsyncSession, tmp_path: Path
) -> None:
    """Un contenu de relation différent est ajouté en version suivante — pas figé
    à la première persistance (reprise incrémentale sans perte)."""
    work = _work()
    ext1 = {
        1: _ext(
            [_char("甲"), _char("乙")],
            relations=[ExtractedRelation(subject="甲", object="乙", relation="ennemi", evidence="")],
        )
    }
    entities = await _resolved(session, tmp_path, work, ext1)
    await reduce_mod.persist_entities(session, work, entities)
    await reduce_mod.persist_relations(session, work, ext1, entities)

    ext2 = {
        1: ext1[1],
        2: _ext(
            [_char("甲"), _char("乙")],
            relations=[ExtractedRelation(subject="甲", object="乙", relation="allié", evidence="")],
        ),
    }
    n = await reduce_mod.persist_relations(session, work, ext2, entities)
    await session.commit()
    assert n == 1
    rows = (
        await session.execute(select(EntityRelation).order_by(EntityRelation.version))
    ).scalars().all()
    assert [(r.relation, r.version, r.from_chapter) for r in rows] == [
        ("ennemi", 1, 1),
        ("allié", 2, 2),
    ]


async def test_risk_chapter_is_segment_chapter(session: AsyncSession, tmp_path: Path) -> None:
    """`chapter_index` est celui du segment, pas celui de l'extraction qui note."""
    work = _work()
    await save_work(session, work)
    extractions = {
        # L'extraction du chapitre 1 mentionne un segment du chapitre 2.
        1: _ext([_char("甲")], risks=[RiskNote(segment_id="w1.c0002.p00001", note="piège")]),
    }
    await reduce_mod.persist_risks(session, work, extractions)
    await session.commit()
    rows = (await session.execute(select(SegmentRisk))).scalars().all()
    assert [(r.segment_id, r.chapter_index) for r in rows] == [("w1.c0002.p00001", 2)]


async def test_risk_new_note_appends_version(session: AsyncSession, tmp_path: Path) -> None:
    """Une note nouvelle sur un segment déjà noté est ajoutée (versions 1..n)."""
    work = _work()
    await save_work(session, work)
    ext1 = {
        1: _ext([_char("甲")], risks=[RiskNote(segment_id="w1.c0001.p00001", note="a")]),
    }
    await reduce_mod.persist_risks(session, work, ext1)
    ext2 = {
        1: _ext(
            [_char("甲")],
            risks=[
                RiskNote(segment_id="w1.c0001.p00001", note="a"),
                RiskNote(segment_id="w1.c0001.p00001", note="b"),
            ],
        ),
    }
    n = await reduce_mod.persist_risks(session, work, ext2)
    await session.commit()
    assert n == 1
    rows = (
        await session.execute(select(SegmentRisk).order_by(SegmentRisk.version))
    ).scalars().all()
    assert [(r.note, r.version) for r in rows] == [("a", 1), ("b", 2)]


async def test_save_work_cleans_segment_risks(session: AsyncSession, tmp_path: Path) -> None:
    """La ré-ingestion remplace les segments : leurs risques partent avant (FK)."""
    work = _work()
    await save_work(session, work)
    extractions = {
        1: _ext([_char("甲")], risks=[RiskNote(segment_id="w1.c0001.p00001", note="a")]),
    }
    await reduce_mod.persist_risks(session, work, extractions)
    await session.commit()
    assert (await session.execute(select(SegmentRisk))).scalars().all()

    await save_work(session, work)  # remplacement : ne doit pas casser sur FK
    await session.commit()
    rows = (await session.execute(select(SegmentRisk))).scalars().all()
    assert rows == [], "les risques des segments remplacés sont purgés"


async def test_save_work_keeps_work_row_and_purges_qa(session: AsyncSession) -> None:
    """La ligne `works` survit (FK `jobs`), la QA des segments part (FK `qa_results`).

    Régression : la ré-ingestion supprimait la ligne `works` → violation
    `jobs_work_id_fkey` sur PostgreSQL, et les `qa_results` n'étaient jamais
    purgés (`qa_results_translation_id_fkey`). IR tronqué couvert aussi : les
    segments des chapitres disparus ne doivent pas rester orphelins.
    """
    from factory.db.orm import Chapter as ChapterRow
    from factory.db.orm import Job, QaResult, Translation
    from factory.db.orm import Segment as SegmentRow

    await save_work(session, _work())
    session.add(Job(work_id="w1", stage="ingest", status="done", triggered_by="test"))
    session.add(
        Translation(
            segment_id="w1.c0002.p00001",
            attempt=1,
            texte="traduit",
            context_hash="h",
            idempotency_key="k1",
            status="accepted",
        )
    )
    await session.flush()
    translation = (
        await session.execute(select(Translation).where(Translation.idempotency_key == "k1"))
    ).scalar_one()
    session.add(QaResult(translation_id=translation.id, kind="judge", verdict="accepted"))
    await session.commit()

    # IR tronqué (1 chapitre au lieu de 2) : remplacement complet.
    full = _work()
    truncated = Work(id="w1", title="T", chapters=full.chapters[:1])
    await save_work(session, truncated)
    await session.commit()

    assert len((await session.execute(select(Job))).scalars().all()) == 1, "jobs conservés"
    assert (await session.execute(select(Translation))).scalars().all() == []
    assert (await session.execute(select(QaResult))).scalars().all() == []
    assert len((await session.execute(select(ChapterRow))).scalars().all()) == 1
    assert (
        await session.execute(select(SegmentRow).where(SegmentRow.id == "w1.c0002.p00001"))
    ).scalar_one_or_none() is None
