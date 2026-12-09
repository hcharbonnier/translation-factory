"""QA routing (invariant 5): accepted / flagged / targeted repair.

Rules:
- any **blocking** deterministic check in failure -> `repair` (objective defect);
  a **warning** failure (uncalibrated check) never repairs: it signals
  (`flagged`) - never a rewrite triggered by an uncalibrated check (batch B-6);
- the judge is **advisory** (D-J30): a `critical` or `major` defect of the judge
  signals (`flagged`), it never triggers a repair;
- low judge confidence or too many `minor` defects -> `flagged` (score kept);
- otherwise -> `accepted`.

The `flagged` implies no human: it is a comparison datum (invariant 5).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING

from factory.models.qa import (
    CheckSeverity,
    DeterministicCheck,
    JudgeResult,
    QaIssue,
    QaSeverity,
    RoutingDecision,
)

if TYPE_CHECKING:
    from factory.config import Settings

#: **Pre-registered** fallback values (27/10/2026). The effective thresholds
#: come from the typed settings (`config.Settings`, database); without an available
#: setting, routing falls back on these constants - same values.
CONFIDENCE_THRESHOLD = 0.6
MINOR_ISSUE_THRESHOLD = 3

#: Standard MQM weight (batch B-2): the penalty is an MQM point count,
#: no longer a bespoke severity x confidence blend. `cosmetic` costs nothing
#: (rating kept, without effect on the score). **Fallback** values: the
#: effective weights come from the typed settings (`mqm_weight_*`).
MQM_SEVERITY_WEIGHT: dict[QaSeverity, float] = {
    QaSeverity.CRITICAL: 25.0,
    QaSeverity.MAJOR: 5.0,
    QaSeverity.MINOR: 1.0,
    QaSeverity.COSMETIC: 0.0,
}

#: Reference volume for normalization: the penalty density is
#: expressed in **MQM points per 100 source units** (words in alphabetic,
#: characters in CJK - `count_source_units`).
SCORE_REFERENCE_UNITS = 100

#: Failure threshold: MQM point density per 100 source units from
#: which the score drops to 0. **Fixed before measurement** (quality plan B-2);
#: recalibrated by `evaluation/calibration.py` on an annotated set, which changes
#: `SCORE_VERSION` (never a comparison between two score versions).
MQM_FAIL_THRESHOLD = 10.0

#: Version of the score protocol written in `qa_results.score_version`:
#: `None` = historical score (confidence x severity blend, window);
#: `"mqm1-window"` = MQM normalized by the source volume of the window (B-2);
#: `"mqm1-segment"` = MQM normalized by the source volume **of the segment** (B-3).
#: Never a comparison between two versions (quality plan section 6.1).
SCORE_VERSION = "mqm1-window"
SEGMENT_SCORE_VERSION = "mqm1-segment"


def _effective_settings(settings: Settings | None) -> Settings | None:
    """Provided settings, otherwise the application ones; `None` if unavailable."""
    if settings is not None:
        return settings
    try:
        from factory.config import get_settings

        return get_settings()
    except Exception:
        return None


def _setting_value[T](settings: Settings | None, name: str, fallback: T) -> T:
    """Value of a setting, or `fallback` if the setting is absent."""
    if settings is None:
        return fallback
    value = getattr(settings, name, None)
    return fallback if value is None else value


def severity_weights(settings: Settings | None = None) -> dict[QaSeverity, float]:
    """Effective MQM weights, read from the settings (fallback constants)."""
    resolved = _effective_settings(settings)
    return {
        QaSeverity.CRITICAL: float(
            _setting_value(
                resolved,
                "mqm_weight_critical",
                MQM_SEVERITY_WEIGHT[QaSeverity.CRITICAL],
            )
        ),
        QaSeverity.MAJOR: float(
            _setting_value(resolved, "mqm_weight_major", MQM_SEVERITY_WEIGHT[QaSeverity.MAJOR])
        ),
        QaSeverity.MINOR: float(
            _setting_value(resolved, "mqm_weight_minor", MQM_SEVERITY_WEIGHT[QaSeverity.MINOR])
        ),
        QaSeverity.COSMETIC: float(
            _setting_value(
                resolved,
                "mqm_weight_cosmetic",
                MQM_SEVERITY_WEIGHT[QaSeverity.COSMETIC],
            )
        ),
    }


def count_source_units(text: str, *, is_cjk: bool) -> int:
    """Source volume: characters (excluding spaces) for CJK, words elsewhere.

    Unit per profile (`LanguageProfile.is_cjk`, quality plan B-2) - no
    per-language-pair rule.
    """
    if is_cjk:
        return sum(1 for ch in text if not ch.isspace())
    return len(text.split())


def route(
    deterministic: list[DeterministicCheck],
    judge: JudgeResult | None,
    *,
    confidence_threshold: float | None = None,
    minor_issue_threshold: int | None = None,
    settings: Settings | None = None,
) -> RoutingDecision:
    """Decide the routing of a candidate translation from the QA results.

    `confidence_threshold` and `minor_issue_threshold` are configurable for
    calibration (C2.1, `evaluation/calibration.py`); failing that, the values
    come from `settings` (typed settings in the database), themselves failing that
    the pre-registered constants of this module.
    """
    resolved = _effective_settings(settings)
    if confidence_threshold is None:
        confidence_threshold = float(
            _setting_value(resolved, "confidence_threshold", CONFIDENCE_THRESHOLD)
        )
    if minor_issue_threshold is None:
        minor_issue_threshold = int(
            _setting_value(resolved, "minor_issue_threshold", MINOR_ISSUE_THRESHOLD)
        )
    if any(
        not c.passed and c.severity == CheckSeverity.BLOCKING for c in deterministic
    ):
        return RoutingDecision.REPAIR
    if judge is not None:
        if any(i.severity in (QaSeverity.CRITICAL, QaSeverity.MAJOR) for i in judge.issues):
            # D-J30: the judge is advisory - a major defect signals, it
            # never triggers a repair (only the blocking deterministic part repairs).
            return RoutingDecision.FLAGGED
        if judge.confidence < confidence_threshold:
            return RoutingDecision.FLAGGED
        minor = sum(1 for i in judge.issues if i.severity == QaSeverity.MINOR)
        if minor > minor_issue_threshold:
            return RoutingDecision.FLAGGED
    if any(not c.passed for c in deterministic):
        # Only `warning` failures: signaled, never repaired (B-6).
        return RoutingDecision.FLAGGED
    return RoutingDecision.ACCEPTED


def repair_targets(
    window_ids: Sequence[str],
    issues: Sequence[QaIssue],
    checks: Sequence[DeterministicCheck],
    *,
    risk_segments: Sequence[str] = (),
) -> list[str]:
    """**Localized** repair targets (F-6): never the whole window.

    Only the **failing deterministic checks** can target a
    repair (D-J30): the judge issues are advisory and never enter
    the targets.

    - the suspects named by the failing checks are the targets
      (unchanged behavior);
    - without a named suspect, a deterministic failure is attributed to the
      deterministic **probable loci** - the at-risk segments of the scene analysis
      present in the window (declared before translation; the attribution never
      relaunches an LLM call);
    - without a locus: the defect degrades to `warning`: the list is **empty**, the
      window publishes `flagged` with its score, without repair (never a
      systematic rewrite - invariant 5).
    """
    window_set = set(window_ids)
    named = {
        sid for c in checks if not c.passed for sid in c.segment_ids if sid in window_set
    }
    if named:
        return sorted(named)
    # A deterministic failure without a named segment: probable loci, otherwise warning.
    # The judge issues (`issues`) are ignored: advisory opinion only.
    if any(not c.passed for c in checks):
        risk = set(risk_segments)
        return [sid for sid in window_ids if sid in risk]
    return []


def segment_statuses(
    segment_ids: Sequence[str],
    deterministic: list[DeterministicCheck],
    judge: JudgeResult | None,
    *,
    settings: Settings | None = None,
) -> dict[str, RoutingDecision]:
    """**Per-segment** verdict (batch B-3): `accepted` or `flagged`, never `repair`.

    A segment is `accepted` if it has no `major+` issue, is not suspected by
    any deterministic check, and remains below the `minor` threshold
    (`minor_issue_threshold`, typed setting - constant as fallback); otherwise
    `flagged`. A deterministic failure **without a
    named suspect** flags the whole window, and an unfavorable **window**
    verdict (`route`: low confidence...) **without any localizable signal**
    likewise flags the whole window: no segment publishes itself
    `accepted` under a `flagged`/`repair` window verdict (graduation B-6) -
    the window then remains doubtful as a whole, and second chance takes it
    back as before B-3. A **localized** signal (even `minor`) doubts only
    its segment: the segments without a signal remain `accepted`. The window
    verdict remains an aggregate for repair routing (`route`): `repair` does
    not exist at the segment level (B-3 section 4).
    """
    flagged_all = any(not c.passed and not c.segment_ids for c in deterministic)
    minor_limit = int(
        _setting_value(
            _effective_settings(settings), "minor_issue_threshold", MINOR_ISSUE_THRESHOLD
        )
    )
    statuses: dict[str, RoutingDecision] = {
        sid: (RoutingDecision.FLAGGED if flagged_all else RoutingDecision.ACCEPTED)
        for sid in segment_ids
    }
    for check in deterministic:
        if check.passed:
            continue
        for sid in check.segment_ids:
            if sid in statuses:
                statuses[sid] = RoutingDecision.FLAGGED
    localized = False
    if judge is not None:
        minors: dict[str, int] = {}
        for issue in judge.issues:
            if issue.segment_id not in statuses:
                continue
            localized = True
            if issue.severity in (QaSeverity.CRITICAL, QaSeverity.MAJOR):
                statuses[issue.segment_id] = RoutingDecision.FLAGGED
            elif issue.severity == QaSeverity.MINOR:
                minors[issue.segment_id] = minors.get(issue.segment_id, 0) + 1
        for sid, count in minors.items():
            if count > minor_limit:
                statuses[sid] = RoutingDecision.FLAGGED
    if (
        all(st == RoutingDecision.ACCEPTED for st in statuses.values())
        and not localized
        and route(deterministic, judge, settings=settings) != RoutingDecision.ACCEPTED
    ):
        statuses = {sid: RoutingDecision.FLAGGED for sid in segment_ids}
    return statuses


def score(
    judge: JudgeResult | None,
    *,
    source_units: int | None = None,
    weights: Mapping[QaSeverity, float] | None = None,
    fail_threshold: float | None = None,
    settings: Settings | None = None,
) -> float:
    """Normalized MQM score 0->1 (batch B-2): 1 - penalty density / failure threshold.

    `penalty = SUM weight(severity)` (MQM weights, typed settings - constant as
    fallback), normalized by the source volume (`source_units`; without a provided
    volume, reference `SCORE_REFERENCE_UNITS`), expressed in points per
    `SCORE_REFERENCE_UNITS` units then bounded by the failure threshold
    (`fail_threshold`, typed setting `mqm_fail_threshold` as fallback). The
    judge `confidence` **no longer** enters the score: it is a separate
    signal (`route`, review). Signature kept: a `score(judge)` call
    remains valid (normalization on nominal volume).
    """
    if judge is None:
        return 1.0
    resolved = _effective_settings(settings)
    effective_weights = (
        weights if weights is not None else severity_weights(resolved)
    )
    limit = (
        float(fail_threshold)
        if fail_threshold is not None
        else float(_setting_value(resolved, "mqm_fail_threshold", MQM_FAIL_THRESHOLD))
    )
    penalty = sum(effective_weights[i.severity] for i in judge.issues)
    units = source_units if source_units is not None and source_units > 0 else SCORE_REFERENCE_UNITS
    density = penalty * SCORE_REFERENCE_UNITS / units
    return max(0.0, min(1.0, 1.0 - min(1.0, density / limit)))


#: Preference rank between two candidate translations of a window:
#: `accepted` > `flagged` > `repair` (a verdict that still requests a repair
#: is the worst of the three: it is not even publishable as-is).
_DECISION_RANK: dict[RoutingDecision, int] = {
    RoutingDecision.REPAIR: 0,
    RoutingDecision.FLAGGED: 1,
    RoutingDecision.ACCEPTED: 2,
}


def is_better(
    decision: RoutingDecision,
    candidate_score: float | None,
    baseline: RoutingDecision,
    baseline_score: float | None,
    *,
    candidate_accepted: int,
    baseline_accepted: int,
    min_gain: float = 0.0,
) -> bool:
    """Is a candidate better than the reference candidate (second chance)?

    Selection rule: keep the **best** candidate, never against the
    judge verdict. Order: `accepted` > `flagged` > `repair`; at equal decision,
    the **number of `accepted` segments** (B-3, finding T8: a candidate
    that improves 1 segment and degrades 5 is not better); then the score
    must exceed the reference by at least `min_gain` (at zero gain, any
    strict improvement suffices). At strict equality, `False`: the reference
    candidate (the first translated) is kept - second chance is retained
    only if it **improves** something (status quo otherwise).

    A `None` score means **judge unavailable** (never a fabricated `1.0`): an
    unscored candidate cannot be proven better than a **scored** reference
    - the reference is kept (otherwise an unscored deterministic `accepted`
    would replace a judged `flagged` and lose its defects). When both
    scores are `None`, the decision and the accepted count remain the only
    tie-breakers, and a strict equality keeps the reference.
    """
    if candidate_score is None and baseline_score is not None:
        return False
    rank = _DECISION_RANK[decision] - _DECISION_RANK[baseline]
    if rank != 0:
        return rank > 0
    if candidate_accepted != baseline_accepted:
        return candidate_accepted > baseline_accepted
    if candidate_score is None or baseline_score is None:
        return False
    if min_gain > 0:
        return candidate_score >= baseline_score + min_gain
    return candidate_score > baseline_score
