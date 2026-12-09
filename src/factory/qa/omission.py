"""Omission detection by length ratio (SOTA audit report, C2.3).

Principle (SEGALE, EMNLP 2025): the `target length / source length` ratio of a
translated segment is compared to the **median of its segment-type stratum**
(poem, system, dialogue, narration do not have the same expansion profile) - an
omission leaves a target markedly shorter than the rhythm observed elsewhere
in the same window, same stratum.

Multilingual advantage: the baseline is **self-calibrated** by the window itself,
no per-language-pair table is necessary (unlike
`check_ratio`, which keeps absolute bounds for the extremes).

Guards against noise:
- too-short source segments are ignored (a ratio is volatile there) - threshold
  per **source language** profile (`LanguageProfile.min_omission_chars`);
- empty targets are excluded from the median computation and signaled **directly**
  (an empty target is a certain omission: it must not depress the
  baseline nor let the window pass silently);
- a stratum with fewer than `MIN_STRATUM_SIZE` usable segments falls back on the
  global median (documented: stratum too small, unreliable median);
- a relative **and** absolute gap is required ("markedly shorter").

`segment_ids` carries the stable IDs of the suspected segments (invariant 1): the
targeted repair re-translates them; `details` remains readable.
"""

from __future__ import annotations

from statistics import median

from factory.context.assembler import Window
from factory.languages import get_profile
from factory.models.qa import CheckSeverity, DeterministicCheck

# Ratio below `SUSPECT_FACTOR x median` -> suspected omission.
SUSPECT_FACTOR = 0.35
# Minimum absolute gap (target shorter than the expected median by this threshold).
MIN_SHORTFALL_CHARS = 15
# Minimum size of a segment-type stratum to serve as baseline;
# below it, fall back on the global median of the window.
MIN_STRATUM_SIZE = 3

TRANSLATED_TYPES = ("dialogue", "narration", "poem", "system", "title")


def _check(
    name: str,
    passed: bool,
    details: str | None = None,
    segment_ids: list[str] | None = None,
) -> DeterministicCheck:
    # Uncalibrated check (batch B-6): `warning` - visible, never repaired alone.
    return DeterministicCheck(
        name=name,
        passed=passed,
        details=details,
        segment_ids=segment_ids or [],
        severity=CheckSeverity.WARNING,
    )


def check_omission(
    window: Window, translations: dict[str, str], source_language: str = "zh-s"
) -> DeterministicCheck:
    """Flag segments whose target is abnormally short vs the window.

    Baseline per segment-type stratum (median of the stratum if it has
    at least `MIN_STRATUM_SIZE` usable segments, global median otherwise).
    Empty targets are suspected outright. Returns an `omission` check:
    `passed=False` lists the suspected segments in `segment_ids` (stable IDs -
    targeted repair) and in `details` (readable).
    """
    min_source_chars = get_profile(source_language).min_omission_chars
    strata: dict[str, list[tuple[str, float, int, int]]] = {}
    empty_ids: list[str] = []
    for seg in window.segments:
        if seg.type.value not in TRANSLATED_TYPES:
            continue
        src_len = seg.char_count
        if src_len <= 0:
            continue
        tgt_len = len(translations.get(seg.id, ""))
        if tgt_len == 0:
            empty_ids.append(seg.id)
            continue
        if src_len < min_source_chars:
            continue
        strata.setdefault(seg.type.value, []).append((seg.id, tgt_len / src_len, src_len, tgt_len))

    items = [item for stratum in strata.values() for item in stratum]
    if len(items) < 2 and not empty_ids:
        return _check("omission", True)

    global_med = median(r for _s, r, _src, _tgt in items) if items else 0.0
    baselines = {
        stype: median(r for _s, r, _src, _tgt in stratum)
        for stype, stratum in strata.items()
        if len(stratum) >= MIN_STRATUM_SIZE
    }
    effective = {stype: baselines.get(stype, global_med) for stype in strata}
    if any(med <= 0 for med in effective.values()):
        # Never a silent pass: an unusable baseline is a deterministic
        # failure, not an acceptance (mostly empty segments, etc.).
        return _check("omission", False, "omission : médiane de ratio non exploitable (<= 0)")

    suspects: dict[str, str] = {}
    for seg_id in empty_ids:
        suspects[seg_id] = "cible vide"
    for stype, stratum in strata.items():
        med = effective[stype]
        for seg_id, ratio, src_len, tgt_len in stratum:
            expected = med * src_len
            shortfall = expected - tgt_len
            if ratio < SUSPECT_FACTOR * med and shortfall >= MIN_SHORTFALL_CHARS:
                suspects[seg_id] = (
                    f"cible {tgt_len} car. vs attendu ~{expected:.0f}, "
                    f"ratio {ratio:.2f} vs médiane {med:.2f}"
                )

    ordered = [s.id for s in window.segments if s.id in suspects]
    if ordered:
        entries = [f"{seg_id} ({suspects[seg_id]})" for seg_id in ordered]
        details = "omission probable : " + " ; ".join(entries[:5])
        if len(entries) > 5:
            details += f" (+{len(entries) - 5} autre(s))"
        return _check(
            "omission",
            False,
            details,
            ordered,
        )
    return _check("omission", True)
