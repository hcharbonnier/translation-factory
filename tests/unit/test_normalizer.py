"""Tests du normaliseur : NFC, OpenCC, ponctuation pleine largeur, idempotence, profils."""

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


def test_space_aware_english_preserves_spaces() -> None:
    result = normalize("Word   1\nWord 2", language="en")
    assert "Word   1" in result
    assert "Word 2" in result


def test_non_space_aware_chinese_reduces_spaces() -> None:
    result = normalize("你好   世界", language="zh-s")
    assert result == "你好 世界"


def test_detect_language_english() -> None:
    assert detect_language("He walked into the room. It was very dark and cold.") == "en"


def test_detect_language_french() -> None:
    assert detect_language("Il est entré dans la pièce. C'était très sombre et froid.") == "fr"


def test_detect_language_cyrillic_resolves_russian_profile() -> None:
    assert detect_language("Он вошёл в комнату. Было очень темно и холодно.") == "ru"
