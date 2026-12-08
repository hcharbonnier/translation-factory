"""False-positive / false-negative measurement for target output controls.

This module measures the two deterministic output controls that gate the
promotion decision of the V-13 bench:

- ``target_script``: the translation is written in the target script family.
- ``target_language_id``: the translation is in the target language (optional
  ``lingua`` detector behind ``generic_lingua_enabled``).

The measurement replays the **real** controls (``factory.qa.generic``) on a
corpus of paired texts. A real translation is never faulty by construction, so
any alert on it is a false positive (FP). The positives are fabricated: the
target is set to the source (an untranslated copy); any non-alert is a false
negative (FN).

Only script-distinct pairs can exercise ``target_script`` FN: a copy whose
source already uses the target script is out of the control's scope and is not
counted (the same guard as ``probes._target_script_detectable``). A
``target_language_id`` positive requires a known source language different
from the target language; otherwise a copied target is indistinguishable from
a valid translation.

Decision rule, pre-registered here before the measurement:

- ``promote_blocking`` when the control is active, has at least
  ``MIN_MEASURABLE`` negatives and positives, the witness is clean, the FP
  point estimate is at most ``FP_POINT_MAX``, the Wilson 95 % FP upper bound is
  at most ``FP_UPPER_MAX``, the FN point estimate is zero, and the Wilson 95 %
  FN upper bound is at most ``FN_UPPER_MAX``;
- ``keep_warning`` when the sample is measurable but a point estimate exceeds
  its bound, the witness is flagged, or at least one copy is missed;
- ``needs_more_data`` when the control is inactive or the sample is too small
  or too uncertain to decide.

Measurement result (2026-12-08, read-only):

- Combined corpus: 1010 negatives, 934/935 fabricated positives (wpilot
  zh->fr 990 published segments plus example zh->en 20 paired chapters).
- ``target_script``: 0 FP / 0 FN; Wilson 95 % upper bounds 0.38 % / 0.41 %.
- ``target_language_id``: 1 FP / 0 FN; the single FP is the French interjection
  ``wpilot.c0012.p00001`` detected as Catalan; Wilson 95 % bounds
  [0.017 %, 0.56 %] / [0 %, 0.41 %]. A chapter-cluster bootstrap sensitivity
  gives [0 %, 0.33 %] / [0 %, 0 %], so the low rate survives the clustering.
- Both controls meet the promotion rule. ``target_script`` is already
  ``blocking`` (objective, plan 2.2) and is not demoted. The operator
  authorized on 2026-12-08 the promotion of ``target_language_id`` to
  ``blocking`` when active; it is applied in ``factory.qa.generic`` (decision
  ``docs/decisions/2026-12-08-target-language-id-blocking.md``). Off-by-default
  behavior (``generic_lingua_enabled=False``) and the inert state when
  ``lingua`` is missing stay ``warning`` and unchanged.

No LLM call, no database, no pipeline mutation: the measurement is read-only.
"""

from __future__ import annotations

import math
from collections.abc import Iterable
from dataclasses import dataclass, field

from factory.context.assembler import Window
from factory.evaluation.probes import _target_script_detectable
from factory.languages import get_profile
from factory.models.ir import Segment, SegmentType
from factory.models.qa import DeterministicCheck
from factory.qa import generic

CONTROLS = ("target_script", "target_language_id")

#: Minimum measurable sample per side (V-13 used 20 paired chapters).
MIN_MEASURABLE = 20

#: Pre-registered bounds: the FP point estimate and the Wilson 95 % upper bound,
#: plus the Wilson 95 % FN upper bound (zero misses is not enough on its own).
FP_POINT_MAX = 0.05
FP_UPPER_MAX = 0.10
FN_UPPER_MAX = 0.05

#: Two-sided 95 % normal quantile used by the Wilson interval.
WILSON_Z = 1.96

#: Short proper-noun witnesses: a target this short is never an untranslated
#: copy, so flagging it is a defect of the bench (same intent as V-13).
_WITNESS_SOURCE = "铁锈湖。"
_WITNESS_TARGETS: dict[str, str] = {
    "en": "Lake Rusty.",
    "fr": "Le lac Tiexiu.",
}


@dataclass
class _Counts:
    fp: int = 0
    negatives: int = 0
    fn: int = 0
    positives: int = 0
    fp_samples: list[str] = field(default_factory=list)
    fn_samples: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class ControlMeasurement:
    """FP/FN counts, Wilson intervals and recommendation for one control."""

    name: str
    active: bool
    severity: str
    fp: int
    negatives: int
    fn: int
    positives: int
    fp_rate: float | None
    fn_rate: float | None
    fp_ci_low: float | None
    fp_ci_high: float | None
    fn_ci_low: float | None
    fn_ci_high: float | None
    fp_sample: tuple[str, ...]
    fn_sample: tuple[str, ...]
    recommendation: str
    reason: str

    def to_dict(self) -> dict[str, object]:
        return {
            "name": self.name,
            "active": self.active,
            "severity": self.severity,
            "fp": self.fp,
            "negatives": self.negatives,
            "fn": self.fn,
            "positives": self.positives,
            "fp_rate": self.fp_rate,
            "fn_rate": self.fn_rate,
            "fp_ci_low": self.fp_ci_low,
            "fp_ci_high": self.fp_ci_high,
            "fn_ci_low": self.fn_ci_low,
            "fn_ci_high": self.fn_ci_high,
            "fp_sample": list(self.fp_sample),
            "fn_sample": list(self.fn_sample),
            "recommendation": self.recommendation,
            "reason": self.reason,
        }


@dataclass(frozen=True)
class TargetControlReport:
    """Measurement of the target output controls on one corpus."""

    target_language: str
    source_language: str
    records: int
    witness_ok: bool
    witness_note: str
    controls: dict[str, ControlMeasurement]

    def to_dict(self) -> dict[str, object]:
        return {
            "target_language": self.target_language,
            "source_language": self.source_language,
            "records": self.records,
            "witness_ok": self.witness_ok,
            "witness_note": self.witness_note,
            "controls": {
                name: measurement.to_dict()
                for name, measurement in self.controls.items()
            },
            "recommendation": {
                name: measurement.recommendation
                for name, measurement in self.controls.items()
            },
        }


def wilson_interval(
    successes: int, n: int, *, z: float = WILSON_Z
) -> tuple[float, float]:
    """Two-sided Wilson score interval for a binomial proportion.

    ``n <= 0`` returns ``(0.0, 1.0)``: an empty sample carries no information.
    """
    if n <= 0:
        return 0.0, 1.0
    successes = max(0, min(successes, n))
    p = successes / n
    denominator = 1.0 + z * z / n
    center = (p + z * z / (2.0 * n)) / denominator
    half = (
        z
        * math.sqrt(p * (1.0 - p) / n + z * z / (4.0 * n * n))
        / denominator
    )
    return max(0.0, center - half), min(1.0, center + half)


def _primary(code: str) -> str:
    return code.lower().split("-")[0].split("_")[0]


def _window(index: int, text: str) -> Window:
    return Window(
        work_id="target-controls",
        chapter_index=0,
        segments=(
            Segment(
                id=f"tc.{index:06d}",
                chapter_index=0,
                index=1,
                source_text=text,
                source_hash="h" * 64,
                char_count=len(text),
                type=SegmentType.NARRATION,
            ),
        ),
    )


def _run(
    name: str,
    window: Window,
    translation: str,
    target_language: str,
    *,
    min_confidence: float,
) -> DeterministicCheck:
    translations = {window.segment_ids[0]: translation}
    profile = get_profile(target_language)
    if name == "target_script":
        return generic.check_target_script(window, translations, profile)
    return generic.check_target_language_id(
        window,
        translations,
        profile,
        enabled=True,
        min_confidence=min_confidence,
    )


def _is_active(name: str, target_language: str) -> bool:
    if name == "target_script":
        profile = get_profile(target_language)
        return generic.SCRIPT_FAMILIES.get(profile.script or "") is not None
    language_cls, _builder_cls = generic._lingua_detector()
    if language_cls is None:
        return False
    return generic._LINGUA_LANGUAGE_NAMES.get(_primary(target_language)) is not None


def _severity(name: str, target_language: str, min_confidence: float) -> str:
    window = _window(0, _WITNESS_SOURCE)
    check = _run(
        name,
        window,
        _WITNESS_TARGETS.get(_primary(target_language), "Lake Rusty."),
        target_language,
        min_confidence=min_confidence,
    )
    return check.severity.value


def _recommend(
    counts: _Counts,
    *,
    active: bool,
    witness_measured: bool,
    witness_ok: bool,
    fp_ci: tuple[float, float] | None,
    fn_ci: tuple[float, float] | None,
) -> tuple[str, str]:
    if not active:
        return "needs_more_data", "control inactive (script unknown or lingua unavailable)"
    if counts.negatives < MIN_MEASURABLE:
        return "needs_more_data", f"only {counts.negatives} negatives (min {MIN_MEASURABLE})"
    if counts.positives < MIN_MEASURABLE:
        return "needs_more_data", f"only {counts.positives} positives (min {MIN_MEASURABLE})"
    if not witness_measured:
        return "needs_more_data", "no witness for the target language"
    if not witness_ok:
        return "keep_warning", "witness flagged"
    fp_rate = counts.fp / counts.negatives
    if fp_rate > FP_POINT_MAX:
        return "keep_warning", f"FP point estimate {fp_rate:.4f} > {FP_POINT_MAX}"
    if counts.fn > 0:
        return "keep_warning", f"{counts.fn} fabricated copies missed"
    if fp_ci is not None and fp_ci[1] > FP_UPPER_MAX:
        return (
            "needs_more_data",
            f"FP Wilson upper bound {fp_ci[1]:.4f} > {FP_UPPER_MAX}",
        )
    if fn_ci is not None and fn_ci[1] > FN_UPPER_MAX:
        return (
            "needs_more_data",
            f"FN Wilson upper bound {fn_ci[1]:.4f} > {FN_UPPER_MAX}",
        )
    return "promote_blocking", "FP/FN within pre-registered bounds"


def measure_target_controls(
    records: Iterable[tuple[str, str, str]],
    *,
    target_language: str,
    source_language: str = "",
    min_confidence: float = 0.5,
    z: float = WILSON_Z,
) -> TargetControlReport:
    """Measure ``target_script`` and ``target_language_id`` on paired records.

    Each record is ``(record_id, source, target)``. The source language is
    required to fabricate ``target_language_id`` positives; without it, that
    side is not measurable (``needs_more_data``), never a false success.
    """
    entries = list(records)
    counts = {name: _Counts() for name in CONTROLS}
    active = {name: _is_active(name, target_language) for name in CONTROLS}
    source_primary = _primary(source_language) if source_language else ""
    target_primary = _primary(target_language)
    same_language = bool(source_primary) and source_primary == target_primary

    for index, (record_id, source, target) in enumerate(entries):
        window = _window(index, source)
        for name in CONTROLS:
            if not active[name]:
                continue
            counts[name].negatives += 1
            if not _run(
                name, window, target, target_language, min_confidence=min_confidence
            ).passed:
                counts[name].fp += 1
                if len(counts[name].fp_samples) < 10:
                    counts[name].fp_samples.append(record_id)

        if len(generic._normalized(source)) < generic.MIN_COMPARE_CHARS:
            continue
        if active["target_script"] and _target_script_detectable(
            source, target_language
        ):
            counts["target_script"].positives += 1
            if _run(
                "target_script",
                window,
                source,
                target_language,
                min_confidence=min_confidence,
            ).passed:
                counts["target_script"].fn += 1
                if len(counts["target_script"].fn_samples) < 10:
                    counts["target_script"].fn_samples.append(record_id)
        if active["target_language_id"] and source_primary and not same_language:
            counts["target_language_id"].positives += 1
            if _run(
                "target_language_id",
                window,
                source,
                target_language,
                min_confidence=min_confidence,
            ).passed:
                counts["target_language_id"].fn += 1
                if len(counts["target_language_id"].fn_samples) < 10:
                    counts["target_language_id"].fn_samples.append(record_id)

    witness_target = _WITNESS_TARGETS.get(target_primary)
    witness_measured = witness_target is not None
    if witness_target is None:
        # No witness means the short proper-noun case was not exercised: never
        # a vacuous pass, the report must stay at needs_more_data.
        witness_ok = False
        witness_note = f"no witness for target {target_language!r}"
    else:
        witness_window = _window(0, _WITNESS_SOURCE)
        witness_ok = all(
            _run(
                name,
                witness_window,
                witness_target,
                target_language,
                min_confidence=min_confidence,
            ).passed
            for name in CONTROLS
            if active[name]
        )
        witness_note = (
            f"{_WITNESS_SOURCE!r} -> {witness_target!r}: "
            f"{'clean' if witness_ok else 'flagged'}"
        )

    controls: dict[str, ControlMeasurement] = {}
    for name in CONTROLS:
        item = counts[name]
        fp_ci = wilson_interval(item.fp, item.negatives, z=z) if item.negatives else None
        fn_ci = wilson_interval(item.fn, item.positives, z=z) if item.positives else None
        recommendation, reason = _recommend(
            item,
            active=active[name],
            witness_measured=witness_measured,
            witness_ok=witness_ok,
            fp_ci=fp_ci,
            fn_ci=fn_ci,
        )
        controls[name] = ControlMeasurement(
            name=name,
            active=active[name],
            severity=_severity(name, target_language, min_confidence),
            fp=item.fp,
            negatives=item.negatives,
            fn=item.fn,
            positives=item.positives,
            fp_rate=(item.fp / item.negatives) if item.negatives else None,
            fn_rate=(item.fn / item.positives) if item.positives else None,
            fp_ci_low=fp_ci[0] if fp_ci else None,
            fp_ci_high=fp_ci[1] if fp_ci else None,
            fn_ci_low=fn_ci[0] if fn_ci else None,
            fn_ci_high=fn_ci[1] if fn_ci else None,
            fp_sample=tuple(item.fp_samples),
            fn_sample=tuple(item.fn_samples),
            recommendation=recommendation,
            reason=reason,
        )

    return TargetControlReport(
        target_language=target_language,
        source_language=source_language,
        records=len(entries),
        witness_ok=witness_ok,
        witness_note=witness_note,
        controls=controls,
    )


def combine_reports(
    reports: Iterable[TargetControlReport], *, z: float = WILSON_Z
) -> TargetControlReport:
    """Aggregate several measurements, recomputing intervals and verdicts.

    Used to pool the zh->fr segments and the zh->en chapters into one bound.
    Every report must carry the same control names; the target language becomes
    ``"combined"`` and the witness must be clean everywhere.
    """
    items = list(reports)
    if not items:
        raise ValueError("no report to combine")
    names = tuple(items[0].controls)
    if any(tuple(report.controls) != names for report in items):
        raise ValueError("reports measure different controls")
    pooled = {name: _Counts() for name in names}
    for report in items:
        for name in names:
            measurement = report.controls[name]
            target = pooled[name]
            target.fp += measurement.fp
            target.negatives += measurement.negatives
            target.fn += measurement.fn
            target.positives += measurement.positives
            target.fp_samples.extend(measurement.fp_sample)
            target.fn_samples.extend(measurement.fn_sample)
    witness_ok = all(report.witness_ok for report in items)
    witness_measured = all(
        "no witness" not in report.witness_note for report in items
    )
    controls: dict[str, ControlMeasurement] = {}
    for name in names:
        item = pooled[name]
        active = any(report.controls[name].active for report in items)
        fp_ci = wilson_interval(item.fp, item.negatives, z=z) if item.negatives else None
        fn_ci = wilson_interval(item.fn, item.positives, z=z) if item.positives else None
        recommendation, reason = _recommend(
            item,
            active=active,
            witness_measured=witness_measured,
            witness_ok=witness_ok,
            fp_ci=fp_ci,
            fn_ci=fn_ci,
        )
        severity = next(
            (
                report.controls[name].severity
                for report in items
                if report.controls[name].severity == "blocking"
            ),
            items[0].controls[name].severity,
        )
        controls[name] = ControlMeasurement(
            name=name,
            active=active,
            severity=severity,
            fp=item.fp,
            negatives=item.negatives,
            fn=item.fn,
            positives=item.positives,
            fp_rate=(item.fp / item.negatives) if item.negatives else None,
            fn_rate=(item.fn / item.positives) if item.positives else None,
            fp_ci_low=fp_ci[0] if fp_ci else None,
            fp_ci_high=fp_ci[1] if fp_ci else None,
            fn_ci_low=fn_ci[0] if fn_ci else None,
            fn_ci_high=fn_ci[1] if fn_ci else None,
            fp_sample=tuple(item.fp_samples[:10]),
            fn_sample=tuple(item.fn_samples[:10]),
            recommendation=recommendation,
            reason=reason,
        )
    return TargetControlReport(
        target_language="combined",
        source_language=",".join(
            sorted({report.source_language for report in items if report.source_language})
        ),
        records=sum(report.records for report in items),
        witness_ok=witness_ok,
        witness_note="all witnesses must be clean",
        controls=controls,
    )
