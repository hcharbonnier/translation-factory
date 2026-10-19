"""Pipeline d'ingestion : parser → normalizer → cleaner → segmenter → arcs → rapport.

Idempotent : ré-ingérer la même œuvre remplace l'IR existante (clés stables).
La langue source est résolue une seule fois, par le parser (détection par script
pour le TXT, métadonnée ``DC:language`` + garde-fou pour l'EPUB, ou paramètre
explicite) et propagée à toutes les étapes via ``ParsedWork.language`` — aucune
re-détection en aval, qui contournerait le garde-fou EPUB. La langue cible est
stockée sur l'œuvre avant le pré-passe.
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
from factory.ingestion.encoding import decode_text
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


def build_ir(
    parsed: ParsedWork,
    work_id: str,
    language: str,
    source_file: str | None = None,
    target_language: str = "fr",
) -> Work:
    """Transforme un ParsedWork en IR complète (segments, arcs)."""
    chapters = []
    for raw in parsed.chapters:
        text = normalizer.normalize(raw.text, language)
        cleaned, notes = cleaner.clean(text, language)
        chapter = segment_chapter(work_id, raw.index, cleaned, language=language)
        chapter.title = raw.title
        attach_author_notes(chapter, notes)
        chapters.append(chapter)

    # Frontières naturelles d'arc : ouvertures de volume vues par le parser
    # (couche `volume_rules`), jamais devinées sur les titres.
    volume_starts: dict[int, str | None] = {
        raw.index: (raw.volume_title or None)
        for raw in parsed.chapters
        if raw.volume_title is not None
    }
    chapters.sort(key=lambda c: c.index)
    work = Work(
        id=work_id,
        title=parsed.title,
        author=parsed.author,
        source_language=language,
        target_language=target_language,
        source_file=source_file,
        chapters=chapters,
        arcs=arcs_mod.split_arcs(chapters, volume_starts=volume_starts),
    )
    return work


async def ingest_file(
    session: AsyncSession,
    path: str | Path,
    work_id: str | None = None,
    source_lang: str | None = None,
    target_lang: str | None = None,
    chapter_regex: str | None = None,
) -> tuple[Work, report.IngestionReport]:
    """Ingestion complète d'un fichier TXT ou EPUB, avec persistance.

    ``source_lang`` / ``target_lang`` sont optionnels : la langue source vient du
    parser (détection par script pour le TXT, métadonnée EPUB vérifiée contre le
    script pour l'EPUB) si absente, la langue cible défaut à ``fr``.
    ``chapter_regex`` (échappatoire E3.5) remplace les patterns de titres du
    profil ; elle est reprise telle quelle dans le rapport (provenance).
    Le TXT est décodé par ``decode_text`` (échelle déterministe multi-encodages) ;
    l'encodage retenu est reporté dans le rapport d'ingestion.
    """
    path = Path(path)
    raw_bytes = path.read_bytes()
    source_sha256 = hashlib.sha256(raw_bytes).hexdigest()
    tgt = target_lang or "fr"

    if path.suffix.lower() == ".epub":
        parsed = parse_epub(str(path), language=source_lang, chapter_regex=chapter_regex)
        encoding = "utf-8 (epub)"
        decode_warnings: list[str] = []
    else:
        decoded = decode_text(raw_bytes)
        parsed = parse_text(
            decoded.text, title=path.stem, language=source_lang, chapter_regex=chapter_regex
        )
        encoding = decoded.encoding
        decode_warnings = list(decoded.warnings)
    if source_lang is None:
        # La langue résolue par le parser fait foi (métadonnée EPUB + garde-fou,
        # détection par script pour le TXT) — pas de re-détection ici : sur le
        # texte des chapitres, elle contournerait le garde-fou (hanzi résiduel
        # dans un texte latin détourné vers le profil chinois).
        source_lang = parsed.language or normalizer.detect_language(
            "\n".join(c.text for c in parsed.chapters)
        )

    if work_id is None:
        rows = (await session.execute(select(WorkRow.id))).scalars().all()
        work_id = next_work_id(list(rows))

    work = build_ir(parsed, work_id, source_lang, source_file=str(path), target_language=tgt)
    work.source_sha256 = source_sha256

    rep = report.build_report(
        work_id,
        work.chapters,
        encoding=encoding,
        fallback=parsed.fallback,
        renumbered=parsed.renumbered,
        chapter_regex=chapter_regex,
        warnings=decode_warnings,
    )
    report.raise_on_fatal(rep)

    await persist.save_work(session, work)
    return work, rep
