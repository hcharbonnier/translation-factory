"""Threshold sets (`ThresholdSet`, plan section 2.1): timestamped identifier, fingerprint.

A `ThresholdSet` is the **published snapshot** of all the thresholds that decide
QA routing and score (MQM weights, failure threshold, confidence, `minor` threshold,
score reference units, `generic_*` thresholds, second chance, judge
passes, inter-pass disagreement). Its identifier
`ts-<fix date>-<fingerprint>` stamps each `qa_results` row
(migration 0022, nullable column next to `score_version`): **never a
comparison between two threshold sets** (section 2.1), as never between two
`score_version`.

Value regimes (section 2.1, "a single home"):
- MQM weights, `mqm_fail_threshold`, `confidence_threshold`,
  `minor_issue_threshold`: `config.Settings` (admin, database), values
  pre-registered on 27/10/2026 - identical to the historical constants of
  `qa/routing.py`, which remain the fallback when a setting is absent;
- `SCORE_REFERENCE_UNITS`: pre-registered constant of `qa/routing.py`
  (nominal score normalization volume);
- `generic_*` thresholds, `second_chance_min_gain`, judge passes, disagreement
  threshold, fix date: `config.Settings` (admin, database).

Each value is **read from its single source** at construction time:
the fingerprint cannot diverge from the values actually executed. Changing a
threshold changes the fingerprint and therefore the identifier - the comparison key
shatters **by construction**. A `ThresholdSet` already stamped on
`qa_results` remains authoritative: this construction describes the **current**
set, it never rewrites a persisted identifier. B-8 will add to the set the values
from calibration (dated set which then stamps the `qa_results`); the
migration of routing constants to `Settings` follows the same path, without
ever copying a value by hand.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import date

from factory.config import Settings
from factory.qa import routing


@dataclass(frozen=True)
class ThresholdSet:
    """Published snapshot of the thresholds: identifier, fix date, fingerprint."""

    #: Timestamped identifier (`ts-YYYY-MM-DD-<fingerprint 12>`) - the comparison
    #: key carried by `qa_results.threshold_set`.
    id: str
    #: Fix date (ISO) - `Settings.thresholds_fixed_at`, to be updated on
    #: each threshold change.
    fixed_at: str
    #: SHA-256 fingerprint of the canonical values (never the raw text of the
    #: labels, only the key/value pairs).
    fingerprint: str
    #: Canonical values, per single source (provenance invariant).
    values: dict[str, object]

    def to_dict(self) -> dict[str, object]:
        return {
            "id": self.id,
            "fixed_at": self.fixed_at,
            "fingerprint": self.fingerprint,
            "values": dict(self.values),
        }


def threshold_values(settings: Settings) -> dict[str, object]:
    """Canonical values of the current set, read from their single source."""
    return {
        "mqm_weight_critical": settings.mqm_weight_critical,
        "mqm_weight_major": settings.mqm_weight_major,
        "mqm_weight_minor": settings.mqm_weight_minor,
        "mqm_weight_cosmetic": settings.mqm_weight_cosmetic,
        "mqm_fail_threshold": settings.mqm_fail_threshold,
        "confidence_threshold": settings.confidence_threshold,
        "minor_issue_threshold": settings.minor_issue_threshold,
        "score_reference_units": routing.SCORE_REFERENCE_UNITS,
        "second_chance_min_gain": settings.second_chance_min_gain,
        "generic_copy_of_source_ratio": settings.generic_copy_of_source_ratio,
        "generic_ngram_min_repeats": settings.generic_ngram_min_repeats,
        "generic_lingua_enabled": settings.generic_lingua_enabled,
        "generic_lingua_min_confidence": settings.generic_lingua_min_confidence,
        "judge_passes": settings.judge_passes,
        "judge_passes_reinforced": settings.judge_passes_reinforced,
        "judge_disagreement_rejudge": settings.judge_disagreement_rejudge,
        "judge_kappa_min": settings.judge_kappa_min,
    }


def _finish(values: dict[str, object], fixed: date) -> ThresholdSet:
    payload = json.dumps(values, sort_keys=True, ensure_ascii=False)
    fingerprint = hashlib.sha256(payload.encode("utf-8")).hexdigest()
    fixed_at = fixed.isoformat()
    return ThresholdSet(
        id=f"ts-{fixed_at}-{fingerprint[:12]}",
        fixed_at=fixed_at,
        fingerprint=fingerprint,
        values=values,
    )


def build_threshold_set(settings: Settings) -> ThresholdSet:
    """Build the **current** threshold set (pure, deterministic).

    `Settings.thresholds_fixed_at` must be a valid ISO date (the typed
    schema `SettingSpec("date")` guarantees it on the admin side; a corrupted field in
    the database remains rejected here, never silently accepted).
    """
    try:
        fixed = date.fromisoformat(settings.thresholds_fixed_at)
    except ValueError:
        raise ValueError(
            f"thresholds_fixed_at : date ISO attendue (reçu {settings.thresholds_fixed_at!r})"
        ) from None
    return _finish(threshold_values(settings), fixed)


def threshold_set_from_values(values: dict[str, object], *, fixed_at: str) -> ThresholdSet:
    """Dated set from already aggregated values (B-8: sweep candidate).

    Same fingerprint and same identifier as `build_threshold_set`: a set
    swept then retained **becomes** the set that stamps `qa_results` when
    the operator reports its values (manual recalibration, section 2.1) - never two
    encodings of the same set.
    """
    try:
        fixed = date.fromisoformat(fixed_at)
    except ValueError:
        raise ValueError(f"fixed_at : date ISO attendue (reçu {fixed_at!r})") from None
    return _finish(dict(values), fixed)
