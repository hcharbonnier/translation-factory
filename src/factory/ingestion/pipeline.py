"""Ingestion pipeline: parser -> normalizer -> cleaner -> segmenter -> arcs -> report.

Idempotent: re-ingesting the same work replaces the existing IR (stable keys).
The source language is resolved once, by the parser (script detection
for TXT, ``DC:language`` metadata + guard for EPUB, or explicit
parameter) and propagated to all steps via ``ParsedWork.language`` - no
re-detection downstream, which would bypass the EPUB guard. The target language is
stored on the work before the pre-pass.
"""

from __future__ import annotations

import asyncio
import hashlib
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from factory.bible import inherit as inherit_mod
from factory.config import get_settings
from factory.db import persist
from factory.db.orm import Work as WorkRow
from factory.ingestion import arcs as arcs_mod
from factory.ingestion import cleaner, normalizer, report
from factory.ingestion.encoding import decode_text
from factory.ingestion.parser import ParsedWork, parse_epub, parse_text
from factory.ingestion.segmenter import attach_author_notes, attach_title_segment, segment_chapter
from factory.models.ir import Work
from factory.models.relations import RelationKind

WORK_ID_PREFIX = "w"

# Ingestion progress (standard payload `{phase, current, total, message}`):
# consumed by the `ingest` stage (`ctx.progress` -> `jobs.progress` + SSE).
ProgressFn = Callable[[dict[str, Any]], Awaitable[None]]


async def _notify(progress: ProgressFn | None, payload: dict[str, Any]) -> None:
    if progress is not None:
        await progress(payload)


def next_work_id(existing_ids: list[str]) -> str:
    max_n = 0
    for wid in existing_ids:
        if wid.startswith(WORK_ID_PREFIX) and wid[1:].isdigit():
            max_n = max(max_n, int(wid[1:]))
    return f"{WORK_ID_PREFIX}{max_n + 1:03d}"


#: Target language fallback shared by all layers (web reception, job,
#: provisional card) - a single resolution, never copied by hand.
DEFAULT_TARGET_LANG = "fr"


def resolve_target_lang(target_lang: str | None) -> str:
    """Effective target language: the provided value, otherwise the common fallback."""
    return target_lang or DEFAULT_TARGET_LANG


async def build_ir(
    parsed: ParsedWork,
    work_id: str,
    language: str,
    source_file: str | None = None,
    target_language: str = "fr",
    progress: ProgressFn | None = None,
    paratext_repeat_ratio: float | None = None,
) -> Work:
    """Transform a ParsedWork into a complete IR (segments, arcs).

    ``progress`` (optional) emits `{phase: "building", current, total}` per
    chapter, subsampled (~100 events at most); the ``await`` points
    also let the event loop serve in-flight requests during a long
    ingestion.

    Paratext (E-5b): the profile rules run in ``cleaner.clean``, then
    the **structural fallback** - the same short line repeated at the head of
    ``>= paratext_repeat_ratio`` of the chapters - is detected on the cleaned
    texts then removed; every removal is traced in ``chapter.author_notes``
    with its cause (``rule`` | ``repeated-header``). The ratio comes from
    ``Settings.paratext_repeat_ratio`` (pre-registered starting value 80%,
    set by probe V-14); ``None`` = module default value.
    """
    ratio = (
        cleaner.PARATEXT_REPEAT_RATIO_DEFAULT
        if paratext_repeat_ratio is None
        else paratext_repeat_ratio
    )
    total = len(parsed.chapters)
    step = max(1, total // 100)
    cleaned_texts: list[str] = []
    rule_notes: list[list[cleaner.RemovedLine]] = []
    for i, raw in enumerate(parsed.chapters, start=1):
        text = normalizer.normalize(raw.text, language)
        cleaned, notes = cleaner.clean(text, language)
        cleaned_texts.append(cleaned)
        rule_notes.append(notes)
        if progress is not None and (i % step == 0 or i == total):
            await _notify(
                progress,
                {
                    "phase": "building",
                    "current": i,
                    "total": total,
                    "message": raw.title or "",
                },
            )

    # Structural fallback (E-5b): corpus detection, removal per chapter.
    repeated = cleaner.detect_repeated_headers(cleaned_texts, min_ratio=ratio)

    chapters = []
    for raw, cleaned, notes in zip(parsed.chapters, cleaned_texts, rule_notes, strict=True):
        cleaned, extra = cleaner.strip_repeated_headers(cleaned, repeated)
        chapter = segment_chapter(work_id, raw.index, cleaned, language=language)
        chapter.title = raw.title
        attach_title_segment(work_id, chapter)
        attach_author_notes(chapter, [*notes, *extra])
        chapters.append(chapter)

    # Natural arc boundaries: volume openings seen by the parser
    # (`volume_rules` layer), never guessed on the titles.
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
    progress: ProgressFn | None = None,
    relation: RelationKind | None = None,
    related_work_id: str | None = None,
) -> tuple[Work, report.IngestionReport]:
    """Complete ingestion of a TXT or EPUB file, with persistence.

    ``source_lang`` / ``target_lang`` are optional: the source language comes from the
    parser (script detection for TXT, EPUB metadata checked against the
    script for EPUB) if absent, the target language defaults to ``fr``.
    ``chapter_regex`` (E3.5 escape hatch) replaces the profile title
    patterns; it is carried as is into the report (provenance).
    The TXT is decoded by ``decode_text`` (deterministic multi-encoding ladder);
    the retained encoding is reported in the ingestion report.
    ``progress`` (optional) emits the phases `{phase, current, total, message}`
    (`parsing` -> `building` -> `saving` -> `done`); decoding and parse run
    in a thread to let the event loop serve in-flight requests.
    ``relation`` / ``related_work_id`` (literary series) declare the work as
    ``sequel`` / ``same_universe`` / ``prequel`` of ``related_work_id``: the
    relation is validated before persistence (same target language, no
    cycle - D7) then recorded in ``work_relations``; the bible inheritance
    happens at the pre-pass (`factory.bible.inherit`).
    """
    path = Path(path)
    raw_bytes = path.read_bytes()
    source_sha256 = hashlib.sha256(raw_bytes).hexdigest()
    tgt = resolve_target_lang(target_lang)
    await _notify(progress, {"phase": "parsing", "current": 0, "total": 0, "message": path.name})

    if path.suffix.lower() == ".epub":
        parsed = await asyncio.to_thread(
            parse_epub, str(path), language=source_lang, chapter_regex=chapter_regex
        )
        encoding = "utf-8 (epub)"
        decode_warnings: list[str] = []
    else:
        decoded = await asyncio.to_thread(decode_text, raw_bytes)
        parsed = await asyncio.to_thread(
            parse_text,
            decoded.text,
            title=path.stem,
            language=source_lang,
            chapter_regex=chapter_regex,
        )
        encoding = decoded.encoding
        decode_warnings = list(decoded.warnings)
    if source_lang is None:
        # The language resolved by the parser prevails (EPUB metadata + guard,
        # script detection for TXT) - no re-detection here: on the
        # chapter text, it would bypass the guard (residual hanzi
        # in a Latin text diverted to the Chinese profile).
        source_lang = parsed.language or normalizer.detect_language(
            "\n".join(c.text for c in parsed.chapters)
        )

    if work_id is None:
        rows = (await session.execute(select(WorkRow.id))).scalars().all()
        work_id = next_work_id(list(rows))

    work = await build_ir(
        parsed,
        work_id,
        source_lang,
        source_file=str(path),
        target_language=tgt,
        progress=progress,
        paratext_repeat_ratio=get_settings().paratext_repeat_ratio,
    )
    work.source_sha256 = source_sha256

    if relation is not None:
        if related_work_id is None:
            raise inherit_mod.RelationError("related_work_id est requis avec une relation de série")
        decode_warnings.extend(
            await inherit_mod.validate_relation(
                session,
                work.id,
                related_work_id,
                relation,
                child_languages=(work.source_language, work.target_language),
            )
        )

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

    await _notify(progress, {"phase": "saving", "current": 0, "total": 0, "message": "enregistrement"})
    await persist.save_work(session, work)
    if relation is not None and related_work_id is not None:
        work_relation = await persist.add_work_relation(
            session, work.id, related_work_id, relation
        )
        # Naming policy: copied from the reference work only if
        # the child has no local choice (a re-ingestion does not overwrite it).
        await inherit_mod.inherit_translation_policy(session, work_relation)
    await _notify(
        progress,
        {
            "phase": "done",
            "current": 1,
            "total": 1,
            "message": f"{len(work.chapters)} chapitre(s)",
        },
    )
    return work, rep
