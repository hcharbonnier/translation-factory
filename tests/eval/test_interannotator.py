"""Tests de l'outillage M6 : accord inter-annotateurs et statistiques MQM.

Aucun appel LLM, aucun reseau : les valeurs connues sont verifiees a la main
(Cohen, Fleiss, Krippendorff), les IC et tests sont deterministes.
"""

from __future__ import annotations

import json
import math
import subprocess
import sys
from pathlib import Path

import pytest

from factory.evaluation.annotation import SheetRow, write_sheet
from factory.evaluation.calibration import AnnotatedSegment
from factory.evaluation.interannotator import (
    METHOD_KRIPPENDORFF,
    AgreementError,
    Rating,
    ScoreError,
    ScoreRow,
    cohen_kappa,
    fleiss_kappa,
    format_agreement,
    format_scores,
    interannotator_agreement,
    krippendorff_alpha_nominal,
    load_ratings,
    load_scores,
    loads_ratings,
    loads_scores,
    mean_estimate,
    mqm_score_report,
    ratings_from_annotations,
    ratings_from_sheets,
)
from factory.models.qa import JudgeResult, RoutingDecision

REPO_ROOT = Path(__file__).resolve().parents[2]

COHEN_PAIRS = (
    [("Y", "Y")] * 4
    + [("Y", "N")]
    + [("N", "N")] * 4
    + [("N", "Y")]
)


def _ratings_from_pairs(
    pairs: list[tuple[str, str]],
    *,
    witness_items: set[str] | None = None,
) -> list[Rating]:
    witness = witness_items or set()
    ratings: list[Rating] = []
    for index, (first, second) in enumerate(pairs, 1):
        item_id = f"s{index:02d}"
        ratings.append(Rating(item_id, "alice", first, item_id in witness))
        ratings.append(Rating(item_id, "bob", second, item_id in witness))
    return ratings


def _three_annotators(
    units: list[tuple[str | None, str | None, str | None]],
) -> list[Rating]:
    ratings: list[Rating] = []
    for index, labels in enumerate(units, 1):
        item_id = f"u{index}"
        for annotator, label in zip(("alice", "bob", "carol"), labels, strict=True):
            if label is not None:
                ratings.append(Rating(item_id, annotator, label))
    return ratings


def _score_rows(
    system_a: dict[str, float],
    system_b: dict[str, float],
    *,
    witness_items: set[str] | None = None,
) -> list[ScoreRow]:
    witness = witness_items or set()
    rows: list[ScoreRow] = []
    for item_id, score in system_a.items():
        rows.append(ScoreRow(item_id, "A", score, item_id in witness))
    for item_id, score in system_b.items():
        rows.append(ScoreRow(item_id, "B", score, item_id in witness))
    return rows


def test_cohen_kappa_known_value() -> None:
    assert cohen_kappa(COHEN_PAIRS) == pytest.approx(0.6)


def test_cohen_kappa_two_by_two_table() -> None:
    pairs = (
        [("Y", "Y")] * 20
        + [("Y", "N")] * 5
        + [("N", "Y")] * 10
        + [("N", "N")] * 15
    )
    assert cohen_kappa(pairs) == pytest.approx(0.4)


def test_fleiss_kappa_known_value() -> None:
    units = [["A", "A", "A"], ["A", "A", "B"], ["A", "B", "B"], ["B", "B", "B"]]
    assert fleiss_kappa(units) == pytest.approx(1.0 / 3.0)


def test_krippendorff_alpha_known_value_and_missing_data() -> None:
    units = [["A", "A", "A"], ["A", "A", "B"], ["A", "B", "B"], ["B", "B", "B"]]
    assert krippendorff_alpha_nominal(units) == pytest.approx(7.0 / 18.0)
    missing = [["A", "A", "A"], ["A", "A"], ["A", "B", "B"], ["B", "B", "B"]]
    assert krippendorff_alpha_nominal(missing) == pytest.approx(2.0 / 3.0)


def test_undefined_agreement_is_none_not_one() -> None:
    assert cohen_kappa([("A", "A")] * 5) is None
    assert fleiss_kappa([["A", "A"], ["A", "A"]]) is None
    assert krippendorff_alpha_nominal([["A", "A"], ["A", "A"]]) is None


def test_single_unit_agreement_edges() -> None:
    assert cohen_kappa([("A", "B")]) == pytest.approx(0.0)
    assert fleiss_kappa([["A", "B"]]) == pytest.approx(-1.0)
    assert krippendorff_alpha_nominal([["A", "B"]]) == pytest.approx(0.0)


def test_perfect_agreement_with_mixed_labels_is_one() -> None:
    pairs = [("Y", "Y"), ("N", "N"), ("Y", "Y"), ("N", "N")]
    units = [["Y", "Y", "Y"], ["N", "N", "N"], ["Y", "Y", "Y"], ["N", "N", "N"]]
    assert cohen_kappa(pairs) == pytest.approx(1.0)
    assert fleiss_kappa(units) == pytest.approx(1.0)
    assert krippendorff_alpha_nominal(units) == pytest.approx(1.0)


def test_empty_inputs() -> None:
    assert cohen_kappa([]) is None
    assert fleiss_kappa([]) is None
    assert krippendorff_alpha_nominal([]) is None
    with pytest.raises(AgreementError, match="aucune"):
        interannotator_agreement([])
    with pytest.raises(ScoreError, match="aucun"):
        mqm_score_report([], system_a="A", system_b="B")


def test_is_witness_defaults_to_false() -> None:
    assert Rating("s1", "alice", "Y").is_witness is False
    assert ScoreRow("s1", "A", 1.0).is_witness is False
    assert loads_ratings(
        json.dumps({"item_id": "s1", "annotator": "alice", "label": "Y"})
    )[0].is_witness is False
    assert loads_scores(
        json.dumps({"item_id": "s1", "system": "A", "score": 1.0})
    )[0].is_witness is False


def test_identifiers_are_stripped_and_empty_systems_rejected() -> None:
    rating = Rating(" s1 ", " alice ", " accepted ")
    assert (rating.item_id, rating.annotator, rating.label) == (
        "s1",
        "alice",
        "accepted",
    )
    score = ScoreRow(" s1 ", " A ", 1)
    assert (score.item_id, score.system, score.score) == ("s1", "A", 1.0)
    with pytest.raises(ScoreError, match="non vides"):
        mqm_score_report(
            [ScoreRow("s1", "A", 1.0), ScoreRow("s1", "B", 2.0)],
            system_a=" ",
            system_b="B",
        )


def test_auto_method_and_pairwise_cohen() -> None:
    ratings = _three_annotators(
        [
            ("A", "A", "A"),
            ("A", "A", "B"),
            ("A", "B", "B"),
            ("B", "B", "B"),
        ]
    )
    report = interannotator_agreement(ratings, seed=1, replicates=100)
    assert report.method == METHOD_KRIPPENDORFF
    assert report.overall.value == pytest.approx(7.0 / 18.0)
    assert len(report.pairwise) == 3
    pairs = {
        (pair.annotator_a, pair.annotator_b) for pair in report.pairwise
    }
    assert pairs == {
        ("alice", "bob"),
        ("alice", "carol"),
        ("bob", "carol"),
    }
    values = {
        (pair.annotator_a, pair.annotator_b): pair.estimate.value
        for pair in report.pairwise
    }
    assert values[("alice", "bob")] == pytest.approx(0.5)
    assert values[("alice", "carol")] == pytest.approx(0.2)
    assert values[("bob", "carol")] == pytest.approx(0.5)
    two = interannotator_agreement(_ratings_from_pairs(COHEN_PAIRS))
    assert two.method == "cohen_kappa"
    assert two.overall.value == pytest.approx(0.6)
    assert len(two.pairwise) == 1


def test_fleiss_report_complete_items() -> None:
    ratings = _three_annotators(
        [
            ("A", "A", "A"),
            ("A", "A", "B"),
            ("A", "B", "B"),
            ("B", "B", "B"),
        ]
    )
    report = interannotator_agreement(
        ratings, method="fleiss", seed=4, replicates=100
    )
    assert report.method == "fleiss_kappa"
    assert report.overall.value == pytest.approx(1.0 / 3.0)
    assert report.overall.n_units == 4
    assert report.overall.n_ratings == 12
    assert report.overall.ci.n_defined + report.overall.ci.n_skipped == 100


def test_krippendorff_excludes_single_rating_items() -> None:
    ratings = _three_annotators(
        [
            ("A", "A", "A"),
            ("A", "A", None),
            ("A", "B", "B"),
            ("B", "B", "B"),
            ("A", None, None),
        ]
    )
    report = interannotator_agreement(
        ratings, method="krippendorff", seed=2, replicates=100
    )
    assert report.n_items == 5
    assert report.overall.n_units == 4
    assert report.overall.n_ratings == 11
    assert report.overall.n_items_excluded == 1
    assert report.overall.value == pytest.approx(2.0 / 3.0)


def test_witness_stratification_agreement() -> None:
    ratings = _ratings_from_pairs(
        [("Y", "Y"), ("N", "N"), ("Y", "Y"), ("Y", "N")],
        witness_items={"s01", "s02"},
    )
    report = interannotator_agreement(
        ratings, method="cohen", seed=3, replicates=100
    )
    assert report.overall.value == pytest.approx(0.5)
    assert report.by_witness["witness"].value == pytest.approx(1.0)
    assert report.by_witness["non_witness"].value == pytest.approx(0.0)
    assert report.by_witness["witness"].n_units == 2
    assert report.by_witness["non_witness"].n_units == 2


def test_absent_witness_strata_are_omitted() -> None:
    ratings = _ratings_from_pairs([("Y", "Y"), ("N", "N")])
    report = interannotator_agreement(ratings, seed=1, replicates=50)
    assert "witness" not in report.by_witness
    assert "non_witness" in report.by_witness
    assert report.unmeasured_strata == ()

    score_report = mqm_score_report(
        _score_rows({"s1": 0.0}, {"s1": 1.0}),
        system_a="A",
        system_b="B",
        seed=1,
        replicates=50,
        permutations=50,
    )
    assert "witness" not in score_report.by_witness
    assert "non_witness" in score_report.by_witness


def test_bootstrap_ci_is_deterministic_and_tracks_skips() -> None:
    ratings = _ratings_from_pairs([("Y", "Y")] * 5 + [("N", "N")] * 5)
    first = interannotator_agreement(ratings, seed=7, replicates=200)
    second = interannotator_agreement(ratings, seed=7, replicates=200)
    assert first.to_dict() == second.to_dict()
    assert first.overall.value == pytest.approx(1.0)
    assert first.overall.ci.low == pytest.approx(1.0)
    assert first.overall.ci.high == pytest.approx(1.0)
    assert first.overall.ci.n_defined + first.overall.ci.n_skipped == 200
    assert first.overall.ci.n_skipped > 0


def test_bootstrap_mean_ci_known_two_point_distribution() -> None:
    estimate = mean_estimate("A", [0.0, 1.0], seed=123, replicates=2000)
    assert estimate.mean == pytest.approx(0.5)
    assert estimate.ci.low == pytest.approx(0.0)
    assert estimate.ci.high == pytest.approx(1.0)
    assert estimate.ci.n_defined == 2000
    assert estimate.ci.n_skipped == 0


def test_method_validation() -> None:
    ratings = _three_annotators([("A", "A", "A"), ("B", "B", "B")])
    with pytest.raises(AgreementError, match="exactement deux"):
        interannotator_agreement(ratings, method="cohen")
    with pytest.raises(AgreementError, match="inconnue"):
        interannotator_agreement(ratings, method="bogus")
    incomplete = _ratings_from_pairs([("Y", "Y"), ("N", "N")])
    incomplete.append(Rating("s03", "alice", "Y"))
    with pytest.raises(AgreementError, match="Fleiss"):
        interannotator_agreement(incomplete, method="fleiss")


def test_inconsistent_witness_flag_raises() -> None:
    ratings = [
        Rating("s1", "alice", "Y", True),
        Rating("s1", "bob", "Y", False),
    ]
    with pytest.raises(AgreementError, match="contradictoire"):
        interannotator_agreement(ratings)
    rows = [
        ScoreRow("s1", "A", 1.0, True),
        ScoreRow("s1", "B", 2.0, False),
    ]
    with pytest.raises(ScoreError, match="contradictoire"):
        mqm_score_report(rows, system_a="A", system_b="B")


def test_load_ratings_is_strict_and_roundtrips(tmp_path: Path) -> None:
    text = (
        json.dumps(
            {
                "item_id": "s1",
                "annotator": "alice",
                "label": "accepted",
                "is_witness": True,
            }
        )
        + "\n"
    )
    expected = [Rating("s1", "alice", "accepted", True)]
    assert loads_ratings(text) == expected
    path = tmp_path / "ratings.jsonl"
    path.write_text(text, encoding="utf-8")
    assert load_ratings(path) == expected
    with pytest.raises(AgreementError, match="inconnue"):
        loads_ratings(
            json.dumps(
                {
                    "item_id": "s1",
                    "annotator": "alice",
                    "label": "accepted",
                    "extra": 1,
                }
            )
        )
    with pytest.raises(AgreementError, match="doublon"):
        loads_ratings(text + text)
    with pytest.raises(AgreementError, match="label"):
        loads_ratings(json.dumps({"item_id": "s1", "annotator": "alice"}))


def test_ratings_from_sheets_skips_empty_and_marks_witness() -> None:
    def row(segment_id: str, human: str | None) -> SheetRow:
        return SheetRow(
            segment_id=segment_id,
            split="dev",
            segment_type="dialogue",
            source="source",
            target="target",
            human=human,
        )

    sheets = {
        "alice": [row("s1", "accepted"), row("s2", None)],
        "bob": [row("s1", "flagged"), row("s2", "accepted")],
    }
    ratings = ratings_from_sheets(sheets, witness_items={"s1"})
    assert len(ratings) == 3
    assert all(rating.is_witness for rating in ratings if rating.item_id == "s1")
    assert all(not rating.is_witness for rating in ratings if rating.item_id == "s2")
    assert {rating.annotator for rating in ratings} == {"alice", "bob"}
    with pytest.raises(AgreementError, match="duplique"):
        ratings_from_sheets({"alice": [row("s1", "accepted"), row("s1", "flagged")]})


def test_ratings_from_annotations_wires_calibrate_format() -> None:
    annotations = [
        AnnotatedSegment(
            segment_id="s1",
            human=RoutingDecision.ACCEPTED,
            judge=JudgeResult(issues=[], confidence=0.5),
        )
    ]
    ratings = ratings_from_annotations("alice", annotations, witness_items={"s1"})
    assert ratings == [Rating("s1", "alice", "accepted", True)]


def test_load_scores_is_strict_and_roundtrips(tmp_path: Path) -> None:
    text = (
        json.dumps(
            {
                "item_id": "s1",
                "system": "A",
                "score": 1.5,
                "is_witness": True,
            }
        )
        + "\n"
    )
    expected = [ScoreRow("s1", "A", 1.5, True)]
    assert loads_scores(text) == expected
    path = tmp_path / "scores.jsonl"
    path.write_text(text, encoding="utf-8")
    assert load_scores(path) == expected
    with pytest.raises(ScoreError, match="inconnue"):
        loads_scores(
            json.dumps(
                {
                    "item_id": "s1",
                    "system": "A",
                    "score": 1.5,
                    "extra": 1,
                }
            )
        )
    with pytest.raises(ScoreError, match="doublon"):
        loads_scores(text + text)
    with pytest.raises(ScoreError, match="score"):
        loads_scores(json.dumps({"item_id": "s1", "system": "A"}))
    with pytest.raises(ScoreError, match="fini"):
        loads_scores(
            json.dumps({"item_id": "s1", "system": "A", "score": float("inf")})
        )


def test_mean_estimate_ci_and_empty() -> None:
    first = mean_estimate("A", [1.0, 2.0, 3.0, 4.0, 5.0], seed=3, replicates=500)
    second = mean_estimate("A", [1.0, 2.0, 3.0, 4.0, 5.0], seed=3, replicates=500)
    assert first.to_dict() == second.to_dict()
    assert first.mean == pytest.approx(3.0)
    assert first.ci.low is not None and first.ci.high is not None
    assert first.ci.low <= 3.0 <= first.ci.high
    empty = mean_estimate("A", [], seed=3, replicates=10)
    assert empty.mean is None
    assert empty.ci.low is None
    assert empty.ci.n_skipped == 10


def test_paired_score_comparison_known_effect_sizes() -> None:
    system_a = {f"s{index}": 0.0 for index in range(1, 6)}
    system_b = {f"s{index}": float(index) for index in range(1, 6)}
    report = mqm_score_report(
        _score_rows(system_a, system_b),
        system_a="A",
        system_b="B",
        seed=11,
        replicates=500,
        permutations=500,
    )
    paired = report.overall.paired
    assert paired is not None
    assert paired.n_pairs == 5
    assert paired.mean_delta == pytest.approx(3.0)
    assert paired.median_delta == pytest.approx(3.0)
    assert paired.stdev_delta == pytest.approx(math.sqrt(2.5))
    assert paired.cohens_dz == pytest.approx(3.0 / math.sqrt(2.5))
    assert paired.rank_biserial == pytest.approx(1.0)
    assert paired.sign_test_p == pytest.approx(2.0 / 32.0)
    assert paired.ci_excludes_zero is True
    assert paired.ci.low is not None and paired.ci.high is not None
    assert paired.ci.low <= 3.0 <= paired.ci.high
    assert paired.permutation_p is not None
    assert 0.0 < paired.permutation_p <= 0.2


def test_paired_single_pair_edges() -> None:
    report = mqm_score_report(
        _score_rows({"s1": 0.0}, {"s1": 1.0}),
        system_a="A",
        system_b="B",
        seed=1,
        replicates=50,
        permutations=50,
    )
    paired = report.overall.paired
    assert paired is not None
    assert paired.n_pairs == 1
    assert paired.mean_delta == pytest.approx(1.0)
    assert paired.stdev_delta is None
    assert paired.cohens_dz is None
    assert paired.rank_biserial == pytest.approx(1.0)
    assert paired.sign_test_p == pytest.approx(1.0)
    assert paired.permutation_p == pytest.approx(1.0)
    assert paired.ci.low == pytest.approx(1.0)
    assert paired.ci.high == pytest.approx(1.0)
    assert paired.ci_excludes_zero is True


def test_paired_ties_and_zero_deltas_effect_sizes() -> None:
    tied = mqm_score_report(
        _score_rows(
            {"s1": 0.0, "s2": 0.0, "s3": 0.0},
            {"s1": 2.0, "s2": 1.0, "s3": -1.0},
        ),
        system_a="A",
        system_b="B",
        seed=7,
        replicates=100,
        permutations=100,
    )
    tied_paired = tied.overall.paired
    assert tied_paired is not None
    assert tied_paired.rank_biserial == pytest.approx(0.5)

    zeros = mqm_score_report(
        _score_rows(
            {"s1": 0.0, "s2": 0.0, "s3": 0.0},
            {"s1": 1.0, "s2": -1.0, "s3": 0.0},
        ),
        system_a="A",
        system_b="B",
        seed=7,
        replicates=100,
        permutations=100,
    )
    zero_paired = zeros.overall.paired
    assert zero_paired is not None
    assert zero_paired.rank_biserial == pytest.approx(0.0)
    assert zero_paired.sign_test_p == pytest.approx(1.0)
    assert zero_paired.permutation_p == pytest.approx(1.0)


def test_non_finite_values_are_rejected() -> None:
    with pytest.raises(ValueError, match="non finie"):
        mean_estimate("A", [0.0, float("nan")], replicates=10)
    with pytest.raises(ValueError, match="non finie"):
        mean_estimate("A", [1e308, 1e308], replicates=10)
    rows = [
        ScoreRow("s1", "A", 1e308),
        ScoreRow("s1", "B", -1e308),
    ]
    with pytest.raises(ScoreError, match="difference non finie"):
        mqm_score_report(
            rows,
            system_a="A",
            system_b="B",
            replicates=10,
            permutations=10,
        )


def test_paired_score_comparison_counts_missing_items() -> None:
    system_a = {"s1": 1.0, "s2": 2.0, "s3": 3.0}
    system_b = {"s2": 2.5, "s3": 3.5, "s4": 4.5}
    report = mqm_score_report(
        _score_rows(system_a, system_b),
        system_a="A",
        system_b="B",
        seed=1,
        replicates=50,
        permutations=50,
    )
    paired = report.overall.paired
    assert paired is not None
    assert paired.n_pairs == 2
    assert paired.missing_a == 1
    assert paired.missing_b == 1
    assert report.overall.systems["A"].n == 3
    assert report.overall.systems["B"].n == 3


def test_score_stratification_by_witness() -> None:
    system_a = {"w1": 0.0, "w2": 0.0, "n1": 0.0, "n2": 0.0}
    system_b = {"w1": 1.0, "w2": 2.0, "n1": 3.0, "n2": 4.0}
    report = mqm_score_report(
        _score_rows(system_a, system_b, witness_items={"w1", "w2"}),
        system_a="A",
        system_b="B",
        seed=2,
        replicates=100,
        permutations=100,
    )
    assert report.overall.paired is not None
    assert report.overall.paired.mean_delta == pytest.approx(2.5)
    witness = report.by_witness["witness"]
    non_witness = report.by_witness["non_witness"]
    assert witness.n_items == 2
    assert non_witness.n_items == 2
    assert witness.paired is not None and witness.paired.mean_delta == pytest.approx(1.5)
    assert non_witness.paired is not None
    assert non_witness.paired.mean_delta == pytest.approx(3.5)


def test_zero_variance_effect_size_is_none() -> None:
    system_a = {"s1": 1.0, "s2": 1.0}
    system_b = {"s1": 2.0, "s2": 2.0}
    report = mqm_score_report(
        _score_rows(system_a, system_b),
        system_a="A",
        system_b="B",
        seed=4,
        replicates=50,
        permutations=50,
    )
    paired = report.overall.paired
    assert paired is not None
    assert paired.mean_delta == pytest.approx(1.0)
    assert paired.stdev_delta == pytest.approx(0.0)
    assert paired.cohens_dz is None
    assert paired.rank_biserial == pytest.approx(1.0)
    assert paired.sign_test_p == pytest.approx(0.5)


def test_score_report_is_deterministic() -> None:
    rows = _score_rows(
        {"s1": 0.0, "s2": 0.0, "s3": 0.0},
        {"s1": 1.0, "s2": 3.0, "s3": 2.0},
    )
    first = mqm_score_report(
        rows,
        system_a="A",
        system_b="B",
        seed=9,
        replicates=200,
        permutations=200,
    )
    second = mqm_score_report(
        rows,
        system_a="A",
        system_b="B",
        seed=9,
        replicates=200,
        permutations=200,
    )
    assert first.to_dict() == second.to_dict()


def test_format_scores_without_pairs() -> None:
    report = mqm_score_report(
        _score_rows({"s1": 0.0}, {"s2": 1.0}),
        system_a="A",
        system_b="B",
        seed=1,
        replicates=50,
        permutations=50,
    )
    text = format_scores(report)
    assert "n_pairs=0" in text
    assert "ci_excludes_zero=n/a" in text


def test_mqm_validation() -> None:
    with pytest.raises(ScoreError, match="aucun score"):
        mqm_score_report([], system_a="A", system_b="B")
    with pytest.raises(ScoreError, match="differer"):
        mqm_score_report([ScoreRow("s1", "A", 1.0)], system_a="A", system_b="A")
    with pytest.raises(ScoreError, match="absent"):
        mqm_score_report([ScoreRow("s1", "A", 1.0)], system_a="A", system_b="B")


def test_formats_are_ascii_and_contain_key_fields() -> None:
    agreement = interannotator_agreement(
        _ratings_from_pairs(COHEN_PAIRS), seed=5, replicates=100
    )
    agreement_text = format_agreement(agreement)
    assert agreement_text.isascii()
    assert "inter-annotator agreement" in agreement_text
    assert "cohen_kappa" in agreement_text

    score_report = mqm_score_report(
        _score_rows({"s1": 0.0, "s2": 0.0}, {"s1": 1.0, "s2": 3.0}),
        system_a="A",
        system_b="B",
        seed=5,
        replicates=100,
        permutations=100,
    )
    score_text = format_scores(score_report)
    assert score_text.isascii()
    assert "effect sizes" in score_text
    assert "sign_test_p" in score_text
    assert "ci_excludes_zero=" in score_text


def test_interannotator_cli_writes_json(tmp_path: Path) -> None:
    ratings_path = tmp_path / "ratings.jsonl"
    lines = []
    for index, (first, second) in enumerate(COHEN_PAIRS, 1):
        item_id = f"s{index:02d}"
        lines.append(
            json.dumps(
                {"item_id": item_id, "annotator": "alice", "label": first}
            )
        )
        lines.append(
            json.dumps({"item_id": item_id, "annotator": "bob", "label": second})
        )
    ratings_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    output = tmp_path / "report.json"
    result = subprocess.run(
        [
            sys.executable,
            "scripts/eval/interannotator.py",
            "--ratings",
            str(ratings_path),
            "--replicates",
            "50",
            "--output",
            str(output),
        ],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    payload = json.loads(output.read_text(encoding="utf-8"))
    assert payload["schema"] == "interannotator"
    assert payload["report"]["method"] == "cohen_kappa"
    assert payload["report"]["overall"]["value"] == pytest.approx(0.6)
    assert "inter-annotator agreement" in result.stdout


def test_interannotator_cli_accepts_sheets(tmp_path: Path) -> None:
    def row(segment_id: str, human: str) -> SheetRow:
        return SheetRow(
            segment_id=segment_id,
            split="dev",
            segment_type="dialogue",
            source="source",
            target="target",
            human=human,
        )

    alice = tmp_path / "alice.jsonl"
    bob = tmp_path / "bob.jsonl"
    write_sheet([row("s1", "accepted"), row("s2", "flagged")], alice)
    write_sheet([row("s1", "accepted"), row("s2", "accepted")], bob)
    result = subprocess.run(
        [
            sys.executable,
            "scripts/eval/interannotator.py",
            "--sheet",
            f"alice={alice}",
            "--sheet",
            f"bob={bob}",
            "--replicates",
            "20",
        ],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert "inter-annotator agreement" in result.stdout


def test_interannotator_cli_rejects_invalid_input(tmp_path: Path) -> None:
    bad = tmp_path / "bad.jsonl"
    bad.write_text("not json\n", encoding="utf-8")
    result = subprocess.run(
        [
            sys.executable,
            "scripts/eval/interannotator.py",
            "--ratings",
            str(bad),
        ],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode != 0
    assert "error" in result.stderr


def test_clis_reject_missing_inputs(tmp_path: Path) -> None:
    missing = tmp_path / "missing.jsonl"
    cases = [
        ("scripts/eval/interannotator.py", ["--ratings", str(missing)]),
        (
            "scripts/eval/mqm_stats.py",
            [
                "--scores",
                str(missing),
                "--system-a",
                "A",
                "--system-b",
                "B",
            ],
        ),
    ]
    for script, arguments in cases:
        result = subprocess.run(
            [sys.executable, script, *arguments],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        assert result.returncode != 0
        assert "introuvable" in result.stderr


def test_mqm_stats_cli_writes_json(tmp_path: Path) -> None:
    scores_path = tmp_path / "scores.jsonl"
    lines = []
    for index in range(1, 6):
        lines.append(
            json.dumps(
                {"item_id": f"s{index}", "system": "A", "score": 0.0}
            )
        )
        lines.append(
            json.dumps(
                {"item_id": f"s{index}", "system": "B", "score": float(index)}
            )
        )
    scores_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    output = tmp_path / "report.json"
    result = subprocess.run(
        [
            sys.executable,
            "scripts/eval/mqm_stats.py",
            "--scores",
            str(scores_path),
            "--system-a",
            "A",
            "--system-b",
            "B",
            "--replicates",
            "50",
            "--permutations",
            "50",
            "--output",
            str(output),
        ],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    payload = json.loads(output.read_text(encoding="utf-8"))
    assert payload["schema"] == "mqm-stats"
    assert payload["report"]["overall"]["paired"]["n_pairs"] == 5
    assert "MQM score comparison" in result.stdout
