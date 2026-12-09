"""Bench of cases with known verdicts for check_tu_vous (V-6/H6, B-9)."""

from __future__ import annotations

from factory.context.alias_index import AliasIndex
from factory.context.assembler import Window
from factory.models.bible import AddressRule, Bible, Entity, EntityType
from factory.models.ir import Segment, SegmentType
from factory.models.translation import SceneAnalysis, Speaker
from factory.qa.deterministic import check_tu_vous


def _bible(*rules: AddressRule) -> Bible:
    return Bible(
        work_id="w1",
        version=1,
        entities=[
            Entity(id=entity_id, work_id="w1", type=EntityType.CHARACTER, canonical_form=entity_id)
            for entity_id in ("A", "B", "C")
        ],
        address_rules=list(rules),
    )


def _window(chapter: int, *source_texts: str) -> Window:
    return Window(
        work_id="w1",
        chapter_index=chapter,
        segments=tuple(
            Segment(
                id=f"s{index}",
                chapter_index=chapter,
                index=index,
                source_text=source,
                source_hash="h" * 64,
                char_count=len(source),
                type=SegmentType.DIALOGUE,
            )
            for index, source in enumerate(source_texts, start=1)
        ),
    )


def _scene(*speakers: Speaker) -> SceneAnalysis:
    return SceneAnalysis(speakers=list(speakers))


def test_common_noun_ton_is_not_a_tu_marker() -> None:
    check = check_tu_vous(
        _window(1, "A parle à B"),
        {"s1": "Un ton froid."},
        _bible(AddressRule(entity_a="A", entity_b="B", form="vous")),
        AliasIndex([("A", "A"), ("B", "B")]),
        "fr",
        scene=_scene(Speaker(segment_id="s1", entity="A", addressed_to="B")),
    )
    assert check.passed


def test_two_couples_keep_their_correct_markers() -> None:
    check = check_tu_vous(
        _window(1, "A B", "A C"),
        {"s1": "Vous partez.", "s2": "Tu pars."},
        _bible(
            AddressRule(entity_a="A", entity_b="B", form="vous"),
            AddressRule(entity_a="A", entity_b="C", form="tu"),
        ),
        AliasIndex([("A", "A"), ("B", "B"), ("C", "C")]),
        "fr",
        scene=_scene(
            Speaker(segment_id="s1", entity="A", addressed_to="B"),
            Speaker(segment_id="s2", entity="A", addressed_to="C"),
        ),
    )
    assert check.passed


def test_future_rule_is_not_applied() -> None:
    check = check_tu_vous(
        _window(3, "A B"),
        {"s1": "Tu es là, monsieur ?"},
        _bible(AddressRule(entity_a="A", entity_b="B", form="vous", from_chapter=50)),
        AliasIndex([("A", "A"), ("B", "B")]),
        "fr",
        scene=_scene(Speaker(segment_id="s1", entity="A", addressed_to="B")),
    )
    assert check.passed


def test_true_violation_is_reported_on_its_segment() -> None:
    check = check_tu_vous(
        _window(1, "A B"),
        {"s1": "Tu es là, monsieur ?"},
        _bible(AddressRule(entity_a="A", entity_b="B", form="vous")),
        AliasIndex([("A", "A"), ("B", "B")]),
        "fr",
        scene=_scene(Speaker(segment_id="s1", entity="A", addressed_to="B")),
    )
    assert not check.passed
    assert check.segment_ids == ["s1"]


def test_scene_attribution_keeps_recall_with_two_couples() -> None:
    check = check_tu_vous(
        _window(1, "A B", "A C", "A C"),
        {"s1": "Vous partez.", "s2": "Tu pars.", "s3": "Vous partez."},
        _bible(
            AddressRule(entity_a="A", entity_b="B", form="vous"),
            AddressRule(entity_a="A", entity_b="C", form="tu"),
        ),
        AliasIndex([("A", "A"), ("B", "B"), ("C", "C")]),
        "fr",
        scene=_scene(
            Speaker(segment_id="s1", entity="A", addressed_to="B"),
            Speaker(segment_id="s2", entity="A", addressed_to="C"),
            Speaker(segment_id="s3", entity="A", addressed_to="C"),
        ),
    )
    assert not check.passed
    assert check.segment_ids == ["s3"]


def test_single_rule_fallback_still_detects_a_violation() -> None:
    check = check_tu_vous(
        _window(1, "A B"),
        {"s1": "Tu es là, monsieur ?"},
        _bible(AddressRule(entity_a="A", entity_b="B", form="vous")),
        AliasIndex([("A", "A"), ("B", "B")]),
        "fr",
    )
    assert not check.passed
    assert check.segment_ids == ["s1"]
