"""Rapport d'anomalies d'ingestion.

Le pipeline s'ARRÊTE sur un trou de numérotation (ou un doublon) : traduire avec un
chapitre manquant produirait une œuvre incohérente. Les autres anomalies sont des
warnings.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from factory.models.ir import Chapter


@dataclass
class IngestionReport:
    work_id: str
    chapter_count: int
    segment_count: int
    total_chars: int
    holes: list[int] = field(default_factory=list)
    duplicates: list[int] = field(default_factory=list)
    truncated: list[int] = field(default_factory=list)
    empty: list[int] = field(default_factory=list)

    @property
    def fatal(self) -> bool:
        return bool(self.holes or self.duplicates)

    def summary(self) -> str:
        lines = [
            f"œuvre {self.work_id}: {self.chapter_count} chapitres, "
            f"{self.segment_count} segments, {self.total_chars} caractères"
        ]
        if self.holes:
            lines.append(f"  TROUS (fatal) : {self.holes}")
        if self.duplicates:
            lines.append(f"  DOUBLONS (fatal) : {self.duplicates}")
        if self.truncated:
            lines.append(f"  tronqués (< {TRUNCATED_THRESHOLD} car.) : {self.truncated}")
        if self.empty:
            lines.append(f"  vides : {self.empty}")
        return "\n".join(lines)


class IngestionError(RuntimeError):
    """Anomalie fatale d'ingestion (trou, doublon)."""


TRUNCATED_THRESHOLD = 50


def build_report(work_id: str, chapters: list[Chapter]) -> IngestionReport:
    seen: dict[int, int] = {}
    for chapter in chapters:
        seen[chapter.index] = seen.get(chapter.index, 0) + 1

    holes: list[int] = []
    if seen:
        numbers = sorted(seen)
        for prev, cur in zip(numbers, numbers[1:], strict=False):
            if cur - prev > 1:
                holes.extend(range(prev + 1, cur))

    duplicates = sorted(n for n, count in seen.items() if count > 1)
    truncated = [c.index for c in chapters if 0 < c.char_count < TRUNCATED_THRESHOLD]
    empty = [c.index for c in chapters if c.char_count == 0]

    return IngestionReport(
        work_id=work_id,
        chapter_count=len(chapters),
        segment_count=sum(len(c.segments) for c in chapters),
        total_chars=sum(c.char_count for c in chapters),
        holes=holes,
        duplicates=duplicates,
        truncated=truncated,
        empty=empty,
    )


def raise_on_fatal(report: IngestionReport) -> None:
    if report.fatal:
        raise IngestionError(
            f"ingestion de {report.work_id} interrompue : {report.summary()}"
        )
