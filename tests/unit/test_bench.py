"""Tests du banc d'essai stratifié (C2.4) : strates et échantillonnage."""

from __future__ import annotations

from factory.context.alias_index import AliasIndex
from factory.evaluation import bench
from factory.models.ir import Chapter, Segment, SegmentType, Work, source_hash


def _seg(chapter: int, index: int, text: str, seg_type: SegmentType = SegmentType.NARRATION) -> Segment:
    return Segment(
        id=f"w1.c{chapter:04d}.p{index:05d}",
        chapter_index=chapter,
        index=index,
        source_text=text,
        source_hash=source_hash(text),
        char_count=len(text),
        type=seg_type,
    )


def _work() -> Work:
    """4 chapitres : dialogue / poésie / lore dense / action."""
    chapters = [
        Chapter(
            index=1,
            segments=[
                _seg(1, 1, "「你来了。」", SegmentType.DIALOGUE),
                _seg(1, 2, "「是的。」", SegmentType.DIALOGUE),
            ],
        ),
        Chapter(
            index=2,
            segments=[_seg(2, 1, "明月几时有。", SegmentType.POEM)],
        ),
        Chapter(
            index=3,
            segments=[
                _seg(3, 1, "林黛玉来到洛阳城，见到青云宗的长老。"),
                _seg(3, 2, "洛阳城很热闹。"),
            ],
        ),
        Chapter(index=4, segments=[_seg(4, 1, "他走了。")]),
    ]
    return Work(id="w1", title="T", chapters=chapters)


def _index() -> AliasIndex:
    return AliasIndex(
        [("林黛玉", "e1"), ("洛阳城", "e2"), ("青云宗", "e3"), ("长老", "e3")]
    )


def test_segment_strata_classification() -> None:
    assert bench.segment_stratum(_seg(1, 1, "x", SegmentType.DIALOGUE), 0) == "dialogue"
    assert bench.segment_stratum(_seg(2, 1, "x", SegmentType.POEM), 0) == "poetry"
    assert bench.segment_stratum(_seg(2, 1, "x", SegmentType.SYSTEM), 0) == "system"
    assert bench.segment_stratum(_seg(4, 1, "x"), 0) == "action"
    assert bench.segment_stratum(_seg(4, 1, "x"), bench.LORE_MENTION_THRESHOLD) == "lore"


def test_sample_stratified_covers_rare_strata() -> None:
    """Le tirage couvre les strates rares (poésie) avant les strates communes."""
    work = _work()
    sampled, strata = bench.sample_stratified(work, _index(), 3)
    indices = {c.index for c in sampled.chapters}
    assert 2 in indices, "chapitre de poésie couvert"
    assert 1 in indices, "chapitre de dialogues couvert"
    assert len(sampled.chapters) == 3
    assert strata.get("poetry") == 1
    assert strata.get("dialogue") == 2
    assert sum(strata.values()) == 5, "strates comptées sur les segments de l'échantillon"


def test_sample_stratified_lore_vs_action() -> None:
    work = _work()
    sampled, strata = bench.sample_stratified(work, _index(), 4)
    assert {c.index for c in sampled.chapters} == {1, 2, 3, 4}
    # Ch.3 : narration dense en entités → lore ; narration nue → action.
    assert strata.get("lore") == 1
    assert strata.get("action") == 2


def test_sample_stratified_small_work_returns_all() -> None:
    work = _work()
    sampled, strata = bench.sample_stratified(work, _index(), 10)
    assert len(sampled.chapters) == 4
    assert sum(strata.values()) == 6


def test_alloc_quotas_is_integer_partition() -> None:
    quotas = bench._alloc_quotas({"dialogue": 5, "action": 3, "poetry": 1, "system": 0, "lore": 1}, 4)
    assert sum(quotas.values()) == 4
    assert quotas["dialogue"] == 2
    assert quotas["poetry"] + quotas["lore"] == 1, "reste attribué à une strate rare"
    assert quotas["system"] == 0
