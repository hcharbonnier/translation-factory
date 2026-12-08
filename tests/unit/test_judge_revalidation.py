import importlib.util
import json
import sqlite3
import sys
from pathlib import Path

import pytest

MODULE_PATH = Path(__file__).resolve().parents[2] / "scripts" / "eval" / "judge_revalidation.py"


def load_module():
    spec = importlib.util.spec_from_file_location("judge_revalidation", MODULE_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _double_json(value):
    return json.dumps(json.dumps(value, ensure_ascii=False))


def _deterministic_checks(failing_segment=None):
    checks = [
        {
            "name": "alignment",
            "passed": True,
            "details": None,
            "segment_ids": [],
            "severity": "blocking",
        }
    ]
    if failing_segment:
        checks.append(
            {
                "name": "numbers",
                "passed": False,
                "details": "bounded",
                "segment_ids": [failing_segment],
                "severity": "blocking",
            }
        )
    return checks


def _judge_checks(major_segment=None):
    issues = []
    if major_segment:
        issues.append(
            {
                "segment_id": major_segment,
                "category": "accuracy",
                "severity": "major",
                "description": "bounded",
                "quote": "bounded",
                "needs_confirmation": False,
                "fallback_severity": None,
            }
        )
    return {
        "passes": [
            {
                "index": index,
                "judge_model": "model",
                "idempotency_key": f"key-{index}",
                "confidence": 0.8,
                "issue_count": 1 if major_segment else 0,
                "dropped_issues": 0,
                "batch_index": 0,
                "segment_ids": [],
                "batching_version": 1,
                "batching_key": "batch",
                "issue_keys": [[major_segment, "accuracy", "major"]] if major_segment else [],
            }
            for index in range(3)
        ],
        "issues": issues,
        "confidence": 0.8,
        "notes": "",
    }


def build_db(path: Path) -> None:
    connection = sqlite3.connect(path)
    connection.executescript(
        """
        create table works (
            id text primary key,
            title text,
            source_language text,
            target_language text
        );
        create table chapters (
            id text primary key,
            work_id text,
            "index" integer,
            title text,
            char_count integer,
            segment_count integer,
            status text
        );
        create table segments (
            id text primary key,
            chapter_id text,
            "index" integer,
            source_text text,
            source_hash text,
            char_count integer,
            type text,
            inline_tags text
        );
        create table translations (
            id integer primary key,
            segment_id text,
            attempt integer,
            texte text,
            context_hash text,
            idempotency_key text,
            model text,
            prompt_version text,
            bible_version text,
            status text,
            created_at text
        );
        create table qa_results (
            id integer primary key,
            translation_id integer,
            kind text,
            checks text,
            score real,
            score_version text,
            verdict text,
            judge_model text,
            created_at text,
            threshold_set text
        );
        create table llm_calls (
            id integer primary key,
            run_id text,
            role text,
            model text,
            backend_id text,
            prompt_version text,
            bible_version text,
            input_tokens integer,
            output_tokens integer,
            cached_tokens integer,
            reasoning_tokens integer,
            latency_ms integer,
            cost_usd real,
            idempotency_key text,
            status text,
            payload_ref text,
            created_at text
        );
        """
    )
    connection.execute("insert into works values ('wpilot', 'w', 'zh-s', 'fr')")
    connection.execute("insert into works values ('wwitness', 'w', 'zh-s', 'fr')")
    qa_id = 1
    translation_id = 1
    for work_id, count in (("wpilot", 10), ("wwitness", 2)):
        for chapter_index in range(1, count + 1):
            chapter_id = f"{work_id}.c{chapter_index:04d}"
            connection.execute(
                "insert into chapters values (?, ?, ?, ?, ?, ?, ?)",
                (chapter_id, work_id, chapter_index, "t", 100, 2, "flagged"),
            )
            for segment_index in (1, 2):
                segment_id = f"{work_id}.c{chapter_index:04d}.p{segment_index:04d}"
                connection.execute(
                    "insert into segments values (?, ?, ?, ?, ?, ?, ?, ?)",
                    (segment_id, chapter_id, segment_index, "source", "hash", 5, "narration", None),
                )
                connection.execute(
                    "insert into translations values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        translation_id,
                        segment_id,
                        1,
                        "target",
                        f"ctx-{chapter_index}",
                        "key",
                        "model",
                        "v5",
                        "b1",
                        "flagged",
                        "2026-12-08",
                    ),
                )
                translation_id += 1
            anchor = translation_id - 2
            failing = f"{work_id}.c{chapter_index:04d}.p0001" if chapter_index % 2 == 0 else None
            major = f"{work_id}.c{chapter_index:04d}.p0001" if chapter_index % 3 == 0 else None
            connection.execute(
                "insert into qa_results values (?, ?, 'deterministic', ?, null, null, ?, null, ?, ?)",
                (
                    qa_id,
                    anchor,
                    _double_json(_deterministic_checks(failing)),
                    "repair" if failing else "flagged",
                    "2026-12-08",
                    "ts",
                ),
            )
            qa_id += 1
            connection.execute(
                "insert into qa_results values (?, ?, 'judge', ?, 0.9, 'mqm1-window', ?, 'model', ?, ?)",
                (
                    qa_id,
                    anchor,
                    _double_json(_judge_checks(major)),
                    "repair" if major else "flagged",
                    "2026-12-08",
                    "ts",
                ),
            )
            qa_id += 1
    connection.execute(
        "insert into llm_calls ("
        "id, run_id, role, model, backend_id, prompt_version, bible_version, "
        "input_tokens, output_tokens, cached_tokens, reasoning_tokens, latency_ms, "
        "cost_usd, idempotency_key, status, payload_ref, created_at"
        ") values (1, 'run', 'judge', 'model', 'bk', 'v5', 'b1', "
        "1, 1, 0, 0, 1, 0.01, 'k1', 'ok', null, '2026-12-08')"
    )
    connection.execute(
        "insert into llm_calls ("
        "id, run_id, role, model, backend_id, prompt_version, bible_version, "
        "input_tokens, output_tokens, cached_tokens, reasoning_tokens, latency_ms, "
        "cost_usd, idempotency_key, status, payload_ref, created_at"
        ") values (2, 'run', 'judge', 'model', 'bk', 'v5', 'b1', "
        "1, 1, 0, 0, 1, 0.0, 'k2', 'error', null, '2026-12-08')"
    )
    connection.commit()
    connection.close()


def test_decode_checks_double_encoded():
    module = load_module()
    payload = {"passes": [], "issues": []}
    assert module.decode_checks(_double_json(payload)) == payload
    assert module.decode_checks(payload) == payload


def test_confusion_and_kappa():
    module = load_module()
    result = module.confusion([True, True, False, False], [True, False, True, False])
    assert result["tp"] == 1
    assert result["fp"] == 1
    assert result["fn"] == 1
    assert result["tn"] == 1
    assert result["accuracy"] == 0.5
    assert result["kappa"] == 0.0


def test_spearman_monotonic():
    module = load_module()
    assert module.spearman([1.0, 2.0, 3.0], [10.0, 20.0, 30.0]) == pytest.approx(1.0)
    assert module.spearman([1.0, 2.0, 3.0], [30.0, 20.0, 10.0]) == pytest.approx(-1.0)


def test_select_sample_and_provenance(tmp_path):
    module = load_module()
    db = tmp_path / "fixture.db"
    build_db(db)
    connection = module.connect_read_only(db)
    try:
        sample = module.select_sample(connection)
    finally:
        connection.close()
    assert len(sample) == 11
    assert sum(1 for window in sample if window.work_id == "wpilot") == 9
    assert sum(1 for window in sample if window.work_id == "wwitness") == 2

    report = module.provenance_report(db)
    assert report["sample_segments"] == 22
    assert report["sample_window_pairs"] == 11
    assert report["sample_pair_metrics"]["n"] == 11
    assert report["sample_per_pass"]["passes_total"] == 33
    assert report["sample_per_pass"]["batches_3of3"] == 11
    assert report["llm_calls"]["judge_total_ok"] == 1
    assert report["llm_calls"]["judge_total_error"] == 1


def test_compare_report_identical(tmp_path):
    module = load_module()
    before = tmp_path / "before.db"
    after = tmp_path / "after.db"
    build_db(before)
    build_db(after)
    report = module.compare_report(before, after)
    assert report["before_pair_metrics"]["n"] == 11
    assert report["after_pair_metrics"]["n"] == 11
    assert all(change["changed"] is False for change in report["verdict_changes"])
    assert report["after_stability"]["batches"] == 11
