"""Multilingual ingestion: encodings, BOM, line endings and titles per script.

**Synthetic** fixtures only (a few non-narrative lines): no real novel text
is committed. Each case verifies either an exact decoding, or a
deterministic chapter split - never a zero-chapter success.
"""

from __future__ import annotations

import codecs
from dataclasses import dataclass

import pytest

from factory.ingestion.chapter_rules import heading_number, validate_chapter_rule
from factory.ingestion.encoding import decode_text
from factory.ingestion.parser import parse_text
from factory.ingestion.report import IngestionError

# ---------------------------------------------------------------------------
# Synthetic fixtures (short, non-narrative).
# ---------------------------------------------------------------------------

EN = "Chapter 1 Alpha\nSynthetic body one.\nChapter 2 Beta\nSynthetic body two."
FR = "Chapitre 1 Alpha\nTexte synthétique un.\nChapitre 2 Beta\nTexte synthétique deux."
ES = "Capítulo 1 Inicio\nTexto sintético uno.\nCapítulo 2 Fin\nTexto sintético dos."
ZH = "第一章 测试\n合成正文一。\n第二章 结束\n合成正文二。"
ZHT = "第一章 測試\n這是合成文字。\n第二章 結束\n這是合成文字。"
JA = "第一話 テスト\n合成本文一。\n第二話 終わり\n合成本文二。"
KO = "제1장 테스트\n합성 본문 하나입니다.\n제2장 끝\n합성 본문 둘입니다."
RU = "Глава 1 Начало\nСинтетический текст один.\n\nГлава 2 Конец\nСинтетический текст два."
AR = "الفصل 1 البداية\nنص اصطناعي واحد.\n\nالفصل 2 النهاية\nنص اصطناعي اثنان."


@dataclass(frozen=True)
class EncodingCase:
    name: str
    text: str
    raw: bytes
    expected_encodings: frozenset[str]


def _utf16_bom(text: str, endian: str) -> bytes:
    bom = codecs.BOM_UTF16_LE if endian == "le" else codecs.BOM_UTF16_BE
    return bom + text.encode(f"utf-16-{endian}")


ENCODING_CASES: tuple[EncodingCase, ...] = (
    EncodingCase("utf-8", EN, EN.encode("utf-8"), frozenset({"utf-8"})),
    EncodingCase("utf-8-bom", FR, FR.encode("utf-8-sig"), frozenset({"utf-8-sig"})),
    EncodingCase("utf-16-le-bom", EN, _utf16_bom(EN, "le"), frozenset({"utf-16"})),
    EncodingCase("utf-16-be-bom", FR, _utf16_bom(FR, "be"), frozenset({"utf-16"})),
    EncodingCase("gb18030", ZH, ZH.encode("gb18030"), frozenset({"gb18030"})),
    EncodingCase("big5", ZHT, ZHT.encode("big5"), frozenset({"big5"})),
    EncodingCase(
        "shift-jis",
        JA,
        JA.encode("shift_jis"),
        frozenset({"shift_jis", "cp932"}),
    ),
    EncodingCase(
        "euc-jp",
        JA,
        JA.encode("euc_jp"),
        frozenset({"euc_jp", "cp932"}),
    ),
    EncodingCase(
        "euc-kr",
        KO,
        KO.encode("euc_kr"),
        frozenset({"euc_kr", "cp949"}),
    ),
    EncodingCase(
        "cp949",
        KO,
        KO.encode("cp949"),
        frozenset({"euc_kr", "cp949"}),
    ),
    EncodingCase(
        "windows-1252",
        FR,
        FR.encode("cp1252"),
        frozenset({"cp1252", "iso8859-1", "iso8859-15"}),
    ),
)


@pytest.fixture(params=ENCODING_CASES, ids=lambda case: case.name)
def encoding_case(request: pytest.FixtureRequest) -> EncodingCase:
    return request.param


def test_decode_required_encodings_exact(encoding_case: EncodingCase) -> None:
    result = decode_text(encoding_case.raw)
    assert result.text == encoding_case.text
    assert result.encoding in encoding_case.expected_encodings


def test_decode_is_deterministic(encoding_case: EncodingCase) -> None:
    assert decode_text(encoding_case.raw) == decode_text(encoding_case.raw)


def test_euc_kr_is_not_misread_as_gb18030() -> None:
    """EUC-KR: double bytes are also valid in gb18030.

    Without a hangul signal, the CJK bonus and the fixed preference made
    gb18030 win (hanzi mojibake); Korean text must stay exact hangul.
    """
    result = decode_text(KO.encode("euc_kr"))
    assert result.text == KO
    assert any("\uac00" <= ch <= "\ud7af" for ch in result.text)


@pytest.mark.parametrize("codec", ["shift_jis", "euc_jp"])
def test_short_japanese_with_single_kana_stays_japanese(codec: str) -> None:
    # A single kana in the whole text: the bounded kana vote (Japanese codecs,
    # >= 2 kana) must not regress this minimal Japanese case.
    text = "第1話 序\n本文だ。\n第2話 終\n本文。"
    result = decode_text(text.encode(codec))
    assert result.text == text


def test_bom_with_incoherent_content_raises() -> None:
    # A declarative BOM does not whitewash incoherent bytes (D-T4).
    raw = codecs.BOM_UTF16_LE + bytes(range(256)) * 2
    with pytest.raises(IngestionError):
        decode_text(raw)


# ---------------------------------------------------------------------------
# Line endings: LF, CRLF, CR and mixed.
# ---------------------------------------------------------------------------

LINE_ENDINGS = {
    "lf": "\n",
    "crlf": "\r\n",
    "cr": "\r",
    "mixed": None,
}


@pytest.mark.parametrize("kind", sorted(LINE_ENDINGS))
def test_line_endings_split_the_same_chapters(kind: str) -> None:
    lines = ["Chapter 1 Alpha", "Body one.", "Body two.", "Chapter 2 Beta", "Body three."]
    if kind == "mixed":
        raw = lines[0] + "\r\n" + lines[1] + "\r" + lines[2] + "\n" + lines[3] + "\r\n" + lines[4]
    else:
        separator = LINE_ENDINGS[kind]
        assert separator is not None
        raw = separator.join(lines)
    parsed = parse_text(raw, language="en")
    assert [c.index for c in parsed.chapters] == [1, 2]
    assert parsed.chapters[0].title == "Alpha"
    assert parsed.chapters[0].text == "Body one.\nBody two."
    assert parsed.chapters[1].title == "Beta"
    assert parsed.chapters[1].text == "Body three."
    assert all("\r" not in c.text for c in parsed.chapters)
    assert all(c.title is None or "\r" not in c.title for c in parsed.chapters)


def test_cr_only_russian_profile_splits() -> None:
    # CR only: line-ending normalization precedes splitting, and the explicit
    # Russian profile (detected by script) carries the "Глава N" rules.
    raw = RU.replace("\n", "\r")
    parsed = parse_text(raw)
    assert parsed.language == "ru"
    assert parsed.fallback is None
    assert [c.index for c in parsed.chapters] == [1, 2]
    assert [c.title for c in parsed.chapters] == ["Начало", "Конец"]
    assert "\r" not in parsed.chapters[0].text


def test_chapter_rule_validation_normalizes_cr_only() -> None:
    # The E8 preview also reads the lines: a CR-only file must produce the
    # same matches as the same file in LF (not a false TOO_FEW_MATCHES).
    text = "Chapter 1 Alpha\rBody one.\rChapter 2 Beta\rBody two."
    result = validate_chapter_rule(r"^Chapter ([0-9]+) (.*)$", text)
    assert result.ok
    assert result.match_count == 2


def test_digits_in_prose_are_not_headings() -> None:
    # Digits in a body sentence do not create a chapter: the "isolated line"
    # guard and end punctuation keep priority.
    raw = (
        "Глава 1 Начало\n"
        "В 2024 году он вернулся в город.\n\n"
        "Глава 2 Конец\n"
        "В 2025 году всё изменилось.\n"
    )
    parsed = parse_text(raw)
    assert parsed.language == "ru"
    assert parsed.fallback is None
    assert [c.index for c in parsed.chapters] == [1, 2]
    assert [c.title for c in parsed.chapters] == ["Начало", "Конец"]
    assert "2024" in parsed.chapters[0].text
    assert "2025" in parsed.chapters[1].text


# ---------------------------------------------------------------------------
# Title detection by script (CJK, latin, cyrillic, arabic).
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ChapterCase:
    name: str
    text: str
    language: str | None
    expected_language: str
    expected_fallback: str | None


CHAPTER_CASES: tuple[ChapterCase, ...] = (
    ChapterCase("zh", ZH, None, "zh-s", None),
    ChapterCase("ja", JA, "ja", "ja", None),
    ChapterCase("ko", KO, "ko", "ko", None),
    ChapterCase("en", EN, "en", "en", None),
    ChapterCase("fr", FR, "fr", "fr", None),
    ChapterCase("es", ES, "es", "es", None),
    ChapterCase("ru-profile", RU, "ru", "ru", None),
    ChapterCase("ru-auto", RU, None, "ru", None),
    ChapterCase("ar-auto", AR, None, "ar", None),
)


@pytest.fixture(params=CHAPTER_CASES, ids=lambda case: case.name)
def chapter_case(request: pytest.FixtureRequest) -> ChapterCase:
    return request.param


def test_chapter_rules_per_script(chapter_case: ChapterCase) -> None:
    parsed = parse_text(chapter_case.text, language=chapter_case.language)
    assert parsed.language == chapter_case.expected_language
    assert parsed.fallback == chapter_case.expected_fallback
    assert [c.index for c in parsed.chapters] == [1, 2]
    assert all(c.text for c in parsed.chapters)


def test_korean_auto_detection_uses_numbered_headings() -> None:
    """Auto-detected Korean ``ko``: "제1장" is a numbered heading of the profile.

    The digit is glued to non-ASCII letters: the explicit Korean profile
    (detected by script) recognizes "제N장" without going through the heuristic.
    """
    raw = "제1장 시작\n그는 눈을 떴다.\n\n제2장 끝\n그는 떠났다."
    parsed = parse_text(raw)
    assert parsed.language == "ko"
    assert parsed.fallback is None
    assert [c.index for c in parsed.chapters] == [1, 2]
    assert parsed.chapters[0].title == "시작"
    assert parsed.chapters[0].text == "그는 눈을 떴다."


def test_heading_number_allows_non_ascii_adjacency_only() -> None:
    # The digit is recognized glued to hangul/kanji ("제1장", "第1章") but not
    # to an ASCII letter ("COVID19"), so as not to create false titles.
    assert heading_number("제1장 시작") == 1
    assert heading_number("第1章 开始") == 1
    assert heading_number("COVID19") is None
    assert heading_number("XII") == 12


@pytest.mark.parametrize("text", [ZH, JA, KO, EN, FR, ES, RU, AR])
def test_never_zero_chapters(text: str) -> None:
    parsed = parse_text(text)
    assert len(parsed.chapters) >= 1
    assert sum(len(c.text) for c in parsed.chapters) > 0


def test_unknown_text_falls_back_to_one_chapter() -> None:
    parsed = parse_text("Texte synthétique sans aucun marqueur.", title="synthetic")
    assert parsed.fallback == "single-chapter"
    assert [c.index for c in parsed.chapters] == [1]
    assert parsed.chapters[0].text == "Texte synthétique sans aucun marqueur."
