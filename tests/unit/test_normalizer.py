"""Tests du normaliseur : NFC, OpenCC, ponctuation pleine largeur, idempotence."""

from factory.ingestion.normalizer import detect_language, normalize


def test_nfc_normalization() -> None:
    # e + combining acute vs précomposé
    decomposed = "é"
    assert normalize(decomposed) == "é"


def test_traditional_to_simplified() -> None:
    assert normalize("國學", language="zh-t") == "国学"


def test_simplified_untouched() -> None:
    assert normalize("国学", language="zh-s") == "国学"


def test_fullwidth_punctuation() -> None:
    assert normalize("你好，世界。") == "你好,世界."
    assert normalize("真的？太好了！") == "真的?太好了!"
    assert normalize("（括号）") == "(括号)"


def test_quotes_normalized_to_straight() -> None:
    assert normalize("他说「你好」。") == '他说"你好".'
    assert normalize("他说“你好”。") == '他说"你好".'


def test_fullwidth_ascii_to_halfwidth() -> None:
    assert normalize("ＡＢＣ１２３") == "ABC123"


def test_whitespace_normalization() -> None:
    assert normalize("  你好   世界  \n\r\n\t行二  ") == "你好 世界\n\n行二"


def test_idempotent() -> None:
    text = "他说「你好」，然后走了。"
    once = normalize(text)
    assert normalize(once) == once


def test_detect_language_simplified() -> None:
    assert detect_language("他走进了房间，看了看四周。") == "zh-s"


def test_detect_language_traditional() -> None:
    assert detect_language("他走進了房間，看了看四周。") == "zh-t"
