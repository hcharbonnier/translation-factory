"""Pipeline d'ingestion : parser → normalizer → cleaner → segmenter → arcs → rapport.

Idempotent : ré-ingérer la même œuvre remplace l'IR existante (clés stables).
La langue source est résolue une seule fois, par le parser (détection par script
pour le TXT, métadonnée ``DC:language`` + garde-fou pour l'EPUB, ou paramètre
explicite) et propagée à toutes les étapes via ``ParsedWork.language`` — aucune
re-détection en aval, qui contournerait le garde-fou EPUB. La langue cible est
stockée sur l'œuvre avant le pré-passe.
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

# Progression d'ingestion (payload standard `{phase, current, total, message}`) :
# consommée par le stage `ingest` (`ctx.progress` → `jobs.progress` + SSE).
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


#: Repli de langue cible partagé par toutes les couches (réception web, job,
#: fiche provisoire) — une seule résolution, jamais copiée à la main.
DEFAULT_TARGET_LANG = "fr"


def resolve_target_lang(target_lang: str | None) -> str:
    """Langue cible effective : la valeur fournie, sinon le repli commun."""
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
    """Transforme un ParsedWork en IR complète (segments, arcs).

    ``progress`` (optionnel) émet `{phase: "building", current, total}` par
    chapitre, sous-échantillonné (~100 événements au plus) ; les points
    ``await`` laissent aussi l'event loop servir les requêtes en cours pendant
    une ingestion longue.

    Paratexte (E-5b) : les règles de profil passent dans ``cleaner.clean``, puis
    le **repli structurel** — une même ligne courte répétée en tête de
    ``≥ paratext_repeat_ratio`` des chapitres — est détecté sur les textes
    nettoyés puis retiré ; tout retrait est tracé dans ``chapter.author_notes``
    avec sa cause (``rule`` | ``repeated-header``). Le ratio vient de
    ``Settings.paratext_repeat_ratio`` (valeur de départ pré-enregistrée 80 %,
    fixée par la sonde V-14) ; ``None`` = valeur par défaut du module.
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

    # Repli structurel (E-5b) : détection corpus, retrait par chapitre.
    repeated = cleaner.detect_repeated_headers(cleaned_texts, min_ratio=ratio)

    chapters = []
    for raw, cleaned, notes in zip(parsed.chapters, cleaned_texts, rule_notes, strict=True):
        cleaned, extra = cleaner.strip_repeated_headers(cleaned, repeated)
        chapter = segment_chapter(work_id, raw.index, cleaned, language=language)
        chapter.title = raw.title
        attach_title_segment(work_id, chapter)
        attach_author_notes(chapter, [*notes, *extra])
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
    progress: ProgressFn | None = None,
    relation: RelationKind | None = None,
    related_work_id: str | None = None,
) -> tuple[Work, report.IngestionReport]:
    """Ingestion complète d'un fichier TXT ou EPUB, avec persistance.

    ``source_lang`` / ``target_lang`` sont optionnels : la langue source vient du
    parser (détection par script pour le TXT, métadonnée EPUB vérifiée contre le
    script pour l'EPUB) si absente, la langue cible défaut à ``fr``.
    ``chapter_regex`` (échappatoire E3.5) remplace les patterns de titres du
    profil ; elle est reprise telle quelle dans le rapport (provenance).
    Le TXT est décodé par ``decode_text`` (échelle déterministe multi-encodages) ;
    l'encodage retenu est reporté dans le rapport d'ingestion.
    ``progress`` (optionnel) émet les phases `{phase, current, total, message}`
    (`parsing` → `building` → `saving` → `done`) ; décodage et parse tournent
    dans un thread pour laisser l'event loop servir les requêtes en cours.
    ``relation`` / ``related_work_id`` (série littéraire) déclarent l'œuvre comme
    ``sequel`` / ``same_universe`` / ``prequel`` de ``related_work_id`` : la
    relation est validée avant persistance (langue cible identique, pas de
    cycle — D7) puis enregistrée dans ``work_relations`` ; l'héritage de la
    bible a lieu au pré-passe (`factory.bible.inherit`).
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
        # Politique de noms : copiee depuis l'oeuvre de reference seule si
        # l'enfant n'a pas de choix local (une re-ingestion ne l'ecrase pas).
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
