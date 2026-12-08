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


def _pass(index, *, batch_index=0, issue_count=0, confidence=0.8, major=False, batching_key="b"):
    return {
        "index": index,
        "judge_model": "model",
        "idempotency_key": f"key-{batching_key}-{batch_index}-{index}",
        "confidence": confidence,
        "issue_count": issue_count,
        "dropped_issues": 0,
        "batch_index": batch_index,
        "segment_ids": [],
        "batching_version": 1,
        "batching_key": batching_key,
        "issue_keys": [["seg", "accuracy", "major"]] if major else [],
    }


def _checks(passes, issues=None):
    return {"passes": passes, "issues": issues or [], "confidence": 0.8, "notes": ""}


def _first_sample_anchor(connection, module):
    sample = module.select_sample(connection)
    window = sample[0]
    row = connection.execute(
        "select t.id from translations t join segments s on s.id = t.segment_id "
        "where s.chapter_id = ? and t.status in ('accepted', 'flagged') order by t.id limit 1",
        (module._chapter_id(window),),
    ).fetchone()
    return window, int(row["id"])


def test_wilson_interval():
    module = load_module()
    low, high = module.wilson_interval(5, 51)
    assert low == pytest.approx(0.043, abs=0.002)
    assert high == pytest.approx(0.210, abs=0.002)
    assert module.wilson_interval(0, 0) == (None, None)
    low, high = module.wilson_interval(5, 5)
    assert low == pytest.approx(0.566, abs=0.002)
    assert high == 1.0


def test_empty_pass_and_single_pass(tmp_path):
    module = load_module()
    db = tmp_path / "fixture.db"
    build_db(db)
    connection = sqlite3.connect(db)
    connection.row_factory = sqlite3.Row
    connection.execute(
        "update qa_results set checks = ? where translation_id = 1 and kind = 'judge'",
        (
            _double_json(
                _checks(
                    [
                        _pass(0, confidence=0.0, issue_count=0),
                        _pass(1, issue_count=0),
                        _pass(2, issue_count=0),
                        _pass(0, batch_index=1, issue_count=0),
                    ]
                )
            ),
        ),
    )
    connection.commit()
    rows = [row for row in module.load_qa(connection) if row["translation_id"] == 1]
    connection.close()
    stats = module.per_pass_stats(rows)
    assert stats["passes_total"] == 4
    assert stats["passes_empty"] == 1
    assert stats["batches_total"] == 2
    assert stats["batches_3of3"] == 1
    assert stats["qa_rows_total"] == 1
    assert stats["qa_rows_3of3"] == 0
    stab = module.stability(rows)
    assert stab["batches"] == 1
    assert stab["batches_unanimous_major"] == 1


def test_unanimous_vs_split_major(tmp_path):
    module = load_module()
    db = tmp_path / "fixture.db"
    build_db(db)
    connection = sqlite3.connect(db)
    connection.row_factory = sqlite3.Row
    connection.execute(
        "update qa_results set checks = ? where translation_id = 1 and kind = 'judge'",
        (_double_json(_checks([_pass(0, major=True), _pass(1, major=True), _pass(2, major=True)])),),
    )
    connection.execute(
        "update qa_results set checks = ? where translation_id = 3 and kind = 'judge'",
        (_double_json(_checks([_pass(0, major=True), _pass(1), _pass(2)])),),
    )
    connection.commit()
    rows = [row for row in module.load_qa(connection) if row["translation_id"] in (1, 3)]
    connection.close()
    stab = module.stability(rows)
    assert stab["batches"] == 2
    assert stab["batches_unanimous_major"] == 1
    assert stab["unanimous_major_rate"] == 0.5


def test_no_deterministic_positives():
    module = load_module()
    result = module.confusion([False, False], [True, False])
    assert result["tp"] == 0
    assert result["fp"] == 1
    assert result["fn"] == 0
    assert result["tn"] == 1
    assert result["sensitivity"] is None
    assert result["kappa"] == 0.0
    segments = module.segment_metrics(
        [
            {
                "deterministic_checks": [
                    {"passed": True, "severity": "blocking", "segment_ids": []}
                ],
                "judge_checks": {
                    "issues": [{"segment_id": "s1", "severity": "major"}],
                    "passes": [],
                },
            }
        ],
        ["s1", "s2"],
    )
    assert segments["deterministic_blocking_segments"] == 0
    assert segments["major_issues"]["precision"] == 0.0
    assert segments["major_issues"]["recall"] is None
    assert segments["major_issues"]["f1"] == 0.0


def test_missing_rows_skip_chapter(tmp_path):
    module = load_module()
    db = tmp_path / "fixture.db"
    build_db(db)
    connection = sqlite3.connect(db)
    connection.row_factory = sqlite3.Row
    _, anchor = _first_sample_anchor(connection, module)
    connection.execute(
        "delete from qa_results where translation_id = ? and kind = 'judge'", (anchor,)
    )
    connection.commit()
    connection.close()
    report = module.provenance_report(db)
    assert report["sample_window_pairs"] == 10
    assert report["sample_pair_metrics"]["n"] == 10


def test_superseded_qa_excluded(tmp_path):
    module = load_module()
    db = tmp_path / "fixture.db"
    build_db(db)
    connection = sqlite3.connect(db)
    connection.row_factory = sqlite3.Row
    window, anchor = _first_sample_anchor(connection, module)
    final = connection.execute(
        "select q.verdict, q.score from qa_results q where q.translation_id = ? and q.kind = 'judge'",
        (anchor,),
    ).fetchone()
    segment_id = connection.execute(
        "select segment_id from translations where id = ?", (anchor,)
    ).fetchone()["segment_id"]
    connection.execute(
        "insert into translations (id, segment_id, attempt, texte, context_hash, idempotency_key, "
        "model, prompt_version, bible_version, status, created_at) "
        "values (9000, ?, 1, 'old', 'ctx-old', 'key-old', 'old', 'v5', 'b1', 'superseded', '2026-12-08')",
        (segment_id,),
    )
    connection.execute(
        "insert into qa_results (id, translation_id, kind, checks, score, score_version, verdict, "
        "judge_model, created_at, threshold_set) "
        "values (9001, 9000, 'deterministic', ?, null, null, 'repair', null, '2026-12-08', 'ts')",
        (_double_json(_deterministic_checks(segment_id)),),
    )
    connection.execute(
        "insert into qa_results (id, translation_id, kind, checks, score, score_version, verdict, "
        "judge_model, created_at, threshold_set) "
        "values (9002, 9000, 'judge', ?, 0.123, 'mqm1-window', 'repair', 'old', '2026-12-08', 'ts')",
        (_double_json(_judge_checks(segment_id)),),
    )
    connection.commit()
    pairs = module.chapter_pairs(connection, [window])
    connection.close()
    assert len(pairs) == 1
    assert pairs[0]["judge_verdict"] == str(final["verdict"])
    assert pairs[0]["judge_score"] != 0.123


def test_length_bias_no_duplication():
    module = load_module()
    first = module.Window("w", 1, "h1", ("s1", "s2"), 100, 400)
    second = module.Window("w", 2, "h2", ("s3", "s4"), 100, 500)
    pairs = [
        {
            "window_key": first.key,
            "judge_checks": {
                "issues": [{"segment_id": "s1", "severity": "major"}],
                "passes": [],
            },
        },
        {
            "window_key": second.key,
            "judge_checks": {
                "issues": [{"segment_id": "s3", "severity": "major"}],
                "passes": [],
            },
        },
    ]
    result = module.length_bias(pairs, [first, second])
    assert result["segment_n"] == 4
    assert result["segment_major_rate"] == 0.5
