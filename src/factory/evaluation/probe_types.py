"""Shared result contract for measurement probes.

This module is deliberately lightweight: it imports only the standard library,
so a probe that needs the result type does not pull the pipeline, LLM, config or
database layers. ``factory.evaluation.probes`` re-exports both names for
compatibility.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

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
