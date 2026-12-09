"""Tests for the threshold set (`ThresholdSet`, plan section 2.1).

A set is the published snapshot of the routing and score thresholds: timestamped
identifier, fix date, fingerprint of the values. Changing a threshold changes
the identifier (the comparison key breaks by construction); two
constructions of the same values yield the same identifier (idempotence).
"""

from __future__ import annotations

import re

import pytest

from factory.config import Settings
from factory.qa import routing
from factory.qa.thresholds import build_threshold_set, threshold_values


def _settings(**overrides: object) -> Settings:
    return Settings(**overrides)  # type: ignore[arg-type]


def test_threshold_set_id_is_timestamped_and_stable() -> None:
    settings = _settings()
    first = build_threshold_set(settings)
    second = build_threshold_set(settings)
    assert first == second
    assert re.fullmatch(r"ts-2026-10-27-[0-9a-f]{12}", first.id)
    assert first.fixed_at == "2026-10-27"
    assert len(first.fingerprint) == 64


def test_threshold_values_read_each_single_source() -> None:
    settings = _settings()
    values = threshold_values(settings)
    assert values["mqm_weight_critical"] == settings.mqm_weight_critical
    assert values["mqm_weight_major"] == settings.mqm_weight_major
    assert values["mqm_weight_minor"] == settings.mqm_weight_minor
    assert values["mqm_weight_cosmetic"] == settings.mqm_weight_cosmetic
    assert values["mqm_fail_threshold"] == settings.mqm_fail_threshold
    assert values["confidence_threshold"] == settings.confidence_threshold
    assert values["minor_issue_threshold"] == settings.minor_issue_threshold
    assert values["score_reference_units"] == routing.SCORE_REFERENCE_UNITS
    assert values["generic_copy_of_source_ratio"] == settings.generic_copy_of_source_ratio
    assert values["judge_disagreement_rejudge"] == settings.judge_disagreement_rejudge
    assert set(values) == {
        "mqm_weight_critical",
        "mqm_weight_major",
        "mqm_weight_minor",
        "mqm_weight_cosmetic",
        "mqm_fail_threshold",
        "confidence_threshold",
        "minor_issue_threshold",
        "score_reference_units",
        "second_chance_min_gain",
        "generic_copy_of_source_ratio",
        "generic_ngram_min_repeats",
        "generic_lingua_enabled",
        "generic_lingua_min_confidence",
        "judge_passes",
        "judge_passes_reinforced",
        "judge_disagreement_rejudge",
        "judge_kappa_min",
    }


def test_changing_any_threshold_changes_the_id() -> None:
    base = build_threshold_set(_settings()).id
    assert build_threshold_set(_settings(generic_ngram_min_repeats=5)).id != base
    assert build_threshold_set(_settings(judge_disagreement_rejudge=0.1)).id != base
    assert build_threshold_set(_settings(second_chance_min_gain=0.1)).id != base
    assert build_threshold_set(_settings(judge_passes=5)).id != base


def test_changing_routing_settings_changes_the_id() -> None:
    base = build_threshold_set(_settings()).id
    changed_confidence = build_threshold_set(_settings(confidence_threshold=0.7)).id
    changed_minor = build_threshold_set(_settings(minor_issue_threshold=4)).id
    changed_weight = build_threshold_set(_settings(mqm_weight_major=6.0)).id
    changed_fail = build_threshold_set(_settings(mqm_fail_threshold=12.0)).id
    assert changed_confidence != base, "seuil de confiance : l'empreinte suit la valeur executee"
    assert changed_minor != base, "seuil de minor : idem"
    assert changed_weight != base, "poids MQM : idem"
    assert changed_fail != base, "seuil d'echec MQM : idem"
    assert routing.SCORE_REFERENCE_UNITS == 100, (
        "constante de score hors reglages : toujours le volume nominal pre-enregistre"
    )


def test_fix_date_is_part_of_the_id() -> None:
    dated = build_threshold_set(_settings(thresholds_fixed_at="2026-10-29"))
    assert dated.id.startswith("ts-2026-10-29-")
    assert dated.id != build_threshold_set(_settings()).id


def test_invalid_fix_date_is_refused() -> None:
    with pytest.raises(ValueError, match="thresholds_fixed_at"):
        build_threshold_set(_settings(thresholds_fixed_at="27/10/2026"))


def test_to_dict_is_serializable_and_complete() -> None:
    data = build_threshold_set(_settings()).to_dict()
    assert data["id"] == build_threshold_set(_settings()).id
    assert data["fixed_at"] == "2026-10-27"
    assert isinstance(data["values"], dict)


def test_threshold_set_from_values_matches_build_encoding() -> None:
    """B-8: a swept then retained set encodes **like** the current set -
    same fingerprint, same identifier, never two encodings of the same set."""
    settings = _settings()
    built = build_threshold_set(settings)
    from factory.qa.thresholds import threshold_set_from_values

    rebuilt = threshold_set_from_values(built.values, fixed_at=built.fixed_at)
    assert rebuilt == built
    with pytest.raises(ValueError, match="fixed_at"):
        threshold_set_from_values(built.values, fixed_at="30/10/2026")
