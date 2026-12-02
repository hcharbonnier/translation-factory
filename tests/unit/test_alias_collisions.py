"""Tests deterministes des collisions d'alias residuelles (hors LLM)."""

from __future__ import annotations

import importlib.util
import sqlite3
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from types import ModuleType

import pytest

from factory.evaluation.alias_collisions import (
    ambiguous_forms,
    current_alias_rows,
    find_table_collisions,
    measure_work,
    scan_span_collisions,
)

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "measure_alias_collisions.py"


def _measurement_script() -> ModuleType:
    spec = importlib.util.spec_from_file_location("measure_alias_collisions", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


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


def test_current_alias_rows_skips_empty_form() -> None:
    rows = [("e1", "", 1, "namer", 1), ("e1", "X", 1, "namer", 2)]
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


def test_no_table_collision_empty() -> None:
    assert find_table_collisions("w", []) == []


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


def test_span_collision_at_end_of_text() -> None:
    pairs = [("Han", "e1"), ("Han", "e2")]
    collisions, occurrences = scan_span_collisions("w", pairs, [("s1", 1, "say Han")], "en")
    assert len(collisions) == 1
    assert collisions[0].end == 7
    assert occurrences == {"Han": 1}


def test_span_collision_without_word_boundaries_for_cjk_source() -> None:
    pairs = [("Han", "e1"), ("Han", "e2")]
    collisions, occurrences = scan_span_collisions("w", pairs, [("s1", 1, "Hannah")], "zh-s")
    assert len(collisions) == 1
    assert occurrences == {"Han": 1}


def test_overlapping_unambiguous_alias_adds_no_second_collision() -> None:
    pairs = [("Han", "e1"), ("Han", "e2"), ("an", "e3")]
    collisions, occurrences = scan_span_collisions(
        "w", pairs, [("s1", 1, "Han Solo")], "zh-s"
    )
    assert [(c.start, c.end, c.form) for c in collisions] == [(0, 3, "Han")]
    assert occurrences == {"Han": 1}


def test_no_span_collision_without_ambiguous_form() -> None:
    pairs = [("Han", "e1"), ("Solo", "e2")]
    collisions, occurrences = scan_span_collisions(
        "w", pairs, [("s1", 1, "Han and Solo")], "en"
    )
    assert collisions == []
    assert occurrences == {}


def test_no_span_collision_empty_corpus() -> None:
    pairs = [("Han", "e1"), ("Han", "e2")]
    collisions, occurrences = scan_span_collisions("w", pairs, [], "en")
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
    assert report.alias_rows == 3
    assert report.distinct_forms == 2
    assert report.entities == 2
    assert report.segments == 1
    assert report.table_collision_count == 1
    assert report.span_collision_count == 1
    assert report.canonical_forms_not_in_aliases == 0
    assert "secret corpus" not in repr(report)


def test_measure_work_zero_aliases_empty_corpus() -> None:
    report = measure_work("w", "en", 0, [], [], canonical_forms_not_in_aliases=0)
    assert report.alias_rows == 0
    assert report.distinct_forms == 0
    assert report.segments == 0
    assert not report.has_collisions


def test_measure_work_clean_corpus() -> None:
    rows = [("e1", "Alpha", 1, "namer", 1), ("e2", "Beta", 1, "namer", 2)]
    report = measure_work("w", "en", 2, rows, [("seg-1", 1, "Alpha and Beta")])
    assert not report.has_collisions
    assert report.table_collision_count == 0
    assert report.span_collision_count == 0


def _write_pilot_source(path: Path) -> None:
    """Ecrit un mini corpus source avec le schema ORM courant."""

    from sqlalchemy import create_engine

    from factory.db.orm import Alias, Base, Chapter, Entity, Segment, Work

    engine = create_engine(f"sqlite:///{path}", future=True)
    try:
        Base.metadata.create_all(engine)
        with engine.begin() as conn:
            conn.execute(
                Work.__table__.insert(),
                [
                    {
                        "id": "w",
                        "title": "pilot",
                        "source_language": "en",
                        "target_language": "fr",
                        "ingested_at": datetime(2026, 1, 1, tzinfo=UTC),
                    }
                ],
            )
            conn.execute(
                Entity.__table__.insert(),
                [
                    {
                        "id": "e1",
                        "work_id": "w",
                        "type": "character",
                        "canonical_form": "Han",
                    },
                    {
                        "id": "e2",
                        "work_id": "w",
                        "type": "character",
                        "canonical_form": "Solo",
                    },
                ],
            )
            conn.execute(
                Chapter.__table__.insert(),
                [{"id": "c1", "work_id": "w", "index": 1}],
            )
            conn.execute(
                Segment.__table__.insert(),
                [
                    {
                        "id": "s1",
                        "chapter_id": "c1",
                        "index": 1,
                        "source_text": "Han meets Solo",
                        "source_hash": "h1",
                        "char_count": 14,
                    }
                ],
            )
            conn.execute(
                Alias.__table__.insert(),
                [
                    {"entity_id": "e1", "alias_form": "Han", "version": 1, "auteur": "namer"},
                    {"entity_id": "e2", "alias_form": "Han", "version": 1, "auteur": "namer"},
                    {"entity_id": "e2", "alias_form": "Solo", "version": 1, "auteur": "namer"},
                ],
            )
    finally:
        engine.dispose()


def test_copy_pilot_rows_preserves_measurement(tmp_path: Path) -> None:
    module = _measurement_script()
    source = tmp_path / "source.db"
    target = tmp_path / "target.db"
    _write_pilot_source(source)

    counts = module.copy_sqlite_to_database(source, f"sqlite:///{target}")
    assert counts["works"] == 1
    assert counts["entities"] == 2
    assert counts["aliases"] == 3
    assert counts["segments"] == 1

    conn = sqlite3.connect(target)
    try:
        reports = module.measure(conn, ["w"])
    finally:
        conn.close()
    report = reports["w"]
    assert report.entities == 2
    assert report.alias_rows == 3
    assert report.table_collision_count == 1
    assert report.span_collision_count == 1
    assert report.table_collisions[0].form == "Han"


def test_engine_query_path_matches_sqlite_measurement(tmp_path: Path) -> None:
    from sqlalchemy import create_engine

    module = _measurement_script()
    source = tmp_path / "source.db"
    target = tmp_path / "target.db"
    _write_pilot_source(source)
    module.copy_sqlite_to_database(source, f"sqlite:///{target}")

    engine = create_engine(f"sqlite:///{target}", future=True)
    try:
        with engine.connect() as conn:
            reports = module._measure_engine(conn, ["w"])
    finally:
        engine.dispose()
    report = reports["w"]
    assert report.alias_rows == 3
    assert report.segments == 1
    assert report.table_collision_count == 1
    assert report.span_collision_count == 1


def test_postgres_url_normalisation_never_leaks_password() -> None:
    module = _measurement_script()
    for raw in (
        "postgres://u:secret@127.0.0.1:55433/factory",
        "postgresql://u:secret@127.0.0.1:55433/factory",
        "postgresql+psycopg2://u:secret@127.0.0.1:55433/factory",
    ):
        assert module._is_postgres(raw)
        assert module._postgres_url(raw).startswith("postgresql+psycopg://")
    assert not module._is_postgres("sqlite:///pilot.db")
    assert "secret" not in module._redacted_database(
        "postgresql+psycopg://u:secret@127.0.0.1:55433/factory"
    )


def test_copy_pilot_rows_is_idempotent(tmp_path: Path) -> None:
    module = _measurement_script()
    source = tmp_path / "source.db"
    target = tmp_path / "target.db"
    _write_pilot_source(source)

    first = module.copy_sqlite_to_database(source, f"sqlite:///{target}")
    second = module.copy_sqlite_to_database(source, f"sqlite:///{target}")
    assert first == second
    assert second["aliases"] == 3
    assert second["entities"] == 2

    conn = sqlite3.connect(target)
    try:
        reports = module.measure(conn, ["w"])
    finally:
        conn.close()
    assert reports["w"].table_collision_count == 1


def test_copy_pilot_rows_missing_source_exits(tmp_path: Path) -> None:
    module = _measurement_script()
    with pytest.raises(SystemExit):
        module.copy_sqlite_to_database(
            tmp_path / "absent.db", f"sqlite:///{tmp_path / 'target.db'}"
        )


def test_engine_query_path_empty_and_missing_work(tmp_path: Path) -> None:
    from sqlalchemy import create_engine

    module = _measurement_script()
    source = tmp_path / "source.db"
    target = tmp_path / "target.db"
    _write_pilot_source(source)
    module.copy_sqlite_to_database(source, f"sqlite:///{target}")

    engine = create_engine(f"sqlite:///{target}", future=True)
    try:
        with engine.connect() as conn:
            assert module._measure_engine(conn, []) == {}
            with pytest.raises(SystemExit):
                module._measure_engine(conn, ["absent"])
    finally:
        engine.dispose()


def test_reports_fingerprint_is_deterministic_and_covers_occurrences(
    tmp_path: Path,
) -> None:
    from sqlalchemy import create_engine

    module = _measurement_script()
    source = tmp_path / "source.db"
    target = tmp_path / "target.db"
    _write_pilot_source(source)
    module.copy_sqlite_to_database(source, f"sqlite:///{target}")

    engine = create_engine(f"sqlite:///{target}", future=True)
    try:
        with engine.connect() as conn:
            reports = module._measure_engine(conn, ["w"])
    finally:
        engine.dispose()
    fingerprint = module._reports_fingerprint(reports)
    assert fingerprint == module._reports_fingerprint(reports)
    changed = {"w": replace(reports["w"], ambiguous_occurrences={"Han": 99})}
    assert module._reports_fingerprint(changed) != fingerprint
