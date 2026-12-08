"""Inherited-glossary export (J12/S12.2).

Covers the sequel chain provenance, inherited versus local entries, a local
divergence that is never overwritten, deterministic ordering/output, and the
read-only guarantee (no row and no hash input changes).
"""

from __future__ import annotations

import csv
import io
import json
from pathlib import Path

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from factory.bible.inherit import declare_relation, inherit_bible
from factory.db import persist
from factory.db.orm import Chapter as ChapterRow
from factory.db.orm import Entity as EntityRow
from factory.db.orm import Segment as SegmentRow
from factory.db.orm import TermDecision as TermDecisionRow
from factory.db.orm import Translation as TranslationRow
from factory.db.orm import Work as WorkRow
from factory.export.glossary import (
    INHERITED_AUTHOR,
    build_glossary,
    write_glossary_csv,
    write_glossary_json,
)
from factory.models.relations import RelationKind
from factory.prepass.reduce import entity_id

W0 = "w0"
W1 = "w1"
W2 = "w2"


async def _seed_work(session: AsyncSession, work_id: str) -> None:
    session.add(
        WorkRow(
            id=work_id,
            title=work_id,
            source_language="zh-s",
            target_language="fr",
        )
    )
    await session.flush()


async def _seed_term(
    session: AsyncSession,
    work_id: str,
    entity_id: str,
    canonical: str,
    target: str,
    *,
    auteur: str = "nomenclature",
    version: int = 1,
) -> None:
    session.add(
        EntityRow(
            id=entity_id,
            work_id=work_id,
            type="character",
            canonical_form=canonical,
        )
    )
    session.add(
        TermDecisionRow(
            entity_id=entity_id,
            target_form=target,
            strategie="transliterate",
            version=version,
            auteur=auteur,
        )
    )
    await session.flush()


async def _inherit_chain(session: AsyncSession) -> None:
    relation1, _ = await declare_relation(session, W1, W0, RelationKind.SEQUEL)
    await inherit_bible(session, relation1)
    relation2, _ = await declare_relation(session, W2, W1, RelationKind.SEQUEL)
    await inherit_bible(session, relation2)


async def _snapshot(session: AsyncSession, work_id: str) -> tuple[object, ...]:
    bible = await persist.load_bible(session, work_id)
    assert bible is not None
    decisions = tuple(
        sorted((d.id, d.entity_id, d.target_form, d.version, d.auteur) for d in bible.decisions)
    )
    count = (await session.execute(select(func.count(TermDecisionRow.id)))).scalar_one()
    hashes = tuple(
        sorted(
            (row.segment_id, row.attempt, row.context_hash)
            for row in (await session.execute(select(TranslationRow))).scalars()
        )
    )
    return (bible.version, decisions, int(count), hashes)


async def test_sequel_chain_marks_ultimate_origin(session: AsyncSession) -> None:
    for work_id in (W0, W1, W2):
        await _seed_work(session, work_id)
    await _seed_term(session, W0, "w0.e1", "Alpha", "Alpha FR")
    await _inherit_chain(session)

    export = await build_glossary(session, W2)
    assert len(export.entries) == 1
    entry = export.entries[0]
    assert entry.source_form == "Alpha"
    assert entry.target_form == "Alpha FR"
    assert entry.inherited is True
    assert entry.auteur == INHERITED_AUTHOR
    assert entry.origin_work_id == W0
    assert entry.origin_ref_id is not None
    assert export.inherited_count == 1
    assert export.own_count == 0


async def test_local_decision_is_not_inherited(session: AsyncSession) -> None:
    for work_id in (W0, W1, W2):
        await _seed_work(session, work_id)
    await _seed_term(session, W0, "w0.e1", "Alpha", "Alpha FR")
    await _seed_term(session, W2, "w2.e1", "Beta", "Beta FR", auteur="namer")
    await _inherit_chain(session)

    export = await build_glossary(session, W2)
    by_source = {entry.source_form: entry for entry in export.entries}
    assert set(by_source) == {"Alpha", "Beta"}
    assert by_source["Alpha"].inherited is True
    assert by_source["Alpha"].origin_work_id == W0
    assert by_source["Beta"].inherited is False
    assert by_source["Beta"].auteur == "namer"
    assert by_source["Beta"].origin_work_id is None
    assert export.own_count == 1
    assert export.inherited_count == 1


async def test_local_divergence_is_not_overwritten(session: AsyncSession) -> None:
    for work_id in (W0, W1, W2):
        await _seed_work(session, work_id)
    await _seed_term(session, W0, "w0.e1", "Alpha", "Alpha FR")
    await _inherit_chain(session)

    child_entity_id = entity_id(W2, "Alpha")
    child_entity = await session.get(EntityRow, child_entity_id)
    assert child_entity is not None
    session.add(
        TermDecisionRow(
            entity_id=child_entity_id,
            target_form="Alpha Local",
            strategie="keep",
            version=2,
            auteur="human",
        )
    )
    await session.flush()

    relation, _ = await declare_relation(session, W2, W1, RelationKind.SEQUEL)
    report = await inherit_bible(session, relation)
    assert report.diverged == 1
    assert report.decisions == 0

    export = await build_glossary(session, W2)
    assert len(export.entries) == 1
    entry = export.entries[0]
    assert entry.target_form == "Alpha Local"
    assert entry.auteur == "human"
    assert entry.inherited is False


async def test_ordering_and_files_are_deterministic(session: AsyncSession, tmp_path: Path) -> None:
    for work_id in (W0, W1, W2):
        await _seed_work(session, work_id)
    await _seed_term(session, W0, "w0.e1", "Zulu", "Zulu FR")
    await _seed_term(session, W2, "w2.e1", "Alpha", "Alpha FR", auteur="namer")
    await _seed_term(session, W2, "w2.e2", "Mike", "Mike FR", auteur="namer")
    await _inherit_chain(session)

    first = await build_glossary(session, W2)
    second = await build_glossary(session, W2)
    assert [entry.source_form for entry in first.entries] == ["Alpha", "Mike", "Zulu"]
    assert first.as_dict() == second.as_dict()

    json_path = write_glossary_json(first, tmp_path / "glossary.json")
    csv_path = write_glossary_csv(first, tmp_path / "glossary.csv")
    first_json = json_path.read_bytes()
    first_csv = csv_path.read_bytes()

    write_glossary_json(second, json_path)
    write_glossary_csv(second, csv_path)
    assert json_path.read_bytes() == first_json
    assert csv_path.read_bytes() == first_csv

    payload = json.loads(first_json.decode("utf-8"))
    assert payload["inherited_count"] == 1
    assert payload["own_count"] == 2
    assert payload["label"] == "Glossaire"


async def test_unrefreshed_parent_uses_materialized_source(session: AsyncSession) -> None:
    for work_id in (W0, W1, W2):
        await _seed_work(session, work_id)
    await _seed_term(session, W0, "w0.e1", "Alpha", "Alpha W0")
    await _seed_term(session, W1, "w1.e1", "Alpha", "Alpha W1")
    await declare_relation(session, W1, W0, RelationKind.SEQUEL)
    relation, _ = await declare_relation(session, W2, W1, RelationKind.SEQUEL)
    await inherit_bible(session, relation)

    export = await build_glossary(session, W2)
    assert len(export.entries) == 1
    entry = export.entries[0]
    assert entry.target_form == "Alpha W1"
    assert entry.origin_work_id == W1
    assert entry.origin_work_id != W0


async def test_json_and_csv_escape_special_characters(session: AsyncSession, tmp_path: Path) -> None:
    await _seed_work(session, W0)
    canonical = 'He said, "hi"\nnext'
    target = 'Café, "x"'
    await _seed_term(session, W0, "w0.e1", canonical, target)

    export = await build_glossary(session, W0)
    json_path = write_glossary_json(export, tmp_path / "glossary.json")
    csv_path = write_glossary_csv(export, tmp_path / "glossary.csv")

    payload = json.loads(json_path.read_text(encoding="utf-8"))
    assert payload["entries"][0]["source_form"] == canonical
    assert payload["entries"][0]["target_form"] == target

    raw = csv_path.read_bytes()
    assert b"\r" not in raw
    rows = list(csv.DictReader(io.StringIO(raw.decode("utf-8"), newline="")))
    assert rows[0]["source_form"] == canonical
    assert rows[0]["target_form"] == target

    json_bytes = json_path.read_bytes()
    csv_bytes = csv_path.read_bytes()
    write_glossary_json(export, json_path)
    write_glossary_csv(export, csv_path)
    assert json_path.read_bytes() == json_bytes
    assert csv_path.read_bytes() == csv_bytes


async def test_export_is_read_only(session: AsyncSession) -> None:
    for work_id in (W0, W1, W2):
        await _seed_work(session, work_id)
    await _seed_term(session, W0, "w0.e1", "Alpha", "Alpha FR")
    await _seed_term(session, W2, "w2.e1", "Beta", "Beta FR", auteur="namer")
    await _inherit_chain(session)

    session.add(ChapterRow(id="w2.c0001", work_id=W2, index=1, title="c1"))
    await session.flush()
    session.add(
        SegmentRow(
            id="w2.c0001.p00001",
            chapter_id="w2.c0001",
            index=1,
            source_text="Alpha",
            source_hash="a" * 64,
            char_count=5,
        )
    )
    await session.flush()
    session.add(
        TranslationRow(
            segment_id="w2.c0001.p00001",
            attempt=1,
            texte="Alpha FR",
            context_hash="deadbeef" * 8,
            idempotency_key="read-only-check",
            status="accepted",
        )
    )
    await session.flush()

    before = await _snapshot(session, W2)
    export = await build_glossary(session, W2)
    after = await _snapshot(session, W2)
    assert before == after
    assert not session.new
    assert not session.dirty
    assert len(export.entries) == 2
