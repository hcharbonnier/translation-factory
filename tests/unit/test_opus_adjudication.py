"""Deterministic tests for the Opus blind adjudication script (no network)."""

from __future__ import annotations

import json
from argparse import Namespace
from pathlib import Path

import pytest

from scripts.audit.opus_adjudication import (
    AuditError,
    _quadratic_weighted_kappa,
    _usage_value,
    build_batches,
    build_schema,
    parse_packet,
    score,
    validate_answers,
)

PACKET = """# Packet

## 1. Objet

Texte.

## Fenetre W01

Cases a arbitrer dans cette fenetre : `H001`, `H002`

### Source (fenetre)

````text
[H001|narration] source un
````

### Traduction candidate (fenetre)

````text
[H001] cible un
[H002] cible deux
````

### Textes de case completes

La fenetre ne contenait pas tout le texte de ces cases.

**H002**

Source (complete) :

````text
source deux
````

### Formulaires

#### H001

- Defaut majeur present ? `[ ] oui` `[ ] non`

#### H002

- Defaut majeur present ? `[ ] oui` `[ ] non`
"""


def _answer(case_id: str, decision: str = "accept") -> dict[str, str]:
    if decision == "repair":
        return {
            "id": case_id,
            "major_defect": "yes",
            "severity": "major",
            "category": "accuracy",
            "decision": "repair",
            "comment": "",
        }
    if decision == "flag":
        return {
            "id": case_id,
            "major_defect": "no",
            "severity": "minor",
            "category": "fluency",
            "decision": "flag",
            "comment": "",
        }
    return {
        "id": case_id,
        "major_defect": "no",
        "severity": "none",
        "category": "none",
        "decision": "accept",
        "comment": "",
    }


def test_parse_packet_merges_complete_sources() -> None:
    windows = parse_packet(PACKET)
    assert len(windows) == 1
    window = windows[0]
    assert window.window_id == "W01"
    assert window.case_ids == ("H001", "H002")
    assert window.sources["H001"] == "source un"
    assert window.sources["H002"] == "source deux"
    assert window.targets["H002"] == "cible deux"


def test_parse_packet_rejects_duplicate_case_ids() -> None:
    duplicate = PACKET + """
## Fenetre W02

Cases a arbitrer dans cette fenetre : `H001`

### Source (fenetre)

````text
[H001|narration] source un bis
````

### Traduction candidate (fenetre)

````text
[H001] cible un bis
````
"""
    with pytest.raises(AuditError):
        parse_packet(duplicate)


def test_build_batches_limits_size_and_keeps_order() -> None:
    windows = parse_packet(PACKET)
    windows[0] = type(windows[0])(
        window_id=windows[0].window_id,
        case_ids=("H001", "H002", "H003", "H004", "H005"),
        sources={},
        targets={},
        source_order=(),
        target_order=(),
    )
    batches = build_batches(windows, batch_size=4)
    assert [batch.case_ids for batch in batches] == [
        ("H001", "H002", "H003", "H004"),
        ("H005",),
    ]
    assert [batch.batch_id for batch in batches] == ["W01-01", "W01-02"]


def test_schema_has_exact_case_enum() -> None:
    schema = build_schema(("H001", "H002"))
    items = schema["properties"]["cases"]["items"]
    assert items["properties"]["id"]["enum"] == ["H001", "H002"]
    assert schema["properties"]["cases"]["minItems"] == 2


def test_validate_answers_reorders_and_accepts_consistent() -> None:
    parsed = {"cases": [_answer("H002"), _answer("H001", "flag")]}
    ordered = validate_answers(parsed, ("H001", "H002"))
    assert [item["id"] for item in ordered] == ["H001", "H002"]
    assert ordered[0]["decision"] == "flag"


def test_validate_answers_rejects_inconsistent_major() -> None:
    parsed = {
        "cases": [
            {
                "id": "H001",
                "major_defect": "yes",
                "severity": "minor",
                "category": "fluency",
                "decision": "flag",
                "comment": "",
            }
        ]
    }
    with pytest.raises(AuditError):
        validate_answers(parsed, ("H001",))


def test_validate_answers_rejects_missing_case() -> None:
    with pytest.raises(AuditError):
        validate_answers({"cases": [_answer("H001")]}, ("H001", "H002"))


def test_quadratic_weighted_kappa_perfect() -> None:
    labels = ("none", "minor", "major")
    assert _quadratic_weighted_kappa(["none", "major"], ["none", "major"], labels) == 1.0


def test_quadratic_weighted_kappa_undefined_when_constant() -> None:
    labels = ("none", "minor", "major")
    assert _quadratic_weighted_kappa(["none", "none"], ["none", "none"], labels) is None


def test_usage_value_reads_nested_details() -> None:
    usage = {
        "prompt_tokens": 10,
        "completion_tokens": 20,
        "completion_tokens_details": {"reasoning_tokens": 7},
        "prompt_tokens_details": {"cached_tokens": 3},
    }
    assert _usage_value(usage, "reasoning_tokens") == 7
    assert _usage_value(usage, "cached_tokens") == 3
    assert _usage_value(usage, "prompt_tokens") == 10


def _key_case(case_id: str, *, proxy: str, judge: str, kimi: str) -> dict[str, object]:
    return {
        "segment_id": f"w.c0001.p{case_id[-3:]}",
        "split": "dev",
        "work_id": "w",
        "segment_type": "narration",
        "decision_type": "action",
        "judge_decision": judge,
        "judge_major": "repair" if judge == "repair" else "accepted",
        "judge_issues": [{"category": "accuracy", "severity": "major"}] if judge == "repair" else [],
        "kimi_decision": kimi,
        "kimi_major": "repair" if kimi == "repair" else "accepted",
        "kimi_e6": kimi,
        "kimi_issues": [{"category": "accuracy", "severity": "major"}] if kimi == "repair" else [],
        "proxy_full": proxy,
        "proxy_major": "repair" if proxy == "repair" else "accepted",
    }


def test_score_produces_comparisons_and_disagreements(tmp_path: Path) -> None:
    key = {
        "cases": {
            "H001": _key_case("H001", proxy="repair", judge="accepted", kimi="repair"),
            "H002": _key_case("H002", proxy="accepted", judge="accepted", kimi="accepted"),
            "H003": _key_case("H003", proxy="flagged", judge="flagged", kimi="accepted"),
            "H004": _key_case("H004", proxy="repair", judge="repair", kimi="repair"),
        }
    }
    answers = [
        _answer("H001", "repair"),
        _answer("H002"),
        _answer("H003", "flag"),
        _answer("H004", "repair"),
    ]
    responses = [
        {
            "batch_id": "b",
            "window_id": "W01",
            "case_ids": ["H001", "H002", "H003", "H004"],
            "answers": answers,
        }
    ]
    (tmp_path / "responses.jsonl").write_text(
        "".join(json.dumps(row) + "\n" for row in responses), encoding="utf-8"
    )
    key_path = tmp_path / "key.json"
    key_path.write_text(json.dumps(key), encoding="utf-8")
    result = score(Namespace(out=str(tmp_path), answer_key=str(key_path), seed=20261203))
    assert result["n"] == 4
    assert result["comparisons"]["opus_vs_proxy_major"]["n"] == 4
    assert result["comparisons"]["opus_vs_proxy_major"]["binary"]["tp"] == 2
    assert result["severity"]["opus_vs_judge"]["qwk"] is not None
    assert result["n_disagreement_cases"] >= 1
    assert (tmp_path / "summary.md").exists()
    assert (tmp_path / "disagreements.json").exists()


def test_score_rejects_extra_answers(tmp_path: Path) -> None:
    key = {"cases": {"H001": _key_case("H001", proxy="accepted", judge="accepted", kimi="accepted")}}
    responses = [
        {
            "batch_id": "b",
            "window_id": "W01",
            "case_ids": ["H001", "H999"],
            "answers": [_answer("H001"), _answer("H999")],
        }
    ]
    (tmp_path / "responses.jsonl").write_text(
        "".join(json.dumps(row) + "\n" for row in responses), encoding="utf-8"
    )
    key_path = tmp_path / "key.json"
    key_path.write_text(json.dumps(key), encoding="utf-8")
    with pytest.raises(AuditError):
        score(Namespace(out=str(tmp_path), answer_key=str(key_path), seed=20261203))
