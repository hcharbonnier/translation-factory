"""Reconstruction EPUB + JSONL bilingue (M5, invariants 1 & 7 : IDs stables, hors LLM).

L'EPUB est reconstruit depuis l'IR : métadonnées DC (titre, auteur, langue cible
``work.target_language``, langue source ``work.source_language``), une entrée de TOC
et un fichier XHTML par chapitre (``lang`` = langue cible), balisage inline préservé
(``<i>``, ``<b>``, ``</b>``, ``<br/>``), glossaire optionnel en annexe (décisions de
la bible), annexe « Notes » optionnelle (paratexte retiré à l'ingestion, non
traduit — E-5). Un JSONL bilingue d'alignement (un objet par segment traduit, clés
``source``/``target``) est écrit à côté. L'export est idempotent : il reconstruit
depuis l'IR sans LLM, typographie pilotée par le profil de langue cible.

Règle de sélection : la « traduction finale » d'un segment est la tentative la plus
haute parmi les statuts ``accepted`` / ``flagged`` (même règle que l'audit M4).
"""

from __future__ import annotations

import json
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ebooklib import epub
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from factory.db import persist
from factory.db.orm import Chapter, Segment, Translation
from factory.export.typography import apply_typography
from factory.models.bible import Bible, TermDecision
from factory.models.ir import Work

FINAL_STATUSES = ("accepted", "flagged")

# Progression d'étape (W6 fine) : payload `{phase, current, total, message}`.
ProgressFn = Callable[[dict[str, Any]], Awaitable[None]]


async def _report(
    progress: ProgressFn | None, phase: str, current: int, total: int, message: str = ""
) -> None:
    if progress is None:
        return
    payload: dict[str, Any] = {"phase": phase, "current": current, "total": total}
    if message:
        payload["message"] = message
    await progress(payload)
_INLINE_TAG_RE = re.compile(r"</?(?:i|b)>|<br/>")
# Ré-implantation du balisage inline autorisé, après échappement XML.
_ALLOWED_TAGS = (
    ("&lt;i&gt;", "<i>"),
    ("&lt;/i&gt;", "</i>"),
    ("&lt;b&gt;", "<b>"),
    ("&lt;/b&gt;", "</b>"),
    ("&lt;br/&gt;", "<br/>"),
)

_CSS = (
    "body { font-family: 'Georgia', serif; line-height: 1.5; margin: 1em; }\n"
    "h1 { font-size: 1.4em; margin-top: 1.5em; }\n"
    "h2 { font-size: 1.15em; margin-top: 1.2em; }\n"
    "p { margin: 0.5em 0; }\n"
    "li { margin: 0.25em 0; }\n"
)

# Libellés de structure par langue cible (décision §2.8 du rapport multilingue) :
# français inchangé ; anglais fourni ; défaut = libellé français.
_CHAPTER_LABEL: dict[str, str] = {"fr": "Chapitre", "en": "Chapter"}
_GLOSSARY_LABEL: dict[str, str] = {"fr": "Glossaire", "en": "Glossary"}

# Section « Notes » (E-5) : paratexte retiré à l'ingestion (`chapter_author_notes`),
# conservé **tel quel** — jamais traduit (la revue humaine est sa source de vérité).
_NOTES_LABEL: dict[str, str] = {"fr": "Notes", "en": "Notes"}
_NOTES_CAUSE_LABELS: dict[str, dict[str, str]] = {
    "rule": {"fr": "règle de nettoyage", "en": "cleaning rule"},
    "repeated-header": {"fr": "en-tête répété", "en": "repeated header"},
}


@dataclass
class ExportResult:
    work_id: str
    epub_path: Path
    jsonl_path: Path
    chapter_count: int
    segment_count: int


def _escape_html(text: str) -> str:
    # Échappement complet (attributs inclus) : `"` et `'` sont neutralisés pour
    # qu'une valeur comme `work.source_language` ne puisse pas sortir du
    # contexte d'attribut (notes.xhtml, `lang="..."`).
    return (
        text.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
        .replace("'", "&#39;")
    )


def _render_paragraph(text: str) -> str:
    """Un paragraphe en XHTML : échappement XML puis ré-implantation du balisage inline."""
    escaped = _escape_html(text)
    for src, dst in _ALLOWED_TAGS:
        escaped = escaped.replace(src, dst)
    return f"<p>{escaped}</p>"


def _clean(text: str) -> str:
    """Texte net (balisage inline retiré) pour le JSONL d'alignement."""
    text = _INLINE_TAG_RE.sub(" ", text)
    return re.sub(r"\s+", " ", text).strip()


def _chapter_title(chapter_index: int, title: str | None, language: str = "fr") -> str:
    if title:
        return apply_typography(title, language=language, is_title=True)
    label = _CHAPTER_LABEL.get(language, "Chapitre")
    return f"{label} {chapter_index}"


async def _load_final_translations(session: AsyncSession, work_id: str) -> dict[str, str]:
    """Traduction finale par segment (tentative la plus haute parmi ``accepted``/``flagged``)."""
    rows = (
        (
            await session.execute(
                select(Translation)
                .join(Segment, Translation.segment_id == Segment.id)
                .join(Chapter, Segment.chapter_id == Chapter.id)
                .where(Chapter.work_id == work_id, Translation.status.in_(FINAL_STATUSES))
            )
        )
        .scalars()
        .all()
    )
    best: dict[str, tuple[int, int, str]] = {}
    for t in rows:
        # Tie-break `(attempt, id)` : même règle que le pipeline — deux
        # tentatives de même numéro ne se départagent jamais par l'ordre de
        # la requête SQL (déterminisme de l'export).
        key = (t.attempt, t.id)
        cur = best.get(t.segment_id)
        if cur is None or key > (cur[0], cur[1]):
            best[t.segment_id] = (t.attempt, t.id, t.texte)
    return {sid: v[2] for sid, v in best.items()}


def _glossary_item(bible: Bible, css: Any, language: str = "fr") -> Any:
    """Annexe glossaire : terme source (canonique) → forme cible fixée par la bible."""
    if not bible.decisions:
        return None
    label = _GLOSSARY_LABEL.get(language, "Glossaire")
    entity_by_id = {e.id: e for e in bible.entities}

    def _key(d: TermDecision) -> str:
        ent = entity_by_id.get(d.entity_id)
        return ent.canonical_form if ent is not None else d.entity_id

    rows: list[str] = []
    for d in sorted(bible.decisions, key=_key):
        ent = entity_by_id.get(d.entity_id)
        src = ent.canonical_form if ent is not None else d.entity_id
        rows.append(f"<li><b>{_escape_html(src)}</b> — {_escape_html(d.target_form)}</li>")
    content = (
        '<html xmlns="http://www.w3.org/1999/xhtml"><body>'
        f"<h1>{label}</h1><p>{len(rows)} termes.</p><ul>{''.join(rows)}</ul></body></html>"
    )
    item = epub.EpubHtml(title=label, file_name="glossaire.xhtml", lang=language)
    item.content = content
    item.add_item(css)
    return item


def _notes_item(work: Work, css: Any) -> Any:
    """Annexe « Notes » : paratexte retiré à l'ingestion, **non traduit** (E-5).

    Les lignes sont rendues verbatim dans la langue source de l'œuvre, groupées
    par chapitre, avec leur cause (`rule` / `repeated-header`) pour la revue
    humaine. Absence de note → pas d'annexe.
    """
    entries = [
        (chapter.index, note)
        for chapter in sorted(work.chapters, key=lambda c: c.index)
        for note in chapter.author_notes
    ]
    if not entries:
        return None
    language = work.target_language
    label = _NOTES_LABEL.get(language, "Notes")
    chapter_label = _CHAPTER_LABEL.get(language, "Chapitre")
    rows: list[str] = []
    for chapter_index, note in entries:
        cause = _NOTES_CAUSE_LABELS.get(note.cause, {}).get(language, note.cause)
        rows.append(
            f"<li><b>{chapter_label} {chapter_index}</b> — "
            f'<span lang="{_escape_html(work.source_language)}">{_escape_html(note.text)}</span> '
            f"<i>({_escape_html(cause)})</i></li>"
        )
    content = (
        '<html xmlns="http://www.w3.org/1999/xhtml"><body>'
        f"<h1>{label}</h1><p>{len(rows)} note(s).</p><ul>{''.join(rows)}</ul></body></html>"
    )
    item = epub.EpubHtml(title=label, file_name="notes.xhtml", lang=language)
    item.content = content
    item.add_item(css)
    return item


async def build_epub(
    session: AsyncSession,
    work_id: str,
    output_dir: str | Path,
    *,
    glossary: bool = True,
    notes: bool = False,
    progress: ProgressFn | None = None,
) -> ExportResult:
    """Reconstruit l'EPUB et le JSONL d'alignement d'une œuvre depuis l'IR.

    Écrit ``<output_dir>/<work_id>.epub`` et ``<output_id>.jsonl``. Retourne les
    chemins et les compteurs (chapitres, segments) exportés. `progress` (W6
    fine) : un palier par chapitre, puis `notes`, `glossaire` et `écriture`.
    `notes` (E-5) ajoute l'annexe « Notes » (paratexte retiré à l'ingestion,
    non traduit) — absente de l'EPUB si aucune note n'a été enregistrée.
    """
    work = await persist.load_work(session, work_id)
    if work is None:
        raise ValueError(f"œuvre introuvable : {work_id}")
    translations = await _load_final_translations(session, work_id)
    bible = await persist.load_bible(session, work_id) if glossary else None

    book = epub.EpubBook()
    book.set_identifier(work.id)
    book.set_title(work.title)
    book.set_language(work.target_language)
    if work.author:
        book.add_author(work.author)
    book.add_metadata("DC", "source-language", work.source_language)
    book.add_metadata("DC", "description", f"Traduction automatique : {work.title}")

    css = epub.EpubItem(
        uid="style", file_name="style/default.css", media_type="text/css", content=_CSS
    )
    book.add_item(css)

    items: list[Any] = []
    jsonl_lines: list[str] = []
    segment_count = 0
    chapter_count = 0

    chapters = sorted(work.chapters, key=lambda c: c.index)
    await _report(progress, "chapitres", 0, len(chapters))
    for done, ch in enumerate(chapters, start=1):
        title = _chapter_title(ch.index, ch.title, work.target_language)
        paragraphs: list[str] = []
        for seg in sorted(ch.segments, key=lambda s: s.index):
            texte = translations.get(seg.id)
            if texte is None:
                continue
            published = apply_typography(texte, language=work.target_language)
            paragraphs.append(_render_paragraph(published))
            jsonl_lines.append(
                json.dumps(
                    {
                        "id": seg.id,
                        "chapter": seg.chapter_index,
                        "segment": seg.index,
                        "type": seg.type,
                        "source": _clean(seg.source_text),
                        "target": _clean(published),
                    },
                    ensure_ascii=False,
                )
            )
            segment_count += 1
        if paragraphs:
            # chapitre sans texte traduit → exclu de l'EPUB
            item = epub.EpubHtml(
                title=title, file_name=f"chapter_{ch.index:04d}.xhtml", lang=work.target_language
            )
            item.content = (
                '<html xmlns="http://www.w3.org/1999/xhtml"><body>'
                f"<h1>{_escape_html(title)}</h1>{''.join(paragraphs)}</body></html>"
            )
            item.add_item(css)
            book.add_item(item)
            items.append(item)
            chapter_count += 1
        await _report(progress, "chapitres", done, len(chapters), f"chapitre {ch.index}")

    if notes:
        await _report(progress, "notes", 0, 1)
        notes_item = _notes_item(work, css)
        if notes_item is not None:
            book.add_item(notes_item)
            items.append(notes_item)
        await _report(progress, "notes", 1, 1)

    if glossary:
        await _report(progress, "glossaire", 0, 1)
        if bible is not None:
            gloss = _glossary_item(bible, css, work.target_language)
            if gloss is not None:
                book.add_item(gloss)
                items.append(gloss)
        await _report(progress, "glossaire", 1, 1)

    if not items:
        raise ValueError(f"aucun contenu traduit à exporter pour {work_id}")

    book.spine = items
    book.toc = items
    book.add_item(epub.EpubNcx())
    book.add_item(epub.EpubNav())

    await _report(progress, "écriture", 0, 1, "EPUB + JSONL")
    out_dir = Path(output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    epub_path = out_dir / f"{work_id}.epub"
    epub.write_epub(str(epub_path), book, {})

    jsonl_path = out_dir / f"{work_id}.jsonl"
    jsonl_path.write_text("\n".join(jsonl_lines) + ("\n" if jsonl_lines else ""), encoding="utf-8")
    await _report(
        progress,
        "écriture",
        1,
        1,
        f"{chapter_count} chapitre(s) · {segment_count} segment(s)",
    )

    return ExportResult(
        work_id=work_id,
        epub_path=epub_path,
        jsonl_path=jsonl_path,
        chapter_count=chapter_count,
        segment_count=segment_count,
    )
