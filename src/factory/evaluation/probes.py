"""Pure measurement probes, without LLM calls (validation plan, class M).

A ``skipped`` verdict means missing data, never a success. The functions reuse
the pipeline's real functions rather than copies of their rules; tests on a
synthetic corpus therefore verify the useful measurement.
"""

from __future__ import annotations

import json
import math
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from rapidfuzz import fuzz

from factory.context import assembler
from factory.context.alias_index import AliasIndex
from factory.context.assembler import Window
from factory.evaluation.probe_types import (
    ProbeResult as ProbeResult,
)
from factory.evaluation.probe_types import (
    ProbeVerdict as ProbeVerdict,
)
from factory.export.typography import apply_typography
from factory.ingestion import cleaner
from factory.languages import get_profile
from factory.models.bible import Bible
from factory.models.ir import Segment, SegmentType
from factory.models.qa import DeterministicCheck
from factory.prepass import reduce
from factory.qa import generic, judge
from factory.qa.deterministic import _DEFAULT_RATIO, RATIO_BOUNDS, check_names, check_ratio


def probe_variant_cap(
    groups: dict[str, list[reduce._Mention]], *, min_len: int = reduce._MIN_VARIANT_LEN
) -> ProbeResult:
    """Variant residual: candidate pairs outside the batch plan (D-3).

    The silent cap of 100 is replaced by batch processing with
    **total** coverage (`variant_batch_plan`): the structural residual must
    be zero (preregistered threshold "residual = 0"). A cap introduced in
    the batch plan leaves a tail of candidates here; a cap upstream of the
    plan (candidates discarded before batches) can only be seen by the A-8 residual
    of `resolve_variants` - this probe measures the plan, not the reducer. `min_len`
    must carry the source profile threshold (`TermRules.variant_min_len`) to
    measure the same set of candidates as `resolve_variants`.
    """
    candidates = reduce.variant_candidates(groups, min_len=min_len)
    batches = reduce.variant_batch_plan(candidates)
    scheduled = {pair for batch in batches for pair in batch}
    residual = [pair for pair in candidates if pair not in scheduled]
    max_freq_residual = max(
        (min(len(groups[short]), len(groups[long])) for short, long in residual),
        default=0,
    )
    return ProbeResult(
        name="variant_cap",
        value=len(residual) / max(1, len(candidates)),
        threshold=0.0,
        verdict="alert" if residual else "ok",
        n=len(candidates),
        detail={
            "residual": len(residual),
            "residual_pairs": [{"short": short, "long": long} for short, long in residual],
            "max_freq_residual": max_freq_residual,
            "batches": len(batches),
        },
    )


def probe_hard_window_rate(
    windows: Iterable[Window], bible: Bible, *, threshold: float = 0.5
) -> ProbeResult:
    """Share of escalated windows, with the cause of the escalation (F-9).

    The probe follows exactly the production rule (`assembler.hard_window_steps`):
    a window counts as escalated if the share of `poem`/`system` segments
    reaches `HARD_WINDOW_SHARE` or if a risk note is persisted. An
    isolated hard segment below the threshold is counted separately (`below_share`): this is
    precisely the false signal that F-9 removes.
    """
    total = 0
    hard = 0
    causes = {"type": 0, "risk_note": 0, "both": 0, "below_share": 0}
    hard_chapters: list[int] = []
    shares: list[float] = []
    for window in windows:
        total += 1
        share = assembler.hard_segment_share(window)
        has_type = share >= assembler.HARD_WINDOW_SHARE
        has_risk = bool(assembler.window_risk_notes(window, bible))
        # Verdict = the production rule itself (never a copy of its
        # boundary); `has_type`/`has_risk` only serve the cause detail.
        if not assembler.is_hard_window(window, bible):
            if share > 0:
                causes["below_share"] += 1
            continue
        hard += 1
        hard_chapters.append(window.chapter_index)
        shares.append(round(share, 4))
        causes["both" if has_type and has_risk else "type" if has_type else "risk_note"] += 1
    if total == 0:
        return ProbeResult("hard_window_rate", None, threshold, "skipped", 0, {"causes": causes})
    value = hard / total
    return ProbeResult(
        name="hard_window_rate",
        value=value,
        threshold=threshold,
        verdict="alert" if value > threshold else "ok",
        n=total,
        detail={"hard": hard, "causes": causes, "chapters": hard_chapters, "shares": shares},
    )


def probe_typography_delta(
    records: Iterable[tuple[str, str, str]], language: str
) -> ProbeResult:
    """Share of segments whose published text differs from the computed typography.

    Each entry is ``(segment_id, text_before_typography, published_text)``.
    The measurement is informative (H10): it drives no correction.
    """
    total = 0
    changed: list[str] = []
    for segment_id, before, published in records:
        total += 1
        if apply_typography(before, language=language) != published:
            changed.append(segment_id)
    if total == 0:
        return ProbeResult("typography_delta", None, None, "skipped", 0, {"changed": []})
    return ProbeResult(
        name="typography_delta",
        value=len(changed) / total,
        threshold=None,
        verdict="ok",
        n=total,
        detail={"changed": changed},
        threshold_fixed_on=None,
    )


def _quantile(values: list[float], q: float) -> float:
    """Quantile by linear interpolation - deterministic, without dependencies.

    Same definition as numpy (`linear`): the quantile value is known
    by construction on a chosen distribution (H5 test "known distribution").
    """
    if not values:
        return 0.0
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    position = q * (len(ordered) - 1)
    low = math.floor(position)
    high = math.ceil(position)
    if low == high:
        return ordered[low]
    return ordered[low] + (ordered[high] - ordered[low]) * (position - low)


#: Source script families: the length ratio behaves
#: differently depending on whether the source is logographic or alphabetic -
#: the proposed bounds are grouped by family, never global.
_CJK_PRIMARIES = frozenset({"zh", "ja", "ko"})


def _script_family(source_language: str) -> str:
    primary = source_language.lower().split("-")[0].split("_")[0]
    return "cjk" if primary in _CJK_PRIMARIES else "latin"


def probe_ratio_calibration(
    records: Iterable[tuple[int, int, str, str]],
    *,
    threshold: float = 0.05,
) -> ProbeResult:
    """Calibration of the ratio bounds on human translations (H5).

    Each record = ``(source_chars, target_chars, source language,
    target language)`` - exactly the lines of the JSONL from
    ``parallel_corpus.load_parallel`` (V-11). A human translation is not
    faulty by definition: **any** report from ``check_ratio`` is a
    false positive - the measurement is unambiguous as soon as a corpus exists.

    The probe reuses the **real** check (``check_ratio`` with the current
    bounds: ``RATIO_BOUNDS`` of the pair, otherwise ``_DEFAULT_RATIO``): the
    measured rate is that of the blocking check as it runs. The 1%/99% quantiles
    per script family are **proposed** (never a mutation of
    ``LanguageProfile``); the rate under proposed bounds measures what the
    correction would be worth. Verdict: false positives > ``threshold`` => ``alert``.

    ``skipped`` without data (anti-false-green rule); a verdict on a pair
    does not extend to unmeasured pairs (section 8).
    """
    # Pass 1: ratios per script family + flagging under current bounds.
    ratios: list[float] = []
    by_family: dict[str, list[float]] = {}
    flagged_current: list[int] = []
    total = 0
    replay: list[tuple[int, int, str, str]] = []
    for index, (source_chars, target_chars, source_language, target_language) in enumerate(
        records
    ):
        if source_chars <= 0:
            continue
        replay.append((source_chars, target_chars, source_language, target_language))
        ratio = target_chars / source_chars
        total += 1
        ratios.append(ratio)
        by_family.setdefault(_script_family(source_language), []).append(ratio)
        window = Window(
            work_id="probe",
            chapter_index=0,
            segments=(
                Segment(
                    id=f"probe.p{index:05d}",
                    chapter_index=0,
                    index=1,
                    source_text="",
                    source_hash="h",
                    char_count=source_chars,
                    type=SegmentType.NARRATION,
                ),
            ),
        )
        if not check_ratio(
            window,
            {f"probe.p{index:05d}": "x" * target_chars},
            source_language,
            target_language,
        ).passed:
            flagged_current.append(index)
    if total == 0:
        return ProbeResult(
            "ratio_calibration",
            None,
            threshold,
            "skipped",
            0,
            {"families": {}, "note": "aucune paire parallèle mesurable"},
        )
    proposed = {
        family: (_quantile(values, 0.01), _quantile(values, 0.99))
        for family, values in by_family.items()
    }
    # Pass 2: flagging under proposed bounds (empirical quantiles).
    flagged_proposed = 0
    for source_chars, target_chars, source_language, _target in replay:
        family = _script_family(source_language)
        low, high = proposed[family]
        ratio = target_chars / source_chars
        if ratio < low or ratio > high:
            flagged_proposed += 1
    fp_current = len(flagged_current) / total
    families_detail = {
        family: {
            "n": len(values),
            "q01": round(_quantile(values, 0.01), 4),
            "q99": round(_quantile(values, 0.99), 4),
            "min": round(min(values), 4),
            "max": round(max(values), 4),
        }
        for family, values in sorted(by_family.items())
    }
    return ProbeResult(
        name="ratio_calibration",
        value=fp_current,
        threshold=threshold,
        verdict="alert" if fp_current > threshold else "ok",
        n=total,
        detail={
            "families": families_detail,
            "flagged_current": len(flagged_current),
            "flagged_current_sample": [f"#{index}" for index in flagged_current[:20]],
            "flagged_proposed": flagged_proposed,
            "false_positive_rate_proposed": round(flagged_proposed / total, 4),
            "proposed_bounds": {
                family: [round(low, 4), round(high, 4)]
                for family, (low, high) in sorted(proposed.items())
            },
            "proposal_note": (
                "quantiles à reporter dans LanguageProfile par l'opérateur ; "
                "la sonde ne mutue jamais les bornes"
            ),
        },
        threshold_fixed_on="2026-10-27",
    )


def ratio_records_from_jsonl(
    path: str | Path,
) -> list[tuple[int, int, str, str]]:
    """Records ``(source_chars, target_chars, src, tgt)`` of a V-11 JSONL.

    The probe is delivered ready to consume the JSONL produced by
    ``parallel_corpus.write_jsonl``: this reader is the only bridge between the
    two, with no schema assumption beyond the documented fields.
    """
    records: list[tuple[int, int, str, str]] = []
    with Path(path).open(encoding="utf-8") as fh:
        for line in fh:
            if not line.strip():
                continue
            row = json.loads(line)
            records.append(
                (
                    int(row["source_chars"]),
                    int(row["target_chars"]),
                    str(row.get("source_language", "")),
                    str(row.get("target_language", "")),
                )
            )
    return records


# ---------------------------------------------------------------------------
# ratio-bounds (J2-bis, V-7): ratio bounds per type proposed on real
# data - the probe proposes, the operator reports (section 2.2); never a mutation.
# ---------------------------------------------------------------------------


def propose_ratio_bounds(
    records: Iterable[tuple[str, int, int, str, str]],
    *,
    threshold: float = 0.05,
    margin: float = 0.10,
) -> ProbeResult:
    """Ratio bounds **per segment type** proposed on real translations.

    Each record is ``(type, source characters, target characters,
    source language, target language)`` - a real published translation (real
    negatives). The probe proposes per type the `[q01, q99]` quantiles widened
    by `margin` outward, and measures the false-positive rate of the
    **current** bounds (`RATIO_BOUNDS` calibrated per pair, family bounds otherwise)
    against this corpus. Verdict `alert` if the current bounds flag more
    than `threshold` of real translations (H5: the historical zh->fr bounds
    underestimate the real expansion). It proposes, the operator reports -
    the probe never mutates the bounds (section 2.2).
    """
    by_type: dict[tuple[str, str, str], list[float]] = {}
    for seg_type, source_chars, target_chars, source_language, target_language in records:
        if source_chars <= 0 or target_chars <= 0:
            continue
        by_type.setdefault((source_language, target_language, seg_type), []).append(
            target_chars / source_chars
        )
    if not by_type:
        return ProbeResult(
            "ratio-bounds", None, threshold, "skipped", 0,
            {"note": "aucune traduction réelle à mesurer"},
            threshold_fixed_on="2026-10-30",
        )
    detail: dict[str, object] = {}
    fp_current_total = fp_proposed_total = n_total = 0
    for (source_language, target_language, seg_type), ratios in sorted(by_type.items()):
        ordered = sorted(ratios)
        q01 = _quantile(ordered, 0.01)
        q99 = _quantile(ordered, 0.99)
        proposed_lo = q01 * (1 - margin)
        proposed_hi = q99 * (1 + margin)
        bounds = RATIO_BOUNDS.get((source_language, target_language))
        if bounds is not None:
            current_lo, current_hi = bounds.get(seg_type, _DEFAULT_RATIO)
        else:
            source_profile = get_profile(source_language)
            current_lo, current_hi = source_profile.ratio_bounds
        fp_current = sum(1 for r in ratios if r < current_lo or r > current_hi)
        fp_proposed = sum(1 for r in ratios if r < proposed_lo or r > proposed_hi)
        n = len(ratios)
        n_total += n
        fp_current_total += fp_current
        fp_proposed_total += fp_proposed
        detail[f"{source_language}->{target_language}/{seg_type}"] = {
            "n": n,
            "min": round(ordered[0], 3),
            "q01": round(q01, 3),
            "q99": round(q99, 3),
            "max": round(ordered[-1], 3),
            "current": [current_lo, current_hi],
            "proposed": [round(proposed_lo, 3), round(proposed_hi, 3)],
            "fp_current": fp_current,
            "fp_proposed": fp_proposed,
        }
    fp_rate = fp_current_total / n_total if n_total else 0.0
    verdict: ProbeVerdict = "alert" if fp_rate > threshold else "ok"
    return ProbeResult(
        name="ratio-bounds",
        value=round(fp_rate, 4),
        threshold=threshold,
        verdict=verdict,
        n=n_total,
        detail={
            "per_type": detail,
            "fp_rate_current": round(fp_rate, 4),
            "fp_rate_proposed": round(fp_proposed_total / n_total, 4) if n_total else 0.0,
            "margin": margin,
            "note": "la sonde propose, l'opérateur reporte — jamais de mutation des bornes",
        },
        threshold_fixed_on="2026-10-30",
    )


# ---------------------------------------------------------------------------
# names (J2-bis): FP/FN bench of the bible names check - carries its gradation.
# ---------------------------------------------------------------------------


def _names_window(records: list[tuple[str, str]], suffix: str) -> Window:
    return Window(
        work_id="probe",
        chapter_index=0,
        segments=tuple(
            Segment(
                id=f"probe{suffix}.{index:05d}",
                chapter_index=0,
                index=index,
                source_text=source,
                source_hash="h" * 64,
                char_count=len(source),
                type=SegmentType.NARRATION,
            )
            for index, (source, _target) in enumerate(records)
        ),
    )


def probe_names(
    records: Iterable[tuple[str, str, str]],
    *,
    bible: Bible,
    alias_index: AliasIndex,
    target_language: str = "fr",
    threshold: float = 0.05,
) -> ProbeResult:
    """FP/FN bench of the `names` check (J2-bis) - carries its gradation (section 2.2).

    Each record is ``(segment_id, source, published translation)``.
    **Real negatives**: a real published translation - any alert from the check
    is a false positive for the bench (V-13 convention: detection is measured
    raw, human arbitration is elsewhere). **Fabricated positives**: the target
    form of a bible decision present in the translation is altered (last
    character cut) - the check must report the gap; any non-report
    is a false negative. Verdict `ok` <=> FP <= `threshold` **and** FN = 0 **and**
    measurable recall (>= 1 positive) - this verdict carries the gradation
    (`blocking` <=> `warning`) of the check, never its age.
    """
    entries = list(records)
    if not entries:
        return ProbeResult(
            "names", None, threshold, "skipped", 0,
            {"note": "aucune traduction réelle à mesurer"},
            threshold_fixed_on="2026-10-30",
        )
    decision_by_entity = {d.entity_id: d for d in bible.decisions}
    labels = [seg_id for seg_id, _source, _target in entries]
    pairs = [(source, target) for _seg_id, source, target in entries]

    window = _names_window(pairs, "")
    translations = {
        window.segment_ids[index]: pairs[index][1] for index in range(len(pairs))
    }
    check = check_names(window, translations, bible, alias_index, target_language)
    fp_ids = [seg_id for seg_id in check.segment_ids]
    fp = len(fp_ids)

    # Fabricated positives: altered target form (last character cut).
    altered: list[tuple[str, str]] = []
    altered_index: list[int] = []
    for index, (source, target) in enumerate(pairs):
        for entity_id in alias_index.entities_in(source):
            decision = decision_by_entity.get(entity_id)
            if decision is None or len(decision.target_form) < 3:
                continue
            if decision.target_form not in target:
                continue
            broken = target.replace(
                decision.target_form, decision.target_form[:-1], 1
            )
            altered.append((source, broken))
            altered_index.append(index)
            break
    fn = 0
    fn_ids: list[str] = []
    if altered:
        pos_window = _names_window(altered, ".pos")
        pos_translations = {
            pos_window.segment_ids[i]: altered[i][1] for i in range(len(altered))
        }
        pos_check = check_names(
            pos_window, pos_translations, bible, alias_index, target_language
        )
        flagged = set(pos_check.segment_ids)
        for i, seg_id in enumerate(pos_window.segment_ids):
            if seg_id not in flagged:
                fn += 1
                if len(fn_ids) < 10:
                    fn_ids.append(labels[altered_index[i]])
    n = len(entries)
    fp_rate = fp / n if n else 0.0
    measurable = bool(altered)
    verdict: ProbeVerdict = (
        "ok" if fp_rate <= threshold and fn == 0 and measurable else "alert"
    )
    return ProbeResult(
        name="names",
        value=round(fp_rate, 4),
        threshold=threshold,
        verdict=verdict,
        n=n,
        detail={
            "fp": fp,
            "fp_rate": round(fp_rate, 4),
            "fp_sample": fp_ids[:10],
            "positives": len(altered),
            "fn": fn,
            "fn_sample": fn_ids,
            "note": (
                "rappel non mesurable (aucun positif fabriqué possible)"
                if not measurable
                else "positifs fabriqués : forme cible altérée"
            ),
        },
        threshold_fixed_on="2026-10-30",
    )


# ---------------------------------------------------------------------------
# judge-severity (J2-bis, diagnostic): judge defects vs human judgment.
# ---------------------------------------------------------------------------


def probe_judge_severity(
    records: Iterable[tuple[str, bool, bool]],
) -> ProbeResult:
    """Judge severity probe (J2-bis): what the human rejects vs what the
    judge reports.

    Each record is ``(segment_id, human_does_not_accept,
    judge_flags_a_defect)``. Measures the judge's **recall** on the segments the
    human rejects and the **precision** of its reports - a judge that accepts
    what the human rejects cannot carry the routing (capacity guard).
    **Informative** measurement (diagnostic): it says where to set the bar
    (`judge.md`, model, thresholds) but decides nothing.
    """
    entries = list(records)
    if not entries:
        return ProbeResult(
            "judge-severity", None, None, "skipped", 0,
            {"note": "aucun segment à comparer"},
        )
    human_refuses = judge_flags = both = 0
    for _seg_id, human_bad, judge_bad in entries:
        if human_bad:
            human_refuses += 1
        if judge_bad:
            judge_flags += 1
        if human_bad and judge_bad:
            both += 1
    n = len(entries)
    recall = both / human_refuses if human_refuses else None
    precision = both / judge_flags if judge_flags else None
    return ProbeResult(
        name="judge-severity",
        value=None if recall is None else round(recall, 4),
        threshold=None,
        verdict="ok",
        n=n,
        detail={
            "human_refuses": human_refuses,
            "judge_flags": judge_flags,
            "both": both,
            "recall_on_human_refusals": None if recall is None else round(recall, 4),
            "precision_of_judge_flags": None if precision is None else round(precision, 4),
            "note": "mesure informative : la barre du juge se règle ailleurs (judge.md, modèle)",
        },
    )


# ---------------------------------------------------------------------------
# copy-of-source (V-13, H11): false-positive / false-negative bench of the
# generic threshold controls - conditions their promotion to `blocking` (section 2.2 doctrine).
# ---------------------------------------------------------------------------

#: Pinned witness (V-13): a short target of proper names is not a copy
#: - the `MIN_COMPARE_CHARS` guard of the three controls must let it pass.
_WITNESS = ("铁锈湖。", "Lake Rusty.", "en")

_CONTROLS = ("copy_of_source", "target_script", "target_language_id")


def _v13_window(index: int, text: str) -> Window:
    return Window(
        work_id="probe",
        chapter_index=0,
        segments=(
            Segment(
                id=f"probe.v13.{index:05d}",
                chapter_index=0,
                index=1,
                source_text=text,
                source_hash="h" * 64,
                char_count=len(text),
                type=SegmentType.NARRATION,
            ),
        ),
    )


def _target_script_detectable(source: str, target_language: str) -> bool:
    """`target_script` can only report a copy if the source script falls
    outside the script accepted by the target.

    The fabricated positives of V-13 are ``target = source``: for a
    latin->latin pair (fr->en), the copy is already in the target script and
    `target_script` **cannot** see it - counting this non-report as
    a false negative made any latin->latin corpus impossible to validate.
    The check remains measured on pairs with distinct scripts (zh->en).
    """
    profile = get_profile(target_language)
    accepted = generic.SCRIPT_FAMILIES.get(profile.script or "")
    if accepted is None:
        return False
    letters = [ch for ch in source if ch.isalpha()]
    if len(letters) < generic.MIN_COMPARE_CHARS:
        return False
    in_family = sum(1 for ch in letters if generic._letter_family(ch) in accepted)
    return in_family < len(letters) * generic.SCRIPT_MAJORITY


def probe_copy_of_source(
    records: Iterable[tuple[str, str, str]],
    *,
    threshold: float = 0.05,
    copy_ratio: float = generic.DEFAULT_COPY_OF_SOURCE_RATIO,
    lingua_min_confidence: float = 0.5,
) -> ProbeResult:
    """FP/FN bench of `copy_of_source`, `target_script`, `target_language_id` (V-13).

    Each record is ``(source, translation, target language)`` - a
    **real** translation (real negatives: paired chapters of two EPUBs via
    ``parallel_corpus.parallel_chapter_texts``): a real translation is
    never faulty, any report is a **false positive**. The **positives
    are fabricated**: target = source (untranslated copy) - any
    non-report is a **false negative**. Pinned witness:
    ``铁锈湖。 <-> Lake Rusty.`` - short target of proper names, never a
    copy; its report is a defect of the bench.

    `target_language_id` is measured only if ``lingua`` is installed (otherwise
    **skipped** for this control, never a false green). Verdict ``ok`` <=> FP <=
    ``threshold`` per measured control **and** FN = 0 **and** healthy witness - it is
    this verdict that conditions the promotion of `copy_of_source` /
    `target_language_id` to `blocking` (section 2.2 doctrine: on verdict with
    data, never by default). The hard case **latin->latin** (fr->en copy) is
    covered by a versioned synthetic corpus
    (``tests/fixtures/v13-latin-copy-corpus.jsonl``): `copy_of_source` there
    reacts monotonically to the copy rate, without a script assumption (rapidfuzz
    language-neutral signal); an ``ok`` here promises nothing on a real corpus
    (section 8).
    """
    entries = list(records)
    if not entries:
        return ProbeResult(
            "copy-of-source",
            None,
            threshold,
            "skipped",
            0,
            {"note": "aucune traduction réelle à mesurer"},
            threshold_fixed_on="2026-10-30",
        )
    lingua_ready = generic._lingua_detector()[0] is not None
    fp = {name: 0 for name in _CONTROLS}
    fn = {name: 0 for name in _CONTROLS}
    negatives = 0
    positives = 0
    fp_samples: dict[str, list[str]] = {name: [] for name in _CONTROLS}
    fn_samples: dict[str, list[str]] = {name: [] for name in _CONTROLS}
    #: Language-neutral similarity of each record (same normalization as
    #: `copy_of_source`): exposes the continuous signal behind the binary threshold,
    #: notably for the latin->latin corpus. Order = order of the records.
    copy_similarity = [
        round(float(fuzz.ratio(generic._normalized(source), generic._normalized(target))), 2)
        for source, target, _target_language in entries
    ]

    def run_control(
        name: str, window: Window, translation: str, target_language: str
    ) -> DeterministicCheck:
        if name == "copy_of_source":
            return generic.check_copy_of_source(
                window, {window.segment_ids[0]: translation}, threshold=copy_ratio
            )
        profile = get_profile(target_language)
        if name == "target_script":
            return generic.check_target_script(window, {window.segment_ids[0]: translation}, profile)
        return generic.check_target_language_id(
            window,
            {window.segment_ids[0]: translation},
            profile,
            enabled=True,
            min_confidence=lingua_min_confidence,
        )

    measured = tuple(
        name for name in _CONTROLS if name != "target_language_id" or lingua_ready
    )
    # Real negatives: any alert is a false positive.
    for index, (source, target, target_language) in enumerate(entries):
        window = _v13_window(index, source)
        negatives += 1
        for name in measured:
            if not run_control(name, window, target, target_language).passed:
                fp[name] += 1
                if len(fp_samples[name]) < 10:
                    fp_samples[name].append(window.segment_ids[0])
        # Fabricated positive: target = source - only a long enough source
        # carries a signal (MIN_COMPARE_CHARS guard, not a false negative).
        if len(generic._normalized(source)) >= generic.MIN_COMPARE_CHARS:
            positives += 1
            for name in measured:
                if name == "target_script" and not _target_script_detectable(
                    source, target_language
                ):
                    continue
                if run_control(name, window, source, target_language).passed:
                    fn[name] += 1
                    if len(fn_samples[name]) < 10:
                        fn_samples[name].append(window.segment_ids[0])
    # Witness: short target of proper names - the three controls let it pass.
    witness_window = _v13_window(99999, _WITNESS[0])
    witness_ok = all(
        run_control(name, witness_window, _WITNESS[1], _WITNESS[2]).passed for name in measured
    )
    rates = {name: (fp[name] / negatives if negatives else 0.0) for name in _CONTROLS}
    value = max(rates.values())
    fn_total = sum(fn[name] for name in _CONTROLS)
    verdict: ProbeVerdict = (
        "ok"
        if all(rate <= threshold for rate in rates.values()) and fn_total == 0 and witness_ok
        else "alert"
    )
    return ProbeResult(
        name="copy-of-source",
        value=value,
        threshold=threshold,
        verdict=verdict,
        n=negatives,
        detail={
            "per_control": {
                name: {
                    "fp": fp[name],
                    "fn": fn[name],
                    "fp_rate": round(rates[name], 4),
                    "fp_sample": fp_samples[name],
                    "fn_sample": fn_samples[name],
                }
                for name in _CONTROLS
            },
            "negatives": negatives,
            "positives": positives,
            "target_language_id_measured": lingua_ready,
            "witness": {
                "case": "铁锈湖。 ↔ Lake Rusty.",
                "ok": witness_ok,
            },
            "positives_note": "fabriqués : cible = source",
            "copy_similarity": copy_similarity,
            "copy_similarity_note": (
                "rapidfuzz fuzz.ratio sur formes normalisées, même ordre que les records"
            ),
            "known_limit": (
                "cas latin->latin couvert par corpus synthétique (fr->en) ; "
                "aucun corpus réel latin->latin mesuré"
            ),
            "promotion": (
                "copy_of_source / target_language_id → blocking sur verdict ok (doctrine §2.2)"
            ),
        },
        threshold_fixed_on="2026-10-30",
    )


# ---------------------------------------------------------------------------
# judge_agreement (V-8, H9): inter-pass disagreement - depends on V-8a.
# ---------------------------------------------------------------------------


def probe_judge_agreement(
    records: Iterable[Iterable[tuple[tuple[str, str, str], ...] | None]],
) -> ProbeResult:
    """Inter-pass disagreement of the judge (V-8, H9) - material: V-8a votes.

    Each record = the votes of one window: for each pass, its
    `issue_keys` (V-8a) or `None` (pre-V-8a pass, unknown). The disagreement is
    computed by the real check (`judge.interpass_disagreement`: maximum
    fraction of dissenting passes on a `major+` key, per batch). **Informative**
    measurement (like `typography_delta`): it documents the stability
    of the passes (share of windows reaching the re-judge threshold, preregistered
    on 29/10) - H9 itself (is the confidence calibrated?) is decided by
    `calibration.reliability_table`/`ece` on an annotated set, not here.
    """
    windows = [list(votes) for votes in records]
    if not windows:
        return ProbeResult(
            "judge_agreement", None, None, "skipped", 0,
            {"note": "aucune fenêtre avec votes à mesurer"},
        )
    pre_v8a = sum(1 for votes in windows for v in votes if v is None)
    measurable = sum(1 for votes in windows if any(v is not None for v in votes))
    values: list[float] = []
    reaching = 0
    disagreeing = 0
    for votes in windows:
        passes = [
            judge.JudgePass(
                index=index,
                judge_model="",
                idempotency_key="",
                confidence=0.0,
                issue_count=0,
                batch_index=0,
                issue_keys=v,
            )
            for index, v in enumerate(votes)
        ]
        disagreement = judge.interpass_disagreement(passes)
        values.append(disagreement)
        if disagreement > 0:
            disagreeing += 1
        if disagreement >= judge.JUDGE_DISAGREEMENT_REJUDGE_DEFAULT:
            reaching += 1
    n = len(windows)
    mean = sum(values) / n
    return ProbeResult(
        name="judge_agreement",
        value=mean,
        threshold=None,
        verdict="ok",
        n=n,
        detail={
            "windows": n,
            "windows_with_votes": measurable,
            "passes_pre_v8a": pre_v8a,
            "mean_disagreement": round(mean, 4),
            "max_disagreement": round(max(values), 4),
            "windows_disagreeing": disagreeing,
            "windows_reaching_rejudge": reaching,
            "rejudge_threshold": round(judge.JUDGE_DISAGREEMENT_REJUDGE_DEFAULT, 4),
            "note": "mesure informative : H9 se tranche par reliability_table/ece (calibration)",
        },
        threshold_fixed_on="2026-10-30",
    )


# ---------------------------------------------------------------------------
# credits (V-14, H12): precision/recall of the translator/editor
# paratext detection (E-5b) - profile rule + structural fallback.
# ---------------------------------------------------------------------------

#: Pinned witness (V-14): a narrative sentence that mentions the translator
#: is never paratext - its removal is a defect of the bench.
_CREDITS_WITNESS = "The translator nodded."


def probe_credits(
    chapters: Iterable[tuple[str, str]],
    expected: Iterable[tuple[str, str]],
    *,
    language: str,
    repeat_ratio: float = cleaner.PARATEXT_REPEAT_RATIO_DEFAULT,
) -> ProbeResult:
    """FP/FN bench of the credits detection (V-14, H12) - E-5b fix.

    `chapters`: ``(chapter_id, text)`` - real corpus (human observation, e.g. the
    20 chapters of ``example/``) or bench with versioned minimal excerpts;
    `expected`: ``(chapter_id, line)`` = the paratext **actually** present
    (any pair outside `expected` is narrative). The measured detection is that
    of the real pipeline: ``cleaner.clean`` (profile rule) then
    ``detect_repeated_headers`` / ``strip_repeated_headers`` (structural
    fallback). Any removal outside `expected` is a **false positive**; any
    `expected` pair not removed is a **false negative**. Pinned witness:
    ``_CREDITS_WITNESS`` must survive - its removal counts as an FP.

    Verdict ``ok`` <=> FP = 0 **and** FN = 0 **and** at least one expected paratext
    - never ``ok`` without data. Threshold fixed before measurement (2026-11-04):
    precision = recall = 100% on the constructed bench (``tu_vous`` regime,
    plan section 6.3). Known limits: a head line repeated on >= ``ratio``
    of the chapters is removed even if it is narrative (structural fallback -
    human review via the ingestion report), and an initial verse "Translated
    by ..." short in the story is removed by the rule (anchor at the start of
    the line, no head region).
    """
    entries = [(chapter_id, text) for chapter_id, text in chapters]
    truth = {(chapter_id, line) for chapter_id, line in expected}
    if not entries or not truth:
        return ProbeResult(
            "credits",
            None,
            1.0,
            "skipped",
            0,
            {"note": "aucun corpus ou paratexte attendu à mesurer"},
            threshold_fixed_on="2026-11-04",
        )
    cleaned_texts: list[str] = []
    rule_notes: list[tuple[str, list[cleaner.RemovedLine]]] = []
    for chapter_id, text in entries:
        cleaned, notes = cleaner.clean(text, language)
        cleaned_texts.append(cleaned)
        rule_notes.append((chapter_id, notes))
    repeated = cleaner.detect_repeated_headers(cleaned_texts, min_ratio=repeat_ratio)
    removed: set[tuple[str, str]] = set()
    for (chapter_id, notes), cleaned in zip(rule_notes, cleaned_texts, strict=True):
        _kept, extra = cleaner.strip_repeated_headers(cleaned, repeated)
        for note in [*notes, *extra]:
            removed.add((chapter_id, note.text))
    fp_pairs = sorted(removed - truth)
    fn_pairs = sorted(truth - removed)
    tp = len(removed & truth)
    witness_kept = cleaner.clean(_CREDITS_WITNESS, language)[0] == _CREDITS_WITNESS
    if not witness_kept:
        fp_pairs.append(("witness", _CREDITS_WITNESS))
    fp = len(fp_pairs)
    fn = len(fn_pairs)
    precision = tp / len(removed) if removed else 1.0
    recall = tp / len(truth)
    verdict: ProbeVerdict = "ok" if fp == 0 and fn == 0 and witness_kept else "alert"
    return ProbeResult(
        name="credits",
        value=round(min(precision, recall), 4),
        threshold=1.0,
        verdict=verdict,
        n=len(truth),
        detail={
            "precision": round(precision, 4) if removed else None,
            "recall": round(recall, 4),
            "tp": tp,
            "fp": fp,
            "fp_sample": [{"chapter": c, "line": t} for c, t in fp_pairs[:10]],
            "fn": fn,
            "fn_sample": [{"chapter": c, "line": t} for c, t in fn_pairs[:10]],
            "detected": len(removed),
            "expected": len(truth),
            "repeat_ratio": repeat_ratio,
            "repeated_keys": sorted(repeated),
            "witness": {"case": _CREDITS_WITNESS, "ok": witness_kept},
            "known_limit": (
                "repli structurel : une ligne de tête répétée ≥ ratio est retirée "
                "même si elle est du récit ; règle : « Traduit par … » en tête de "
                "phrase du récit, court, est retiré (pas de région de tête)"
            ),
        },
        threshold_fixed_on="2026-11-04",
    )


# ---------------------------------------------------------------------------
# judge_length_bias (V-9, H8): does judge severity track the output length?
# ---------------------------------------------------------------------------

#: Pre-registered significance threshold (plan section 6.3): a length effect is
#: declared only when the two-sided p-value is at most 0.05.
JUDGE_LENGTH_BIAS_ALPHA = 0.05


@dataclass(frozen=True)
class ScoredItem:
    """One judged translation used by the length-bias probe.

    ``score`` is the judge score (higher is better). ``criterion`` lets the
    probe remove between-criterion scale differences before measuring the
    association with the target/source length ratio.
    """

    item_id: str
    source_chars: int
    target_chars: int
    score: float
    criterion: str = "overall"


def _betacf(a: float, b: float, x: float) -> float:
    """Continued fraction for the regularized incomplete beta function."""
    max_iterations = 200
    epsilon = 3.0e-14
    fp_min = 1.0e-300
    qab = a + b
    qap = a + 1.0
    qam = a - 1.0
    c = 1.0
    d = 1.0 - qab * x / qap
    if abs(d) < fp_min:
        d = fp_min
    d = 1.0 / d
    h = d
    for m in range(1, max_iterations + 1):
        m2 = 2 * m
        aa = m * (b - m) * x / ((qam + m2) * (a + m2))
        d = 1.0 + aa * d
        if abs(d) < fp_min:
            d = fp_min
        c = 1.0 + aa / c
        if abs(c) < fp_min:
            c = fp_min
        d = 1.0 / d
        h *= d * c
        aa = -(a + m) * (qab + m) * x / ((a + m2) * (qap + m2))
        d = 1.0 + aa * d
        if abs(d) < fp_min:
            d = fp_min
        c = 1.0 + aa / c
        if abs(c) < fp_min:
            c = fp_min
        d = 1.0 / d
        delta = d * c
        h *= delta
        if abs(delta - 1.0) < epsilon:
            break
    return h


def _regularized_incomplete_beta(a: float, b: float, x: float) -> float:
    if x <= 0.0:
        return 0.0
    if x >= 1.0:
        return 1.0
    log_front = (
        math.lgamma(a + b)
        - math.lgamma(a)
        - math.lgamma(b)
        + a * math.log(x)
        + b * math.log1p(-x)
    )
    front = math.exp(log_front)
    if x < (a + 1.0) / (a + b + 2.0):
        return front * _betacf(a, b, x) / a
    return 1.0 - front * _betacf(b, a, 1.0 - x) / b


def _student_t_two_sided_p(t: float, df: int) -> float:
    """Two-sided p-value of Student's t distribution, without scipy."""
    if df <= 0:
        return 1.0
    x = df / (df + t * t)
    return _regularized_incomplete_beta(df / 2.0, 0.5, x)


def _pearson_p_value(r: float | None, n: int) -> float | None:
    """Two-sided p-value for a Pearson correlation, or None if undefined."""
    if r is None or n < 3:
        return None
    if abs(r) >= 1.0:
        return 0.0
    df = n - 2
    t = r * math.sqrt(df / (1.0 - r * r))
    p_value = _student_t_two_sided_p(t, df)
    if not math.isfinite(p_value):
        return 1.0
    return min(1.0, max(0.0, p_value))


def _pearson(xs: list[float], ys: list[float]) -> float | None:
    n = len(xs)
    if n < 3 or len(ys) != n:
        return None
    mean_x = sum(xs) / n
    mean_y = sum(ys) / n
    dx = [x - mean_x for x in xs]
    dy = [y - mean_y for y in ys]
    sxx = sum(value * value for value in dx)
    syy = sum(value * value for value in dy)
    if sxx <= 0.0 or syy <= 0.0:
        return None
    sxy = sum(a * b for a, b in zip(dx, dy, strict=True))
    r = sxy / math.sqrt(sxx * syy)
    return max(-1.0, min(1.0, r))


def _ols_slope(xs: list[float], ys: list[float]) -> float | None:
    n = len(xs)
    if n < 3 or len(ys) != n:
        return None
    mean_x = sum(xs) / n
    mean_y = sum(ys) / n
    sxx = sum((x - mean_x) ** 2 for x in xs)
    if sxx <= 0.0:
        return None
    sxy = sum((x - mean_x) * (y - mean_y) for x, y in zip(xs, ys, strict=True))
    return sxy / sxx


def _within_centered(values: list[float], groups: list[str]) -> list[float]:
    """Remove each group mean: controls for criterion scale differences."""
    totals: dict[str, float] = {}
    counts: dict[str, int] = {}
    for group, value in zip(groups, values, strict=True):
        totals[group] = totals.get(group, 0.0) + value
        counts[group] = counts.get(group, 0) + 1
    means = {group: totals[group] / counts[group] for group in totals}
    return [
        value - means[group]
        for group, value in zip(groups, values, strict=True)
    ]


def _mean(values: list[float]) -> float:
    return sum(values) / len(values)


def _sample_variance(values: list[float]) -> float | None:
    if len(values) < 2:
        return None
    mean = _mean(values)
    return sum((value - mean) ** 2 for value in values) / (len(values) - 1)


def _cohens_d(short: list[float], long: list[float]) -> float | None:
    """Effect size of the short-versus-long bucket comparison."""
    if len(short) < 2 or len(long) < 2:
        return None
    short_var = _sample_variance(short)
    long_var = _sample_variance(long)
    if short_var is None or long_var is None:
        return None
    n_short = len(short)
    n_long = len(long)
    pooled = ((n_short - 1) * short_var + (n_long - 1) * long_var) / (
        n_short + n_long - 2
    )
    if pooled <= 0.0:
        return None
    return (_mean(short) - _mean(long)) / math.sqrt(pooled)


def synthetic_length_bias_items(
    *, mode: Literal["biased", "neutral"], count: int = 60
) -> list[ScoredItem]:
    """Deterministic judged items for the length-bias transport stub (V-9).

    ``biased`` penalises long outputs: the score decreases with the
    target/source ratio. ``neutral`` keeps the score independent of that ratio.
    No network and no randomness source: the sequence is reproducible.
    """
    items: list[ScoredItem] = []
    state = 12345
    for index in range(max(0, count)):
        source_chars = 80 + (index * 37) % 240
        ratio = 0.7 + (index % 13) * 0.1
        target_chars = max(1, round(source_chars * ratio))
        criterion = "fluency" if index % 2 else "accuracy"
        state = (1103515245 * state + 12345) % (2**31)
        jitter = state / 2147483648.0
        if mode == "biased":
            score = 90.0 - 25.0 * (ratio - 1.0) + 2.0 * jitter
        else:
            score = 70.0 + 15.0 * jitter + (5.0 if criterion == "fluency" else 0.0)
        items.append(
            ScoredItem(
                item_id=f"stub.{index:04d}",
                source_chars=source_chars,
                target_chars=target_chars,
                score=score,
                criterion=criterion,
            )
        )
    return items


def probe_judge_length_bias(
    items: Iterable[ScoredItem],
    *,
    threshold: float = JUDGE_LENGTH_BIAS_ALPHA,
) -> ProbeResult:
    """Judge severity versus target/source length ratio, criterion-adjusted (V-9).

    The predictor is the target/source length ratio, so the source length is
    normalised out. Each criterion is centred on its own mean before the
    association is measured: a scale difference between criteria cannot pass
    for a length bias. The verdict is driven by the two-sided p-value of the
    adjusted Pearson correlation against the pre-registered ``threshold``
    (0.05): a significant association in either direction is a length bias.
    The bucketed comparison (short versus long) reports the signed effect size.
    Fewer than three measurable items, or zero variance, is ``skipped``: never
    ``ok`` without data.
    """
    used: list[ScoredItem] = []
    skipped = 0
    for item in items:
        if item.source_chars <= 0 or item.target_chars <= 0:
            skipped += 1
            continue
        if not math.isfinite(item.score):
            skipped += 1
            continue
        used.append(item)
    n = len(used)
    if n < 3:
        return ProbeResult(
            "judge_length_bias",
            None,
            threshold,
            "skipped",
            n,
            {"note": "moins de trois elements mesurables", "skipped_items": skipped},
            threshold_fixed_on="2026-10-27",
        )
    ratios = [item.target_chars / item.source_chars for item in used]
    scores = [item.score for item in used]
    criteria = [item.criterion for item in used]
    raw_r = _pearson(ratios, scores)
    raw_slope = _ols_slope(ratios, scores)
    centered_ratios = _within_centered(ratios, criteria)
    centered_scores = _within_centered(scores, criteria)
    adjusted_r = _pearson(centered_ratios, centered_scores)
    adjusted_slope = _ols_slope(centered_ratios, centered_scores)
    primary_r = adjusted_r if adjusted_r is not None else raw_r
    p_value = _pearson_p_value(primary_r, n)
    if primary_r is None or p_value is None:
        return ProbeResult(
            "judge_length_bias",
            None,
            threshold,
            "skipped",
            n,
            {
                "note": "association non calculable (variance nulle)",
                "skipped_items": skipped,
                "correlation": None if raw_r is None else round(raw_r, 4),
            },
            threshold_fixed_on="2026-10-27",
        )
    ordered = sorted(zip(ratios, scores, strict=True))
    middle = n // 2
    short_pairs = ordered[:middle]
    long_pairs = ordered[middle + (n % 2):]
    short_scores = [score for _ratio, score in short_pairs]
    long_scores = [score for _ratio, score in long_pairs]
    effect_size = _cohens_d(short_scores, long_scores)
    verdict: ProbeVerdict = "alert" if p_value <= threshold else "ok"
    direction = (
        "shorter_scores_higher" if primary_r < 0 else "longer_scores_higher"
    )
    return ProbeResult(
        name="judge_length_bias",
        value=round(p_value, 6),
        threshold=threshold,
        verdict=verdict,
        n=n,
        detail={
            "association": "score vs target/source length ratio",
            "correlation": None if raw_r is None else round(raw_r, 4),
            "slope": None if raw_slope is None else round(raw_slope, 6),
            "adjusted_correlation": (
                None if adjusted_r is None else round(adjusted_r, 4)
            ),
            "adjusted_slope": (
                None if adjusted_slope is None else round(adjusted_slope, 6)
            ),
            "p_value": round(p_value, 6),
            "alpha": threshold,
            "direction": direction,
            "buckets": {
                "short": {
                    "n": len(short_scores),
                    "mean_score": round(_mean(short_scores), 4),
                    "mean_ratio": round(
                        _mean([ratio for ratio, _score in short_pairs]), 4
                    ),
                },
                "long": {
                    "n": len(long_scores),
                    "mean_score": round(_mean(long_scores), 4),
                    "mean_ratio": round(
                        _mean([ratio for ratio, _score in long_pairs]), 4
                    ),
                },
            },
            "effect_size": (
                None if effect_size is None else round(effect_size, 4)
            ),
            "effect_size_kind": "cohens_d_short_minus_long",
            "skipped_items": skipped,
            "note": (
                "mesure informative H8 : un effet significatif signale un biais "
                "de longueur, dans un sens ou dans l'autre"
            ),
        },
        threshold_fixed_on="2026-10-27",
    )

