"""Source-target alignment of the "whole chapter" route (D-CH1).

Tool class in the `bertalign`/Gale-Church style: a **monotone** aligner with m-n
transitions (1-1, 1-2, 2-1, 2-2, ... bounded by `max_merge`). The cost follows
the Gale-Church (1993) model: deviation from the expected length ratio,
calibrated on the corpus, plus a `-ln(p(type))` prior per transition type.

Two requirements of the bench, structural here:

- **detect merges**: two source paragraphs translated into one (2-1) and the
  reverse (1-2) are groups, not errors;
- **reduce to 1-1**: the source segments of a group are **merged** (same join
  as the target) to form exactly one source<->translation pair per group -
  scoring and labelling work on 1-1 pairs.

`bertalign` (embeddings) is not kept as a dependency (torch +
sentence-transformers for a bench module); the interface remains that of an
interchangeable aligner if an embedding score ever becomes necessary.
"""

from __future__ import annotations

import math
import re
from collections.abc import Sequence
from dataclasses import dataclass

#: Join of merged units: identical on the source and target sides.
MERGE_JOIN = "\n\n"

#: Alignment-type prior (Gale-Church 1993): 1-1 dominant, the rest decreases
#: exponentially with the group size.
_PRIOR_11 = 0.89


def _prior(ks: int, kt: int) -> float:
    if ks == 1 and kt == 1:
        return _PRIOR_11
    return (1.0 - _PRIOR_11) * 0.5 ** (ks + kt - 2)


def split_paragraphs(text: str) -> list[str]:
    """Target units: non-empty paragraphs (separated by blank lines)."""
    return [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]


@dataclass(frozen=True)
class AlignGroup:
    """An aligned group: merged sources <-> merged targets, a 1-1 pair."""

    source_ids: tuple[str, ...]
    source_text: str
    target_indices: tuple[int, ...]
    target_text: str

    @property
    def kind(self) -> str:
        """Observed transition type: `"<k sources>-<l targets>"` (2-1, 1-2...)."""
        return f"{len(self.source_ids)}-{len(self.target_indices)}"


@dataclass(frozen=True)
class AlignmentResult:
    groups: tuple[AlignGroup, ...]
    kind_counts: dict[str, int]


@dataclass(frozen=True)
class AlignmentValidation:
    """Alignment of a chapter and its verdict, without raising on empty input.

    ``degraded`` is true as soon as one side is not covered or the target order
    goes backward; ``reason`` then carries a stable explanation. The contract is
    deterministic and depends on no external state (no config, cache or DB).
    """

    groups: tuple[AlignGroup, ...]
    kind_counts: dict[str, int]
    source_units: int
    target_units: int
    aligned_source: int
    aligned_target: int
    monotonicity_violations: int
    degraded: bool
    reason: str | None = None

    @property
    def alignment_rate(self) -> float:
        """Share of source units covered by a group (1.0 if source empty)."""
        return self.aligned_source / self.source_units if self.source_units else 1.0

    @property
    def target_coverage(self) -> float:
        """Share of target paragraphs covered (1.0 if target empty)."""
        return self.aligned_target / self.target_units if self.target_units else 1.0


def _monotonicity_violations(groups: Sequence[AlignGroup]) -> int:
    """Groups whose first target index does not follow the previous one."""
    violations = 0
    previous_last = -1
    for group in groups:
        if not group.target_indices:
            violations += 1
            continue
        if group.target_indices[0] <= previous_last:
            violations += 1
        previous_last = group.target_indices[-1]
    return violations


def validate_alignment(
    source_units: Sequence[tuple[str, str]],
    target_paragraphs: Sequence[str],
    *,
    max_merge: int = 2,
) -> AlignmentValidation:
    """Align then validate a chapter; never raises on empty input.

    Explicit degradation, never silent: an empty target, an infeasible tiling,
    partial coverage or a non-monotone target order yield ``degraded=True`` with
    a stable reason. The fallback does not modify the aligner: it only exposes
    its result or its failure.
    """
    n, m = len(source_units), len(target_paragraphs)
    if n == 0 and m == 0:
        return AlignmentValidation((), {}, 0, 0, 0, 0, 0, False, "chapitre vide")
    if n == 0:
        return AlignmentValidation(
            (), {}, 0, m, 0, 0, 0, True, "source vide : cible non alignee"
        )
    if m == 0:
        return AlignmentValidation(
            (), {}, n, 0, 0, 0, 0, True, "traduction vide : aucun paragraphe cible"
        )
    try:
        result = align_paragraphs(source_units, target_paragraphs, max_merge=max_merge)
    except ValueError as exc:
        return AlignmentValidation((), {}, n, m, 0, 0, 0, True, str(exc))
    aligned_source = sum(len(group.source_ids) for group in result.groups)
    aligned_target = sum(len(group.target_indices) for group in result.groups)
    violations = _monotonicity_violations(result.groups)
    coverage_ok = aligned_source == n and aligned_target == m
    if not coverage_ok:
        reason = (
            f"couverture incomplete : source {aligned_source}/{n}, "
            f"cible {aligned_target}/{m}"
        )
    elif violations:
        reason = f"alignement non monotone : {violations} violation(s)"
    else:
        reason = None
    return AlignmentValidation(
        groups=result.groups,
        kind_counts=dict(result.kind_counts),
        source_units=n,
        target_units=m,
        aligned_source=aligned_source,
        aligned_target=aligned_target,
        monotonicity_violations=violations,
        degraded=not coverage_ok or violations > 0,
        reason=reason,
    )


def align_paragraphs(
    source_units: Sequence[tuple[str, str]],
    target_paragraphs: Sequence[str],
    *,
    max_merge: int = 2,
) -> AlignmentResult:
    """Align the source `(segment_id, text)` with the translated paragraphs.

    **Total** coverage of both sides: each segment and each paragraph falls into
    exactly one group (exact tiling guaranteed by the DP) - never a silent
    orphan.

    `max_merge` bounds the size of transitions on both sides; it is raised
    automatically, without a cap, according to the headcount imbalance
    (e.g. 2 segments translated into 9 paragraphs): no ratio makes the DP
    infeasible.
    """
    n, m = len(source_units), len(target_paragraphs)
    if n == 0:
        return AlignmentResult(groups=(), kind_counts={})
    if m == 0:
        raise ValueError("traduction vide : aucun paragraphe cible à aligner")
    src_len = [max(1, len(text)) for _sid, text in source_units]
    tgt_len = [max(1, len(text)) for text in target_paragraphs]
    ratio = sum(tgt_len) / sum(src_len)

    # Raised according to the headcount imbalance: with
    # `span >= ceil(max(n, m) / min(n, m))` an exact tiling always exists.
    span = max(math.ceil(m / n), math.ceil(n / m), max_merge)

    def step_cost(i: int, ks: int, j: int, kt: int) -> float:
        expected = max(1.0, ratio * sum(src_len[i : i + ks]))
        delta = sum(tgt_len[j : j + kt]) - expected
        # Variance proportional to the expectation (Gale-Church model on
        # character counts, constant 2.25).
        return delta * delta / (2.25 * expected) - math.log(_prior(ks, kt))

    inf = float("inf")
    best: list[list[float]] = [[inf] * (m + 1) for _ in range(n + 1)]
    step: dict[tuple[int, int], tuple[int, int]] = {}
    best[n][m] = 0.0
    for i in range(n, -1, -1):
        for j in range(m, -1, -1):
            if i == n and j == m:
                continue
            current = inf
            for ks in range(1, span + 1):
                if i + ks > n:
                    break
                for kt in range(1, span + 1):
                    if j + kt > m:
                        break
                    candidate = step_cost(i, ks, j, kt) + best[i + ks][j + kt]
                    if candidate < current:
                        current = candidate
                        step[(i, j)] = (ks, kt)
            best[i][j] = current
    if best[0][0] == inf:
        raise ValueError(
            f"alignement infaisable : {n} sources pour {m} paragraphes "
            f"(max_merge effectif {span})"
        )

    groups: list[AlignGroup] = []
    kind_counts: dict[str, int] = {}
    i = j = 0
    while i < n and j < m:
        ks, kt = step[(i, j)]
        groups.append(_group(source_units, target_paragraphs, i, ks, j, kt))
        kind_counts[groups[-1].kind] = kind_counts.get(groups[-1].kind, 0) + 1
        i += ks
        j += kt
    return AlignmentResult(groups=tuple(groups), kind_counts=dict(kind_counts))


def _group(
    source_units: Sequence[tuple[str, str]],
    target_paragraphs: Sequence[str],
    i: int,
    ks: int,
    j: int,
    kt: int,
) -> AlignGroup:
    src_ids = tuple(sid for sid, _t in source_units[i : i + ks])
    src_text = MERGE_JOIN.join(text for _sid, text in source_units[i : i + ks])
    tgt_idx = tuple(range(j, j + kt))
    tgt_text = MERGE_JOIN.join(target_paragraphs[j : j + kt])
    return AlignGroup(
        source_ids=src_ids,
        source_text=src_text,
        target_indices=tgt_idx,
        target_text=tgt_text,
    )
