"""Tests du formatage des prompts : placeholders de langue et vouvoiement conditionnel."""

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

def test_v3_prompts_declare_output_language() -> None:
    """Chaque template de prompt déclare la langue de sortie (F.3, toute paire)."""
    import pathlib

    prompts_dir = pathlib.Path(__file__).resolve().parents[2] / "prompts" / "v3"
    for name in ("translate.md", "judge.md", "scene.md", "repair.md", "extract.md"):
        content = (prompts_dir / name).read_text(encoding="utf-8")
        assert "Langue de sortie" in content, f"{name} doit déclarer la langue de sortie"


def test_python_prompts_declare_output_language() -> None:
    """Les prompts construits en Python déclarent aussi la langue de sortie."""
    from factory.prepass.map import build_system_prompt as map_prompt
    from factory.prepass.review import _council_system_prompt, _judge_system_prompt
    from factory.prepass.style_guide import build_system_prompt as style_prompt
    from factory.prepass.summaries import build_fold_messages

    for label, prompt in (
        ("map", map_prompt("ja", "en")),
        ("style", style_prompt("ja", "en")),
        ("judge", _judge_system_prompt("ja", "en")),
        ("council", _council_system_prompt("ja", "en")),
    ):
        assert "Langue de sortie" in prompt, label
    messages = build_fold_messages("l'arc 1", [("c1", "résumé")], "ja", "en")
    assert "même langue" in messages[0]["content"]


def test_output_language_is_target_profile_name() -> None:
    """La langue de sortie annoncée est celle du profil cible (pas « français » en dur)."""
    from factory.prepass.review import _judge_system_prompt

    prompt = _judge_system_prompt("ja", "en")
    assert "anglais" in prompt, "libellé du profil cible interpolé"

