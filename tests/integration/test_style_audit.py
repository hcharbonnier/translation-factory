"""Audit de dérive stylistique déterministe (G-2).

Le z-score borné par arc exige une dispersion interprétable : avec 9 arcs dont
un seul est extrême, |z| = √8 ≈ 2,83 > 2,5 (seuil pré-enregistré) — c'est le
minimum pour qu'un unique outlier soit détectable au seuil.
"""

from __future__ import annotations

from pathlib import Path

import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from factory.audit.arc_audit import audit_work
from factory.context.alias_index import AliasIndex
from factory.db.orm import Arc as ArcRow
from factory.db.orm import Base, Chapter, Segment, Translation
from factory.db.orm import Work as WorkRow
from factory.models.bible import Bible

ARCS = 9
OUTLIER = 5
SHORT = "Court."
LONG = "Une phrase nettement plus longue que toutes les autres dans cet arc."


@pytest_asyncio.fixture
async def style_db(tmp_path: Path):
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{tmp_path / 'style.db'}",
        connect_args={"timeout": 30},
    )
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as session:
        session.add(WorkRow(id="w9", title="Style", source_language="en", target_language="fr"))
        await session.flush()
        for index in range(1, ARCS + 1):
            arc_id = f"w9.a{index}"
            chapter_id = f"w9.c{index:04d}"
            segment_id = f"{chapter_id}.p00000"
            session.add(
                ArcRow(
                    id=arc_id,
                    work_id="w9",
                    index=index,
                    chapter_start=index,
                    chapter_end=index,
                )
            )
            session.add(
                Chapter(
                    id=chapter_id,
                    work_id="w9",
                    arc_id=arc_id,
                    index=index,
                    char_count=70,
                    segment_count=1,
                    status="translated",
                )
            )
            session.add(
                Segment(
                    id=segment_id,
                    chapter_id=chapter_id,
                    index=0,
                    source_text="source " * 10,
                    source_hash=f"h{index}",
                    char_count=70,
                    type="narration",
                )
            )
            session.add(
                Translation(
                    segment_id=segment_id,
                    attempt=1,
                    texte=LONG if index == OUTLIER else SHORT,
                    context_hash=f"ctx{index}",
                    idempotency_key=f"k{index}",
                    status="accepted",
                )
            )
        await session.commit()
    yield factory
    await engine.dispose()


async def test_deterministic_style_drift_flags_outlier_arc(style_db) -> None:
    """9 arcs, un seul au rythme long : un `style_drift` warning, sans re-traduction."""
    async with style_db() as session:
        result = await audit_work(
            session, "w9", Bible(work_id="w9", version=1), AliasIndex([])
        )
    drifts = result.style_drifts
    assert len(drifts) == 1
    assert f"arc {OUTLIER}" in drifts[0].details
    assert drifts[0].severity == "warning"
    assert drifts[0].segment_id is None
    assert result.segments_checked == ARCS
    # Aucune autre famille de signalement sur ce corpus minimal.
    assert result.term_variants == []
    assert result.new_entities == []


async def test_style_drift_is_deterministic(style_db) -> None:
    """Deux exécutions sur le même état produisent exactement les mêmes constats."""
    async with style_db() as session:
        first = await audit_work(session, "w9", Bible(work_id="w9", version=1), AliasIndex([]))
    async with style_db() as session:
        second = await audit_work(session, "w9", Bible(work_id="w9", version=1), AliasIndex([]))
    assert [f.details for f in first.style_drifts] == [f.details for f in second.style_drifts]


async def test_no_style_finding_below_three_measured_arcs(style_db) -> None:
    """Sous `style_drift_min_arcs`, aucune comparaison : pas de faux verdict."""
    async with style_db() as session:
        result = await audit_work(
            session,
            "w9",
            Bible(work_id="w9", version=1),
            AliasIndex([]),
            style_min_arcs=10,
        )
    assert result.style_drifts == []


async def test_style_findings_are_not_persisted_by_read_only_audit(style_db) -> None:
    """`audit_work` reste une lecture : aucune ligne `audit_findings` n'est écrite."""
    from factory.db.orm import AuditFindingRow

    async with style_db() as session:
        await audit_work(session, "w9", Bible(work_id="w9", version=1), AliasIndex([]))
        await session.commit()
        rows = (await session.execute(select(AuditFindingRow))).scalars().all()
    assert rows == []
