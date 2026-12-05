"""Tests du formatage des prompts : placeholders de langue et matrice d'appel conditionnelle."""

import pytest

from factory.translation.pipeline import _format_prompts, _politeness_rules_block


def test_politeness_block_injected_for_fr() -> None:
    block = _politeness_rules_block("fr")
    assert "MATRICE D'APPEL" in block
    assert "« tu »" in block and "« vous »" in block
    assert "français" in block


def test_politeness_block_empty_without_tv_profile() -> None:
    for lang in ("en", "zh-s", "ja", "other", "none"):
        assert _politeness_rules_block(lang) == "", lang


@pytest.mark.parametrize(
    ("lang", "informal", "formal"),
    (
        ("de", "du", "Sie"),
        ("es", "tú", "usted"),
        ("it", "tu", "Lei"),
        ("pt", "tu", "você"),
        ("ru", "ты", "вы"),
        ("ko", "반말", "존댓말"),
    ),
)
def test_politeness_block_reads_forms_from_target_profile(
    lang: str, informal: str, formal: str
) -> None:
    """Le rendu vient du profil cible, jamais d'une paire de formes codée en dur."""
    block = _politeness_rules_block(lang)
    assert "MATRICE D'APPEL" in block
    assert f"« {informal} »" in block
    assert f"« {formal} »" in block
    for canonical, display in (("tu", informal), ("vous", formal)):
        if display != canonical:
            assert f"({canonical})" in block, "étiquette canonique rappelée"


def test_format_prompts_replaces_placeholders() -> None:
    prompts = tuple(
        f"__SOURCE_LANGUAGE__|__TARGET_LANGUAGE__|__POLITENESS_RULES__{s}" for s in "abcde"
    )
    scene, translate, judge, repair, confirm = _format_prompts(*prompts, "zh-s", "fr")
    for p in (scene, translate, judge, repair, confirm):
        assert p is not None
        assert "__SOURCE_LANGUAGE__" not in p
        assert "__TARGET_LANGUAGE__" not in p
        assert "__POLITENESS_RULES__" not in p
        assert p.startswith("chinois simplifié|français|")


def test_format_prompts_strips_politeness_for_en() -> None:
    prompts = ("", "__POLITENESS_RULES__", "", "", None)
    _, translate, _, _, confirm = _format_prompts(*prompts, "zh-s", "en")
    assert translate == ""
    assert confirm is None, "un prompt de confirmation absent traverse tel quel (jamais de template vide)"

def test_versioned_prompts_declare_output_language() -> None:
    """Chaque template de prompt déclare la langue de sortie (F.3, toute paire)."""
    import pathlib

    prompts_root = pathlib.Path(__file__).resolve().parents[2] / "prompts"
    for version in ("v3", "v4", "v5"):
        prompts_dir = prompts_root / version
        for name in ("translate.md", "judge.md", "scene.md", "repair.md", "extract.md"):
            content = (prompts_dir / name).read_text(encoding="utf-8")
            assert "Langue de sortie" in content, f"{version}/{name} doit déclarer la langue de sortie"
    # Le prompt du namer (N2, nouveau en v5) suit la même convention.
    namer = (prompts_root / "v5" / "namer.md").read_text(encoding="utf-8")
    assert "Langue de sortie" in namer
    assert "__SOURCE_LANGUAGE__" in namer and "__TARGET_LANGUAGE__" in namer


def test_python_prompts_declare_output_language() -> None:
    """Les prompts construits en Python déclarent aussi la langue de sortie."""
    from factory.prepass.map import build_system_prompt as map_prompt
    from factory.prepass.review import _council_batch_system_prompt, _judge_system_prompt
    from factory.prepass.style_guide import build_system_prompt as style_prompt
    from factory.prepass.summaries import build_fold_messages

    for label, prompt in (
        ("map", map_prompt("ja", "en")),
        ("style", style_prompt("ja", "en")),
        ("judge", _judge_system_prompt("ja", "en")),
        ("council", _council_batch_system_prompt("ja", "en")),
    ):
        assert "Langue de sortie" in prompt, label
    messages = build_fold_messages("l'arc 1", [("c1", "résumé")], "ja", "en")
    assert "même langue" in messages[0]["content"]


def test_output_language_is_target_profile_name() -> None:
    """La langue de sortie annoncée est celle du profil cible (pas « français » en dur)."""
    from factory.prepass.review import _judge_system_prompt

    prompt = _judge_system_prompt("ja", "en")
    assert "anglais" in prompt, "libellé du profil cible interpolé"


def test_python_pipeline_messages_declare_output_language() -> None:
    """Les messages construits en Python par le pipeline déclarent la langue de sortie.

    Juge, réparation et traduction : même convention v3 que les templates.
    """
    from factory.context.alias_index import AliasIndex
    from factory.context.assembler import Continuity, Window, assemble_context
    from factory.models.bible import Bible
    from factory.models.ir import Segment
    from factory.models.translation import SceneAnalysis
    from factory.qa.judge import build_judge_messages
    from factory.translation.repair import build_repair_messages
    from factory.translation.translator import build_translate_messages

    seg = Segment(
        id="w1.c0001.p00001",
        chapter_index=1,
        index=1,
        source_text="他说话。",
        source_hash="h" * 64,
        char_count=4,
    )
    window = Window(work_id="w1", chapter_index=1, segments=(seg,))
    ctx = assemble_context(
        window=window,
        bible=Bible(work_id="w1", version=1),
        alias_index=AliasIndex([]),
        arc=None,
        arc_summary=None,
        continuity=Continuity(),
        translator_model="m/translator",
        prompt_version="v1",
    )
    for lang, label in (("fr", "français"), ("en", "anglais")):
        judge_user = build_judge_messages(
            ctx, {seg.id: "x"}, "PROMPT", target_language=lang
        )[1]["content"]
        repair_user = build_repair_messages(
            ctx, window, [seg.id], {seg.id: "x"}, [], [], "PROMPT", target_language=lang
        )[1]["content"]
        translate_user = build_translate_messages(
            ctx, SceneAnalysis(), "PROMPT", target_language=lang
        )[1]["content"]
        for label_name, content in (
            ("judge", judge_user),
            ("repair", repair_user),
            ("traduction", translate_user),
        ):
            assert "Langue de sortie" in content, label_name
            assert label in content, f"{label_name} : libellé du profil cible ({lang})"


def test_measurement_conventions_reach_translator_repair_and_judge() -> None:
    """Le meme bloc d'unites est rendu au traducteur, a la reparation et au juge."""
    from factory.context.alias_index import AliasIndex
    from factory.context.assembler import Continuity, Window, assemble_context
    from factory.models.bible import Bible
    from factory.models.ir import Segment
    from factory.models.translation import SceneAnalysis
    from factory.qa.judge import build_judge_messages
    from factory.translation.repair import build_repair_messages
    from factory.translation.translator import build_translate_messages

    seg = Segment(
        id="w1.c0001.p00001",
        chapter_index=1,
        index=1,
        source_text="He speaks.",
        source_hash="h" * 64,
        char_count=10,
    )
    window = Window(work_id="w1", chapter_index=1, segments=(seg,))
    ctx = assemble_context(
        window=window,
        bible=Bible(work_id="w1", version=1),
        alias_index=AliasIndex([]),
        arc=None,
        arc_summary=None,
        continuity=Continuity(),
        translator_model="m/translator",
        prompt_version="v1",
        translation_policy={"measurements": {"distance": "metric"}},
    )
    contents = {
        "juge": build_judge_messages(ctx, {seg.id: "x"}, "PROMPT")[1]["content"],
        "reparation": build_repair_messages(
            ctx, window, [seg.id], {seg.id: "x"}, [], [], "PROMPT"
        )[1]["content"],
        "traduction": build_translate_messages(ctx, SceneAnalysis(), "PROMPT")[1]["content"],
    }
    for label, content in contents.items():
        assert "CONVENTIONS D'UNITES" in content, label
        assert "systeme metrique" in content, label

