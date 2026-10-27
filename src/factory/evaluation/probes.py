"""Sondes de mesure pures, sans appel LLM (plan de validation, classe M).

Un verdict ``skipped`` signifie l'absence de données, jamais un succès. Les
fonctions réutilisent les fonctions réelles du pipeline plutôt que des copies de
leurs règles ; les tests sur corpus synthétique vérifient donc la mesure utile.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Literal

from factory.context import assembler
from factory.context.assembler import Window
from factory.export.typography import apply_typography
from factory.models.bible import Bible
from factory.prepass import reduce

ProbeVerdict = Literal["ok", "alert", "skipped"]


@dataclass(frozen=True)
class ProbeResult:
    name: str
    value: float | None
    threshold: float | None
    verdict: ProbeVerdict
    n: int
    detail: dict[str, object]
    version: int = 1
    threshold_fixed_on: str | None = "2026-10-26"

    def to_dict(self) -> dict[str, object]:
        return {
            "name": self.name,
            "value": self.value,
            "threshold": self.threshold,
            "verdict": self.verdict,
            "n": self.n,
            "detail": self.detail,
            "version": self.version,
            "threshold_fixed_on": self.threshold_fixed_on,
        }


def probe_variant_cap(groups: dict[str, list[reduce._Mention]]) -> ProbeResult:
    """Part exacte des paires de variantes jamais examinées par le plafond."""
    candidates = reduce.variant_candidates(groups)
    cap = reduce._MAX_VARIANT_VALIDATIONS
    dropped = candidates[cap:]
    max_freq_dropped = max(
        (min(len(groups[short]), len(groups[long])) for short, long in dropped),
        default=0,
    )
    return ProbeResult(
        name="variant_cap",
        value=len(dropped) / max(1, len(candidates)),
        threshold=0.0,
        verdict="alert" if dropped else "ok",
        n=len(candidates),
        detail={
            "dropped": len(dropped),
            "dropped_pairs": [{"short": short, "long": long} for short, long in dropped],
            "max_freq_dropped": max_freq_dropped,
        },
    )


def probe_hard_window_rate(
    windows: Iterable[Window], bible: Bible, *, threshold: float = 0.5
) -> ProbeResult:
    """Part des fenêtres escaladées, avec cause de l'escalade."""
    total = 0
    hard = 0
    causes = {"type": 0, "risk_note": 0, "both": 0}
    hard_chapters: list[int] = []
    for window in windows:
        total += 1
        has_type = any(segment.type in assembler.HARD_SEGMENT_TYPES for segment in window.segments)
        has_risk = bool(assembler.window_risk_notes(window, bible))
        if not (has_type or has_risk):
            continue
        hard += 1
        hard_chapters.append(window.chapter_index)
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
        detail={"hard": hard, "causes": causes, "chapters": hard_chapters},
    )


def probe_typography_delta(
    records: Iterable[tuple[str, str, str]], language: str
) -> ProbeResult:
    """Part de segments dont le texte publié diffère de la typographie calculée.

    Chaque entrée est ``(segment_id, texte_avant_typographie, texte_publié)``.
    La mesure est informative (H10) : elle ne pilote aucune correction.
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
