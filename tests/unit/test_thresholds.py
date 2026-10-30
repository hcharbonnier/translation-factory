"""Tests du jeu de seuils (`ThresholdSet`, plan §2.1).

Un jeu est l'instantané publié des seuils de routage et de score : identifiant
horodaté, date de fixation, empreinte des valeurs. Changer un seuil change
l'identifiant (la clé de comparaison vole en éclats par construction) ; deux
constructions des mêmes valeurs rendent le même identifiant (idempotence).
"""

from __future__ import annotations

import re

import pytest

from factory.config import Settings
from factory.models.qa import QaSeverity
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
    assert values["mqm_weight_critical"] == routing.MQM_SEVERITY_WEIGHT[QaSeverity.CRITICAL]
    assert values["mqm_weight_major"] == routing.MQM_SEVERITY_WEIGHT[QaSeverity.MAJOR]
    assert values["mqm_weight_minor"] == routing.MQM_SEVERITY_WEIGHT[QaSeverity.MINOR]
    assert values["mqm_weight_cosmetic"] == routing.MQM_SEVERITY_WEIGHT[QaSeverity.COSMETIC]
    assert values["mqm_fail_threshold"] == routing.MQM_FAIL_THRESHOLD
    assert values["confidence_threshold"] == routing.CONFIDENCE_THRESHOLD
    assert values["minor_issue_threshold"] == routing.MINOR_ISSUE_THRESHOLD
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


def test_changing_routing_constants_changes_the_id(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    base = build_threshold_set(_settings()).id
    monkeypatch.setattr(routing, "MINOR_ISSUE_THRESHOLD", routing.MINOR_ISSUE_THRESHOLD + 1)
    changed_minor = build_threshold_set(_settings()).id
    monkeypatch.setattr(routing, "SCORE_REFERENCE_UNITS", routing.SCORE_REFERENCE_UNITS + 1)
    changed_units = build_threshold_set(_settings()).id
    assert changed_minor != base, "seuil de routage : l'empreinte suit la valeur exécutée"
    assert changed_units != changed_minor, "constante de score : idem"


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
    """B-8 : un jeu balayé puis retenu s'encode **comme** le jeu courant —
    même empreinte, même identifiant, jamais deux encodages d'un même jeu."""
    settings = _settings()
    built = build_threshold_set(settings)
    from factory.qa.thresholds import threshold_set_from_values

    rebuilt = threshold_set_from_values(built.values, fixed_at=built.fixed_at)
    assert rebuilt == built
    with pytest.raises(ValueError, match="fixed_at"):
        threshold_set_from_values(built.values, fixed_at="30/10/2026")
