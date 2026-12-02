"""Tests deterministes des collisions d'alias residuelles (hors LLM)."""

from __future__ import annotations

from factory.evaluation.alias_collisions import (
    ambiguous_forms,
    current_alias_rows,
    find_table_collisions,
    measure_work,
    scan_span_collisions,
)


def test_current_alias_rows_keeps_latest_version() -> None:
    rows = [
        ("e1", "X", 1, "namer", 10),
        ("e1", "X", 2, "namer", 11),
        ("e2", "Y", 1, "namer", 12),
    ]
    assert current_alias_rows(rows) == [("X", "e1"), ("Y", "e2")]


def test_current_alias_rows_human_wins_version_tie() -> None:
    rows = [
        ("e1", "X", 2, "namer", 20),
        ("e1", "X", 2, "human", 19),
    ]
    assert current_alias_rows(rows) == [("X", "e1")]


def test_table_collision_two_entities_same_form() -> None:
    collisions = find_table_collisions(
        "w", [("Han", "e1"), ("Han", "e2"), ("Solo", "e1")]
    )
    assert len(collisions) == 1
    assert collisions[0].form == "Han"
    assert collisions[0].entity_ids == ("e1", "e2")


def test_no_table_collision_same_entity() -> None:
    assert find_table_collisions("w", [("Han", "e1"), ("Han", "e1")]) == []


def test_ambiguous_forms() -> None:
    assert ambiguous_forms([("Han", "e1"), ("Han", "e2"), ("Solo", "e1")]) == {
        "Han": ("e1", "e2")
    }


def test_span_collision_respects_word_boundaries() -> None:
    pairs = [("Han", "e1"), ("Han", "e2")]
    segments = [("s1", 1, "Han met Hannah")]
    collisions, occurrences = scan_span_collisions("w", pairs, segments, "en")
    assert len(collisions) == 1
    assert collisions[0].start == 0
    assert collisions[0].end == 3
    assert collisions[0].entity_ids == ("e1", "e2")
    assert occurrences == {"Han": 1}


def test_no_span_collision_without_ambiguous_form() -> None:
    pairs = [("Han", "e1"), ("Solo", "e2")]
    collisions, occurrences = scan_span_collisions(
        "w", pairs, [("s1", 1, "Han and Solo")], "en"
    )
    assert collisions == []
    assert occurrences == {}


def test_measure_work_counts_and_keeps_no_text() -> None:
    rows = [
        ("e1", "Han", 1, "namer", 1),
        ("e2", "Han", 1, "namer", 2),
        ("e1", "Solo", 1, "namer", 3),
    ]
    segments = [("seg-1", 2, "secret corpus Han here")]
    report = measure_work("w", "en", 2, rows, segments)
    assert report.alias_rows == 2
    assert report.distinct_forms == 2
    assert report.entities == 2
    assert report.segments == 1
    assert report.table_collision_count == 1
    assert report.span_collision_count == 1
    assert "secret corpus" not in repr(report)


def test_measure_work_clean_corpus() -> None:
    rows = [("e1", "Alpha", 1, "namer", 1), ("e2", "Beta", 1, "namer", 2)]
    report = measure_work("w", "en", 2, rows, [("seg-1", 1, "Alpha and Beta")])
    assert not report.has_collisions
    assert report.table_collision_count == 0
    assert report.span_collision_count == 0
