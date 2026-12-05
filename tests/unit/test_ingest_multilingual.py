"""Ingestion multilingue : encodages, BOM, fins de ligne et titres par script.

Fixtures **synthétiques** uniquement (quelques lignes non narratives) : aucun
texte de roman réel n'est committé. Chaque cas vérifie soit un décodage exact,
soit un découpage en chapitres déterministe — jamais un succès à zéro chapitre.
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
# Fixtures synthétiques (courtes, non narratives).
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
    """EUC-KR : les octets doubles sont aussi valides en gb18030.

    Sans signal hangul, le bonus CJK et la préférence fixe faisaient gagner
    gb18030 (mojibake hanzi) ; le texte coréen doit rester du hangul exact.
    """
    result = decode_text(KO.encode("euc_kr"))
    assert result.text == KO
    assert any("\uac00" <= ch <= "\ud7af" for ch in result.text)


@pytest.mark.parametrize("codec", ["shift_jis", "euc_jp"])
def test_short_japanese_with_single_kana_stays_japanese(codec: str) -> None:
    # Un seul kana dans tout le texte : le vote kana borné (codecs japonais,
    # ≥ 2 kana) ne doit pas faire régresser ce cas japonais minimal.
    text = "第1話 序\n本文だ。\n第2話 終\n本文。"
    result = decode_text(text.encode(codec))
    assert result.text == text


def test_bom_with_incoherent_content_raises() -> None:
    # Un BOM déclaratif ne blanchit pas des octets incohérents (D-T4).
    raw = codecs.BOM_UTF16_LE + bytes(range(256)) * 2
    with pytest.raises(IngestionError):
        decode_text(raw)


# ---------------------------------------------------------------------------
# Fins de ligne : LF, CRLF, CR et mélange.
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
    # CR seul : la normalisation des fins de ligne précède le découpage, et le
    # profil russe explicite (détecté par script) porte les règles « Глава N ».
    raw = RU.replace("\n", "\r")
    parsed = parse_text(raw)
    assert parsed.language == "ru"
    assert parsed.fallback is None
    assert [c.index for c in parsed.chapters] == [1, 2]
    assert [c.title for c in parsed.chapters] == ["Начало", "Конец"]
    assert "\r" not in parsed.chapters[0].text


def test_chapter_rule_validation_normalizes_cr_only() -> None:
    # L'aperçu E8 lit aussi les lignes : un fichier CR seul doit produire les
    # mêmes matchs que le même fichier en LF (pas un faux TOO_FEW_MATCHES).
    text = "Chapter 1 Alpha\rBody one.\rChapter 2 Beta\rBody two."
    result = validate_chapter_rule(r"^Chapter ([0-9]+) (.*)$", text)
    assert result.ok
    assert result.match_count == 2


def test_digits_in_prose_are_not_headings() -> None:
    # Les chiffres d'une phrase de corps ne créent pas de chapitre : la garde
    # « ligne isolée » et la ponctuation de fin restent prioritaires.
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
# Détection de titres par script (CJK, latin, cyrillique, arabe).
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
    """Coréen auto-détecté ``ko`` : « 제1장 » est un titre numéroté du profil.

    Le chiffre est collé à des lettres non-ASCII : le profil coréen explicite
    (détecté par script) reconnaît « 제N장 » sans passer par l'heuristique.
    """
    raw = "제1장 시작\n그는 눈을 떴다.\n\n제2장 끝\n그는 떠났다."
    parsed = parse_text(raw)
    assert parsed.language == "ko"
    assert parsed.fallback is None
    assert [c.index for c in parsed.chapters] == [1, 2]
    assert parsed.chapters[0].title == "시작"
    assert parsed.chapters[0].text == "그는 눈을 떴다."


def test_heading_number_allows_non_ascii_adjacency_only() -> None:
    # Le chiffre est reconnu collé à du hangul/kanji (« 제1장 », « 第1章 ») mais
    # pas à une lettre ASCII (« COVID19 »), pour ne pas créer de faux titres.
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
