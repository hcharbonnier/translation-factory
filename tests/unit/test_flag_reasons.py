"""Tests purs des raisons de flag (relecture)."""

from __future__ import annotations

import json
from typing import Any

from factory.qa import routing
from factory.web.flag_reasons import (
    MAX_FLAG_REASONS,
    build_flag_reasons,
    derive_flag_severity,
)
from factory.web.schemas import QaOut


def _qa(kind: str, checks: Any = None, verdict: str | None = None) -> QaOut:
    return QaOut(kind=kind, checks=checks, verdict=verdict)


def _codes(reasons: list[Any]) -> list[str]:
    return [reason.code for reason in reasons]


def _det_failed(name: str, severity: str = "blocking", details: str = "raw story text") -> dict[str, Any]:
    return {"name": name, "passed": False, "severity": severity, "details": details}


def _issue(severity: str, category: str = "accuracy", segment_id: str = "w1.c0001.p00001") -> dict[str, Any]:
    return {
        "segment_id": segment_id,
        "category": category,
        "severity": severity,
        "description": "raw story text",
        "quote": "raw quote",
    }


def _evidence(
    segment_id: str,
    kind: str,
    expected: str | None = None,
    found: str | None = None,
) -> dict[str, Any]:
    item: dict[str, Any] = {"segment_id": segment_id, "kind": kind}
    if expected is not None:
        item["expected"] = expected
    if found is not None:
        item["found"] = found
    return item


def _det_evidence(
    items: list[dict[str, Any]],
    name: str = "names",
    severity: str = "warning",
) -> dict[str, Any]:
    return {
        "name": name,
        "passed": False,
        "severity": severity,
        "evidence": items,
    }


def test_accepted_and_draft_have_no_reasons() -> None:
    qa = [_qa("judge", {"issues": [_issue("critical")], "confidence": 0.1}, verdict="repair")]
    assert build_flag_reasons("accepted", qa) == []
    assert build_flag_reasons("draft", qa) == []
    assert build_flag_reasons(None, qa) == []


def test_deterministic_blocking_failure() -> None:
    reasons = build_flag_reasons("flagged", [_qa("deterministic", [_det_failed("numbers")])])
    assert _codes(reasons) == ["status_flagged", "deterministic_check_failed"]
    assert reasons[0].detail == "quality checks"
    assert reasons[0].severity == "blocking"
    assert reasons[1].severity == "blocking"
    assert reasons[1].detail == "numbers"
    assert all("raw story" not in (reason.detail or "") for reason in reasons)


def test_target_language_id_flag_severity_is_read_from_payload() -> None:
    """UI contract: the persisted check severity drives the review flag level.
    Active target_language_id failures are blocking; a warning row stays warning."""
    blocking = _qa(
        "deterministic", [_det_failed("target_language_id", "blocking")]
    )
    assert derive_flag_severity("flagged", [blocking]) == "blocking"
    warning = _qa("deterministic", [_det_failed("target_language_id", "warning")])
    assert derive_flag_severity("flagged", [warning]) == "warning"


def test_flag_severity_distinguishes_warning_from_blocking() -> None:
    """`blocking` seulement pour un contrôle déterministe bloquant en échec.

    Le juge est consultatif : ses issues `critical`/`major` restent `warning`.
    """
    judge_major = _qa(
        "judge", {"issues": [_issue("major")], "confidence": 0.9}, verdict="flagged"
    )
    assert derive_flag_severity("accepted", [judge_major]) is None
    assert derive_flag_severity("flagged", [judge_major]) == "warning"

    judge_critical = _qa(
        "judge", {"issues": [_issue("critical")], "confidence": 0.9}, verdict="flagged"
    )
    assert derive_flag_severity("flagged", [judge_critical]) == "warning", "juge consultatif"

    warning_check = _qa("deterministic", [_det_failed("ratio", "warning")])
    assert derive_flag_severity("flagged", [warning_check, judge_major]) == "warning"

    blocking_check = _qa("deterministic", [_det_failed("names", "blocking")])
    assert derive_flag_severity("flagged", [blocking_check, judge_major]) == "blocking"


def test_explicit_non_defect_issues_are_ignored() -> None:
    """`is_defect=false` n'est jamais une raison, même dans une charge historique."""
    no_defect = {**_issue("major"), "is_defect": False}
    reasons = build_flag_reasons(
        "flagged",
        [_qa("judge", {"issues": [no_defect, _issue("minor")], "confidence": 0.9})],
    )
    assert _codes(reasons) == ["status_flagged"]
    assert reasons[0].severity == "warning"


def test_empty_judge_pass_reads_as_unavailable() -> None:
    """Confiance 0.0 + aucune issue = échec de passe, jamais un verdict propre."""
    reasons = build_flag_reasons(
        "flagged",
        [_qa("judge", {"issues": [], "confidence": 0.0}, verdict="flagged")],
    )
    assert _codes(reasons) == ["status_flagged", "judge_unavailable"]
    assert reasons[1].detail == "empty"


def test_judge_critical_and_major_issues() -> None:
    reasons = build_flag_reasons(
        "flagged",
        [
            _qa(
                "judge",
                {
                    "issues": [
                        _issue("major", "terminology", "w1.c0001.p00002"),
                        _issue("critical", "accuracy", "w1.c0001.p00001"),
                    ],
                    "confidence": 0.9,
                },
            )
        ],
    )
    assert _codes(reasons) == ["status_flagged", "judge_issue", "judge_issue"]
    assert [reason.severity for reason in reasons[1:]] == ["critical", "major"]
    assert [reason.segment_id for reason in reasons[1:]] == [
        "w1.c0001.p00001",
        "w1.c0001.p00002",
    ]
    assert [reason.detail for reason in reasons[1:]] == ["accuracy", "terminology"]
    assert all("raw story" not in (reason.detail or "") for reason in reasons)


def test_low_confidence() -> None:
    reasons = build_flag_reasons(
        "flagged", [_qa("judge", {"issues": [], "confidence": 0.3}, verdict="flagged")]
    )
    assert _codes(reasons) == ["status_flagged", "judge_low_confidence"]
    assert reasons[1].confidence == 0.3
    assert "0.30" in (reasons[1].detail or "")


def test_too_many_minor_issues() -> None:
    issues = [_issue("minor", "fluency") for _ in range(routing.MINOR_ISSUE_THRESHOLD + 1)]
    reasons = build_flag_reasons(
        "flagged", [_qa("judge", {"issues": issues, "confidence": 0.9})]
    )
    assert _codes(reasons) == ["status_flagged", "judge_minor_issues"]
    assert reasons[1].count == routing.MINOR_ISSUE_THRESHOLD + 1

    at_limit = [_issue("minor", "fluency") for _ in range(routing.MINOR_ISSUE_THRESHOLD)]
    only_status = build_flag_reasons(
        "flagged", [_qa("judge", {"issues": at_limit, "confidence": 0.9})]
    )
    assert _codes(only_status) == ["status_flagged"]


def test_verdict_only_when_no_more_specific_reason() -> None:
    repair = build_flag_reasons(
        "flagged", [_qa("judge", {"issues": [], "confidence": 0.9}, verdict="repair")]
    )
    assert _codes(repair) == ["status_flagged", "judge_verdict"]
    assert repair[1].detail == "repair"
    assert repair[1].severity == "major"

    flagged = build_flag_reasons(
        "flagged", [_qa("judge", {"issues": [], "confidence": 0.9}, verdict="flagged")]
    )
    assert _codes(flagged) == ["status_flagged", "judge_verdict"]
    assert flagged[1].severity == "warning"

    specific = build_flag_reasons(
        "flagged",
        [
            _qa(
                "judge",
                {"issues": [_issue("major")], "confidence": 0.9},
                verdict="repair",
            )
        ],
    )
    assert "judge_verdict" not in _codes(specific)


def test_status_unknown_reason_when_no_qa() -> None:
    reasons = build_flag_reasons("flagged", [])
    assert _codes(reasons) == ["status_flagged"]
    assert reasons[0].detail == "reason not recorded"


def test_judge_unavailable_is_distinct_from_clean() -> None:
    """Un juge indisponible signale `judge_unavailable`, jamais un verdict propre."""
    unavailable = build_flag_reasons(
        "flagged",
        [_qa("judge", {"issues": [], "confidence": None, "unavailable": "truncated"}, verdict="flagged")],
    )
    assert _codes(unavailable) == ["status_flagged", "judge_unavailable"]
    assert unavailable[1].source == "judge"
    assert unavailable[1].severity == "warning"
    assert unavailable[1].detail == "truncated"

    clean = build_flag_reasons(
        "flagged", [_qa("judge", {"issues": [], "confidence": 0.9}, verdict="accepted")]
    )
    assert "judge_unavailable" not in _codes(clean)


def test_malformed_checks_are_tolerated() -> None:
    reasons = build_flag_reasons(
        "flagged",
        [
            _qa("deterministic", "not json"),
            _qa("judge", ["unexpected", "shape"]),
            _qa("judge", {"issues": "oops", "confidence": "high"}),
            _qa("judge", None),
        ],
    )
    assert _codes(reasons) == ["status_flagged"]


def test_historical_string_payloads_are_decoded() -> None:
    judge = json.dumps(
        {
            "issues": [_issue("critical", "accuracy")],
            "confidence": 0.9,
            "notes": None,
        }
    )
    deterministic = json.dumps([_det_failed("names", "warning")])
    reasons = build_flag_reasons(
        "flagged",
        [_qa("deterministic", deterministic), _qa("judge", judge, verdict="flagged")],
    )
    assert _codes(reasons) == [
        "status_flagged",
        "deterministic_check_failed",
        "judge_issue",
    ]
    assert reasons[1].severity == "warning"
    assert reasons[2].severity == "critical"


def test_dedupe_order_and_cap() -> None:
    checks = [_det_failed(f"check-{index:02d}") for index in range(25)]
    checks.append(_det_failed("check-00"))
    reasons = build_flag_reasons("flagged", [_qa("deterministic", checks)])
    assert len(reasons) == MAX_FLAG_REASONS
    assert reasons[0].code == "status_flagged"
    assert [reason.detail for reason in reasons[1:]] == [
        f"check-{index:02d}" for index in range(MAX_FLAG_REASONS - 1)
    ]

    duplicated = build_flag_reasons(
        "flagged",
        [
            _qa(
                "judge",
                {
                    "issues": [
                        _issue("major", "accuracy", "w1.c0001.p00001"),
                        _issue("major", "accuracy", "w1.c0001.p00001"),
                    ],
                    "confidence": 0.9,
                },
            )
        ],
    )
    assert _codes(duplicated) == ["status_flagged", "judge_issue"]


def test_evidence_is_localized_per_segment() -> None:
    """Une ligne n'expose que les preuves de son segment, jamais la raison generique."""
    check = _det_evidence(
        [
            _evidence("s1", "missing", "Lin Daiyu"),
            _evidence("s2", "missing", "Bao Yu"),
            _evidence("s2", "stray", "Bao Yu", "Daiyu"),
        ]
    )
    qa = [_qa("deterministic", [check])]

    s1 = build_flag_reasons("flagged", qa, segment_id="s1")
    assert _codes(s1) == ["status_flagged", "bible_name_missing"]
    assert s1[1].segment_id == "s1"
    assert s1[1].expected == "Lin Daiyu"
    assert s1[1].quote is None
    assert "deterministic_check_failed" not in _codes(s1)

    s2 = build_flag_reasons("flagged", qa, segment_id="s2")
    assert _codes(s2) == ["status_flagged", "bible_name_missing", "bible_name_stray"]
    assert [reason.segment_id for reason in s2[1:]] == ["s2", "s2"]
    assert [reason.expected for reason in s2[1:]] == ["Bao Yu", "Bao Yu"]
    stray = next(reason for reason in s2 if reason.code == "bible_name_stray")
    assert stray.quote == "Daiyu"
    assert "deterministic_check_failed" not in _codes(s2)


def test_historical_check_without_evidence_keeps_generic_reason() -> None:
    """Charge historique sans preuve : localisation inconnue, raison generique."""
    qa = [_qa("deterministic", [_det_failed("names", "warning")])]
    reasons = build_flag_reasons("flagged", qa, segment_id="s1")
    assert _codes(reasons) == ["status_flagged", "deterministic_check_failed"]
    assert reasons[1].detail == "names"
    assert reasons[1].segment_id is None


def test_evidence_for_another_segment_suppresses_generic_reason() -> None:
    """Une preuve existe pour le controle mais pas pour ce segment : aucune raison generique."""
    check = _det_evidence([_evidence("s2", "missing", "Bao Yu")])
    reasons = build_flag_reasons(
        "flagged", [_qa("deterministic", [check])], segment_id="s1"
    )
    assert _codes(reasons) == ["status_flagged"]
    assert reasons[0].severity == "warning"


def test_judge_quote_empty_or_absent_is_not_carried() -> None:
    """Une citation vide, blanche ou non textuelle n'est jamais reprise."""
    values: list[Any] = [None, "", "  \n\x00\t ", 42]
    issues = [
        {**_issue("major", segment_id=f"s{index}"), "quote": value}
        for index, value in enumerate(values)
    ]
    reasons = build_flag_reasons(
        "flagged",
        [_qa("judge", {"issues": issues, "confidence": 0.9})],
    )
    judge_reasons = [reason for reason in reasons if reason.code == "judge_issue"]
    assert len(judge_reasons) == len(issues)
    assert all(reason.quote is None for reason in judge_reasons)


def test_judge_issue_without_quote_field_is_not_carried() -> None:
    issue = _issue("major")
    issue.pop("quote")
    reasons = build_flag_reasons(
        "flagged", [_qa("judge", {"issues": [issue], "confidence": 0.9})]
    )
    judge = next(reason for reason in reasons if reason.code == "judge_issue")
    assert judge.quote is None


def test_judge_issue_carries_short_quote() -> None:
    quote = "  \u00c9lise  \u9edb\n\x00 !  "
    qa = [
        _qa(
            "judge",
            {
                "issues": [{**_issue("major"), "quote": quote}],
                "confidence": 0.9,
            },
        )
    ]
    reasons = build_flag_reasons("flagged", qa)
    judge = next(reason for reason in reasons if reason.code == "judge_issue")
    assert judge.quote == "\u00c9lise \u9edb !"


def test_evidence_preserves_unicode_and_collapses_whitespace() -> None:
    check = _det_evidence(
        [
            _evidence("s1", "missing", "\u00c9lise\n\t\u9edb"),
            _evidence("s1", "stray", "\u00c9lise \u9edb", "Dai\x00yu"),
        ]
    )
    reasons = build_flag_reasons(
        "flagged", [_qa("deterministic", [check])], segment_id="s1"
    )
    missing = next(reason for reason in reasons if reason.code == "bible_name_missing")
    stray = next(reason for reason in reasons if reason.code == "bible_name_stray")
    assert missing.expected == "\u00c9lise \u9edb"
    assert missing.quote is None
    assert stray.expected == "\u00c9lise \u9edb"
    assert stray.quote == "Dai yu"


def test_evidence_text_is_capped() -> None:
    long = "\u00e9" * 300
    check = _det_evidence(
        [
            _evidence("s1", "missing", long),
            _evidence("s1", "stray", "x", long),
        ]
    )
    reasons = build_flag_reasons(
        "flagged", [_qa("deterministic", [check])], segment_id="s1"
    )
    missing = next(reason for reason in reasons if reason.code == "bible_name_missing")
    stray = next(reason for reason in reasons if reason.code == "bible_name_stray")
    assert missing.expected == "\u00e9" * 200
    assert stray.quote == "\u00e9" * 200


def test_evidence_dedupe_keeps_distinct_forms() -> None:
    """Deux preuves identiques sont repliees, deux formes distinctes non."""
    check = _det_evidence(
        [
            _evidence("s1", "stray", "Lin Daiyu", "daiyu"),
            _evidence("s1", "stray", "Lin Daiyu", "daiyu"),
            _evidence("s1", "stray", "Lin Daiyu", "lin"),
        ]
    )
    reasons = build_flag_reasons(
        "flagged", [_qa("deterministic", [check])], segment_id="s1"
    )
    strays = [reason for reason in reasons if reason.code == "bible_name_stray"]
    assert [reason.quote for reason in strays] == ["daiyu", "lin"]


def test_derive_severity_uses_segment_evidence() -> None:
    """Le niveau derive suit les preuves du segment affiche."""
    check = _det_evidence([_evidence("s1", "missing", "Lin Daiyu")], severity="blocking")
    qa = [_qa("deterministic", [check])]
    assert derive_flag_severity("flagged", qa, segment_id="s2") == "warning"
    assert derive_flag_severity("flagged", qa, segment_id="s1") == "blocking"


def test_evidence_ignores_unknown_structure() -> None:
    """Une preuve malformee ou de type inconnu n'echoue jamais."""
    check = _det_evidence(
        [
            {"segment_id": "s1", "kind": "unknown"},
            {"segment_id": "s1"},
            "not a dict",
            {"segment_id": "s1", "kind": "missing", "expected": 42},
        ]
    )
    reasons = build_flag_reasons(
        "flagged", [_qa("deterministic", [check])], segment_id="s1"
    )
    assert _codes(reasons) == ["status_flagged", "bible_name_missing"]
    assert reasons[1].expected is None

    malformed_only = _det_evidence(
        [
            {"kind": "unknown"},
            {"segment_id": 42, "kind": "missing"},
        ]
    )
    fallback = build_flag_reasons(
        "flagged", [_qa("deterministic", [malformed_only])], segment_id="s1"
    )
    assert _codes(fallback) == ["status_flagged", "deterministic_check_failed"]
