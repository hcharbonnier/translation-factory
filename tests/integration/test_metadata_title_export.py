"""Export EPUB : la decision de bible du titre de l'oeuvre fait foi (E-4).

Regression du titre faux : quand la bible tranche 「修真四万年」 en « Quarante
mille ans de cultivation », l'export DC doit preferer cette decision a la ligne
`work_metadata` produite par l'etape metadonnees, et tracer la provenance.
Aucun appel LLM : la base est construite a la main.
"""

from __future__ import annotations

import zipfile
from collections.abc import AsyncIterator
from pathlib import Path

import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from factory.db.orm import Base
from factory.db.orm import Chapter as ChapterRow
from factory.db.orm import Entity as EntityRow
from factory.db.orm import Segment as SegmentRow
from factory.db.orm import TermDecision as TermDecisionRow
from factory.db.orm import Translation as TranslationRow
from factory.db.orm import Work as WorkRow
from factory.db.orm import WorkMetadata as WorkMetadataRow
from factory.export.epub import build_epub
from factory.models.ir import source_hash

WORK_ID = "wmeta"
TITLE_SOURCE = "修真四万年"
TITLE_WRONG = "Quatre mille ans de cultivation"
TITLE_CORRECT = "Quarante mille ans de cultivation"


async def _seed(session: AsyncSession, *, with_bible_title: bool) -> None:
    session.add(
        WorkRow(
            id=WORK_ID,
            title=TITLE_SOURCE,
            author="Auteur",
            source_language="zh-s",
            target_language="fr",
        )
    )
    session.add(
        ChapterRow(
            id=f"{WORK_ID}.c0001",
            work_id=WORK_ID,
            index=1,
            char_count=4,
            segment_count=1,
            status="translated",
        )
    )
    session.add(
        SegmentRow(
            id=f"{WORK_ID}.c0001.p00001",
            chapter_id=f"{WORK_ID}.c0001",
            index=1,
            source_text="他来了。",
            source_hash=source_hash("他来了。"),
            char_count=4,
            type="narration",
        )
    )
    # L'etape metadonnees a produit une conversion fausse : 4 000 au lieu de 40 000.
    session.add(
        WorkMetadataRow(
            work_id=WORK_ID,
            field="title",
            source_text=TITLE_SOURCE,
            target_text=TITLE_WRONG,
            model="stub",
            prompt_version="e4-1",
        )
    )
    session.add(
        TranslationRow(
            segment_id=f"{WORK_ID}.c0001.p00001",
            attempt=1,
            texte="Il vint.",
            context_hash="ctx",
            idempotency_key="idem-body-1",
            model="stub",
            status="accepted",
        )
    )
    if with_bible_title:
        session.add(
            EntityRow(
                id=f"{WORK_ID}.e-title",
                work_id=WORK_ID,
                type="title",
                canonical_form=TITLE_SOURCE,
                first_chapter=1,
                revealed_at_chapter=1,
            )
        )
        session.add(
            TermDecisionRow(
                entity_id=f"{WORK_ID}.e-title",
                target_form=TITLE_CORRECT,
                auteur="namer",
                version=1,
            )
        )
    await session.commit()


@pytest_asyncio.fixture
async def session_factory(tmp_path: Path) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{tmp_path / 'test.db'}",
        connect_args={"timeout": 30},
    )
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    yield factory
    await engine.dispose()


def _opf(epub_path: Path) -> str:
    with zipfile.ZipFile(epub_path) as archive:
        name = next(n for n in archive.namelist() if n.endswith(".opf"))
        return archive.read(name).decode("utf-8")


async def test_export_prefers_bible_title_decision(
    session_factory: async_sessionmaker[AsyncSession], tmp_path: Path
) -> None:
    async with session_factory() as session:
        await _seed(session, with_bible_title=True)
    async with session_factory() as session:
        result = await build_epub(session, WORK_ID, tmp_path / "export_bible", glossary=False)

    opf = _opf(result.epub_path)
    assert TITLE_CORRECT in opf
    assert TITLE_WRONG not in opf
    assert 'name="factory:title-provenance"' in opf
    assert f'content="bible:{WORK_ID}.e-title:namer"' in opf


async def test_export_falls_back_to_work_metadata_without_bible_decision(
    session_factory: async_sessionmaker[AsyncSession], tmp_path: Path
) -> None:
    async with session_factory() as session:
        await _seed(session, with_bible_title=False)
    async with session_factory() as session:
        result = await build_epub(session, WORK_ID, tmp_path / "export_meta", glossary=False)

    opf = _opf(result.epub_path)
    assert TITLE_WRONG in opf
    assert 'name="factory:title-provenance"' in opf
    assert 'content="work_metadata"' in opf
