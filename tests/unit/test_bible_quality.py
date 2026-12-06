"""Audit de qualité des données de bible (lecture seule, borné)."""

from __future__ import annotations

from typing import Any

import pytest_asyncio
from sqlalchemy.ext.asyncio import async_sessionmaker

from factory.bible import quality as quality_mod
from factory.db import persist
from factory.db.orm import Alias as AliasRow
from factory.db.orm import Chapter as ChapterRow
from factory.db.orm import Entity as EntityRow
from factory.db.orm import Segment as SegmentRow
from factory.db.orm import TermDecision as TermDecisionRow
from factory.db.orm import Work as WorkRow
from factory.languages import REGISTRY, LanguageProfile, ProfileStatus
from factory.models.ir import source_hash


async def _seed(
    session_factory: Any,
    *,
    chapters: dict[int, list[str]],
    entities: list[dict[str, Any]],
    aliases: list[dict[str, Any]] | None = None,
    decisions: list[dict[str, Any]] | None = None,
    source_language: str = "zh-s",
    target_language: str = "fr",
    work_id: str = "w1",
) -> None:
    async with session_factory() as session:
        session.add(
            WorkRow(
                id=work_id,
                title="Audit",
                source_language=source_language,
                target_language=target_language,
            )
        )
        await session.flush()
        for chapter_index, texts in chapters.items():
            chapter_id = f"{work_id}.c{chapter_index:04d}"
            session.add(
                ChapterRow(
                    id=chapter_id,
                    work_id=work_id,
                    index=chapter_index,
                    title=None,
                    char_count=sum(len(text) for text in texts),
                    segment_count=len(texts),
                )
            )
            for index, text in enumerate(texts):
                session.add(
                    SegmentRow(
                        id=f"{chapter_id}.p{index:05d}",
                        chapter_id=chapter_id,
                        index=index,
                        source_text=text,
                        source_hash=source_hash(text),
                        char_count=len(text),
                        type="narration",
                    )
                )
        await session.flush()
        session.add_all([EntityRow(work_id=work_id, **entity) for entity in entities])
        session.add_all([AliasRow(**alias) for alias in aliases or []])
        session.add_all(
            [TermDecisionRow(**decision) for decision in decisions or []]
        )
        await session.commit()


async def _audit(session_factory: Any, work_id: str = "w1") -> quality_mod.QualityReport:
    async with session_factory() as session:
        bible = await persist.load_bible(session, work_id)
        assert bible is not None
        work = await session.get(WorkRow, work_id)
        assert work is not None
        return await quality_mod.audit_bible_quality(
            session,
            work_id,
            work.source_language,
            work.target_language,
            bible,
        )


def _codes(report: quality_mod.QualityReport) -> list[str]:
    return [issue.code for issue in report.issues]


@pytest_asyncio.fixture
async def factory(engine) -> async_sessionmaker:
    return async_sessionmaker(engine, expire_on_commit=False)


async def test_alias_unused_and_occurrence_outside_range(factory) -> None:
    await _seed(
        factory,
        chapters={
            1: ["黛玉来了。"],
            2: ["林妹妹走了。"],
        },
        entities=[
            {"id": "e1", "type": "character", "canonical_form": "林黛玉", "first_chapter": 1}
        ],
        aliases=[
            {"entity_id": "e1", "alias_form": "黛玉", "frequency": 1},
            {
                "entity_id": "e1",
                "alias_form": "林妹妹",
                "frequency": 1,
                "from_chapter": 1,
                "to_chapter": 1,
            },
            {"entity_id": "e1", "alias_form": "宝玉", "frequency": 1},
        ],
    )

    report = await _audit(factory)

    by_code = {issue.code: issue for issue in report.issues}
    assert quality_mod.CODE_OCCURRENCE_OUTSIDE_ALIAS_RANGE in by_code
    outside = by_code[quality_mod.CODE_OCCURRENCE_OUTSIDE_ALIAS_RANGE]
    assert outside.alias_form == "林妹妹"
    assert outside.occurrence_count == 1
    assert outside.sample_chapters == (2,)
    assert (outside.chapter_from, outside.chapter_to) == (1, 1)

    assert quality_mod.CODE_ALIAS_UNUSED in by_code
    unused = by_code[quality_mod.CODE_ALIAS_UNUSED]
    assert unused.alias_form == "宝玉"
    assert unused.occurrence_count == 0
    assert unused.sample_chapters == ()

    # L'alias non daté qui apparaît est sain : aucun défaut pour « 黛玉 ».
    assert all(issue.alias_form != "黛玉" for issue in report.issues)
    assert report.counts_by_code == {
        quality_mod.CODE_ALIAS_UNUSED: 1,
        quality_mod.CODE_OCCURRENCE_OUTSIDE_ALIAS_RANGE: 1,
    }
    assert report.counts_by_severity == {"warning": 2}


async def test_decision_starts_after_first_occurrence(factory) -> None:
    await _seed(
        factory,
        chapters={1: ["黛玉来了。"], 2: ["林黛玉走了。"]},
        entities=[
            {"id": "e1", "type": "character", "canonical_form": "林黛玉", "first_chapter": 1}
        ],
        aliases=[{"entity_id": "e1", "alias_form": "黛玉", "frequency": 1}],
        decisions=[
            {
                "entity_id": "e1",
                "target_form": "Lin Daiyu",
                "version": 1,
                "auteur": "human",
                "valid_from_chapter": 3,
            }
        ],
    )

    report = await _audit(factory)

    issue = next(
        issue
        for issue in report.issues
        if issue.code == quality_mod.CODE_DECISION_STARTS_AFTER_FIRST_USE
    )
    assert issue.entity_id == "e1"
    assert issue.chapter_from == 1
    assert issue.chapter_to == 3
    assert issue.sample_chapters == (1,)


async def test_target_form_foreign_script_uses_constructed_profile(
    monkeypatch, factory
) -> None:
    monkeypatch.setitem(
        REGISTRY,
        "xx",
        LanguageProfile(
            code="xx",
            name="profil construit",
            script="cyrillic",
            expected_scripts=("cyrillic",),
            status=ProfileStatus.IMPLEMENTED,
        ),
    )
    await _seed(
        factory,
        chapters={1: ["林黛玉来了。"]},
        entities=[
            {"id": "e1", "type": "character", "canonical_form": "林黛玉", "first_chapter": 1}
        ],
        aliases=[{"entity_id": "e1", "alias_form": "林黛玉", "frequency": 1}],
        decisions=[
            {"entity_id": "e1", "target_form": "Lin Daiyu", "version": 1, "auteur": "human"}
        ],
        target_language="xx",
    )

    report = await _audit(factory)
    issue = next(
        issue
        for issue in report.issues
        if issue.code == quality_mod.CODE_TARGET_FORM_FOREIGN_SCRIPT
    )
    assert issue.target_form == "Lin Daiyu"
    assert issue.occurrence_count == len(
        quality_mod.foreign_script_chars("Lin Daiyu", ("cyrillic",))
    )


async def test_unknown_target_profile_skips_script_check(engine) -> None:
    factory = async_sessionmaker(engine, expire_on_commit=False)
    await _seed(
        factory,
        chapters={1: ["林黛玉来了。"]},
        entities=[
            {"id": "e1", "type": "character", "canonical_form": "林黛玉", "first_chapter": 1}
        ],
        aliases=[{"entity_id": "e1", "alias_form": "林黛玉", "frequency": 1}],
        decisions=[
            {"entity_id": "e1", "target_form": "林黛玉", "version": 1, "auteur": "human"}
        ],
        target_language="sv",
    )

    report = await _audit(factory)
    assert quality_mod.CODE_TARGET_FORM_FOREIGN_SCRIPT not in _codes(report)


async def test_nested_alias_flagged_for_word_bounded_source(factory) -> None:
    await _seed(
        factory,
        chapters={1: ["Hannah met the group."]},
        entities=[
            {"id": "e1", "type": "character", "canonical_form": "Hannah", "first_chapter": 1}
        ],
        aliases=[{"entity_id": "e1", "alias_form": "Han", "frequency": 1}],
        source_language="en",
    )

    report = await _audit(factory)
    issue = next(
        issue for issue in report.issues if issue.code == quality_mod.CODE_ALIAS_NESTED_IN_LONGER_WORD
    )
    assert issue.alias_form == "Han"
    assert issue.occurrence_count == 1
    assert quality_mod.CODE_ALIAS_UNUSED not in _codes(report)


async def test_nested_alias_check_is_conservative_for_cjk(factory) -> None:
    await _seed(
        factory,
        chapters={1: ["小黑点来了。"]},
        entities=[
            {"id": "e1", "type": "character", "canonical_form": "小黑点", "first_chapter": 1}
        ],
        aliases=[{"entity_id": "e1", "alias_form": "小黑", "frequency": 1}],
        source_language="zh-s",
    )

    report = await _audit(factory)
    assert quality_mod.CODE_ALIAS_NESTED_IN_LONGER_WORD not in _codes(report)
    assert quality_mod.CODE_ALIAS_UNUSED not in _codes(report)


async def test_clean_work_has_no_issue(factory) -> None:
    await _seed(
        factory,
        chapters={1: ["林黛玉来了。"]},
        entities=[
            {"id": "e1", "type": "character", "canonical_form": "林黛玉", "first_chapter": 1}
        ],
        aliases=[{"entity_id": "e1", "alias_form": "黛玉", "frequency": 1}],
        decisions=[
            {
                "entity_id": "e1",
                "target_form": "Lin Daiyu",
                "version": 1,
                "auteur": "human",
                "valid_from_chapter": 1,
            }
        ],
    )

    report = await _audit(factory)
    assert report.issues == []
    assert report.counts_by_code == {}
    assert report.counts_by_severity == {}
    assert report.truncated is False


async def test_empty_work_has_no_issue(factory) -> None:
    await _seed(factory, chapters={}, entities=[])

    report = await _audit(factory)
    assert report.issues == []
    assert report.truncated is False


async def test_sample_chapters_are_bounded(factory) -> None:
    chapters = {index: ["宝玉来了。"] for index in range(1, 11)}
    await _seed(
        factory,
        chapters=chapters,
        entities=[
            {"id": "e1", "type": "character", "canonical_form": "宝玉", "first_chapter": 1}
        ],
        aliases=[
            {
                "entity_id": "e1",
                "alias_form": "宝玉",
                "frequency": 10,
                "from_chapter": 11,
                "to_chapter": 12,
            }
        ],
    )

    report = await _audit(factory)
    outside = next(
        issue
        for issue in report.issues
        if issue.code == quality_mod.CODE_OCCURRENCE_OUTSIDE_ALIAS_RANGE
    )
    assert outside.occurrence_count == 10
    assert len(outside.sample_chapters) <= quality_mod.QUALITY_SAMPLE_CHAPTERS
    assert outside.sample_chapters == (1, 2, 3, 4, 5)


async def test_open_ended_alias_range_is_respected(factory) -> None:
    await _seed(
        factory,
        chapters={1: ["黛玉来了。"], 3: ["黛玉走了。"]},
        entities=[
            {"id": "e1", "type": "character", "canonical_form": "林黛玉", "first_chapter": 1}
        ],
        aliases=[
            {"entity_id": "e1", "alias_form": "黛玉", "frequency": 1, "from_chapter": 2}
        ],
    )

    report = await _audit(factory)
    assert quality_mod.CODE_ALIAS_UNUSED not in _codes(report)
    assert quality_mod.CODE_OCCURRENCE_OUTSIDE_ALIAS_RANGE not in _codes(report)


async def test_keep_target_is_not_flagged_as_foreign_script(factory) -> None:
    await _seed(
        factory,
        chapters={1: ["林黛玉来了。"]},
        entities=[
            {"id": "e1", "type": "character", "canonical_form": "林黛玉", "first_chapter": 1}
        ],
        aliases=[{"entity_id": "e1", "alias_form": "林黛玉", "frequency": 1}],
        decisions=[
            {
                "entity_id": "e1",
                "target_form": "林黛玉",
                "strategie": "keep",
                "version": 1,
                "auteur": "human",
            }
        ],
        target_language="fr",
    )

    report = await _audit(factory)
    assert quality_mod.CODE_TARGET_FORM_FOREIGN_SCRIPT not in _codes(report)


async def test_empty_target_form_is_flagged(factory) -> None:
    await _seed(
        factory,
        chapters={1: ["林黛玉来了。"]},
        entities=[
            {"id": "e1", "type": "character", "canonical_form": "林黛玉", "first_chapter": 1}
        ],
        aliases=[{"entity_id": "e1", "alias_form": "林黛玉", "frequency": 1}],
        decisions=[
            {"entity_id": "e1", "target_form": "   ", "version": 1, "auteur": "human"}
        ],
    )

    report = await _audit(factory)
    issue = next(
        issue
        for issue in report.issues
        if issue.code == quality_mod.CODE_TARGET_FORM_EMPTY
    )
    assert issue.target_form == "   "
    assert quality_mod.CODE_TARGET_FORM_FOREIGN_SCRIPT not in _codes(report)


async def test_shared_alias_range_is_not_attributed_to_one_entity(factory) -> None:
    await _seed(
        factory,
        chapters={1: ["Shared。"], 2: ["Shared。"]},
        entities=[
            {"id": "e1", "type": "character", "canonical_form": "One", "first_chapter": 1},
            {"id": "e2", "type": "character", "canonical_form": "Two", "first_chapter": 1},
        ],
        aliases=[
            {
                "entity_id": "e1",
                "alias_form": "Shared",
                "frequency": 1,
                "from_chapter": 1,
                "to_chapter": 1,
            },
            {"entity_id": "e2", "alias_form": "Shared", "frequency": 1},
        ],
        source_language="en",
    )

    report = await _audit(factory)
    assert quality_mod.CODE_OCCURRENCE_OUTSIDE_ALIAS_RANGE not in _codes(report)
    assert quality_mod.CODE_ALIAS_NESTED_IN_LONGER_WORD not in _codes(report)
    assert quality_mod.CODE_ALIAS_UNUSED not in _codes(report)


async def test_truncated_scan_does_not_emit_alias_unused(
    monkeypatch, factory
) -> None:
    monkeypatch.setattr(quality_mod, "QUALITY_SEGMENT_SCAN_CAP", 1)
    monkeypatch.setattr(quality_mod, "QUALITY_SCAN_BATCH", 1)
    await _seed(
        factory,
        chapters={1: ["C。"], 2: ["C。"]},
        entities=[
            {"id": "e1", "type": "character", "canonical_form": "C", "first_chapter": 1}
        ],
        aliases=[{"entity_id": "e1", "alias_form": "Ghost", "frequency": 1}],
    )

    report = await _audit(factory)
    assert report.truncated is True
    assert quality_mod.CODE_ALIAS_UNUSED not in _codes(report)


async def test_truncated_false_when_scan_exactly_covers(
    monkeypatch, factory
) -> None:
    monkeypatch.setattr(quality_mod, "QUALITY_SEGMENT_SCAN_CAP", 1)
    monkeypatch.setattr(quality_mod, "QUALITY_SCAN_BATCH", 1)
    await _seed(
        factory,
        chapters={1: ["C。"]},
        entities=[
            {"id": "e1", "type": "character", "canonical_form": "C", "first_chapter": 1}
        ],
        aliases=[{"entity_id": "e1", "alias_form": "Ghost", "frequency": 1}],
    )

    report = await _audit(factory)
    assert report.truncated is False
    unused = next(
        issue
        for issue in report.issues
        if issue.code == quality_mod.CODE_ALIAS_UNUSED
    )
    assert unused.alias_form == "Ghost"


async def test_form_cap_skips_unscanned_alias_without_false_unused(
    monkeypatch, factory
) -> None:
    monkeypatch.setattr(quality_mod, "QUALITY_SCAN_FORMS", 1)
    await _seed(
        factory,
        chapters={1: ["C。"]},
        entities=[
            {"id": "e1", "type": "character", "canonical_form": "C", "first_chapter": 1}
        ],
        aliases=[
            {"entity_id": "e1", "alias_form": "A1", "frequency": 1},
            {"entity_id": "e1", "alias_form": "A2", "frequency": 1},
        ],
    )

    report = await _audit(factory)
    assert report.truncated is True
    assert [issue.alias_form for issue in report.issues] == ["A1"]
    assert report.issues[0].code == quality_mod.CODE_ALIAS_UNUSED
