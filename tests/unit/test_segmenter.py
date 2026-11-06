"""Tests du segmenteur : IDs stables, hashes, typage, balisage inline."""

import pytest

from factory.ingestion.segmenter import (
    InlineTagError,
    classify_segment,
    segment_chapter,
    validate_inline_tags,
)
from factory.models.ir import SegmentType, segment_id, source_hash


def test_segment_ids_stable() -> None:
    chapter = segment_chapter("w001", 7, "第一段\n第二段")
    assert chapter.segments[0].id == "w001.c0007.p00001"
    assert chapter.segments[1].id == "w001.c0007.p00002"
    assert segment_id("w001", 7, 1) == "w001.c0007.p00001"


def test_source_hash_deterministic() -> None:
    chapter = segment_chapter("w001", 1, "同样的文本")
    assert chapter.segments[0].source_hash == source_hash("同样的文本")
    assert len(chapter.segments[0].source_hash) == 64


def test_char_count() -> None:
    chapter = segment_chapter("w001", 1, "一二三四五")
    assert chapter.segments[0].char_count == 5
    assert chapter.char_count == 5


def test_type_dialogue() -> None:
    assert classify_segment('他说："你好。"') == SegmentType.DIALOGUE


def test_type_system() -> None:
    assert classify_segment("【系统提示：任务完成】") == SegmentType.SYSTEM
    assert classify_segment("叮！你获得了一枚铜币。") == SegmentType.SYSTEM


def test_type_narration_default() -> None:
    assert classify_segment("他推开门，走了进去。") == SegmentType.NARRATION


def test_type_poem() -> None:
    assert classify_segment("吟一首诗，歌大风") == SegmentType.POEM


def test_poem_heuristic_is_carried_by_the_profile(monkeypatch) -> None:
    """F-9 : le typage poésie est une règle de **profil** (motif + longueur).

    Un profil dont la longueur maximale est plus stricte ne type plus la même
    ligne : aucun seuil de longueur ne reste en dur dans le chemin générique.
    """
    import re
    from dataclasses import replace

    from factory import languages
    from factory.ingestion import segmenter

    profile = replace(
        languages.get_profile("zh-s"),
        segment_rules=languages.SegmentRules(
            poem_hint=re.compile("诗"),
            poem_max_chars=5,
        ),
    )
    monkeypatch.setattr(segmenter, "get_profile", lambda _code="zh-s": profile)

    assert segmenter.classify_segment("吟一首诗") == SegmentType.POEM
    assert segmenter.classify_segment("吟一首诗，歌大风") == SegmentType.NARRATION
    assert languages.SegmentRules().poem_max_chars == 20


def test_inline_tags_balanced() -> None:
    tags = validate_inline_tags("他<i>低声</i>说，<b>别动</b>。", "w001.c0001.p00001")
    assert tags == ["<i>", "</i>", "<b>", "</b>"]


def test_inline_tags_br() -> None:
    assert validate_inline_tags("行一<br/>行二", "x") == ["<br/>"]


def test_inline_tags_unbalanced_raises() -> None:
    with pytest.raises(InlineTagError):
        validate_inline_tags("他<i>低声说。", "w001.c0001.p00001")
    with pytest.raises(InlineTagError):
        validate_inline_tags("他说</i>了。", "w001.c0001.p00001")


def test_segment_chapter_raises_on_unbalanced() -> None:
    with pytest.raises(InlineTagError):
        segment_chapter("w001", 1, "坏行<i>\n好行")


def test_empty_lines_skipped() -> None:
    chapter = segment_chapter("w001", 1, "第一段\n\n\n第二段")
    assert len(chapter.segments) == 2
