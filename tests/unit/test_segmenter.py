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


# --- w002 (4) : typage dialogue/narration et systeme ------------------------


def test_type_dialogue_chinese_curly_quotes() -> None:
    """w002 (4) : les guillemets courbes et crochets chinois sont du dialogue."""
    assert classify_segment("他说：“你好。”") == SegmentType.DIALOGUE
    assert classify_segment("「你来了。」他说。") == SegmentType.DIALOGUE
    assert classify_segment("“你来了。”他说。") == SegmentType.DIALOGUE


def test_quoted_term_in_narration_is_not_dialogue() -> None:
    """w002 (4) : un terme cite au fil d'une narration n'est pas un dialogue."""
    assert classify_segment("他被称为“剑圣”的称号。") == SegmentType.NARRATION
    assert classify_segment("江湖人称其为“剑圣”。") == SegmentType.NARRATION


def test_quoted_term_at_line_start_is_not_dialogue() -> None:
    """w002 (4) : un terme cite en tete de ligne ne suffit pas au dialogue."""
    assert classify_segment("“剑圣”是一个称号。") == SegmentType.NARRATION
    assert classify_segment("“剑圣”这个词他听过很多次。") == SegmentType.NARRATION
    # Une prise de parole réelle reste un dialogue.
    assert classify_segment("“走”") == SegmentType.DIALOGUE
    assert classify_segment('"Hello," he said.') == SegmentType.DIALOGUE


def test_reward_narration_is_not_system() -> None:
    """w002 (4) : une narration qui gagne un objet n'est pas un message systeme."""
    assert classify_segment("他获得了一枚灵石。") == SegmentType.NARRATION
    assert classify_segment("铃铛叮当作响。") == SegmentType.NARRATION


def test_common_narration_words_are_not_poem() -> None:
    """w002 (4) : `词`/`歌` seuls ne suffisent plus a typer un vers."""
    assert classify_segment("这个词他听过很多次。") == SegmentType.NARRATION
    assert classify_segment("他唱歌很好听。") == SegmentType.NARRATION




def test_long_narration_with_quote_is_not_dialogue() -> None:
    """w002 (4) : une longue narration qui cite une phrase reste narration."""
    text = (
        "他想起父亲说过的那句话：“吃得苦中苦，方为人上人。”于是继续赶路。"
    )
    assert classify_segment(text) == SegmentType.NARRATION


def test_dialogue_with_leading_quote_after_attribution() -> None:
    """w002 (4) : une incise d'attribution courte ouvre bien un dialogue."""
    assert classify_segment("他说：“你好。”") == SegmentType.DIALOGUE
    assert classify_segment("她低声道，“别动。”") == SegmentType.DIALOGUE


def test_system_message_variants() -> None:
    """w002 (4) : les formules systeme web-novel restent typees `system`."""
    assert classify_segment("恭喜宿主完成任务，获得一百灵石。") == SegmentType.SYSTEM
    assert classify_segment("任务完成：击败三名敌人。") == SegmentType.SYSTEM

