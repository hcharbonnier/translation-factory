"""Parser TXT / EPUB → texte brut structuré en chapitres (avant nettoyage).

Le découpage en chapitres repose sur les patterns de titre de chapitre du profil de
langue (``languages.ChapterRule``) : chinois ``第N章/节/回/卷`` (numéros arabes —
y compris pleine largeur — ou chinois), latins ``Chapter N`` / ``Chapitre N`` …
(numéros arabes ou romains). Deux replis garantissent qu'un texte produise
toujours au moins un chapitre (plan ingestion TXT) : l'heuristique de titres
agnostique du script (``heuristic_chapters`` : lignes isolées courtes, numéros
monotones, titres connus type Prologue) puis le chapitre unique de repli. Le
texte avant le premier titre (préambule) est conservé, jamais jeté. Pour l'EPUB, le
conteneur (ZIP, OPF, métadonnées) est délégué à ``ebooklib`` ; les documents XHTML
sont ordonnés par le spine (ordre de lecture canonique de l'EPUB), à défaut par le
TOC, à défaut par le manifeste. Le document de navigation (nav/ncx) est exclu :
ses entrées « Chapter N » créeraient des chapitres vides en doublon. Le contenu de
chaque document est converti en texte par ``_html_to_tokens`` (BeautifulSoup,
backend lxml) : seul le balisage inline ``<i>``, ``<b>``, ``<br/>`` est conservé
sous forme de jetons, équilibré ligne par ligne (exigence du segmenteur).

La langue source d'un EPUB provient de sa déclaration ``DC:language`` (garanties
par comparaison au script réel du texte, voir ``_epub_language``), à défaut de la
détection par script. La langue résolue est exposée sur ``ParsedWork.language`` :
le pipeline la consomme sans re-détecter (une re-détection par script sur le texte
des chapitres contournerait le garde-fou du parser). Les fragments adjacents de
même numéro (chapitre scindé en plusieurs fichiers, artefact courant des EPUB
Calibre) sont fusionnés (``_merge_adjacent_split_chapters``) : le doublon fatal de
``report.build_report`` ne se déclenche que pour des doublons non adjacents.
"""

from __future__ import annotations

import posixpath
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import unquote

from bs4 import (
    BeautifulSoup,
    CData,
    Comment,
    Declaration,
    Doctype,
    ProcessingInstruction,
    Tag,
)
from bs4.element import NavigableString

from factory.ingestion.chapter_rules import (
    TITLE_LEAD_SEPARATORS,
    compile_chapter_regex,
    heading_number,
    is_heading_line,
    is_volume_name,
    title_start_ok,
)
from factory.ingestion.normalizer import detect_language
from factory.languages import (
    ChapterRule,
    LanguageProfile,
    chinese_to_int,  # noqa: F401  (re-export)
    detect_source_language,
    detect_zh_variant,
    get_profile,
    normalize_language_code,
    parse_chapter_number,
    script_counts,
)


@dataclass
class RawChapter:
    index: int
    title: str | None
    text: str
    # Volume ouvert par ce chapitre (marqueur de la couche `volume_rules` vu
    # avant son titre) : None = pas de marqueur ; "" = marqueur sans titre.
    # Sert de frontière d'arc, jamais de numérotation.
    volume_title: str | None = None


@dataclass
class ParsedWork:
    title: str
    author: str | None
    chapters: list[RawChapter] = field(default_factory=list)
    # Langue source résolue par le parser (détection par script pour le TXT,
    # métadonnée EPUB + garde-fou, ou paramètre explicite). Le pipeline la
    # consomme telle quelle au lieu de re-détecter en aval.
    language: str | None = None
    # Mode de découpage de repli éventuel (provenance / diagnostic) :
    # "heuristic-headings" (titres heuristiques, index séquentiels) ou
    # "single-chapter" (tout le texte dans un chapitre unique). None = patterns
    # de titres du profil.
    fallback: str | None = None
    # Index de chapitre renumérotés séquentiellement (chemins de repli).
    renumbered: bool = False


# Heuristique de titres (repli agnostique du script, E2.2) : les primitives de
# détection (numéro, ligne de titre, extraction de candidats) vivent dans
# `chapter_rules`, partagées avec la validation E8.
_MIN_PROSE_BLOCK_CHARS = 60


def _normalize_newlines(text: str) -> str:
    """Unifie CRLF/CR en LF avant tout découpage.

    Le découpage se fait ligne à ligne sur ``\\n`` : un fichier CR seul (ancien
    Mac) ne produisait qu'une ligne, donc un chapitre unique ; en CRLF, les
    ``\\r`` restaient collés aux lignes internes. La normalisation est
    déterministe et s'applique à tous les chemins (règles, heuristique,
    chapitre unique), avant toute extraction de titre.
    """
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _effective_rules(
    profile: LanguageProfile, chapter_regex: str | None
) -> tuple[ChapterRule, ...]:
    if chapter_regex is None:
        return profile.chapter_rules
    return (ChapterRule(compile_chapter_regex(chapter_regex), parse_chapter_number),)


def _match_chapter_title(line: str, rules: tuple[ChapterRule, ...]) -> tuple[int, str | None] | None:
    """Retourne (numéro, titre) si la ligne est un titre de chapitre des règles."""
    for rule in rules:
        match = rule.pattern.match(line)
        if not match:
            continue
        raw_number = match.group(1)
        number = rule.parse_number(raw_number) if raw_number else None
        if number is None:
            continue
        groups = match.groups()
        title = ((groups[1] if len(groups) > 1 else "") or "").strip()
        probe = title or line[match.end() :].strip()
        if not title_start_ok(probe):
            continue  # phrase citant un titre (« 第三章，"异梦"。 »), pas un titre
        return number, (title or None)
    return None


def _split_lines_into_chapters(
    text: str,
    rules: tuple[ChapterRule, ...],
    volume_rules: tuple[ChapterRule, ...] = (),
) -> tuple[list[RawChapter], list[str]]:
    """Découpe par titres de chapitre ; retourne (chapitres, préambule).

    Le préambule (lignes avant le premier titre) est rendu à part : l'appelant
    le conserve (préfixé au premier chapitre) au lieu de le jeter en silence
    (E4). Un texte sans aucun titre ne produit aucun chapitre — les replis sont
    la responsabilité de ``parse_text``. Les en-têtes de volume (``volume_rules``)
    ne créent jamais de chapitre : placés comme un titre (ligne isolée), ils
    ouvrent le **chapitre suivant** (``volume_title``, frontière d'arc) uniquement
    s'ils le précèdent sans texte entre les deux — une note de fin de volume ou
    une annonce (« 第四卷预告： ») reste du texte (non-perte) et ne nomme rien.
    """
    chapters: list[RawChapter] = []
    preamble: list[str] = []
    current_index: int | None = None
    current_title: str | None = None
    current_volume: str | None = None
    current_lines: list[str] = []
    pending_volume: str | None = None
    has_pending_volume = False
    prose_since_volume = False

    text = _normalize_newlines(text)

    def flush() -> None:
        nonlocal current_index, current_title, current_volume, current_lines
        if current_index is not None:
            chapters.append(
                RawChapter(
                    index=current_index,
                    title=current_title,
                    text="\n".join(current_lines).strip(),
                    volume_title=current_volume,
                )
            )
        current_lines = []

    for line in text.split("\n"):
        matched = _match_chapter_title(line, rules)
        if matched is not None:
            flush()
            current_index, current_title = matched
            current_volume = pending_volume if (has_pending_volume and not prose_since_volume) else None
            pending_volume = None
            has_pending_volume = False
            prose_since_volume = False
            continue
        volume = _match_chapter_title(line, volume_rules) if volume_rules else None
        # Plausibilité de contenu d'une ligne de titre (ponctuation de fin de
        # phrase, TOC, séparateurs, longueur) : « Part 2 of him wanted to
        # leave. » est une phrase de corps, pas un en-tête. La preuve structurelle
        # (« ligne isolée ») est portée par l'adjacence au titre plus bas, pas par
        # les voisins immédiats — un en-tête peut suivre le corps sans ligne vide.
        if volume is not None and is_heading_line(line, prev_blank=True, next_nonblank=True):
            # Nom d'arc : un intitulé plausible, sinon aucun (« 终 », « 预告： »
            # sont des notes de volume, pas des noms).
            title = volume[1] or ""
            pending_volume = title.strip(TITLE_LEAD_SEPARATORS) if is_volume_name(title) else ""
            has_pending_volume = True
            prose_since_volume = False
        elif has_pending_volume and line.strip():
            prose_since_volume = True
        if current_index is not None:
            current_lines.append(line)
        else:
            preamble.append(line)
    flush()
    return chapters, preamble


def _prepend_preamble(chapter: RawChapter, preamble: list[str]) -> None:
    """Préfixe le préambule au texte du premier chapitre (aucune perte, E4)."""
    kept = [line for line in preamble if line.strip()]
    if not kept:
        return
    parts = kept + ([chapter.text] if chapter.text else [])
    chapter.text = "\n".join(parts).strip()


def heuristic_chapters(
    text: str, profile: LanguageProfile
) -> tuple[list[RawChapter], bool] | None:
    """Repli agnostique du script : titres = lignes courtes isolées (E2.2).

    Deux modes :
    - **numéroté / titres connus** : au moins un candidat porte un numéro (ou
      matche un titre non numéroté du profil, ex. « Prologue ») ; les numéros
      déclarés doivent être strictement croissants — sinon rejet, le repli
      « chapitre unique » s'applique. Les chapitres sont indexés séquentiellement
      (1..N), le numéro déclaré reste visible dans le titre.
    - **non numéroté** : aucun candidat structuré ; lignes isolées courtes
      (≥ 2) dont chaque bloc de prose suivant fait ≥ 60 caractères.

    Retourne (chapitres, renuméroté) ou None si le découpage est rejeté.
    """
    text = _normalize_newlines(text)
    lines = text.split("\n")
    structured: list[tuple[int, int | None]] = []
    generic: list[int] = []
    for i, line in enumerate(lines):
        stripped = line.strip()
        prev_blank = i == 0 or not lines[i - 1].strip()
        next_nonblank = i + 1 < len(lines) and bool(lines[i + 1].strip())
        if not is_heading_line(line, prev_blank, next_nonblank):
            continue
        number = heading_number(stripped)
        front = any(p.match(stripped) for p in profile.front_rules)
        if number is not None or front:
            structured.append((i, number))
        else:
            generic.append(i)

    if structured:
        numbers = [n for _, n in structured if n is not None]
        if not all(b > a for a, b in zip(numbers, numbers[1:], strict=False)):
            return None
        chosen = structured
    else:
        if len(generic) < 2:
            return None
        bounds_check = generic + [len(lines)]
        for k, start in enumerate(generic):
            body = "\n".join(lines[start + 1 : bounds_check[k + 1]])
            if len(body.strip()) < _MIN_PROSE_BLOCK_CHARS:
                return None
        chosen = [(i, None) for i in generic]

    chapters: list[RawChapter] = []
    bounds = [i for i, _ in chosen] + [len(lines)]
    renumbered = False
    for k, (line_index, declared) in enumerate(chosen):
        body_lines = lines[bounds[k] + 1 : bounds[k + 1]]
        if k == 0:
            body_lines = lines[:bounds[0]] + body_lines
        title = lines[line_index].strip()
        chapters.append(
            RawChapter(index=k + 1, title=title, text="\n".join(body_lines).strip())
        )
        if declared is not None and declared != k + 1:
            renumbered = True
    return chapters, renumbered


def parse_text(
    raw: str,
    title: str | None = None,
    language: str | None = None,
    chapter_regex: str | None = None,
) -> ParsedWork:
    """Découpe un texte brut en chapitres — **jamais 0 chapitre** (E2).

    Échelle de repli :
    1. patterns de titres du profil (ou la règle ``chapter_regex`` fournie) ;
    2. en-têtes de volume du profil (œuvre numérotée par volumes seuls)
       → ``fallback="volume-headings"`` ;
    3. heuristique de titres agnostique du script → ``fallback="heuristic-headings"``
       (index séquentiels, ``renumbered=True``) ;
    4. chapitre unique de repli → ``fallback="single-chapter"`` : un one-shot
       sans marqueur est une œuvre valide, pas une erreur.

    Le texte avant le premier titre (préambule) est préfixé au premier chapitre
    (E4) : aucune perte. Pour le profil ``other``, l'heuristique (2) est testée
    AVANT les patterns latins (filet de sécurité) : le détecteur est agnostique
    du script (« Глава 1 », « الفصل 12 »…), pas une liste de mots latins.
    """
    raw = _normalize_newlines(raw)
    resolved = language if language is not None else detect_language(raw)
    profile = get_profile(resolved)
    rules = _effective_rules(profile, chapter_regex)
    heuristic_first = profile.code == "other" and chapter_regex is None

    def from_rules() -> list[RawChapter]:
        chapters, preamble = _split_lines_into_chapters(raw, rules, profile.volume_rules)
        chapters = _merge_adjacent_split_chapters(chapters)
        if chapters and preamble:
            _prepend_preamble(chapters[0], preamble)
        return chapters

    def from_volumes() -> list[RawChapter]:
        # Repli de dernier recours : une œuvre numérotée par volumes seuls
        # (« 第N巻 » comme unique numérotation) — les volumes deviennent chapitres.
        chapters, preamble = _split_lines_into_chapters(raw, profile.volume_rules)
        chapters = _merge_adjacent_split_chapters(chapters)
        if chapters and preamble:
            _prepend_preamble(chapters[0], preamble)
        return chapters

    chapters: list[RawChapter] = []
    fallback: str | None = None
    renumbered = False

    if not heuristic_first:
        chapters = from_rules()
    if not chapters and profile.volume_rules and chapter_regex is None:
        chapters = from_volumes()
        if chapters:
            fallback = "volume-headings"
    if not chapters:
        heuristic = heuristic_chapters(raw, profile)
        if heuristic is not None:
            chapters, renumbered = heuristic
            fallback = "heuristic-headings"
    if not chapters and heuristic_first:
        chapters = from_rules()
    if not chapters:
        chapters = [RawChapter(index=1, title=title or "Sans titre", text=raw.strip())]
        fallback = "single-chapter"

    work_title = title
    if work_title is None and chapters:
        work_title = chapters[0].title or "Sans titre"
    return ParsedWork(
        title=work_title or "Sans titre",
        author=None,
        chapters=chapters,
        language=resolved,
        fallback=fallback,
        renumbered=renumbered,
    )


def parse_epub(path: str, language: str | None = None, chapter_regex: str | None = None) -> ParsedWork:
    """Parse un EPUB via ``ebooklib`` : documents XHTML ordonnés par le spine.

    Ordre des documents : spine (ordre de lecture canonique) > TOC > manifeste.
    Le document de navigation est exclu (chapitres fantômes en doublon). Sans
    ``language`` explicite, la langue vient de la métadonnée ``DC:language`` vérifiée
    contre le script réel du texte (``_epub_language``). La langue résolue est
    exposée sur ``ParsedWork.language`` : le pipeline la consomme sans re-détecter.
    Les fragments adjacents d'un chapitre scindé sont fusionnés. ``chapter_regex``
    (échappatoire E3.5) remplace les patterns de titre du profil.
    """
    from ebooklib import ITEM_DOCUMENT, epub

    book = epub.read_epub(path)
    title = book.get_metadata("DC", "title")
    work_title = title[0][0] if title else "Sans titre"
    author_meta = book.get_metadata("DC", "creator")
    author = author_meta[0][0] if author_meta else None

    items = [
        item
        for item in book.get_items_of_type(ITEM_DOCUMENT)
        if not isinstance(item, epub.EpubNav)
    ]
    if not items:
        return ParsedWork(
            title=work_title,
            author=author,
            language=language if language is not None else _epub_language(book, ""),
        )

    ordered = _order_documents(book, items)

    block_texts = [
        _html_to_tokens(item.get_body_content().decode("utf-8", errors="replace")) for item in ordered
    ]
    if language is None:
        language = _epub_language(book, "\n".join(block_texts))
    profile = get_profile(language)
    rules = _effective_rules(profile, chapter_regex)

    chapters: list[RawChapter] = []
    fallback: str | None = None
    renumbered = False
    for text in block_texts:
        # Le préambule de chaque document (couverture, page de titre) est
        # volontairement ignoré : artefacts de mise en page, pas du récit.
        chapters.extend(_split_lines_into_chapters(text, rules, profile.volume_rules)[0])
    if not chapters and profile.volume_rules and chapter_regex is None:
        # Repli de dernier recours (voir parse_text) : œuvre numérotée par volumes.
        for text in block_texts:
            chapters.extend(_split_lines_into_chapters(text, profile.volume_rules)[0])
        if chapters:
            fallback = "volume-headings"
    if not chapters:
        # Repli agnostique du script (comme `parse_text`, E2) : titres = lignes
        # isolées courtes. Les documents sont joints par une ligne vide pour que
        # le premier titre de chacun reste « isolé » (limite de document).
        heuristic = heuristic_chapters(
            "\n\n".join(t for t in block_texts if t.strip()), profile
        )
        if heuristic is not None:
            chapters, renumbered = heuristic
            fallback = "heuristic-headings"
    if not chapters:
        # Repli structurel de l'EPUB : un document = un chapitre (l'unité de
        # lecture du format). **Jamais 0 chapitre** (E2) : sans ce repli, un
        # EPUB dont aucun titre ne matche rendait une œuvre vide, et
        # l'ingestion criait « aucun texte extrait (encodage indéchiffrable) »
        # alors que le texte était là, entier, dans chaque document.
        index = 0
        for item, text in zip(ordered, block_texts, strict=True):
            if not text.strip():
                continue
            index += 1
            chapters.append(
                RawChapter(index=index, title=_document_heading(item, text), text=text)
            )
        if chapters:
            fallback = "document-chapters"

    return ParsedWork(
        title=work_title,
        author=author,
        chapters=_merge_adjacent_split_chapters(chapters),
        language=language,
        fallback=fallback,
        renumbered=renumbered,
    )


def _document_heading(item: Any, text: str) -> str | None:
    """Titre de repli d'un document EPUB (mode « un document = un chapitre »).

    Première ligne courte (titre en tête de document), à défaut le titre du
    manifeste, à défaut le nom du fichier sans extension.
    """
    first = next((line.strip() for line in text.split("\n") if line.strip()), "")
    if first and len(first) <= 80:
        return first
    title = str(getattr(item, "title", "") or "").strip()
    if title:
        return title
    name = posixpath.basename(unquote(str(item.get_name() or "")))
    return name.rsplit(".", 1)[0] or None


def _epub_language(book: Any, text: str) -> str:
    """Langue source de l'EPUB : la métadonnée ``DC:language`` d'abord, la détection
    par script à défaut — ou si le texte contredit la déclaration.

    La détection seule se laisse détourner : un unique hanzi (glose, nom) dans un
    texte massivement latin suffit à classer l'œuvre en chinois, ce qui détruit le
    découpage en chapitres (mauvais profil). La déclaration reste sujette à
    garde-fou : ``zh`` est départagé par sous-étiquettes (``hans``/``hant``,
    région) ou par fréquence de caractères ; ``en``/``fr`` exigent que le latin
    domine le script ; toute contradiction ou code inconnu retombe sur
    ``detect_source_language``.

    Le code déclaré est **normalisé** (`normalize_language_code`) : les producteurs
    écrivent ``en_US`` (souligné), ``eng`` (ISO 639-2) ou ``zh-Hans`` autant que
    ``en`` — sans quoi la déclaration est méconnue et la détection par script
    reprend la main (mesuré : EPUB anglais déclaré ``en_US`` + hanzi résiduel →
    classé ``zh-s``, 0 chapitre).
    """
    declared = book.get_metadata("DC", "language")
    if not declared:
        return detect_source_language(text)

    normalized = normalize_language_code(str(declared[0][0]))
    counts = script_counts(text)

    if normalized in ("zh", "zh-s", "zh-t") and counts["cjk"] > 0:
        if normalized in ("zh-s", "zh-t"):
            return normalized
        return detect_zh_variant(text)
    if normalized == "ja" and counts["kana"] > 0:
        return "ja"
    if normalized in ("en", "fr") and counts["latin"] > counts["cjk"]:
        return normalized
    return detect_source_language(text)


def _merge_adjacent_split_chapters(chapters: list[RawChapter]) -> list[RawChapter]:
    """Fusionne les fragments adjacents de même numéro en un chapitre logique.

    Les EPUB générés par Calibre découpent souvent un long chapitre en plusieurs
    fichiers, chacun répétant le titre en tête (ex. ``Chapter_3_split_000/001``) ;
    leur parsing produit des chapitres consécutifs de même index, signalés en
    doublon fatal par ``report.build_report``. La fusion concatène les textes,
    conserve le premier titre non vide. Les doublons NON adjacents restent des
    anomalies (le rapport les détecte toujours).
    """
    merged: list[RawChapter] = []
    for chapter in chapters:
        if merged and merged[-1].index == chapter.index:
            previous = merged[-1]
            joined = "\n".join(part for part in (previous.text, chapter.text) if part)
            previous.text = joined
            if previous.title is None:
                previous.title = chapter.title
            if previous.volume_title is None:
                previous.volume_title = chapter.volume_title
        else:
            merged.append(chapter)
    return merged


def _order_documents(book: Any, items: list[Any]) -> list[Any]:
    """Ordre de lecture des documents : spine > TOC > manifeste, sans perte.

    Le spine est l'ordre canonique de l'EPUB ; à sa lecture, ``book.spine`` vaut
    ``[(idref, linear), ...]``. Les documents hors spine ou non résolus sont
    ajoutés en fin d'ordre (ordre du manifeste) afin de ne rien perdre.
    """
    by_id = {item.get_id(): item for item in items}
    ordered: list[Any] = []
    for entry in getattr(book, "spine", None) or []:
        idref = entry[0] if isinstance(entry, (tuple, list)) else entry
        if isinstance(idref, str):
            item = by_id.pop(idref, None)
            if item is not None:
                ordered.append(item)
    if ordered:
        placed = {id(doc) for doc in ordered}
        ordered.extend(item for item in items if id(item) not in placed)
        return ordered
    return _order_by_toc(book, items) or list(items)


def _order_by_toc(book: Any, items: list[Any]) -> list[Any]:
    """Ordre par le sommaire : gère ``Link``, ``Section`` et entrées imbriquées
    ``(Section, [enfants])`` telles que produites par ebooklib (nav et ncx)."""
    hrefs: list[str] = []

    def _collect(entries: Any) -> None:
        for entry in entries or []:
            if isinstance(entry, (tuple, list)):
                if entry:
                    href = _toc_href(entry[0])
                    if href:
                        hrefs.append(href)
                if len(entry) > 1:
                    _collect(entry[1])
                continue
            href = _toc_href(entry)
            if href:
                hrefs.append(href)

    _collect(getattr(book, "toc", None))

    by_name: dict[str, Any] = {}
    by_basename: dict[str, Any] = {}
    for item in items:
        name = unquote(item.get_name())
        by_name.setdefault(name, item)
        by_basename.setdefault(posixpath.basename(name), item)

    ordered: list[Any] = []
    placed: set[int] = set()
    for href in hrefs:
        item = by_name.get(href) or by_basename.get(posixpath.basename(href))
        if item is not None and id(item) not in placed:
            ordered.append(item)
            placed.add(id(item))
    return ordered


def _toc_href(entry: Any) -> str | None:
    """HREF d'une entrée de sommaire : fragment retiré, pourcentage décodé."""
    href = getattr(entry, "href", None)
    if not isinstance(href, str) or not href:
        return None
    return unquote(href.split("#", 1)[0])


_NON_TEXT_NODES = (Comment, CData, ProcessingInstruction, Declaration, Doctype)
_DROP_TAGS = frozenset({"script", "style", "head", "title", "template", "nav", "svg", "math"})
_BLOCK_TAGS = frozenset(
    {
        "p", "div", "section", "article", "header", "footer", "aside", "blockquote",
        "li", "ul", "ol", "dl", "dt", "dd", "hr", "pre", "table", "thead", "tbody",
        "tr", "td", "th", "h1", "h2", "h3", "h4", "h5", "h6",
    }
)
_OPEN_TOKENS = {"i": "<i>", "em": "<i>", "b": "<b>", "strong": "<b>"}


def _close_token(token: str) -> str:
    return f"</{token[1:]}"


def _seal_inline(inline: list[str], out: list[str]) -> None:
    for token in reversed(inline):
        out.append(_close_token(token))


def _unseal_inline(inline: list[str], out: list[str]) -> None:
    for token in inline:
        out.append(token)


def _html_to_tokens(html: str) -> str:
    """Convertit le XHTML d'un document EPUB en texte + jetons inline ``<i>/<b>/<br/>``.

    Vraie analyse structurée (BeautifulSoup, backend lxml) plutôt que regex :
    attributs contenant ``>``, entités, commentaires et contenus ``<script>``,
    ``<style>``, ``<head>`` sont traités correctement ; les BOM (\ufeff) résiduels
    des fichiers sont retirés. Aux frontières de ligne (``<br/>``, début et fin de
    bloc), le balisage inline ouvert est fermé puis rouvert : chaque ligne produite
    est équilibrée, comme l'exige le segmenteur, et un bloc commence toujours sa
    propre ligne. Les lignes sont dépouillées de leurs espaces de tête/queue et
    les lignes vides retirées.
    """
    soup = BeautifulSoup(html, "lxml")
    out: list[str] = []
    _walk_html(soup, out, [])
    lines = [line.strip() for line in "".join(out).split("\n")]
    return "\n".join(line for line in lines if line)


def _walk_html(node: Tag, out: list[str], inline: list[str]) -> None:
    for child in node.children:
        if isinstance(child, Tag):
            name = (child.name or "").lower()
            if name in _DROP_TAGS:
                continue
            if name in _OPEN_TOKENS:
                token = _OPEN_TOKENS[name]
                out.append(token)
                inline.append(token)
                _walk_html(child, out, inline)
                out.append(_close_token(token))
                inline.pop()
                continue
            if name == "br":
                _seal_inline(inline, out)
                out.append("<br/>\n")
                _unseal_inline(inline, out)
                continue
            if name in _BLOCK_TAGS:
                _seal_inline(inline, out)
                if out and not out[-1].endswith("\n"):
                    # Un bloc commence toujours sa propre ligne, même précédé de
                    # texte libre ou de balisage inline (XHTML non strict).
                    out.append("\n")
                _walk_html(child, out, [])
                out.append("\n")
                _unseal_inline(inline, out)
                continue
            _walk_html(child, out, inline)
        elif isinstance(child, NavigableString) and not isinstance(child, _NON_TEXT_NODES):
            text = str(child).replace("\ufeff", "")
            out.append(text.replace("\n", " ") if inline else text)
