"""Schema check for the versioned per-pair naming evaluation fixture."""

from __future__ import annotations

import json
import re
from collections import Counter
from pathlib import Path

FIXTURE = Path(__file__).resolve().parents[2] / "tests" / "fixtures" / "naming" / "zh-fr.jsonl"

REQUIRED_FIELDS = {
    "work_id",
    "entity_id",
    "source_language",
    "target_language",
    "candidate",
    "canonical_form",
    "entity_type",
    "category",
    "occurrences",
    "context",
    "published_target_form",
    "published_strategie",
    "published_auteur",
    "published_version",
    "verdict",
    "rationale",
    "annotator_model",
    "annotation_version",
}

CATEGORIES = {"person", "place", "faction", "technique", "title", "other"}
VERDICTS = {"correct", "should_translate", "should_keep", "ambiguous"}
ENTITY_TYPES = {"character", "place", "faction", "technique", "title", "item"}
WORKS = {"wpilot", "wwitness"}
EXPECTED_COUNTS = {"wpilot": 80, "wwitness": 28}
MAX_PER_WORK = 80
ENTITY_ID_RE = re.compile(r"(wpilot|wwitness)\.[0-9a-f]{17}")
MODEL = "anthropic/claude-sonnet-5.5"
VERSION = "naming-annot-v1"


def _load() -> list[dict[str, object]]:
    assert FIXTURE.is_file(), f"missing fixture: {FIXTURE}"
    data = FIXTURE.read_bytes()
    assert data.isascii(), "fixture must be ASCII (unicode escapes only)"
    assert b"\r" not in data, "fixture must use LF only"
    assert data.endswith(b"\n"), "fixture must end with LF"
    rows: list[dict[str, object]] = []
    for lineno, line in enumerate(data.decode("ascii").splitlines(), 1):
        assert line.strip(), f"blank line at {lineno}"
        row = json.loads(line)
        assert isinstance(row, dict), f"line {lineno} is not an object"
        assert json.dumps(row, ensure_ascii=True, sort_keys=True) == line, (
            f"line {lineno} is not canonical JSON"
        )
        rows.append(row)
    return rows


def test_naming_fixture_shape() -> None:
    rows = _load()
    assert rows, "empty naming fixture"
    for row in rows:
        assert set(row) == REQUIRED_FIELDS
        assert row["work_id"] in WORKS
        assert row["source_language"] == "zh-s"
        assert row["target_language"] == "fr"
        entity_id = row["entity_id"]
        assert isinstance(entity_id, str)
        assert ENTITY_ID_RE.fullmatch(entity_id)
        assert isinstance(row["candidate"], str) and row["candidate"]
        assert isinstance(row["canonical_form"], str) and row["canonical_form"]
        assert row["entity_type"] in ENTITY_TYPES
        assert row["category"] in CATEGORIES
        assert row["verdict"] in VERDICTS
        if row["verdict"] == "correct":
            published = row["published_target_form"]
            assert isinstance(published, str) and published
            assert isinstance(row["published_version"], int)
        assert isinstance(row["occurrences"], int) and row["occurrences"] >= 1
        assert isinstance(row["context"], str)
        assert row["published_target_form"] is None or isinstance(row["published_target_form"], str)
        assert row["published_strategie"] is None or isinstance(row["published_strategie"], str)
        assert row["published_auteur"] is None or isinstance(row["published_auteur"], str)
        assert row["published_version"] is None or isinstance(row["published_version"], int)
        assert isinstance(row["rationale"], str)
        assert 1 <= len(row["rationale"]) <= 300
        assert "\n" not in row["rationale"]
        assert row["annotator_model"] == MODEL
        assert row["annotation_version"] == VERSION


def test_naming_fixture_counts_and_order() -> None:
    rows = _load()
    counts = Counter(row["work_id"] for row in rows)
    assert dict(counts) == EXPECTED_COUNTS
    assert max(counts.values()) <= MAX_PER_WORK
    keys = [(row["work_id"], row["entity_id"]) for row in rows]
    assert len(keys) == len(set(keys)), "duplicate (work_id, entity_id)"
    ordered = sorted(
        rows,
        key=lambda row: (
            row["work_id"],
            -row["occurrences"],
            row["candidate"],
            row["entity_id"],
        ),
    )
    assert rows == ordered, "fixture order is not deterministic"


def test_naming_fixture_has_no_untranslated_placeholder() -> None:
    rows = _load()
    assert all(row["rationale"] for row in rows)
    assert all(row["verdict"] != "" for row in rows)
