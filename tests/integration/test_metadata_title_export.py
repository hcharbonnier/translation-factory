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

from factory.db import persist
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
from factory.translation.metadata import WorkMetadataResult, translate_work_metadata
from tests.helpers import default_models

WORK_ID = "wmeta"
TITLE_SOURCE = "修真四万年"
TITLE_WRONG = "Quatre mille ans de cultivation"
TITLE_REPAIRED = "40 000 ans de cultivation"
TITLE_CORRECT = "Quarante mille ans de cultivation"


async def _seed(
    session: AsyncSession,
    *,
    with_bible_title: bool,
    meta_title: str = TITLE_WRONG,
) -> None:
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
            target_text=meta_title,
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


async def test_export_repairs_legacy_work_metadata_without_bible_decision(
    session_factory: async_sessionmaker[AsyncSession], tmp_path: Path
) -> None:
    """Une ligne work_metadata fautive est reparee a l'export, jamais emise."""
    async with session_factory() as session:
        await _seed(session, with_bible_title=False)
    async with session_factory() as session:
        result = await build_epub(session, WORK_ID, tmp_path / "export_meta", glossary=False)

    opf = _opf(result.epub_path)
    assert TITLE_REPAIRED in opf
    assert TITLE_WRONG not in opf
    assert 'name="factory:title-provenance"' in opf
    assert 'content="work_metadata:repaired"' in opf


async def test_export_uses_valid_work_metadata_without_bible_decision(
    session_factory: async_sessionmaker[AsyncSession], tmp_path: Path
) -> None:
    """Une ligne work_metadata coherente est attribuee a work_metadata."""
    async with session_factory() as session:
        await _seed(session, with_bible_title=False, meta_title=TITLE_CORRECT)
    async with session_factory() as session:
        result = await build_epub(session, WORK_ID, tmp_path / "export_valid", glossary=False)

    opf = _opf(result.epub_path)
    assert TITLE_CORRECT in opf
    assert 'content="work_metadata"' in opf


async def test_export_falls_back_to_source_when_legacy_metadata_unrepairable(
    session_factory: async_sessionmaker[AsyncSession], tmp_path: Path
) -> None:
    """Une ligne historique irreparee ne produit jamais de nombre faux."""
    async with session_factory() as session:
        await _seed(
            session,
            with_bible_title=False,
            meta_title="Cultivation immortelle",
        )
    async with session_factory() as session:
        result = await build_epub(
            session, WORK_ID, tmp_path / "export_unrepairable", glossary=False
        )

    opf = _opf(result.epub_path)
    assert TITLE_SOURCE in opf
    assert "Cultivation immortelle" not in opf
    assert 'content="source"' in opf


class _FakeGateway:
    """Passerelle hermétique : rend le titre cible fourni, sans appel réseau."""

    def __init__(self, title: str) -> None:
        self.title = title
        self.plans: list[object] = []

    async def complete_resilient(
        self,
        *,
        session: AsyncSession,
        plan: object,
        schema: object,
        prompt_version: str | None = None,
        **_kwargs: object,
    ) -> tuple[WorkMetadataResult, None]:
        self.plans.append(plan)
        assert schema is WorkMetadataResult
        return WorkMetadataResult(title=self.title, author="Auteur"), None


async def _run_metadata(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    with_bible_title: bool,
    model_title: str,
    source_title: str = TITLE_SOURCE,
) -> tuple[WorkMetadataResult, str, _FakeGateway]:
    async with session_factory() as session:
        await _seed(session, with_bible_title=with_bible_title)
    gateway = _FakeGateway(model_title)
    async with session_factory() as session:
        result = await translate_work_metadata(
            session,
            gateway,  # type: ignore[arg-type]
            default_models(),
            work_id=WORK_ID,
            title=source_title,
            author="Auteur",
            source_language="zh-s",
            target_language="fr",
        )
        persisted = (await persist.latest_work_metadata(session, WORK_ID))["title"]
    return result, persisted.target_text, gateway


async def test_metadata_step_uses_bible_decision(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """Une décision de bible tranche le titre, même si le modèle produit 4 000."""
    result, persisted, gateway = await _run_metadata(
        session_factory, with_bible_title=True, model_title=TITLE_WRONG
    )
    assert result.title == TITLE_CORRECT
    assert persisted == TITLE_CORRECT
    prompt = gateway.plans[0].messages[1]["content"]  # type: ignore[attr-defined]
    assert "Décision de bible" in prompt
    assert TITLE_CORRECT in prompt


async def test_metadata_step_repairs_wrong_quantity(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """Sans décision, 4 000 est réparé en 40 000 : plus de repli source."""
    result, persisted, _gateway = await _run_metadata(
        session_factory, with_bible_title=False, model_title=TITLE_WRONG
    )
    assert result.title == TITLE_REPAIRED
    assert persisted == TITLE_REPAIRED
    assert TITLE_WRONG not in persisted


async def test_metadata_step_repairs_arabic_source_quantity(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """Un titre source en chiffres arabes est réparé de la même façon."""
    result, persisted, _gateway = await _run_metadata(
        session_factory,
        with_bible_title=False,
        model_title="4 000 ans de cultivation",
        source_title="修真40000年",
    )
    assert result.title == TITLE_REPAIRED
    assert persisted == TITLE_REPAIRED


async def test_metadata_step_repairs_and_preserves_chapter_range(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """La plage de chapitres du titre traduit survit à la réparation."""
    result, persisted, _gateway = await _run_metadata(
        session_factory,
        with_bible_title=False,
        model_title="Quatre mille ans de cultivation (chapitres 1-100)",
        source_title="修真四万年（1-100）",
    )
    assert result.title == "40 000 ans de cultivation (chapitres 1-100)"
    assert persisted == result.title
    assert "1-100" in persisted


async def test_metadata_step_w003_title_exact(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """Cas w003 : « chapitres 1 à 3 » conservé, 40 000 produit."""
    result, persisted, _gateway = await _run_metadata(
        session_factory,
        with_bible_title=False,
        model_title="Quatre mille ans de cultivation (chapitres 1 à 3)",
        source_title="修真四万年（1-3）",
    )
    assert result.title == "40 000 ans de cultivation (chapitres 1 à 3)"
    assert persisted == result.title


async def test_metadata_step_falls_back_to_source_when_unrepairable(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """Sans expression fautive localisable, le titre source fait foi."""
    result, persisted, _gateway = await _run_metadata(
        session_factory, with_bible_title=False, model_title="Cultivation immortelle"
    )
    assert result.title == TITLE_SOURCE
    assert persisted == TITLE_SOURCE


async def test_metadata_step_accepts_french_word_quantity(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """`quarante mille` vaut 40 000 : pas de faux négatif, pas de repli."""
    result, persisted, _gateway = await _run_metadata(
        session_factory, with_bible_title=False, model_title=TITLE_CORRECT
    )
    assert result.title == TITLE_CORRECT
    assert persisted == TITLE_CORRECT


async def test_export_of_repaired_metadata_keeps_coherent_provenance(
    session_factory: async_sessionmaker[AsyncSession], tmp_path: Path
) -> None:
    """Le titre réparé par l'étape métadonnées est attribué à work_metadata."""
    async with session_factory() as session:
        await _seed(session, with_bible_title=False)
    gateway = _FakeGateway(TITLE_WRONG)
    async with session_factory() as session:
        result = await translate_work_metadata(
            session,
            gateway,  # type: ignore[arg-type]
            default_models(),
            work_id=WORK_ID,
            title=TITLE_SOURCE,
            author="Auteur",
            source_language="zh-s",
            target_language="fr",
        )
        assert result.title == TITLE_REPAIRED
    async with session_factory() as session:
        exported = await build_epub(
            session, WORK_ID, tmp_path / "export_repaired", glossary=False
        )

    opf = _opf(exported.epub_path)
    assert TITLE_REPAIRED in opf
    assert TITLE_WRONG not in opf
    assert 'content="work_metadata"' in opf
