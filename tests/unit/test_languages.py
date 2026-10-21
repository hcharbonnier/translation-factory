"""Tests du module languages : détection par script, profils, helpers."""

from factory.languages import (
    detect_source_language,
    get_profile,
    normalize_language_code,
    script_counts,
)


def test_script_counts_mixed_scripts() -> None:
    counts = script_counts("Hello 你好、第1章、カタカナ、Он привет")
    assert counts["latin"] == 5
    assert counts["cjk"] == 4
    assert counts["kana"] == 4
    assert counts["cyrillique"] == 8
    assert counts["arabe"] == 0


def test_script_counts_empty() -> None:
    assert script_counts("") == {
        "latin": 0,
        "cjk": 0,
        "kana": 0,
        "cyrillique": 0,
        "arabe": 0,
    }


def test_detect_source_language_zh_simplified() -> None:
    assert detect_source_language("他走进了房间，看了看四周。") == "zh-s"


def test_detect_source_language_zh_traditional() -> None:
    assert detect_source_language("他走進了房間，看了看四周。") == "zh-t"


def test_detect_source_language_english() -> None:
    assert detect_source_language("He walked into the room. It was very dark.") == "en"


def test_detect_source_language_french() -> None:
    assert detect_source_language("Il est entré dans la pièce. C'était très sombre.") == "fr"


def test_detect_source_language_cyrillic() -> None:
    assert detect_source_language("Он вошёл в комнату. Было очень темно.") == "other"


def test_detect_source_language_empty() -> None:
    assert detect_source_language("") == "other"


def test_detect_source_language_japanese_kana() -> None:
    # Hiragana présents → japonais (même avec kanji majoritaires).
    assert detect_source_language("田中太郎は剣を抜いた。「行くぞ」と言った。") == "ja"


def test_detect_source_language_japanese_katakana_only() -> None:
    # Katakana seuls suffisent (pas de kanji dans l'échantillon).
    assert detect_source_language("アイウエオ カキクケコ サシスセソ") == "ja"


def test_profile_ja() -> None:
    p = get_profile("ja")
    assert p.is_cjk
    assert not p.space_aware
    assert p.nomenclature == "hepburn"
    assert p.typography == "none"
    assert p.politeness is None
    assert p.residual_re is not None
    assert "「" in p.dialog_quotes


def test_get_profile_unknown_falls_back() -> None:
    profile = get_profile("xx-unknown")
    assert profile.code == "other"


def test_get_profile_none_falls_back() -> None:
    profile = get_profile(None)
    assert profile.code == "other"


def test_get_profile_case_insensitive() -> None:
    assert get_profile("ZH-S").code == "zh-s"
    assert get_profile("FR").code == "fr"


def test_profile_zh_s_is_cjk() -> None:
    p = get_profile("zh-s")
    assert p.is_cjk
    assert not p.space_aware
    assert p.nomenclature == "pinyin"
    assert p.residual_re is not None


def test_profile_fr_space_aware() -> None:
    p = get_profile("fr")
    assert p.space_aware
    assert not p.is_cjk
    assert p.nomenclature == "identity"
    assert p.typography == "fr"
    assert p.politeness is not None


def test_profile_en_no_politeness() -> None:
    p = get_profile("en")
    assert p.space_aware
    assert p.politeness is None
    assert p.typography == "none"


# ---------------------------------------------------------------------------
# Non-régression w009/w010 (21/10) : codes de langue locaux, script dominant.
# ---------------------------------------------------------------------------


def test_normalize_language_code_variants() -> None:
    """Métadonnées et saisies : `en_US`, `eng`, `zh-Hans` ramenés aux clés de profil."""
    assert normalize_language_code("en_US") == "en"
    assert normalize_language_code("en-GB") == "en"
    assert normalize_language_code("ENG") == "en"
    assert normalize_language_code("fr-FR") == "fr"
    assert normalize_language_code("fra") == "fr"
    assert normalize_language_code("zh-Hans") == "zh-s"
    assert normalize_language_code("zh-CN") == "zh-s"
    assert normalize_language_code("zh-Hant") == "zh-t"
    assert normalize_language_code("zh-TW") == "zh-t"
    assert normalize_language_code("zh-s") == "zh-s"
    assert normalize_language_code("zh") == "zh"
    assert normalize_language_code("jpn") == "ja"
    assert normalize_language_code("") is None
    assert normalize_language_code(None) is None


def test_get_profile_locale_code() -> None:
    # `en_US` (Calibre) ouvre le profil anglais, pas le repli `other`.
    assert get_profile("en_US").code == "en"
    assert get_profile("zh-Hans").code == "zh-s"
    assert get_profile("zh-Hant").code == "zh-t"
    assert get_profile("eng").code == "en"


def test_detect_source_language_dominant_script() -> None:
    """Un hanzi isolé dans un texte massivement latin ne fait pas une œuvre chinoise.

    Régression (21/10) : un glyphe cité dans le récit (« 回 ») pour 39 687
    lettres latines classait un EPUB anglais en `zh-s` — le profil chinois ne
    reconnaissait aucun titre « Chapter N », l'ingestion rendait 0 chapitre.
    """
    text = "English narration with a single stray 回 glyph. " + "More latin text. " * 20
    assert detect_source_language(text) == "en"
    # Inverse : le chinois avec crédits latins reste chinois (dominance CJK).
    zh_text = "他走进了房间，看了看四周。" * 10 + " Translator: X. Editor: Y."
    assert detect_source_language(zh_text) == "zh-s"
