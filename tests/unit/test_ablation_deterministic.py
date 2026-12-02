"""Extraction deterministe d'ablation (sans juge, sans LLM)."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from factory.evaluation.ablation import collect_snapshot, compare_snapshots


def _build_db(path: Path, *, second_status: str = "flagged") -> None:
    conn = sqlite3.connect(path)
    conn.executescript(
        """
        CREATE TABLE works (id TEXT PRIMARY KEY, source_language TEXT, target_language TEXT);
        CREATE TABLE chapters (id TEXT PRIMARY KEY, work_id TEXT, "index" INTEGER);
        CREATE TABLE segments (
            id TEXT PRIMARY KEY,
            chapter_id TEXT,
            "index" INTEGER,
            source_text TEXT,
            source_hash TEXT,
            char_count INTEGER,
            type TEXT
        );
        CREATE TABLE translations (
            id INTEGER PRIMARY KEY,
            segment_id TEXT,
            attempt INTEGER,
            texte TEXT,
            context_hash TEXT,
            idempotency_key TEXT,
            model TEXT,
            prompt_version TEXT,
            status TEXT
        );
        CREATE TABLE qa_results (
            id INTEGER PRIMARY KEY,
            translation_id INTEGER,
            kind TEXT,
            checks TEXT,
            score REAL,
            score_version TEXT,
            threshold_set TEXT,
            verdict TEXT,
            judge_model TEXT
        );
        CREATE TABLE llm_calls (
            id INTEGER PRIMARY KEY,
            run_id TEXT,
            role TEXT,
            model TEXT,
            input_tokens INTEGER,
            output_tokens INTEGER,
            reasoning_tokens INTEGER,
            cached_tokens INTEGER,
            latency_ms INTEGER,
            cost_usd REAL,
            status TEXT
        );
        CREATE TABLE runs (
            id TEXT PRIMARY KEY,
            started_at TEXT,
            finished_at TEXT,
            git_commit TEXT,
            prompts_version TEXT,
            bible_version INTEGER,
            config_version INTEGER,
            status TEXT,
            models TEXT
        );
        """
    )
    conn.execute("INSERT INTO works VALUES ('w1', 'zh-s', 'fr')")
    conn.execute("INSERT INTO chapters VALUES ('c1', 'w1', 1)")
    conn.execute(
        "INSERT INTO segments VALUES ('s1', 'c1', 1, 'src1', 'h1', 100, 'narration')"
    )
    conn.execute(
        "INSERT INTO segments VALUES ('s2', 'c1', 2, 'src2', 'h2', 100, 'dialogue')"
    )
    conn.execute(
        "INSERT INTO translations VALUES "
        "(1, 's1', 1, 'premiere', 'ctx', 'k1', 'm', 'v5', 'flagged')"
    )
    conn.execute(
        "INSERT INTO translations VALUES "
        f"(2, 's1', 2, 'seconde', 'ctx', 'k2', 'm', 'v5', '{second_status}')"
    )
    conn.execute(
        "INSERT INTO translations VALUES "
        "(3, 's2', 1, 'dialogue', 'ctx', 'k3', 'm', 'v5', 'accepted')"
    )
    checks = json.dumps(
        json.dumps(
            [
                {
                    "name": "ratio",
                    "passed": True,
                    "details": None,
                    "segment_ids": [],
                    "severity": "warning",
                },
                {
                    "name": "names",
                    "passed": False,
                    "details": "s2",
                    "segment_ids": ["s2"],
                    "severity": "blocking",
                },
            ]
        )
    )
    conn.execute(
        "INSERT INTO qa_results VALUES "
        f"(10, 2, 'deterministic', '{checks}', NULL, 'sv1', 'ts1', 'repair', NULL)"
    )
    conn.execute(
        "INSERT INTO llm_calls VALUES "
        "(1, 'run1', 'translator', 'm', 10, 20, 0, 0, 100, 0.0, 'ok')"
    )
    conn.execute(
        "INSERT INTO llm_calls VALUES "
        "(2, 'run1', 'judge', 'j', 5, 6, 0, 0, 300, 0.25, 'ok')"
    )
    conn.execute(
        "INSERT INTO llm_calls VALUES "
        "(3, 'run1', 'translator', 'm', 10, 20, 0, 0, 900, 0.0, 'error')"
    )
    conn.execute(
        "INSERT INTO runs VALUES "
        "('run1', '2026-12-02', '2026-12-02', 'abc123', 'v5', 1, 0, 'frozen', "
        "'{\"translator\": {\"model\": \"m\"}}')"
    )
    conn.commit()
    conn.close()


def test_snapshot_uses_latest_translation_and_decodes_checks(tmp_path: Path) -> None:
    db = tmp_path / "pilot.db"
    _build_db(db)

    snapshot = collect_snapshot(db, label="J3", state_sha="deadbeef")

    assert snapshot["schema"] == "ablation-deterministic"
    assert snapshot["db"]["name"] == "pilot.db"
    assert snapshot["totals"]["segments"] == 2
    assert snapshot["translations"]["rows"] == 3
    assert snapshot["translations"]["segments_translated"] == 2
    assert snapshot["translations"]["by_status"] == {"accepted": 1, "flagged": 2}
    assert snapshot["translations"]["attempt_distribution"] == {"1": 1, "2": 1}
    assert snapshot["translations"]["segments_retried"] == 1
    assert snapshot["length_ratio"]["overall"]["n"] == 2
    assert snapshot["length_ratio"]["overall"]["median"] == 0.075

    qa = snapshot["deterministic_qa"]
    assert qa["rows"] == 1
    assert qa["by_verdict"] == {"repair": 1}
    checks = {entry["name"]: entry for entry in qa["checks"]}
    assert checks["ratio"]["passed"] == 1
    assert checks["names"]["failed"] == 1
    assert checks["names"]["severity"] == ["blocking"]

    usage = snapshot["llm_usage"]
    assert usage["non_judge"]["calls"] == 2
    assert usage["non_judge"]["errors"] == 1
    assert usage["judge"]["calls"] == 1
    assert usage["judge"]["cost_usd"] == 0.25
    assert usage["non_judge"]["latency_ms_p95"] == 900


def test_snapshot_is_deterministic(tmp_path: Path) -> None:
    db = tmp_path / "pilot.db"
    _build_db(db)

    first = collect_snapshot(db, label="J3")
    second = collect_snapshot(db, label="J3")

    assert first == second


def test_compare_snapshots_pairs_common_segments(tmp_path: Path) -> None:
    db = tmp_path / "pilot.db"
    _build_db(db)
    before = collect_snapshot(db, label="J3")

    other = tmp_path / "other.db"
    _build_db(other, second_status="accepted")
    after = collect_snapshot(other, label="HEAD")

    comparison = compare_snapshots(before, after)

    assert comparison["common_segments"] == 2
    assert comparison["only_reference"] == 0
    assert comparison["only_candidate"] == 0
    assert comparison["status_transitions"] == {
        "accepted->accepted": 1,
        "flagged->accepted": 1,
    }
    assert comparison["ratio"]["n"] == 2

def test_latest_tie_break_and_missing_usage_is_not_coerced(tmp_path: Path) -> None:
    db = tmp_path / "pilot.db"
    _build_db(db)
    conn = sqlite3.connect(db)
    conn.execute(
        "INSERT INTO translations VALUES "
        "(4, 's2', 1, 'tie', 'ctx', 'k4', 'm', 'v5', 'superseded')"
    )
    conn.execute(
        "INSERT INTO llm_calls VALUES "
        "(4, 'run1', 'translator', 'm', 1, 1, 0, 0, NULL, 0.0, 'ok')"
    )
    conn.execute(
        "INSERT INTO llm_calls VALUES "
        "(5, 'run1', 'translator', 'm', 1, 1, 0, 0, 50, NULL, 'ok')"
    )
    conn.commit()
    conn.close()

    snapshot = collect_snapshot(db, label="J3")

    s2 = next(row for row in snapshot["segments"] if row["segment_id"] == "s2")
    assert s2["target_chars"] == 3
    assert s2["status"] == "superseded"

    usage = snapshot["llm_usage"]["non_judge"]
    assert usage["calls"] == 4
    assert usage["cost_recorded_calls"] == 3
    assert usage["cost_missing_calls"] == 1
    assert usage["latency_recorded_calls"] == 3
    assert usage["latency_ms_max"] == 900
