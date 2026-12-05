"""Tests du parser : découpage en chapitres, numéros chinois, langues latines, EPUB."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from factory.ingestion.parser import _html_to_tokens, _order_by_toc, chinese_to_int, parse_epub, parse_text


def test_chinese_to_int_arabic() -> None:
    assert chinese_to_int("123") == 123


def test_chinese_to_int_chinese() -> None:
    assert chinese_to_int("一") == 1
    assert chinese_to_int("十") == 10
    assert chinese_to_int("二十三") == 23
    assert chinese_to_int("一百") == 100
    assert chinese_to_int("一百二十三") == 123
    assert chinese_to_int("两") == 2


def test_chinese_to_int_shorthand_forms() -> None:
    # Unités élidées (一百三 = 130, 二万三 = 23000) ; 零 explicite force les unités.
    assert chinese_to_int("二万三") == 23000
    assert chinese_to_int("二万三千") == 23000
    assert chinese_to_int("二万零三") == 20003
    assert chinese_to_int("一百三") == 130
    assert chinese_to_int("一千零五") == 1005
    assert chinese_to_int("一千五") == 1500
    assert chinese_to_int("二百三万") == 2300000
    assert chinese_to_int("十万") == 100000
    assert chinese_to_int("万") == 10000


def test_chinese_to_int_invalid() -> None:
    assert chinese_to_int("abc") is None
    assert chinese_to_int("") is None


def test_parse_text_splits_chapters() -> None:
    raw = "第一章 起点\n他醒了。\n第二章 离开\n他走了。"
    parsed = parse_text(raw)
    assert [c.index for c in parsed.chapters] == [1, 2]
    assert parsed.chapters[0].title == "起点"
    assert parsed.chapters[0].text == "他醒了。"
    assert parsed.chapters[1].text == "他走了。"


def test_parse_text_chinese_numbers() -> None:
    raw = "第一百二十三章 风起\n内容一\n第一百二十四章 云涌\n内容二"
    parsed = parse_text(raw)
    assert [c.index for c in parsed.chapters] == [123, 124]


def test_parse_text_no_chapters_single_fallback() -> None:
    # Sans aucun marqueur : repli « chapitre unique » (jamais 0 chapitre),
    # texte conservé — un one-shot sans titre est une œuvre valide.
    parsed = parse_text("aucun chapitre ici", title="monfichier")
    assert parsed.fallback == "single-chapter"
    assert [c.index for c in parsed.chapters] == [1]
    assert parsed.chapters[0].title == "monfichier"
    assert parsed.chapters[0].text == "aucun chapitre ici"


def test_parse_text_preserves_order_with_gap() -> None:
    raw = "第一章 一\nA\n第三章 三\nC"
    parsed = parse_text(raw)
    assert [c.index for c in parsed.chapters] == [1, 3]


def test_parse_text_english_chapters() -> None:
    raw = "Chapter 1 The Start\nText A\nChapter 2 The End\nText B"
    parsed = parse_text(raw, language="en")
    assert [c.index for c in parsed.chapters] == [1, 2]
    assert parsed.chapters[0].title == "The Start"
    assert parsed.chapters[0].text == "Text A"
    assert parsed.chapters[1].title == "The End"
    assert parsed.chapters[1].text == "Text B"


def test_parse_text_french_chapters() -> None:
    raw = "Chapitre 1 Le Début\nTexte A\nChapitre 2 La Fin\nTexte B"
    parsed = parse_text(raw, language="fr")
    assert [c.index for c in parsed.chapters] == [1, 2]
    assert parsed.chapters[0].title == "Le Début"
    assert parsed.chapters[1].title == "La Fin"


def test_parse_text_auto_detect_english() -> None:
    raw = "Chapter 1 The Start\nHe walked into the room. It was dark."
    parsed = parse_text(raw)
    assert [c.index for c in parsed.chapters] == [1]


def test_parse_text_japanese_wa_chapters() -> None:
    # Titres 第N話 (web-novels japonais type Syosetu) + numéro kanji.
    raw = "第一話 始まり\n田中は歩いた。\n第二話 決意\n彼は走った。"
    parsed = parse_text(raw, language="ja")
    assert [c.index for c in parsed.chapters] == [1, 2]
    assert parsed.chapters[0].title == "始まり"
    assert parsed.chapters[0].text == "田中は歩いた。"
    assert parsed.chapters[1].title == "決意"


def test_parse_text_auto_detect_japanese() -> None:
    raw = "第1話 始まり\n田中は歩いた。「行くぞ」と言った。"
    parsed = parse_text(raw)
    assert [c.index for c in parsed.chapters] == [1]


def test_parse_text_exposes_resolved_language() -> None:
    # La langue résolue (détectée ou explicite) est exposée pour éviter toute
    # re-détection en aval.
    assert parse_text("第一章 醒来\n他睁开眼睛。").language == "zh-s"
    assert parse_text("Chapter 1 Start\nSome body.", language="en").language == "en"


def test_parse_text_merges_adjacent_duplicate_chapters() -> None:
    # TXT : fragments adjacents de même numéro (titre répété, chapitre scindé)
    # fusionnés — les doublons NON adjacents restent fatals pour le rapport.
    raw = "Chapter 1 First\nPart one body.\nChapter 1 First\nPart two body."
    parsed = parse_text(raw, language="en")
    assert [c.index for c in parsed.chapters] == [1]
    assert parsed.chapters[0].title == "First"
    assert parsed.chapters[0].text == "Part one body.\nPart two body."


# ---------------------------------------------------------------------------
# Plan ingestion TXT : replis jamais-0, préambule conservé, multilingue.
# ---------------------------------------------------------------------------


def test_parse_text_fullwidth_digits() -> None:
    # Chiffres pleine largeur (第１章) : reconnus comme les chiffres arabes.
    parsed = parse_text("第１章 醒来\n他睁开眼睛。\n第２章 离开\n他走了。")
    assert [c.index for c in parsed.chapters] == [1, 2]
    assert parsed.chapters[0].title == "醒来"
    assert parsed.fallback is None


def test_parse_text_preserves_preamble() -> None:
    # E4 : le texte avant le premier titre est préfixé au premier chapitre,
    # jamais jeté en silence.
    raw = "Avant-propos : comment tout a commencé.\n\n第一章 A\nbody1\n第二章 B\nbody2"
    parsed = parse_text(raw, language="zh-s")
    assert [c.index for c in parsed.chapters] == [1, 2]
    assert parsed.chapters[0].text.startswith("Avant-propos : comment tout a commencé.")
    assert "body1" in parsed.chapters[0].text


def test_parse_text_heuristic_russian() -> None:
    # Profil `ru` réel : « Глава N » est reconnu par le profil (plus de repli
    # heuristique), avec le titre capturé après le numéro.
    raw = (
        "Глава 1 Начало\nОн проснулся рано утром и выглянул в окно.\n\n"
        "Глава 2 Конец\nИ всё закончилось довольно быстро."
    )
    parsed = parse_text(raw)
    assert parsed.language == "ru"
    assert parsed.fallback is None
    assert [c.index for c in parsed.chapters] == [1, 2]
    assert parsed.chapters[0].title == "Начало"
    assert parsed.chapters[0].text == "Он проснулся рано утром и выглянул в окно."


def test_parse_text_heuristic_arabic() -> None:
    raw = (
        "الفصل 1 البداية\nكان هناك رجل يعيش في مدينة صغيرة على البحر.\n\n"
        "الفصل 2 النهاية\nوانتهت القصة كما بدأت، بهدوء."
    )
    parsed = parse_text(raw)
    assert parsed.language == "ar"
    assert parsed.fallback is None
    assert [c.index for c in parsed.chapters] == [1, 2]
    assert parsed.chapters[0].title == "البداية"


def test_parse_text_korean_auto_detection_uses_profile_rules() -> None:
    # Le hangul était classé `other` (gap de détection) : le profil `ko` réel
    # prend maintenant le chapitrage `제N장` sans passer par l'heuristique.
    raw = (
        "제1장 시작\n한국어 본문입니다. 이야기가 시작됩니다.\n\n"
        "제2장 끝\n이야기가 끝났습니다."
    )
    parsed = parse_text(raw)
    assert parsed.language == "ko"
    assert parsed.fallback is None
    assert [c.index for c in parsed.chapters] == [1, 2]
    assert parsed.chapters[0].title == "시작"


def test_parse_text_heuristic_unnumbered() -> None:

    # Sans aucune numérotation : lignes isolées courtes ≥ 2, blocs de prose
    # suffisants → chapitres à index séquentiels.
    raw = (
        "Première partie\nIl se passa bien des choses ce jour-là dans la ville, "
        "et personne ne s'en aperçut vraiment sur le moment.\n\n"
        "Seconde partie\nLe lendemain, tout avait changé d'aspect, et les rues "
        "elles-mêmes semblaient autres."
    )
    parsed = parse_text(raw)
    assert parsed.fallback == "heuristic-headings"
    assert [c.index for c in parsed.chapters] == [1, 2]
    assert parsed.chapters[0].title == "Première partie"


def test_parse_text_heuristic_renumbers_declared() -> None:
    # Chemin heuristique explicite (profil `other`) : numéros déclarés 3 et 5
    # (trous) renumérotés séquentiellement, les trous ne sont jamais fatals.
    raw = (
        "Глава 3 Три\nДостаточно длинный текст третьей главы, чтобы блок прозы "
        "соответствовал порогу длины.\n\n"
        "Глава 5 Пять\nДостаточно длинный текст пятой главы, чтобы блок прозы "
        "соответствовал порогу длины."
    )
    parsed = parse_text(raw, language="other")
    assert parsed.fallback == "heuristic-headings"
    assert parsed.renumbered is True
    assert [c.index for c in parsed.chapters] == [1, 2]


def test_parse_text_heuristic_rejects_non_monotonic() -> None:
    # Chemin heuristique explicite (profil `other`) : numéros décroissants →
    # heuristique rejetée → chapitre unique de repli.
    raw = (
        "Глава 5 Пять\nДостаточно длинный текст пятой главы, чтобы блок прозы "
        "соответствовал порогу длины.\n\n"
        "Глава 3 Три\nДостаточно длинный текст третьей главы, чтобы блок прозы "
        "соответствовал порогу длины."
    )
    parsed = parse_text(raw, language="other")
    assert parsed.fallback == "single-chapter"
    assert [c.index for c in parsed.chapters] == [1]



def test_parse_text_roman_numerals() -> None:
    raw = "Chapter XII The Fall\nText A\nChapter XIII The Rise\nText B"
    parsed = parse_text(raw, language="en")
    assert [c.index for c in parsed.chapters] == [12, 13]
    assert parsed.chapters[0].title == "The Fall"


def test_parse_text_front_rules_unnumbered() -> None:
    # Titres non numérotés connus du profil (Prologue/Épilogue) : reconnus par
    # l'heuristique à index séquentiels, jamais comme trous fatals.
    raw = (
        "Prologue\nIn the beginning there was nothing but darkness and silence "
        "everywhere around them.\n\n"
        "Epilogue\nAnd so their story came to its quiet end, far from everything.\n"
    )
    parsed = parse_text(raw, language="en")
    assert parsed.fallback == "heuristic-headings"
    assert [c.index for c in parsed.chapters] == [1, 2]
    assert parsed.chapters[0].title == "Prologue"


def test_parse_text_chapter_regex_override() -> None:
    raw = "Sezione 1 - Inizio\ntesto qui abbastanza lungo.\nSezione 2 - Fine\ntesto la lungo."
    parsed = parse_text(raw, language="other", chapter_regex=r"^Sezione ([0-9]+) - (.*)$")
    assert parsed.fallback is None
    assert [c.index for c in parsed.chapters] == [1, 2]
    assert parsed.chapters[0].title == "Inizio"


def test_parse_text_chapter_regex_invalid() -> None:
    with pytest.raises(ValueError):
        parse_text("x", chapter_regex="(")
    with pytest.raises(ValueError):
        parse_text("x", chapter_regex="pas de groupe")
    with pytest.raises(ValueError):
        parse_text("x", chapter_regex="x" * 500)


# ---------------------------------------------------------------------------
# _html_to_tokens : conversion XHTML → texte + jetons inline.
# ---------------------------------------------------------------------------


def test_html_to_tokens_drops_script_style_head_comments() -> None:
    html = (
        "<html><head><title>Book</title>"
        "<style>p { color: red; }</style>"
        "<script>var x = 1;</script></head>"
        "<body><!-- hidden --><p>Visible text.</p></body></html>"
    )
    assert _html_to_tokens(html) == "Visible text."


def test_html_to_tokens_preserves_inline_tokens() -> None:
    html = "<p>He said <i>hello</i> and <b>left</b>.</p><p>She <em>stayed</em>.</p>"
    assert _html_to_tokens(html) == "He said <i>hello</i> and <b>left</b>.\nShe <i>stayed</i>."


def test_html_to_tokens_br_inside_italic_rebalances_per_line() -> None:
    html = "<p>a <i>b<br/>c</i> d</p>"
    assert _html_to_tokens(html) == "a <i>b</i><br/>\n<i>c</i> d"


def test_html_to_tokens_decodes_entities_and_tolerates_gt_in_attributes() -> None:
    html = '<p data-note="a>b">Tom &amp; Jerry &laquo;won&raquo;</p>'
    assert _html_to_tokens(html) == "Tom & Jerry «won»"


def test_html_to_tokens_lists_get_line_separators() -> None:
    html = "<p>A</p><ul><li>one</li><li>two</li></ul><p>B</p>"
    assert _html_to_tokens(html) == "A\none\ntwo\nB"


def test_html_to_tokens_strips_bom_artifacts() -> None:
    html = "<p>﻿Real text.</p>"
    assert _html_to_tokens(html) == "Real text."


def test_html_to_tokens_separates_loose_text_from_blocks() -> None:
    # XHTML non strict : texte libre entre/avant des blocs — un bloc commence
    # toujours sa propre ligne, sans concaténation avec le texte qui précède.
    html = "<p>One</p>Loose<p>Two</p>"
    assert _html_to_tokens(html) == "One\nLoose\nTwo"


# ---------------------------------------------------------------------------
# parse_epub : ordre spine > TOC > manifeste, navigation exclue, jetons conservés.
# ---------------------------------------------------------------------------


def _write_epub(
    path: Path,
    chapters: list[tuple[str, str]],
    *,
    language: str = "en",
    spine_order: list[int] | None = None,
    toc_order: list[int] | None = None,
) -> None:
    """Écrit un EPUB minimal : un document XHTML par chapitre, nav et ncx inclus."""
    from ebooklib import epub

    book = epub.EpubBook()
    book.set_identifier("test-book")
    book.set_title("Test Book")
    book.set_language(language)
    book.add_author("A. Author")

    items: list[Any] = []
    for i, (title, body) in enumerate(chapters, start=1):
        item = epub.EpubHtml(title=title, file_name=f"chap_{i:04d}.xhtml", lang=language)
        item.content = f"<html><body><h1>{title}</h1>{body}</body></html>"
        book.add_item(item)
        items.append(item)

    book.add_item(epub.EpubNcx())
    book.add_item(epub.EpubNav())

    assert len(chapters) > 0
    spine = spine_order if spine_order is not None else list(range(len(items)))
    toc = toc_order if toc_order is not None else list(range(len(items)))
    book.spine = [items[i] for i in spine]
    book.toc = [items[i] for i in toc]
    epub.write_epub(str(path), book, {})


def test_parse_epub_finds_chapters(tmp_path: Path) -> None:
    path = tmp_path / "book.epub"
    _write_epub(
        path,
        [
            ("Chapter 1: The Start", "<p>First <i>line</i> here.</p><p>Second line.</p>"),
            ("Chapter 2: The End", "<p>Bye.</p>"),
        ],
    )
    parsed = parse_epub(str(path))
    assert parsed.title == "Test Book"
    assert parsed.author == "A. Author"
    assert [c.index for c in parsed.chapters] == [1, 2]
    assert parsed.chapters[0].title == "The Start"
    assert parsed.chapters[0].text == "First <i>line</i> here.\nSecond line."
    assert parsed.chapters[1].title == "The End"
    assert parsed.chapters[1].text == "Bye."


def test_parse_epub_chinese_chapters(tmp_path: Path) -> None:
    path = tmp_path / "zh.epub"
    _write_epub(
        path,
        [
            ("第一章 醒来", "<p>他睁开眼睛。</p>"),
            ("第二章 离开", "<p>他走了。</p>"),
        ],
        language="zh",
    )
    parsed = parse_epub(str(path))
    assert [c.index for c in parsed.chapters] == [1, 2]
    assert parsed.chapters[0].title == "醒来"
    assert parsed.chapters[0].text == "他睁开眼睛。"


def test_parse_epub_spine_order_fixes_manifest_order(tmp_path: Path) -> None:
    path = tmp_path / "shuffled.epub"
    _write_epub(
        path,
        [
            ("Chapter 2: The End", "<p>Second body.</p>"),
            ("Chapter 1: The Start", "<p>First body.</p>"),
        ],
        spine_order=[1, 0],
        toc_order=[1, 0],
    )
    parsed = parse_epub(str(path))
    assert [c.index for c in parsed.chapters] == [1, 2]
    assert parsed.chapters[0].title == "The Start"
    assert parsed.chapters[0].text == "First body."
    assert parsed.chapters[1].text == "Second body."


def test_parse_epub_toc_order_without_spine(tmp_path: Path) -> None:
    path = tmp_path / "toc_only.epub"
    _write_epub(
        path,
        [
            ("Chapter 2: The End", "<p>Second body.</p>"),
            ("Chapter 1: The Start", "<p>First body.</p>"),
        ],
        spine_order=[],
        toc_order=[1, 0],
    )
    parsed = parse_epub(str(path))
    assert [c.index for c in parsed.chapters] == [1, 2]
    assert parsed.chapters[0].text == "First body."


def test_parse_epub_excludes_navigation_documents(tmp_path: Path) -> None:
    # Le document nav liste « Chapter N » ; s'il fuitait, on obtiendrait des
    # chapitres vides en doublon (indices 1, 1, 2, 2).
    path = tmp_path / "nav.epub"
    _write_epub(
        path,
        [
            ("Chapter 1: The Start", "<p>First body.</p>"),
            ("Chapter 2: The End", "<p>Second body.</p>"),
        ],
    )
    parsed = parse_epub(str(path))
    assert [c.index for c in parsed.chapters] == [1, 2]
    assert parsed.chapters[0].text == "First body."
    assert parsed.chapters[1].text == "Second body."


def test_parse_epub_excludes_inline_style_and_scripts(tmp_path: Path) -> None:
    path = tmp_path / "styled.epub"
    body = (
        "<p>Real text.</p>"
        "<style>p { margin: 0; }</style>"
        "<script>if (a > b) { run(); }</script>"
    )
    _write_epub(path, [("Chapter 1: Styled", body)])
    parsed = parse_epub(str(path))
    assert [c.index for c in parsed.chapters] == [1]
    assert parsed.chapters[0].text == "Real text."


def test_parse_epub_merges_split_chapter_fragments(tmp_path: Path) -> None:
    # Chapitre scindé en deux fichiers (artefact Calibre « _split_000/_001 ») :
    # fragment réduit au titre, puis fragment complet. Sans fusion, le doublon
    # d'index serait fatal pour report.build_report.
    path = tmp_path / "split.epub"
    _write_epub(
        path,
        [
            ("Chapter 3", ""),
            ("Chapter 3: The Uncanny Dream", "<p>Real content.</p>"),
        ],
    )
    parsed = parse_epub(str(path))
    assert [c.index for c in parsed.chapters] == [3]
    assert parsed.chapters[0].title == "The Uncanny Dream"
    assert parsed.chapters[0].text == "Real content."


def test_parse_epub_declared_language_beats_stray_hanzi(tmp_path: Path) -> None:
    # Un unique hanzi (glose) dans un texte massivement latin ne doit pas
    # détourner la détection vers le chinois : la déclaration DC:language (« en »)
    # première, garantie par comparaison au script réel du texte.
    path = tmp_path / "hijack.epub"
    body = "<p>English narration with a stray 回 gloss in the middle.</p>"
    _write_epub(path, [("Chapter 1: Start", body)])
    parsed = parse_epub(str(path))
    assert [c.index for c in parsed.chapters] == [1]
    assert parsed.chapters[0].text.startswith("English narration")


def test_parse_epub_wrong_declaration_falls_back_to_script(tmp_path: Path) -> None:
    # EPUB déclaré « en » mais écrit en chinois : la déclaration contredite par
    # le texte est ignorée, la détection par script prend le relais.
    path = tmp_path / "mislabeled.epub"
    _write_epub(path, [("第一章 醒来", "<p>他睁开眼睛。</p>")], language="en")
    parsed = parse_epub(str(path))
    assert [c.index for c in parsed.chapters] == [1]
    assert parsed.chapters[0].text == "他睁开眼睛。"


def test_parse_epub_declared_zh_variants(tmp_path: Path) -> None:
    path_s = tmp_path / "zhs.epub"
    _write_epub(path_s, [("第一章 醒来", "<p>他睁开眼睛。</p>")], language="zh-CN")
    assert [c.index for c in parse_epub(str(path_s)).chapters] == [1]

    path_t = tmp_path / "zht.epub"
    _write_epub(path_t, [("第一章 醒來", "<p>他睜開眼睛。</p>")], language="zh-TW")
    assert [c.index for c in parse_epub(str(path_t)).chapters] == [1]


def test_parse_epub_exposes_resolved_language(tmp_path: Path) -> None:
    # La langue résolue (métadonnée vérifiée par script) est exposée sur
    # ParsedWork.language — le pipeline la consomme au lieu de re-détecter,
    # ce qui détournerait le hanzi résiduel vers le profil chinois.
    path = tmp_path / "lang.epub"
    body = "<p>English narration with a stray 回 gloss.</p>"
    _write_epub(path, [("Chapter 1: Start", body)], language="en")
    assert parse_epub(str(path)).language == "en"


def test_parse_epub_explicit_language_overrides_declaration(tmp_path: Path) -> None:
    # Langue forcée par l'appelant : déclaration (« en ») et détection par
    # script sont court-circuitées.
    path = tmp_path / "forced.epub"
    _write_epub(path, [("第一章 醒来", "<p>他睁开眼睛。</p>")], language="en")
    parsed = parse_epub(str(path), language="zh-s")
    assert [c.index for c in parsed.chapters] == [1]
    assert parsed.language == "zh-s"


def test_parse_epub_appends_documents_missing_from_spine(tmp_path: Path) -> None:
    # Le spine ne référence que le premier document (« Chapter 2 ») : le second
    # (« Chapter 1 »), hors spine, est ajouté en fin d'ordre — sans perte.
    path = tmp_path / "partial_spine.epub"
    _write_epub(
        path,
        [
            ("Chapter 2: The End", "<p>Second body.</p>"),
            ("Chapter 1: The Start", "<p>First body.</p>"),
        ],
        spine_order=[0],
        toc_order=[0, 1],
    )
    parsed = parse_epub(str(path))
    assert [c.index for c in parsed.chapters] == [2, 1]
    assert parsed.chapters[1].text == "First body."


def test_order_by_toc_handles_sections_and_basename_fallback() -> None:
    from ebooklib import epub

    one = epub.EpubHtml(file_name="Text/chap_0001.xhtml")
    two = epub.EpubHtml(file_name="Text/chap_0002.xhtml")
    # Entrée imbriquée (Section, [enfants]) : le href de la Section ne
    # correspond à aucun nom complet → repli par basename ; le Link résout,
    # lui, par nom complet.
    section = epub.Section("Part One", href="other/chap_0001.xhtml")
    link = epub.Link("Text/chap_0002.xhtml", "Chapter 2", "c2")
    book = SimpleNamespace(toc=[(section, [link])])

    ordered = _order_by_toc(book, [two, one])

    assert [item.get_name() for item in ordered] == ["Text/chap_0001.xhtml", "Text/chap_0002.xhtml"]


def test_volume_headers_are_not_chapters() -> None:
    # Les en-têtes 第N卷 sont des frontières d'arc (couche volume), jamais des
    # chapitres numérotés — ils entreraient en collision avec 第1章…第N章.
    raw = "\n".join(
        [
            "内容简介：",
            "第一卷 天元篇",
            "第一章 起点",
            "正文一。",
            "第一回合，分别输入，一倍标准灵能！",
            "第三章，\u201c异梦\u201d。",
            "正文二。",
            "第二章 离开",
            "正文三。",
            "第二卷 飞星篇",
            "第三章 归来",
            "正文四。",
        ]
    )
    parsed = parse_text(raw)
    assert [c.index for c in parsed.chapters] == [1, 2, 3]
    assert parsed.chapters[0].volume_title == "天元篇"
    assert parsed.chapters[1].volume_title is None
    assert parsed.chapters[2].volume_title == "飞星篇"
    # Non-perte : aucune ligne n'est supprimée (marqueurs et phrases citées inclus).
    kept = "\n".join(c.text for c in parsed.chapters)
    for fragment in ("内容简介：", "第一卷 天元篇", "第一回合", "异梦", "正文四。"):
        assert fragment in kept


def test_round_lines_are_not_titles() -> None:
    # 回合 = manche/round : « 第N回合 » n'est jamais un titre de chapitre.
    raw = "\n".join(
        [
            "第一章 启程",
            "正文。",
            "第一回合，分别输入！",
            "第二回合，两倍输入！",
            "正文。",
            "第二章 结束",
            "正文。",
        ]
    )
    parsed = parse_text(raw)
    assert [c.index for c in parsed.chapters] == [1, 2]


def test_cited_title_line_is_not_a_title() -> None:
    # « 第三章，"异梦"。 » est une phrase citant un titre, pas un titre.
    raw = "\n".join(
        ["第一章 起点", "正文。", "第三章，\u201c异梦\u201d。", "正文。", "第二章 离开", "正文。"]
    )
    parsed = parse_text(raw)
    assert [c.index for c in parsed.chapters] == [1, 2]


def test_volume_only_work_falls_back_to_volume_numbering() -> None:
    # Œuvre numérotée par volumes seuls : les volumes deviennent chapitres
    # (repli de dernier recours), sinon tout le texte retomberait en un chapitre.
    raw = "\n".join(["第一卷 天元篇", "正文一。", "第二卷 飞星篇", "正文二。"])
    parsed = parse_text(raw)
    assert parsed.fallback == "volume-headings"
    assert [c.index for c in parsed.chapters] == [1, 2]
    assert parsed.chapters[0].title == "天元篇"
    assert parsed.chapters[1].text == "正文二。"


def test_ja_volume_headers_are_not_chapters() -> None:
    raw = "\n".join(["第一巻 風起", "第一章 はじまり", "本文。", "第二章 つづき", "本文。"])
    parsed = parse_text(raw, language="ja")
    assert [c.index for c in parsed.chapters] == [1, 2]
    assert parsed.chapters[0].volume_title == "風起"


def test_fr_volume_headers_are_not_chapters() -> None:
    raw = "\n".join(
        [
            "Partie 1 - Origines",
            "Chapitre 1 - Le départ",
            "Texte A.",
            "Partie 2 - Tempêtes",
            "Chapitre 2 - La suite",
            "Texte B.",
        ]
    )
    parsed = parse_text(raw, language="fr")
    assert [c.index for c in parsed.chapters] == [1, 2]
    assert parsed.chapters[0].volume_title == "Origines"
    assert parsed.chapters[1].volume_title == "Tempêtes"


def test_volume_note_never_names_an_arc() -> None:
    # Une annonce ou une note de fin de volume (预告/终) n'ouvre rien : elle est
    # suivie de corps (« 第四卷预告： ») ou son nom n'est pas un intitulé (« 终 »).
    raw = "\n".join(
        [
            "第一章 起点",
            "正文。",
            "",
            "第四卷预告：",
            "预告正文，相当长的一行说明。",
            "",
            "第二章 离开",
            "正文。",
            "",
            "第一卷终",
            "",
            "第三章 归来",
            "正文。",
        ]
    )
    parsed = parse_text(raw)
    assert [c.index for c in parsed.chapters] == [1, 2, 3]
    # « 第四卷预告： » suivi de corps : le marqueur n'ouvre pas le chapitre 2.
    assert parsed.chapters[1].volume_title is None
    # « 第一卷终 » adjacent au titre : frontière, mais nom de note écarté.
    assert parsed.chapters[2].volume_title == ""


def test_latin_body_sentence_is_not_a_volume_marker() -> None:
    # « Part 2 of him wanted to leave. » en fin de chapitre : phrase de corps,
    # pas un en-tête de volume (ponctuation de fin de phrase).
    raw = "\n".join(
        [
            "Chapitre 1 - Le d\u00e9part",
            "Texte A.",
            "",
            "Part 2 of him wanted to leave.",
            "",
            "Chapitre 2 - La suite",
            "Texte B.",
        ]
    )
    parsed = parse_text(raw, language="fr")
    assert [c.index for c in parsed.chapters] == [1, 2]
    assert parsed.chapters[1].volume_title is None


def test_separator_led_titles_match_without_rule_separators() -> None:
    # Une règle --chapter-regex sans classe de séparateurs ne perd pas
    # « 第N章：titre » (sinon trous fataux).
    raw = "\n".join(["第一章：归来", "正文。", "第二章：离别", "正文。"])
    parsed = parse_text(raw, chapter_regex=r"^第([一二三]+)章(.*)$")
    assert [c.index for c in parsed.chapters] == [1, 2]
    assert parsed.chapters[0].title == "：归来"


# ---------------------------------------------------------------------------
# Non-régression w009/w010 (21/10) : code de langue locale, script dominant,
# jamais 0 chapitre sur EPUB.
# ---------------------------------------------------------------------------


def test_parse_epub_locale_language_code_beats_stray_hanzi(tmp_path: Path) -> None:
    """EPUB déclaré `en_US` (Calibre) : la déclaration prime, malgré le hanzi.

    Régression (import de « Forty Millenniums of Cultivation CH 1-500 », 21/10) :
    le code `en_US` (souligné) était méconnu (`split("-")`), la détection par
    script reprenait la main et un **unique hanzi** dans le récit (« 回 », glyphe
    cité) classait l'œuvre en `zh-s` — profil chinois, aucun titre « Chapter N »
    reconnu, **0 chapitre** : « aucun texte extrait (encodage indéchiffrable) ».
    """
    path = tmp_path / "locale.epub"
    body = "<p>English narration with a stray 回 glyph in the middle.</p>"
    _write_epub(path, [("Chapter 1: Start", body)], language="en_US")
    parsed = parse_epub(str(path))
    assert parsed.language == "en"
    assert [c.index for c in parsed.chapters] == [1]
    assert parsed.chapters[0].text.startswith("English narration")


def test_parse_epub_never_zero_chapters_document_fallback(tmp_path: Path) -> None:
    """Un EPUB dont aucun titre ne matche rend un chapitre par document (E2).

    Avant le repli structurel, l'œuvre ressortait **vide** et l'ingestion criait
    « encodage indéchiffrable » alors que le texte était là.
    """
    path = tmp_path / "untitled.epub"
    _write_epub(
        path,
        [
            ("Section Alpha", "<p>Premier bloc de texte.</p>"),
            ("Section Beta", "<p>Second bloc de texte.</p>"),
        ],
    )
    parsed = parse_epub(str(path), language="zh-s")
    assert parsed.fallback == "document-chapters"
    assert [c.index for c in parsed.chapters] == [1, 2]
    assert parsed.chapters[0].title == "Section Alpha"
    assert parsed.chapters[0].text.endswith("Premier bloc de texte.")
    assert parsed.chapters[1].text.endswith("Second bloc de texte.")
