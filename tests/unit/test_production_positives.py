"""Unit tests for the production judge positives audit script."""

from __future__ import annotations

import sqlite3

import pytest

from scripts.audit import production_positives as audit


def _translation(
    *,
    translation_id: int,
    status: str,
    texte: str = "target",
    source_text: str = "source text long enough",
    chapter_index: int = 1,
    segment_index: int = 1,
) -> audit.TranslationText:
    return audit.TranslationText(
        translation_id=translation_id,
        attempt=1,
        status=status,
        model="model",
        texte=texte,
        source_text=source_text,
        chapter_index=chapter_index,
        segment_index=segment_index,
    )


def test_parse_payload_tolerates_legacy_forms() -> None:
    assert audit.parse_payload(None) == {}
    assert audit.parse_payload('{"issues": []}') == {"issues": []}
    assert audit.parse_payload({"issues": []}) == {"issues": []}
    assert audit.parse_payload("not json") == {}
    assert audit.parse_payload([1, 2]) == {}


def test_severity_helpers_and_stratum() -> None:
    issues = [
        {"category": "fluency", "severity": "minor"},
        {"category": "accuracy", "severity": "major"},
    ]
    assert audit._max_severity(issues) == "major"
    assert audit._primary_category(issues) == "accuracy"
    assert audit._stratum(issues) == "severe"
    assert audit._stratum([{"category": "fluency", "severity": "minor"}]) == "minor"
    assert audit._stratum([{"category": "fluency", "severity": "cosmetic"}]) == "exclude"
    assert audit._stratum([]) == "exclude"


def test_choose_translation_prefers_judged_anchor() -> None:
    current = _translation(translation_id=3, status="flagged")
    judged = _translation(translation_id=827, status="superseded")
    chosen = audit._choose_translation([current, judged], preferred_ids=[827])
    assert chosen is not None
    assert chosen.translation_id == 827


def test_choose_translation_falls_back_to_current() -> None:
    old = _translation(translation_id=1, status="superseded")
    current = _translation(translation_id=2, status="accepted")
    chosen = audit._choose_translation([old, current], preferred_ids=[])
    assert chosen is not None
    assert chosen.translation_id == 2


def test_choose_translation_returns_none_without_text() -> None:
    empty = _translation(translation_id=1, status="accepted", texte="   ")
    assert audit._choose_translation([empty], preferred_ids=[]) is None


def test_select_controls_uses_database_segment_id() -> None:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript(
        """
        create table chapters(id integer primary key, "index" integer);
        create table segments(
            id text primary key,
            chapter_id integer,
            "index" integer,
            source_text text
        );
        create table translations(
            id integer primary key,
            segment_id text,
            attempt integer,
            status text,
            model text,
            texte text
        );
        insert into chapters(id, "index") values (1, 1);
        insert into segments(id, chapter_id, "index", source_text) values
            ('custom-seg-1', 1, 1, 'source text long enough'),
            ('custom-seg-2', 1, 2, 'another source text long enough');
        insert into translations(id, segment_id, attempt, status, model, texte) values
            (1, 'custom-seg-1', 1, 'accepted', 'model', 'target one'),
            (2, 'custom-seg-2', 1, 'accepted', 'model', 'target two');
        """
    )
    controls, skipped = audit._select_controls(
        conn,
        judge_rows=[{"chapter_index": 1}],
        issue_segments=set(),
        evaluated_segments=set(),
    )
    assert skipped == 0
    assert len(controls) == 1
    segment_id, translation = controls[0]
    assert segment_id in {"custom-seg-1", "custom-seg-2"}
    assert translation.translation_id in {1, 2}
    assert not segment_id.startswith("w001.")
    second, _ = audit._select_controls(
        conn,
        judge_rows=[{"chapter_index": 1}],
        issue_segments=set(),
        evaluated_segments=set(),
    )
    assert second[0][0] == segment_id


def test_opaque_ids_are_deterministic() -> None:
    def make(segment_id: str, stratum: str) -> audit.Case:
        return audit.Case(
            opaque_id="",
            segment_id=segment_id,
            chapter_index=1,
            segment_index=1,
            stratum=stratum,
            judge_severity="major" if stratum == "severe" else "none",
            judge_categories=(),
            judge_primary_category="none",
            judge_qa_ids=(),
            translation_id=1,
            translation_status="flagged",
            translation_model="model",
            source_text="source",
            target_text="target",
            context=(),
        )

    cases = [make("s1", "severe"), make("s2", "minor"), make("s3", "control")]
    first = audit._assign_opaque_ids(cases)
    second = audit._assign_opaque_ids(cases)
    assert [case.opaque_id for case in first] == [case.opaque_id for case in second]
    assert [case.opaque_id for case in first] == ["C001", "C002", "C003"]
    assert {case.stratum for case in first} == {"severe", "minor", "control"}


def test_build_messages_contains_only_opaque_ids() -> None:
    cases = [
        {
            "id": "C001",
            "context": [{"source": "ctx source", "target": "ctx target"}],
            "source": "case source",
            "target": "case target",
        }
    ]
    messages = audit.build_messages(cases)
    assert messages[0]["role"] == "system"
    assert messages[1]["role"] == "user"
    user = messages[1]["content"]
    assert "C001" in user
    assert "case source" in user
    assert "case target" in user
    assert "judge" not in user.lower()
    assert "severe" not in user.lower()
    assert "control" not in user.lower()


def test_validate_answers_accepts_consistent_response() -> None:
    parsed = {
        "cases": [
            {
                "id": "C001",
                "major_defect": "yes",
                "severity": "major",
                "category": "accuracy",
                "decision": "repair",
                "comment": "defect",
            }
        ]
    }
    answers = audit.validate_answers(parsed, ["C001"])
    assert answers[0]["id"] == "C001"
    assert answers[0]["severity"] == "major"


def test_validate_answers_records_inconsistency() -> None:
    parsed = {
        "cases": [
            {
                "id": "C001",
                "major_defect": "yes",
                "severity": "minor",
                "category": "accuracy",
                "decision": "flag",
                "comment": "defect",
            }
        ]
    }
    answers = audit.validate_answers(parsed, ["C001"])
    assert answers[0]["consistent"] is False


def test_validate_answers_rejects_missing_case() -> None:
    with pytest.raises(audit.AuditError):
        audit.validate_answers({"cases": []}, ["C001"])


def _record(
    opaque_id: str,
    stratum: str,
    judge_severity: str,
    opus_severity: str,
    opus_decision: str,
    *,
    judge_category: str = "accuracy",
    opus_category: str = "accuracy",
) -> dict[str, object]:
    judge_major = judge_severity in ("critical", "major")
    opus_major = opus_severity in ("critical", "major")
    return {
        "opaque_id": opaque_id,
        "stratum": stratum,
        "judge_severity": judge_severity,
        "judge_primary_category": judge_category,
        "judge_major": judge_major,
        "judge_class": "repair" if judge_major else ("flagged" if judge_severity == "minor" else "accepted"),
        "opus_severity": opus_severity,
        "opus_category": opus_category,
        "opus_decision": opus_decision,
        "opus_class": "repair"
        if opus_decision == "repair"
        else ("flagged" if opus_decision == "flag" else "accepted"),
        "opus_major": opus_major,
        "opus_comment": "comment",
    }


def test_score_records_computes_primary_and_control_metrics() -> None:
    records: list[dict[str, object]] = []
    for index in range(7):
        confirmed = index < 5
        records.append(
            _record(
                f"S{index}",
                "severe",
                "major",
                "major" if confirmed else "minor",
                "repair" if confirmed else "flag",
            )
        )
    for index in range(9):
        severity = "major" if index < 3 else ("minor" if index < 7 else "none")
        decision = "repair" if index < 3 else ("flag" if index < 7 else "accept")
        records.append(_record(f"M{index}", "minor", "minor", severity, decision))
    for index in range(16):
        if index == 0:
            severity, decision = "major", "repair"
        elif index < 4:
            severity, decision = "minor", "flag"
        else:
            severity, decision = "none", "accept"
        records.append(_record(f"C{index}", "control", "none", severity, decision))

    result = audit._score_records(records)
    primary = result["primary_severe_ppv"]
    control = result["control_false_negative"]
    broad = result["broad_flagged_ppv"]
    minor = result["minor_calibration"]
    assert primary["n"] == 7
    assert primary["opus_major"] == 5
    assert primary["ppv"] == pytest.approx(5 / 7)
    assert control["n"] == 16
    assert control["opus_repair"] == 1
    assert control["false_negative_rate"] == pytest.approx(1 / 16)
    assert broad["n"] == 16
    assert broad["opus_major"] == 8
    assert broad["ppv"] == pytest.approx(8 / 16)
    assert minor["opus_repair"] == 3
    assert minor["opus_accept"] == 2
    assert len(result["false_positive_inventory"]) == 2
    assert len(result["control_false_negative_inventory"]) == 1
    assert len(result["control_flag_inventory"]) == 3


def test_wilson_ci_bounds() -> None:
    assert audit._wilson_ci(0, 0) == {"low": None, "high": None}
    low = audit._wilson_ci(0, 16)
    high = audit._wilson_ci(16, 16)
    middle = audit._wilson_ci(5, 7)
    assert low["low"] == 0.0
    assert high["high"] == 1.0
    assert 0.0 < middle["low"] < middle["high"] < 1.0
