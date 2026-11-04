"""Rapport d'anomalies d'ingestion.

Le pipeline s'ARRÊTE sur un trou de numérotation (ou un doublon) : traduire avec un
chapitre manquant produirait une œuvre incohérente. Il s'arrête aussi sur une œuvre
VIDE (0 chapitre ou 0 caractère) : un succès à zéros masquerait un échec de décodage
ou de découpage (plan ingestion TXT, D-T4). Les autres anomalies sont des warnings.

Le rapport porte aussi le diagnostic de provenance : encodage retenu, mode de
découpage de repli éventuel, renumérotation, règle de titres fournie, avertissements.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from factory.models.ir import AuthorNote, Chapter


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
    # Diagnostic / provenance (plan ingestion TXT) : None sur rapport reconstruit
    # depuis l'IR persistée (endpoint GET), où ces informations ne sont pas stockées.
    encoding: str | None = None
    fallback: str | None = None
    renumbered: bool = False
    chapter_regex: str | None = None
    warnings: list[str] = field(default_factory=list)
    # Paratexte retiré (E-5b) : trace complète pour la revue humaine — jamais de
    # suppression silencieuse (cause `rule` | `repeated-header`).
    paratext: list[AuthorNote] = field(default_factory=list)

    @property
    def empty_work(self) -> bool:
        return self.chapter_count == 0 or self.total_chars == 0

    @property
    def fatal(self) -> bool:
        return bool(self.holes or self.duplicates) or self.empty_work

    def summary(self) -> str:
        lines = [
            f"œuvre {self.work_id}: {self.chapter_count} chapitres, "
            f"{self.segment_count} segments, {self.total_chars} caractères"
        ]
        if self.empty_work:
            lines.append("  AUCUN TEXTE EXTRAIT (fatal)")
        if self.holes:
            lines.append(f"  TROUS (fatal) : {self.holes}")
        if self.duplicates:
            lines.append(f"  DOUBLONS (fatal) : {self.duplicates}")
        if self.truncated:
            lines.append(f"  tronqués (< {TRUNCATED_THRESHOLD} car.) : {self.truncated}")
        if self.empty:
            lines.append(f"  vides : {self.empty}")
        if self.encoding:
            lines.append(f"  encodage : {self.encoding}")
        if self.fallback:
            lines.append(f"  découpage de repli : {self.fallback}")
        if self.renumbered:
            lines.append("  chapitres renumérotés séquentiellement")
        if self.chapter_regex:
            lines.append(f"  règle de titres fournie : {self.chapter_regex}")
        if self.paratext:
            by_cause: dict[str, int] = {}
            for note in self.paratext:
                by_cause[note.cause] = by_cause.get(note.cause, 0) + 1
            causes = ", ".join(f"{cause}: {count}" for cause, count in sorted(by_cause.items()))
            lines.append(
                f"  paratexte retiré : {len(self.paratext)} ligne(s) ({causes}) — relecture humaine"
            )
            for note in self.paratext[:5]:
                lines.append(
                    f"    ch. {note.chapter_index} [{note.cause}] {note.text[:80]}"
                )
        for warning in self.warnings:
            lines.append(f"  AVERTISSEMENT : {warning}")
        return "\n".join(lines)


class IngestionError(RuntimeError):
    """Anomalie fatale d'ingestion (trou, doublon, œuvre vide)."""


TRUNCATED_THRESHOLD = 50


def build_report(
    work_id: str,
    chapters: list[Chapter],
    *,
    encoding: str | None = None,
    fallback: str | None = None,
    renumbered: bool = False,
    chapter_regex: str | None = None,
    warnings: list[str] | None = None,
) -> IngestionReport:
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
        encoding=encoding,
        fallback=fallback,
        renumbered=renumbered,
        chapter_regex=chapter_regex,
        warnings=list(warnings or ()),
        paratext=[note for c in chapters for note in c.author_notes],
    )


def raise_on_fatal(report: IngestionReport) -> None:
    if not report.fatal:
        return
    if report.empty_work:
        raise IngestionError(
            f"ingestion de {report.work_id} interrompue : aucun texte extrait "
            "(encodage indéchiffrable ou fichier vide après nettoyage — vérifier "
            "l'encodage, ou fournir une règle de titres --chapter-regex)\n"
            + report.summary()
        )
    raise IngestionError(
        f"ingestion de {report.work_id} interrompue : {report.summary()}"
    )
