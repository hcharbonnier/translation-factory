"""Parser tests: chapter splitting, Chinese numbers, Latin languages, EPUB."""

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
    # Elided units (一百三 = 130, 二万三 = 23000); explicit 零 forces the units.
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
    # Without any marker: "single chapter" fallback (never 0 chapters),
    # text preserved - a one-shot without a title is a valid work.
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
    # Titles 第N話 (Japanese web-novels like Syosetu) + kanji number.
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
    # The resolved language (detected or explicit) is exposed to avoid any
    # downstream re-detection.
    assert parse_text("第一章 醒来\n他睁开眼睛。").language == "zh-s"
    assert parse_text("Chapter 1 Start\nSome body.", language="en").language == "en"


def test_parse_text_merges_adjacent_duplicate_chapters() -> None:
    # TXT: adjacent fragments of the same number (repeated title, split chapter)
    # merged - NON-adjacent duplicates remain fatal for the report.
    raw = "Chapter 1 First\nPart one body.\nChapter 1 First\nPart two body."
    parsed = parse_text(raw, language="en")
    assert [c.index for c in parsed.chapters] == [1]
    assert parsed.chapters[0].title == "First"
    assert parsed.chapters[0].text == "Part one body.\nPart two body."


# ---------------------------------------------------------------------------
# TXT ingestion plan: never-0 fallbacks, preserved preamble, multilingual.
# ---------------------------------------------------------------------------


def test_parse_text_fullwidth_digits() -> None:
    # Full-width digits (第１章): recognized like Arabic digits.
    parsed = parse_text("第１章 醒来\n他睁开眼睛。\n第２章 离开\n他走了。")
    assert [c.index for c in parsed.chapters] == [1, 2]
    assert parsed.chapters[0].title == "醒来"
    assert parsed.fallback is None


def test_parse_text_preserves_preamble() -> None:
    # E4: the text before the first title is prefixed to the first chapter,
    # never silently discarded.
    raw = "Avant-propos : comment tout a commencé.\n\n第一章 A\nbody1\n第二章 B\nbody2"
    parsed = parse_text(raw, language="zh-s")
    assert [c.index for c in parsed.chapters] == [1, 2]
    assert parsed.chapters[0].text.startswith("Avant-propos : comment tout a commencé.")
    assert "body1" in parsed.chapters[0].text


def test_parse_text_heuristic_russian() -> None:
    # Real `ru` profile: "Глава N" is recognized by the profile (no more heuristic
    # fallback), with the title captured after the number.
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
    # Hangul was classified `other` (detection gap): the real `ko` profile
    # now takes the `제N장` chaptering without going through the heuristic.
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

    # Without any numbering: short isolated lines >= 2, sufficient prose
    # blocks -> sequential-index chapters.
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
    # Explicit heuristic path (`other` profile): declared numbers 3 and 5
    # (gaps) renumbered sequentially, the gaps are never fatal.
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
    # Explicit heuristic path (`other` profile): decreasing numbers ->
    # heuristic rejected -> single-chapter fallback.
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
    # Unnumbered titles known to the profile (Prologue/Epilogue): recognized by
    # the sequential-index heuristic, never as fatal gaps.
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
# _html_to_tokens: XHTML -> text + inline tokens conversion.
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
    # Non-strict XHTML: free text between/before blocks - a block always
    # starts its own line, without concatenation with the preceding text.
    html = "<p>One</p>Loose<p>Two</p>"
    assert _html_to_tokens(html) == "One\nLoose\nTwo"


# ---------------------------------------------------------------------------
# parse_epub: spine > TOC > manifest order, navigation excluded, tokens preserved.
# ---------------------------------------------------------------------------


def _write_epub(
    path: Path,
    chapters: list[tuple[str, str]],
    *,
    language: str = "en",
    spine_order: list[int] | None = None,
    toc_order: list[int] | None = None,
) -> None:
    """Writes a minimal EPUB: one XHTML document per chapter, nav and ncx included."""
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
    # The nav document lists "Chapter N"; if it leaked, we would get
    # duplicate empty chapters (indices 1, 1, 2, 2).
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
    # Chapter split into two files (Calibre artifact "_split_000/_001"):
    # fragment reduced to the title, then the complete fragment. Without merging, the
    # index duplicate would be fatal for report.build_report.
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
    # A single hanzi (gloss) in a massively Latin text must not
    # divert detection toward Chinese: the DC:language declaration ("en")
    # first, guaranteed by comparison to the real script of the text.
    path = tmp_path / "hijack.epub"
    body = "<p>English narration with a stray 回 gloss in the middle.</p>"
    _write_epub(path, [("Chapter 1: Start", body)])
    parsed = parse_epub(str(path))
    assert [c.index for c in parsed.chapters] == [1]
    assert parsed.chapters[0].text.startswith("English narration")


def test_parse_epub_wrong_declaration_falls_back_to_script(tmp_path: Path) -> None:
    # EPUB declared "en" but written in Chinese: the declaration contradicted by
    # the text is ignored, script-based detection takes over.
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
    # The resolved language (metadata checked by script) is exposed on
    # ParsedWork.language - the pipeline consumes it instead of re-detecting,
    # which would divert residual hanzi toward the Chinese profile.
    path = tmp_path / "lang.epub"
    body = "<p>English narration with a stray 回 gloss.</p>"
    _write_epub(path, [("Chapter 1: Start", body)], language="en")
    assert parse_epub(str(path)).language == "en"


def test_parse_epub_explicit_language_overrides_declaration(tmp_path: Path) -> None:
    # Language forced by the caller: declaration ("en") and script
    # detection are short-circuited.
    path = tmp_path / "forced.epub"
    _write_epub(path, [("第一章 醒来", "<p>他睁开眼睛。</p>")], language="en")
    parsed = parse_epub(str(path), language="zh-s")
    assert [c.index for c in parsed.chapters] == [1]
    assert parsed.language == "zh-s"


def test_parse_epub_appends_documents_missing_from_spine(tmp_path: Path) -> None:
    # The spine references only the first document ("Chapter 2"): the second
    # ("Chapter 1"), outside the spine, is appended at the end of the order - without loss.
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
    # Nested entry (Section, [children]): the Section's href does not
    # match any full name -> basename fallback; the Link resolves,
    # itself, by full name.
    section = epub.Section("Part One", href="other/chap_0001.xhtml")
    link = epub.Link("Text/chap_0002.xhtml", "Chapter 2", "c2")
    book = SimpleNamespace(toc=[(section, [link])])

    ordered = _order_by_toc(book, [two, one])

    assert [item.get_name() for item in ordered] == ["Text/chap_0001.xhtml", "Text/chap_0002.xhtml"]


def test_volume_headers_are_not_chapters() -> None:
    # The 第N卷 headers are arc boundaries (volume layer), never numbered
    # chapters - they would collide with 第1章...第N章.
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
    # No loss: no line is removed (markers and cited sentences included).
    kept = "\n".join(c.text for c in parsed.chapters)
    for fragment in ("内容简介：", "第一卷 天元篇", "第一回合", "异梦", "正文四。"):
        assert fragment in kept


def test_round_lines_are_not_titles() -> None:
    # 回合 = round: "第N回合" is never a chapter title.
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
    # "第三章，"异梦"。" is a sentence citing a title, not a title.
    raw = "\n".join(
        ["第一章 起点", "正文。", "第三章，\u201c异梦\u201d。", "正文。", "第二章 离开", "正文。"]
    )
    parsed = parse_text(raw)
    assert [c.index for c in parsed.chapters] == [1, 2]


def test_volume_only_work_falls_back_to_volume_numbering() -> None:
    # Work numbered by volumes only: the volumes become chapters
    # (last-resort fallback), otherwise all the text would collapse into one chapter.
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
    # An announcement or an end-of-volume note (预告/终) opens nothing: it is
    # followed by body ("第四卷预告：") or its name is not a heading ("终").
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
    # "第四卷预告：" followed by body: the marker does not open chapter 2.
    assert parsed.chapters[1].volume_title is None
    # "第一卷终" adjacent to the title: boundary, but note name discarded.
    assert parsed.chapters[2].volume_title == ""


def test_latin_body_sentence_is_not_a_volume_marker() -> None:
    # "Part 2 of him wanted to leave." at the end of a chapter: body sentence,
    # not a volume header (end-of-sentence punctuation).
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
    # A --chapter-regex rule without a separator class does not lose
    # "第N章：titre" (otherwise fatal gaps).
    raw = "\n".join(["第一章：归来", "正文。", "第二章：离别", "正文。"])
    parsed = parse_text(raw, chapter_regex=r"^第([一二三]+)章(.*)$")
    assert [c.index for c in parsed.chapters] == [1, 2]
    assert parsed.chapters[0].title == "：归来"


# ---------------------------------------------------------------------------
# Non-regression w009/w010 (21/10): locale language code, dominant script,
# never 0 chapters on EPUB.
# ---------------------------------------------------------------------------


def test_parse_epub_locale_language_code_beats_stray_hanzi(tmp_path: Path) -> None:
    """EPUB declared `en_US` (Calibre): the declaration wins, despite the hanzi.

    Regression (import of "Forty Millenniums of Cultivation CH 1-500", 21/10):
    the `en_US` code (underscore) was unrecognized (`split("-")`), script
    detection took over again and a **single hanzi** in the narrative ("回", cited
    glyph) classified the work as `zh-s` - Chinese profile, no "Chapter N" title
    recognized, **0 chapters**: "no text extracted (undecipherable encoding)".
    """
    path = tmp_path / "locale.epub"
    body = "<p>English narration with a stray 回 glyph in the middle.</p>"
    _write_epub(path, [("Chapter 1: Start", body)], language="en_US")
    parsed = parse_epub(str(path))
    assert parsed.language == "en"
    assert [c.index for c in parsed.chapters] == [1]
    assert parsed.chapters[0].text.startswith("English narration")


def test_parse_epub_never_zero_chapters_document_fallback(tmp_path: Path) -> None:
    """An EPUB where no title matches yields one chapter per document (E2).

    Before the structural fallback, the work came out **empty** and ingestion cried
    "undecipherable encoding" while the text was there.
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
