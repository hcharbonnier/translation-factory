"""Tests du formatage des prompts v2 : placeholders de langue et vouvoiement conditionnel."""

from factory.translation.pipeline import _format_prompts, _politeness_rules_block


def test_politeness_block_injected_for_fr() -> None:
    block = _politeness_rules_block("fr")
    assert "tu" in block and "vous" in block
    assert "matrice d'appel" in block


def test_politeness_block_empty_outside_fr() -> None:
    for lang in ("en", "other", "none"):
        assert _politeness_rules_block(lang) == "", lang


def test_format_prompts_replaces_placeholders() -> None:
    prompts = tuple(f"__SOURCE_LANGUAGE__|__TARGET_LANGUAGE__|__POLITENESS_RULES__{s}" for s in "abcd")
    scene, translate, judge, repair = _format_prompts(*prompts, "zh-s", "fr")
    for p in (scene, translate, judge, repair):
        assert "__SOURCE_LANGUAGE__" not in p
        assert "__TARGET_LANGUAGE__" not in p
        assert "__POLITENESS_RULES__" not in p
        assert p.startswith("chinois simplifié|français|")


def test_format_prompts_strips_politeness_for_en() -> None:
    prompts = ("", "__POLITENESS_RULES__", "", "")
    _, translate, _, _ = _format_prompts(*prompts, "zh-s", "en")
    assert translate == ""
