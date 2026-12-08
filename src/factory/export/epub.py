"""Reconstruction EPUB + JSONL bilingue (M5, invariants 1 & 7 : IDs stables, hors LLM).

L'EPUB est reconstruit depuis l'IR : métadonnées DC (titre, auteur, langue cible
``work.target_language``, langue source ``work.source_language``), TOC
hiérarchique arc/volume → chapitre (E-7), un fichier XHTML par chapitre rendu
(``lang`` = langue cible) et des ancres stables (section ``chapter-NNNN``,
paragraphes portant l'ID de segment). Balisage inline préservé (``<i>``,
``<b>``, ``</b>``, ``<br/>``), glossaire optionnel en annexe (décisions de la
bible), annexe « Notes » optionnelle (paratexte retiré à l'ingestion, non
traduit - E-5). Un JSONL bilingue d'alignement (un objet par segment publié,
clés ``source``/``target`` + provenance E-7 : ``context_hash``, ``model``,
``status``, ``author``) est écrit à côté, avec un schéma versionné et un ordre
stable (``factory.export.jsonl``, documenté dans ``docs/export-format.md``).
L'export est idempotent : il reconstruit depuis l'IR sans LLM, typographie
pilotée par le profil de langue cible.

Règle de sélection : la « traduction finale » d'un segment est la tentative la plus
haute parmi les statuts ``accepted`` / ``flagged`` (même règle que l'audit M4).
"""

from __future__ import annotations

import os
import tempfile
import zipfile
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from ebooklib import epub
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from factory.db import persist
from factory.db.orm import Chapter, Segment, Translation
from factory.export import jsonl as jsonl_export
from factory.export.jsonl import (
    chapter_anchor,
    chapter_file_name,
    chapter_href,
    rendered_chapter_indices,
)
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

#: Horodatage EPUB fixe (OPF ``dcterms:modified`` + membres ZIP) : determinisme.
EPUB_MTIME = datetime(1980, 1, 1)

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


def _render_paragraph(text: str, anchor: str) -> str:
    """Un paragraphe XHTML : échappement XML, balisage inline, ancre de segment."""
    escaped = _escape_html(text)
    for src, dst in _ALLOWED_TAGS:
        escaped = escaped.replace(src, dst)
    return f'<p id="{_escape_html(anchor)}">{escaped}</p>'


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


def _toc_by_arc(
    arc_of: dict[int, Arc],
    chapter_entries: Sequence[tuple[int, str, str]],
    annex_links: Sequence[Any],
) -> list[Any]:
    """TOC hiérarchique (E-7) : une section par arc/volume, puis ses chapitres.

    ``chapter_entries`` porte ``(index, titre, href)`` dans l'ordre de lecture ;
    chaque chapitre est un lien vers son ancre stable (``#chapter-NNNN``). Les
    chapitres hors de toute tranche d'arc restent au premier niveau ; les
    annexes (glossaire, notes) sont hors sections. Un arc sans nom reprend le
    repli générique ``#N`` (convention des libellés sans profil) ; le cas
    dégénéré - un arc unique non nommé couvrant tout - reste à plat (aucune
    structure à afficher).
    """
    groups: list[tuple[Arc | None, list[Any]]] = []
    for chapter_index, title, href in chapter_entries:
        link = epub.Link(href, title, f"toc-ch-{chapter_index:04d}")
        arc = arc_of.get(chapter_index)
        if groups and groups[-1][0] is arc:
            groups[-1][1].append(link)
        else:
            groups.append((arc, [link]))
    toc: list[Any] = []
    if len(groups) == 1 and (groups[0][0] is None or not groups[0][0].name):
        toc.extend(groups[0][1])
    else:
        for arc, kids in groups:
            if arc is None:
                toc.extend(kids)
            else:
                toc.append((epub.Section(arc.name or f"#{arc.index}"), tuple(kids)))
    toc.extend(annex_links)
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
        f'<section id="glossary"><h1>{label}</h1>'
        f"<p>{len(rows)} termes.</p><ul>{''.join(rows)}</ul></section></body></html>"
    )
    item = epub.EpubHtml(
        uid="glossary", title=label, file_name="glossaire.xhtml", lang=language
    )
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
        f'<section id="notes"><h1>{label}</h1>'
        f"<p>{len(rows)} note(s).</p><ul>{''.join(rows)}</ul></section></body></html>"
    )
    item = epub.EpubHtml(uid="notes", title=label, file_name="notes.xhtml", lang=language)
    item.content = content
    item.add_item(css)
    return item


async def _no_final_translations_error(session: AsyncSession, work_id: str) -> ValueError:
    """Erreur d'export explicite, avec la cause ``stale`` quand elle est connue."""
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
        f" ({stale_count} chapitre(s) stale : relancer la traduction)" if stale_count else ""
    )
    return ValueError(
        f"aucune traduction finale a exporter pour {work_id} : "
        f"lancer l'etape Translate avant l'Export{cause}"
    )


def _write_deterministic_epub(path: Path) -> None:
    """Reecrit le ZIP EPUB avec des metadonnees fixes (idempotence octet pour octet).

    ``ebooklib`` horodate chaque membre avec l'heure courante et ecrit
    ``dcterms:modified`` a la date du jour : deux exports successifs du meme IR
    differeraient. On fige ``mtime`` a l'ecriture puis on normalise l'archive :
    ``mimetype`` en premier et non compresse (exigence EPUB), autres membres
    tries par nom, horodatage fixe et droits fixes. Le contenu des membres est
    preserve tel quel.
    """
    with zipfile.ZipFile(path) as source:
        members = [
            (info.filename, source.read(info.filename)) for info in source.infolist()
        ]
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{path.stem}.", suffix=".tmp", dir=path.parent
    )
    os.close(fd)
    tmp_path = Path(tmp_name)
    try:
        with zipfile.ZipFile(
            tmp_path, "w", zipfile.ZIP_DEFLATED, compresslevel=9
        ) as target:
            ordered = sorted(members, key=lambda item: (item[0] != "mimetype", item[0]))
            for name, data in ordered:
                is_dir = name.endswith("/")
                info = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
                info.create_system = 0
                info.compress_type = (
                    zipfile.ZIP_STORED
                    if name == "mimetype" or is_dir
                    else zipfile.ZIP_DEFLATED
                )
                info.external_attr = (0o755 if is_dir else 0o644) << 16
                target.writestr(info, data)
        tmp_path.replace(path)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise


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
    chapter_toc: list[tuple[int, str, str]] = []
    annex_items: list[Any] = []
    annex_links: list[Any] = []
    chapter_count = 0

    chapters = sorted(work.chapters, key=lambda c: c.index)
    arc_of = jsonl_export.arc_by_chapter(work.arcs, chapters)
    await _report(progress, "chapitres", 0, len(chapters))
    for done, ch in enumerate(chapters, start=1):
        title = _chapter_heading(ch, translations, work.target_language)
        title_seg = next((s for s in ch.segments if s.type == SegmentType.TITLE), None)
        heading_anchor = (
            title_seg.id
            if title_seg is not None and title_seg.id in translations
            else chapter_anchor(ch.index)
        )
        paragraphs: list[str] = []
        for seg in sorted(ch.segments, key=lambda s: (s.index, s.id)):
            row = translations.get(seg.id)
            if row is None:
                continue
            if seg.type != SegmentType.TITLE:
                # Le segment `title` est rendu comme titre (h1), jamais paragraphe.
                published = apply_typography(row.texte, language=work.target_language)
                paragraphs.append(_render_paragraph(published, seg.id))
        if paragraphs:
            # chapitre sans texte traduit -> exclu de l'EPUB (et du JSONL)
            item = epub.EpubHtml(
                uid=f"chapter_{ch.index:04d}",
                title=title,
                file_name=chapter_file_name(ch.index),
                lang=work.target_language,
            )
            item.content = (
                '<html xmlns="http://www.w3.org/1999/xhtml"><body>'
                f'<section id="{_escape_html(chapter_anchor(ch.index))}">'
                f'<h1 id="{_escape_html(heading_anchor)}">{_escape_html(title)}</h1>'
                f"{''.join(paragraphs)}</section></body></html>"
            )
            item.add_item(css)
            book.add_item(item)
            items.append(item)
            chapter_toc.append((ch.index, title, chapter_href(ch.index)))
            chapter_count += 1
        await _report(progress, "chapitres", done, len(chapters), f"chapitre {ch.index}")

    # Précondition d'export : zéro chapitre final = échec explicite, **avant**
    # toute écriture (une sortie vide ne remplace jamais une exportation
    # valide précédente). Le glossaire seul ne fait pas une œuvre exportable.
    if chapter_count == 0:
        raise await _no_final_translations_error(session, work_id)

    if notes:
        await _report(progress, "notes", 0, 1)
        notes_item = _notes_item(work, css)
        if notes_item is not None:
            book.add_item(notes_item)
            items.append(notes_item)
            annex_items.append(notes_item)
            annex_links.append(
                epub.Link(f"{notes_item.file_name}#notes", notes_item.title, "toc-notes")
            )
        await _report(progress, "notes", 1, 1)

    if glossary:
        await _report(progress, "glossaire", 0, 1)
        if bible is not None:
            gloss = _glossary_item(bible, css, work.target_language)
            if gloss is not None:
                book.add_item(gloss)
                items.append(gloss)
                annex_items.append(gloss)
                annex_links.append(
                    epub.Link(f"{gloss.file_name}#glossary", gloss.title, "toc-glossary")
                )
        await _report(progress, "glossaire", 1, 1)

    if not items:
        raise ValueError(f"aucun contenu traduit à exporter pour {work_id}")

    book.spine = items
    # E-7 : TOC hiérarchique arc/volume -> chapitre ; les annexes restent hors
    # sections et les chapitres hors de toute tranche d'arc au premier niveau.
    book.toc = tuple(_toc_by_arc(arc_of, chapter_toc, annex_links))
    book.add_item(epub.EpubNcx())
    book.add_item(epub.EpubNav())

    records = jsonl_export.records_for_work(
        work, translations, chapter_indices={index for index, _, _ in chapter_toc}
    )
    segment_count = len(records)

    await _report(progress, "écriture", 0, 1, "EPUB + JSONL")
    out_dir = Path(output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    epub_path = out_dir / f"{work_id}.epub"
    epub.write_epub(str(epub_path), book, {"mtime": EPUB_MTIME})
    _write_deterministic_epub(epub_path)

    jsonl_path = out_dir / f"{work_id}.jsonl"
    jsonl_export.write_records(jsonl_path, records)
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


async def build_jsonl(
    session: AsyncSession,
    work_id: str,
    output_dir: str | Path,
    *,
    progress: ProgressFn | None = None,
) -> Path:
    """Écrit uniquement ``<output_dir>/<work_id>.jsonl`` depuis l'IR (aucun LLM).

    Même précondition que l'EPUB : au moins un chapitre rendu (un segment de
    corps publié). L'ordre, le schéma et l'échappement sont ceux de
    :mod:`factory.export.jsonl` ; une ré-exportation est octet pour octet
    idempotente.
    """
    work = await persist.load_work(session, work_id)
    if work is None:
        raise ValueError(f"œuvre introuvable : {work_id}")
    translations = await _load_final_translations(session, work_id)
    chapters = sorted(work.chapters, key=lambda chapter: chapter.index)
    rendered = rendered_chapter_indices(chapters, translations)
    if not rendered:
        raise await _no_final_translations_error(session, work_id)
    records = jsonl_export.records_for_work(
        work, translations, chapter_indices=rendered
    )

    await _report(progress, "écriture", 0, 1, "JSONL")
    out_dir = Path(output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"{work_id}.jsonl"
    jsonl_export.write_records(path, records)
    await _report(progress, "écriture", 1, 1, f"{len(records)} segment(s)")
    return path
