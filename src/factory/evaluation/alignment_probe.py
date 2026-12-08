"""Read-only paragraph alignment probe for inter-version pairing (V13).

The monotone aligner is adopted for evaluation (V-12), but it is not wired into
the translation pipeline: production translations are keyed by stable segment
IDs, and the whole-chapter free-text route was evaluated and rejected (D-CH1).
Wiring the aligner into translation would therefore change translation keys and
requires a product decision that this unit must not force.

This module exposes the aligner through a production read-only measurement
path instead. It compares two versions of the same work chapter by chapter and
reports source/target coverage, merge/split groups and explicit degradation
when alignment is impossible. It imports neither the translation, LLM, config
nor database layers, so it cannot change a cache key or a translation hash.

No LLM, no DB, no network. Deterministic: chapters are sorted by index and the
aligner is the same pure DP used by the evaluation bench.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from factory.evaluation.alignment import validate_alignment
from factory.evaluation.probe_types import ProbeResult

#: Version du contrat de sonde (schema stable du rapport).
ALIGNMENT_PROBE_VERSION = 1


def paragraph_units(text: str) -> list[str]:
    """Unites de paragraphe V-12 : lignes non vides, espaces externes retires."""
    return [line.strip() for line in text.split("\n") if line.strip()]


@dataclass(frozen=True)
class ChapterAlignment:
    """Alignement mesure d'un chapitre apparie, degradation comprise."""

    chapter: int
    source_units: int
    target_units: int
    aligned_source: int
    aligned_target: int
    groups: int
    kind_counts: dict[str, int]
    monotonicity_violations: int
    degraded: bool
    reason: str | None

    def to_dict(self) -> dict[str, Any]:
        return {
            "chapter": self.chapter,
            "source_units": self.source_units,
            "target_units": self.target_units,
            "aligned_source": self.aligned_source,
            "aligned_target": self.aligned_target,
            "groups": self.groups,
            "kind_counts": dict(sorted(self.kind_counts.items())),
            "monotonicity_violations": self.monotonicity_violations,
            "degraded": self.degraded,
            "reason": self.reason,
        }


def align_chapters(
    rows: Iterable[tuple[int, str, str]],
    *,
    max_merge: int = 2,
) -> list[ChapterAlignment]:
    """Aligne chaque chapitre ``(index, texte source, texte cible)``.

    L'ordre de sortie est celui des index croissants, independamment de l'ordre
    d'entree. Une cible vide ou un alignement impossible ne leve pas : le
    chapitre est marque ``degraded`` et le suivant est traite.
    """
    ordered = sorted(rows, key=lambda row: row[0])
    chapters: list[ChapterAlignment] = []
    for index, source_text, target_text in ordered:
        sources = paragraph_units(source_text)
        targets = paragraph_units(target_text)
        validation = validate_alignment(
            [(f"c{index}.p{position}", text) for position, text in enumerate(sources)],
            targets,
            max_merge=max_merge,
        )
        chapters.append(
            ChapterAlignment(
                chapter=index,
                source_units=validation.source_units,
                target_units=validation.target_units,
                aligned_source=validation.aligned_source,
                aligned_target=validation.aligned_target,
                groups=len(validation.groups),
                kind_counts=dict(validation.kind_counts),
                monotonicity_violations=validation.monotonicity_violations,
                degraded=validation.degraded,
                reason=validation.reason,
            )
        )
    return chapters


def probe_alignment(
    rows: Iterable[tuple[int, str, str]],
    *,
    min_coverage: float = 1.0,
    max_merge: int = 2,
) -> ProbeResult:
    """Couverture de l'aligneur entre deux versions, sans LLM ni DB.

    Verdict ``ok`` seulement si tous les chapitres sont alignes, si la couverture
    source et cible atteint ``min_coverage`` et si l'ordre cible est monotone.
    Sans aucun chapitre mesurable le verdict est ``skipped`` (jamais ``ok``).
    Les chapitres degrades sont listes avec leur raison ; ils ne masquent pas
    les chapitres valides.
    """
    if not 0.0 <= min_coverage <= 1.0:
        raise ValueError("min_coverage doit etre dans [0, 1]")
    if not 1 <= max_merge <= 100:
        raise ValueError("max_merge doit etre dans [1, 100]")
    chapters = align_chapters(rows, max_merge=max_merge)
    if not chapters:
        return ProbeResult(
            "alignment_coverage",
            None,
            min_coverage,
            "skipped",
            0,
            {"note": "aucun chapitre apparie", "min_coverage": min_coverage},
            version=ALIGNMENT_PROBE_VERSION,
            threshold_fixed_on="2026-12-08",
        )
    total_source = sum(item.source_units for item in chapters)
    total_target = sum(item.target_units for item in chapters)
    aligned_source = sum(item.aligned_source for item in chapters)
    aligned_target = sum(item.aligned_target for item in chapters)
    degraded = [item for item in chapters if item.degraded]
    monotonicity = sum(item.monotonicity_violations for item in chapters)
    kind_counts: dict[str, int] = {}
    for item in chapters:
        for kind, count in item.kind_counts.items():
            kind_counts[kind] = kind_counts.get(kind, 0) + count
    non_1_1 = sum(count for kind, count in kind_counts.items() if kind != "1-1")
    alignment_rate = aligned_source / total_source if total_source else 0.0
    target_coverage = aligned_target / total_target if total_target else 0.0
    if total_source == 0 and total_target == 0:
        return ProbeResult(
            "alignment_coverage",
            None,
            min_coverage,
            "skipped",
            len(chapters),
            {
                "note": "aucun paragraphe mesurable",
                "chapters": [item.to_dict() for item in chapters],
                "min_coverage": min_coverage,
            },
            version=ALIGNMENT_PROBE_VERSION,
            threshold_fixed_on="2026-12-08",
        )
    ok = (
        not degraded
        and alignment_rate >= min_coverage
        and target_coverage >= min_coverage
        and monotonicity == 0
    )
    return ProbeResult(
        name="alignment_coverage",
        value=round(min(alignment_rate, target_coverage), 4),
        threshold=min_coverage,
        verdict="ok" if ok else "alert",
        n=len(chapters),
        detail={
            "chapters": [item.to_dict() for item in chapters],
            "degraded": [
                {"chapter": item.chapter, "reason": item.reason} for item in degraded
            ],
            "kind_counts": dict(sorted(kind_counts.items())),
            "non_1_1_groups": non_1_1,
            "monotonicity_violations": monotonicity,
            "alignment_rate": round(alignment_rate, 4),
            "target_coverage": round(target_coverage, 4),
            "min_coverage": min_coverage,
            "max_merge": max_merge,
        },
        version=ALIGNMENT_PROBE_VERSION,
        threshold_fixed_on="2026-12-08",
    )
