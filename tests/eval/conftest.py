"""Shared fixtures for the QE-1 prototype tests."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

CHECK_PAYLOAD = [
    {
        "name": "names",
        "passed": False,
        "details": (
            "w1.c0001.p00001 : terme X absent ; w1.c0001.p00002 : terme Y absent"
        ),
        "segment_ids": ["w1.c0001.p00001", "w1.c0001.p00002"],
        "severity": "blocking",
    },
    {
        "name": "numbers",
        "passed": False,
        "details": "w1.c0001.p00001 : nombre(s) [10] absent(s)",
        "segment_ids": ["w1.c0001.p00001"],
        "severity": "blocking",
    },
    {
        "name": "ratio",
        "passed": True,
        "details": None,
        "segment_ids": [],
        "severity": "warning",
    },
    {
        "name": "window_check",
        "passed": False,
        "details": None,
        "segment_ids": [],
        "severity": "warning",
    },
]

JUDGE_PAYLOAD = {
    "passes": [
        {
            "batch_index": 0,
            "segment_ids": [
                "w1.c0001.p00001",
                "w1.c0001.p00002",
                "w1.c0001.p00003",
                "w1.c0001.p00004",
                "w1.c0001.p00005",
            ],
            "issue_keys": [["w1.c0001.p00003", "fluency", "Minor"]],
        }
    ],
    "issues": [
        {
            "segment_id": "w1.c0001.p00003",
            "category": "fluency",
            "severity": "Minor",
            "description": "maladroit",
        }
    ],
    "confidence": 0.8,
    "notes": "",
}


def _double_encode(payload: object) -> str:
    return json.dumps(json.dumps(payload, ensure_ascii=False), ensure_ascii=False)


def make_sample_db(path: Path) -> Path:
    connection = sqlite3.connect(path)
    try:
        connection.executescript(
            """
            CREATE TABLE segments (
                id TEXT PRIMARY KEY,
                chapter_id TEXT NOT NULL,
                source_text TEXT NOT NULL,
                type TEXT NOT NULL
            );
            CREATE TABLE translations (
                id INTEGER PRIMARY KEY,
                segment_id TEXT NOT NULL,
                attempt INTEGER NOT NULL,
                texte TEXT NOT NULL,
                context_hash TEXT NOT NULL,
                idempotency_key TEXT NOT NULL,
                model TEXT,
                prompt_version TEXT,
                bible_version INTEGER,
                status TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            CREATE TABLE qa_results (
                id INTEGER PRIMARY KEY,
                translation_id INTEGER NOT NULL,
                kind TEXT NOT NULL,
                checks TEXT,
                score REAL,
                score_version TEXT,
                verdict TEXT,
                judge_model TEXT,
                created_at TEXT NOT NULL,
                threshold_set TEXT
            );
            """
        )
        for index in range(1, 6):
            segment_id = f"w1.c0001.p0000{index}"
            connection.execute(
                "INSERT INTO segments VALUES (?, ?, ?, ?)",
                (
                    segment_id,
                    "w1.c0001",
                    f"source {index}",
                    "dialogue" if index % 2 else "narration",
                ),
            )
        for index in range(1, 5):
            segment_id = f"w1.c0001.p0000{index}"
            connection.execute(
                "INSERT INTO translations VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    index,
                    segment_id,
                    1,
                    f"target {index}",
                    "ctx",
                    f"key-{index}",
                    "model-1",
                    "v1",
                    1,
                    "accepted",
                    "2026-10-28 14:39:07",
                ),
            )
        connection.execute(
            "INSERT INTO translations VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                5,
                "w1.c0001.p00005",
                1,
                "target 5",
                "ctx",
                "key-5",
                "model-2",
                "v1",
                1,
                "accepted",
                "2026-10-28 14:39:07",
            ),
        )
        connection.execute(
            "INSERT INTO qa_results VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                1,
                1,
                "deterministic",
                _double_encode(CHECK_PAYLOAD),
                None,
                None,
                "repair",
                None,
                "2026-10-28 14:39:07",
                "ts-test",
            ),
        )
        connection.execute(
            "INSERT INTO qa_results VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                2,
                1,
                "judge",
                _double_encode(JUDGE_PAYLOAD),
                0.7,
                "mqm1-window",
                "flagged",
                "judge-test",
                "2026-10-28 14:39:07",
                "ts-test",
            ),
        )
        connection.commit()
    finally:
        connection.close()
    return path


@pytest.fixture()
def sample_db(tmp_path: Path) -> Path:
    return make_sample_db(tmp_path / "sample.db")
