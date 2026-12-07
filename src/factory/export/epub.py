"""Reconstruction EPUB + JSONL bilingue (M5, invariants 1 & 7 : IDs stables, hors LLM).

L'EPUB est reconstruit depuis l'IR : métadonnées DC (titre, auteur, langue cible
``work.target_language``, langue source ``work.source_language``), TOC
hiérarchique arc → chapitre (E-7) et un fichier XHTML par chapitre (``lang`` =
langue cible), balisage inline préservé (``<i>``, ``<b>``, ``</b>``, ``<br/>``),
glossaire optionnel en annexe (décisions de la bible), annexe « Notes »
optionnelle (paratexte retiré à l'ingestion, non traduit — E-5). Un JSONL
bilingue d'alignement (un objet par segment traduit, clés ``source``/``target``
+ provenance E-7 : ``context_hash``, ``model``, ``status``, ``author``) est
écrit à côté. L'export est idempotent : il reconstruit depuis l'IR sans LLM,
typographie pilotée par le profil de langue cible.

Règle de sélection : la « traduction finale » d'un segment est la tentative la plus
haute parmi les statuts ``accepted`` / ``flagged`` (même règle que l'audit M4).
"""

from __future__ import annotations

import json
import re
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ebooklib import epub
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from factory.db import persist
from factory.db.orm import Chapter, Segment, Translation
from factory.export.typography import apply_typography
from factory.languages import get_profile
from factory.models.bible import Bible, TermDecision
from factory.models.ir import Arc, SegmentType, Work
from factory.models.ir import Chapter as ChapterIR
from factory.qa.metadata_checks import (
    check_metadata_numbers,
    repair_metadata_numbers,
    title_decision,
)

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

# Libellés de structure : issus du profil de langue **cible** (E-4). Les dicts
# `_CHAPTER_LABEL`/`_GLOSSARY_LABEL` historiques sont levés — chaque profil
# porte ses libellés ; replis : générique « #N » pour le chapitre, libellés
# français historiques pour les annexes.


def _chapter_label(language: str, chapter_index: int) -> str:
    template = get_profile(language).chapter_label
    return template.format(n=chapter_index) if template else f"#{chapter_index}"


def _glossary_label(language: str) -> str:
    return get_profile(language).glossary_label or "Glossaire"


def _notes_label(language: str) -> str:
    return get_profile(language).notes_label or "Notes"


# Section « Notes » (E-5) : paratexte retiré à l'ingestion (`chapter_author_notes`),
# conservé **tel quel** — jamais traduit (la revue humaine est sa source de vérité).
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


def _chapter_heading(
    chapter: ChapterIR,
    translations: dict[str, Translation],
    language: str,
) -> str:
    """Titre de chapitre (E-4) : segment `title` traduit, titre source, libellé du profil.

    Le segment `title` (index 0) suit le pipeline normal (bible, juge, hash) ;
    sans traduction publiée, repli sur le titre source typographié, puis sur le
    libellé du profil cible (`chapter_label`), repli générique ``#N``.
    """
    title_seg = next((s for s in chapter.segments if s.type == SegmentType.TITLE), None)
    if title_seg is not None:
        row = translations.get(title_seg.id)
        if row is not None:
            return apply_typography(row.texte, language=language, is_title=True)
    if chapter.title:
        return apply_typography(chapter.title, language=language, is_title=True)
    return _chapter_label(language, chapter.index)


async def _load_final_translations(session: AsyncSession, work_id: str) -> dict[str, Translation]:
    """Ligne finale par segment (tentative la plus haute parmi ``accepted``/``flagged``).

    Retourne la **ligne** complète (E-7 : `context_hash`, modèle, statut,
    auteur de la décision pour le JSONL de provenance), pas seulement le texte.
    """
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
    best: dict[str, tuple[int, int, Translation]] = {}
    for t in rows:
        # Tie-break `(attempt, id)` : même règle que le pipeline — deux
        # tentatives de même numéro ne se départagent jamais par l'ordre de
        # la requête SQL (déterminisme de l'export).
        key = (t.attempt, t.id)
        cur = best.get(t.segment_id)
        if cur is None or key > (cur[0], cur[1]):
            best[t.segment_id] = (t.attempt, t.id, t)
    return {sid: v[2] for sid, v in best.items()}


def _translation_author(row: Translation) -> str:
    """Auteur de la décision de publication : ``human`` (édition) ou ``machine``.

    Les éditions humaines portent un modèle ``human``/``human|<modèle>``
    (`db.persist`) ; tout le reste vient du modèle de traduction.
    """
    return "human" if persist.is_human_model(row.model) else "machine"


def _arc_by_chapter(arcs: Sequence[Arc], chapters: Sequence[ChapterIR]) -> dict[int, Arc]:
    """Arc de chaque chapitre : premier arc dont la tranche le contient (déterministe)."""
    out: dict[int, Arc] = {}
    for ch in chapters:
        for arc in arcs:
            if arc.chapter_start <= ch.index <= arc.chapter_end:
                out[ch.index] = arc
                break
    return out


def _toc_by_arc(
    arc_of: dict[int, Arc],
    chapter_items: Sequence[tuple[int, Any]],
    annex_items: Sequence[Any],
) -> list[Any]:
    """TOC hiérarchique (E-7) : une section par arc contenant ses chapitres.

    Les chapitres hors de toute tranche d'arc restent au premier niveau ; les
    annexes (glossaire, notes) sont hors sections. Un arc sans nom reprend le
    repli générique ``#N`` (convention des libellés sans profil) ; le cas
    dégénéré — un arc unique non nommé couvrant tout — reste à plat (aucune
    structure à afficher).
    """
    groups: list[tuple[Arc | None, list[Any]]] = []
    for ch_index, item in chapter_items:
        arc = arc_of.get(ch_index)
        if groups and groups[-1][0] is arc:
            groups[-1][1].append(item)
        else:
            groups.append((arc, [item]))
    toc: list[Any] = []
    if len(groups) == 1 and (groups[0][0] is None or not groups[0][0].name):
        toc.extend(groups[0][1])
    else:
        for arc, kids in groups:
            if arc is None:
                toc.extend(kids)
            else:
                toc.append((epub.Section(arc.name or f"#{arc.index}"), tuple(kids)))
    toc.extend(annex_items)
    return toc


def _glossary_item(bible: Bible, css: Any, language: str = "fr") -> Any:
    """Annexe glossaire : terme source (canonique) → forme cible fixée par la bible."""
    if not bible.decisions:
        return None
    label = _glossary_label(language)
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
    label = _notes_label(language)
    rows: list[str] = []
    for chapter_index, note in entries:
        cause = _NOTES_CAUSE_LABELS.get(note.cause, {}).get(language, note.cause)
        rows.append(
            f"<li><b>{_escape_html(_chapter_label(language, chapter_index))}</b> — "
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

    Précondition : une œuvre sans aucun chapitre rendu dans l'EPUB n'est
    **jamais** exportée. Un chapitre ne compte que s'il porte au moins un
    segment de corps final (`accepted`/`flagged`) hors titre : un chapitre dont
    seul le titre est traduit reste vide (l'EPUB n'a pas de contenu, le JSONL
    n'aurait que des lignes de titre). L'échec se produit avant toute écriture :
    les fichiers d'une exportation précédente restent intacts (une exportation
    vide ne détruit pas un résultat valide). Le message nomme l'action à
    relancer et, le cas échéant, la cause (`stale`).
    """
    work = await persist.load_work(session, work_id)
    if work is None:
        raise ValueError(f"œuvre introuvable : {work_id}")
    translations = await _load_final_translations(session, work_id)
    # Glossaire : vue complète (décisions + entités), sinon vue allégée suffisante
    # pour la décision de titre (entités, alias, décisions).
    bible = (
        await persist.load_bible(session, work_id)
        if glossary
        else await persist.load_bible_terms(session, work_id)
    )
    # E-4 : la décision de bible du titre de l'œuvre fait foi (invariant 2) ;
    # repli sur l'étape « métadonnées », puis sur le titre source.
    bible_title = title_decision(bible, work.title)
    metadata = await persist.latest_work_metadata(session, work_id)
    meta_title = metadata.get("title")
    meta_author = metadata.get("author")
    if bible_title is not None:
        target_title = bible_title.target_form
        title_provenance = f"bible:{bible_title.entity_id}:{bible_title.auteur}"
    elif meta_title and meta_title.target_text:
        # Garde d'export : une ligne `work_metadata` ancienne ou fautive ne doit
        # jamais produire un nombre faux. Une quantité erronée localisable est
        # réparée (provenance dédiée) ; sinon le titre source fait foi.
        repair = repair_metadata_numbers(
            work.title,
            meta_title.target_text,
            work.source_language,
            work.target_language,
        )
        if repair.repaired:
            target_title = repair.text
            title_provenance = "work_metadata:repaired"
        elif check_metadata_numbers(
            work.title,
            repair.text,
            work.source_language,
            work.target_language,
        ).passed:
            target_title = repair.text
            title_provenance = "work_metadata"
        else:
            target_title = work.title
            title_provenance = "source"
    else:
        target_title = work.title
        title_provenance = "source"
    target_author = (meta_author.target_text if meta_author else "") or work.author

    book = epub.EpubBook()
    book.set_identifier(work.id)
    book.set_title(target_title)
    book.set_language(work.target_language)
    if target_author:
        book.add_author(target_author)
    book.add_metadata("DC", "source-language", work.source_language)
    # Provenance du titre : décision de bible, étape métadonnées ou source.
    book.add_metadata(
        None,
        "meta",
        "",
        {"name": "factory:title-provenance", "content": title_provenance},
    )
    description = get_profile(work.target_language).description_template.format(
        title=target_title
    )
    book.add_metadata("DC", "description", description)

    css = epub.EpubItem(
        uid="style", file_name="style/default.css", media_type="text/css", content=_CSS
    )
    book.add_item(css)

    items: list[Any] = []
    chapter_items: list[tuple[int, Any]] = []
    annex_items: list[Any] = []
    jsonl_lines: list[str] = []
    segment_count = 0
    chapter_count = 0

    chapters = sorted(work.chapters, key=lambda c: c.index)
    arc_of = _arc_by_chapter(work.arcs, chapters)
    await _report(progress, "chapitres", 0, len(chapters))
    for done, ch in enumerate(chapters, start=1):
        title = _chapter_heading(ch, translations, work.target_language)
        paragraphs: list[str] = []
        for seg in sorted(ch.segments, key=lambda s: s.index):
            row = translations.get(seg.id)
            if row is None:
                continue
            texte = row.texte
            published = apply_typography(texte, language=work.target_language)
            if seg.type != SegmentType.TITLE:
                # Le segment `title` est rendu comme titre (h1), jamais paragraphe.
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
                        # E-7 : provenance de la ligne publiée (invariant 9).
                        "context_hash": row.context_hash,
                        "model": row.model,
                        "status": row.status,
                        "author": _translation_author(row),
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
            chapter_items.append((ch.index, item))
            chapter_count += 1
        await _report(progress, "chapitres", done, len(chapters), f"chapitre {ch.index}")

    # Précondition d'export : zéro chapitre final = échec explicite, **avant**
    # toute écriture (une sortie vide ne remplace jamais une exportation
    # valide précédente). Le glossaire seul ne fait pas une œuvre exportable.
    if chapter_count == 0:
        stale_count = int(
            (
                await session.execute(
                    select(func.count())
                    .select_from(Chapter)
                    .where(Chapter.work_id == work_id, Chapter.status == "stale")
                )
            ).scalar_one()
        )
        cause = (
            f" ({stale_count} chapitre(s) stale : relancer la traduction)"
            if stale_count
            else ""
        )
        raise ValueError(
            f"aucune traduction finale a exporter pour {work_id} : "
            f"lancer l'etape Translate avant l'Export{cause}"
        )

    if notes:
        await _report(progress, "notes", 0, 1)
        notes_item = _notes_item(work, css)
        if notes_item is not None:
            book.add_item(notes_item)
            items.append(notes_item)
            annex_items.append(notes_item)
        await _report(progress, "notes", 1, 1)

    if glossary:
        await _report(progress, "glossaire", 0, 1)
        if bible is not None:
            gloss = _glossary_item(bible, css, work.target_language)
            if gloss is not None:
                book.add_item(gloss)
                items.append(gloss)
                annex_items.append(gloss)
        await _report(progress, "glossaire", 1, 1)

    if not items:
        raise ValueError(f"aucun contenu traduit à exporter pour {work_id}")

    book.spine = items
    # E-7 : TOC hiérarchique arc → chapitre ; les annexes restent hors sections
    # et les chapitres hors de toute tranche d'arc au premier niveau.
    book.toc = tuple(
        _toc_by_arc(arc_of, chapter_items, annex_items)
    )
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
