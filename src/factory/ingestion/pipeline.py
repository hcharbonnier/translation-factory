"""Pipeline d'ingestion : parser → normalizer → cleaner → segmenter → arcs → rapport.

Idempotent : ré-ingérer la même œuvre remplace l'IR existante (clés stables).
"""

from __future__ import annotations

import hashlib
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from factory.db import persist
from factory.db.orm import Work as WorkRow
from factory.ingestion import arcs as arcs_mod
from factory.ingestion import cleaner, normalizer, report
from factory.ingestion.parser import ParsedWork, parse_epub, parse_text
from factory.ingestion.segmenter import attach_author_notes, segment_chapter
from factory.models.ir import Work

WORK_ID_PREFIX = "w"


def next_work_id(existing_ids: list[str]) -> str:
    max_n = 0
    for wid in existing_ids:
        if wid.startswith(WORK_ID_PREFIX) and wid[1:].isdigit():
            max_n = max(max_n, int(wid[1:]))
    return f"{WORK_ID_PREFIX}{max_n + 1:03d}"


def build_ir(parsed: ParsedWork, work_id: str, language: str, source_file: str | None = None) -> Work:
    """Transforme un ParsedWork en IR complète (segments, arcs)."""
    chapters = []
    for raw in parsed.chapters:
        text = normalizer.normalize(raw.text, language)
        cleaned, notes = cleaner.clean(text)
        chapter = segment_chapter(work_id, raw.index, cleaned)
        chapter.title = raw.title
        attach_author_notes(chapter, notes)
        chapters.append(chapter)

    chapters.sort(key=lambda c: c.index)
    work = Work(
        id=work_id,
        title=parsed.title,
        author=parsed.author,
        language=language,
        source_file=source_file,
        chapters=chapters,
        arcs=arcs_mod.split_arcs(chapters),
    )
    return work


async def ingest_file(
    session: AsyncSession,
    path: str | Path,
    work_id: str | None = None,
) -> tuple[Work, report.IngestionReport]:
    """Ingestion complète d'un fichier TXT ou EPUB, avec persistance."""
    path = Path(path)
    raw_bytes = path.read_bytes()
    source_sha256 = hashlib.sha256(raw_bytes).hexdigest()

    if path.suffix.lower() == ".epub":
        parsed = parse_epub(str(path))
        language = normalizer.detect_language("\n".join(c.text for c in parsed.chapters))
    else:
        raw = raw_bytes.decode("utf-8", errors="replace")
        parsed = parse_text(raw, title=path.stem)
        language = normalizer.detect_language(raw)

    if work_id is None:
        rows = (await session.execute(select(WorkRow.id))).scalars().all()
        work_id = next_work_id(list(rows))

    work = build_ir(parsed, work_id, language, source_file=str(path))
    work.source_sha256 = source_sha256

    rep = report.build_report(work_id, work.chapters)
    report.raise_on_fatal(rep)

    await persist.save_work(session, work)
    return work, rep
