"""Export JSONL deterministe de l'IR traduite (E-7, invariant 1 & 7).

Un fichier ``<work_id>.jsonl`` contient **une ligne JSON par segment final**
(tentative publiee, meme regle que l'audit M4). Le schema est versionne
(:data:`JSONL_SCHEMA`) et documente dans ``docs/export-format.md``.

Ordre stable, independant de l'ordre SQL : chapitre croissant, puis index de
segment croissant, puis identifiant de segment (tie-break final). Les chapitres
sans aucun segment de corps publie sont exclus, comme dans l'EPUB : chaque
``anchor`` pointe donc vers un fichier XHTML et un id reellement presents.

Encodage : UTF-8, fins de ligne LF, ``ensure_ascii=False``. Les sauts de ligne,
guillemets et caracteres de controle sont echappes par ``json.dumps`` ; les
champs ``source``/``target`` sont du texte net (balisage inline retire, espaces
normalises).
"""

from __future__ import annotations

import json
import re
from collections.abc import Collection, Iterable, Mapping, Sequence
from pathlib import Path
from typing import Final, TypedDict

from factory.db import persist
from factory.db.orm import Translation
from factory.export.typography import apply_typography
from factory.models.ir import Arc, Chapter, Segment, SegmentType, Work

#: Version du schema JSONL. Toute rupture de compatibilite increment e.
JSONL_SCHEMA: Final[str] = "translation-factory/export-jsonl/v1"

#: Champs d'une ligne, dans l'ordre de serialisation (schema documente).
JSONL_FIELDS: Final[tuple[str, ...]] = (
    "schema",
    "id",
    "chapter",
    "segment",
    "type",
    "arc",
    "arc_name",
    "anchor",
    "source",
    "target",
    "context_hash",
    "model",
    "status",
    "author",
)

_INLINE_TAG_RE = re.compile(r"</?(?:i|b)>|<br/>")


class JsonlRecord(TypedDict):
    """Une ligne du JSONL d'export (schema :data:`JSONL_SCHEMA`)."""

    schema: str
    id: str
    chapter: int
    segment: int
    type: str
    arc: int | None
    arc_name: str | None
    anchor: str
    source: str
    target: str
    context_hash: str | None
    model: str | None
    status: str
    author: str


def clean_text(text: str) -> str:
    """Texte net (balisage inline retire, espaces normalises) pour l'export."""
    text = _INLINE_TAG_RE.sub(" ", text)
    return re.sub(r"\s+", " ", text).strip()


def chapter_file_name(chapter_index: int) -> str:
    """Nom de fichier XHTML stable d'un chapitre (meme regle que l'EPUB)."""
    return f"chapter_{chapter_index:04d}.xhtml"


def chapter_anchor(chapter_index: int) -> str:
    """Ancre stable de chapitre, posee sur la section XHTML."""
    return f"chapter-{chapter_index:04d}"


def chapter_href(chapter_index: int) -> str:
    """Lien TOC vers la section stable du chapitre."""
    return f"{chapter_file_name(chapter_index)}#{chapter_anchor(chapter_index)}"


def segment_href(chapter_index: int, segment_id: str) -> str:
    """Lien vers l'ancre stable d'un segment dans le XHTML du chapitre."""
    return f"{chapter_file_name(chapter_index)}#{segment_id}"


def arc_by_chapter(arcs: Sequence[Arc], chapters: Sequence[Chapter]) -> dict[int, Arc]:
    """Arc de chaque chapitre : premier arc (debut, index) dont la tranche le contient."""
    ordered = sorted(arcs, key=lambda arc: (arc.chapter_start, arc.index))
    out: dict[int, Arc] = {}
    for chapter in chapters:
        for arc in ordered:
            if arc.chapter_start <= chapter.index <= arc.chapter_end:
                out[chapter.index] = arc
                break
    return out


def rendered_chapter_indices(
    chapters: Sequence[Chapter], translations: Mapping[str, Translation]
) -> set[int]:
    """Chapitres rendus : au moins un segment de corps final (hors titre).

    Un chapitre dont seul le titre est traduit n'a pas de contenu dans l'EPUB ;
    ses lignes JSONL pointeraient vers un fichier absent. Il est exclu.
    """
    rendered: set[int] = set()
    for chapter in chapters:
        if any(
            segment.type != SegmentType.TITLE and segment.id in translations
            for segment in chapter.segments
        ):
            rendered.add(chapter.index)
    return rendered


def _translation_author(row: Translation) -> str:
    """Auteur de la decision publiee : ``human`` (edition) ou ``machine``."""
    return "human" if persist.is_human_model(row.model) else "machine"


def _record(
    *,
    chapter: Chapter,
    segment: Segment,
    arc: Arc | None,
    row: Translation,
    language: str,
) -> JsonlRecord:
    published = apply_typography(row.texte, language=language)
    return {
        "schema": JSONL_SCHEMA,
        "id": segment.id,
        "chapter": chapter.index,
        "segment": segment.index,
        "type": str(segment.type),
        "arc": arc.index if arc is not None else None,
        "arc_name": arc.name if arc is not None else None,
        "anchor": segment_href(chapter.index, segment.id),
        "source": clean_text(segment.source_text),
        "target": clean_text(published),
        "context_hash": row.context_hash,
        "model": row.model,
        "status": row.status,
        "author": _translation_author(row),
    }


def records_for_work(
    work: Work,
    translations: Mapping[str, Translation],
    *,
    chapter_indices: Collection[int] | None = None,
) -> list[JsonlRecord]:
    """Lignes JSONL ordonnees de l'IR traduite (aucun appel LLM).

    ``chapter_indices`` restreint l'export aux chapitres rendus dans l'EPUB ;
    sans restriction, seuls les chapitres ayant un segment de corps publie sont
    exportes (meme precondition que l'EPUB).
    """
    chapters = sorted(work.chapters, key=lambda chapter: chapter.index)
    rendered = (
        set(chapter_indices)
        if chapter_indices is not None
        else rendered_chapter_indices(chapters, translations)
    )
    arc_of = arc_by_chapter(work.arcs, chapters)
    records: list[JsonlRecord] = []
    for chapter in chapters:
        if chapter.index not in rendered:
            continue
        arc = arc_of.get(chapter.index)
        for segment in sorted(chapter.segments, key=lambda item: (item.index, item.id)):
            row = translations.get(segment.id)
            if row is None:
                continue
            records.append(
                _record(
                    chapter=chapter,
                    segment=segment,
                    arc=arc,
                    row=row,
                    language=work.target_language,
                )
            )
    return records


def record_order_key(record: JsonlRecord) -> tuple[int, int, str]:
    """Cle d'ordre stable du JSONL (chapitre, index de segment, id)."""
    return (record["chapter"], record["segment"], record["id"])


def write_records(path: str | Path, records: Iterable[JsonlRecord]) -> int:
    """Ecrit les lignes en ordre stable, UTF-8/LF, et retourne le nombre ecrit.

    Le tri est applique ici : un appelant qui fournit des lignes dans un autre
    ordre produit malgre tout un fichier canonique. Une re-ecriture a partir des
    memes lignes est octet pour octet identique (idempotence).
    """
    ordered = sorted(records, key=record_order_key)
    lines = [json.dumps(record, ensure_ascii=False) for record in ordered]
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("w", encoding="utf-8", newline="\n") as handle:
        if lines:
            handle.write("\n".join(lines))
            handle.write("\n")
    return len(lines)
