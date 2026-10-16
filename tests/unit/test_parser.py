"""Tests du parser : découpage en chapitres, numéros chinois, langues latines."""

from factory.ingestion.parser import chinese_to_int, parse_text


def test_chinese_to_int_arabic() -> None:
    assert chinese_to_int("123") == 123


def test_chinese_to_int_chinese() -> None:
    assert chinese_to_int("一") == 1
    assert chinese_to_int("十") == 10
    assert chinese_to_int("二十三") == 23
    assert chinese_to_int("一百") == 100
    assert chinese_to_int("一百二十三") == 123
    assert chinese_to_int("两") == 2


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


def test_parse_text_no_chapters() -> None:
    parsed = parse_text("aucun chapitre ici")
    assert parsed.chapters == []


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
