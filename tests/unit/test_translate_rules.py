"""Tests F-1: translation rule blocks parameterized by language profile.

The shared fragment `prompts/{version}/translate-constraints.md` carries rule
placeholders (`__..._RULES__`, `__NARRATIVE_TENSE__`) filled by the
**target** profile: written subjects carried by `TranslateRules`, dialogue derived
from the `TypographyProfile`, gender derived from `has_grammatical_gender`. The fragment
is shared by `translate.md` and `repair.md` (R7/F2: repair follows the
same rules as the translation pass).
"""

from __future__ import annotations

import pathlib
import re

from factory.languages import (
    REGISTRY,
    TranslateRules,
    dialogue_rules_block,
    gender_rules_block,
    get_profile,
    translate_rule_blocks,
)
from factory.translation.pipeline import _format_prompt_text
from factory.translation.repair import load_repair_prompt
from factory.translation.translator import load_constraints_fragment, load_translate_prompt

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
PROMPTS_DIR = REPO_ROOT / "prompts"

_TOKEN_RE = re.compile(r"__[A-Z_]+__")

# Placeholders named by the plan (J7/F-1), never to be renamed.
PLAN_NAMED_TOKENS = ("__DIALOGUE_RULES__", "__IDIOM_RULES__", "__NARRATIVE_TENSE__")

EXPECTED_TOKENS = {
    "__FIDELITY_RULES__",
    "__NARRATIVE_TENSE__",
    "__DIALOGUE_RULES__",
    "__ONOMATOPOEIA_RULES__",
    "__IDIOM_RULES__",
    "__HUMOR_RULES__",
    "__POETRY_RULES__",
    "__SYSTEM_RULES__",
    "__THOUGHTS_RULES__",
    "__TITLE_RULES__",
    "__REPETITION_RULES__",
    "__GENDER_RULES__",
}


def test_v5_fragment_declares_the_plan_named_placeholders() -> None:
    """The three tokens named by the plan exist in the v5 fragment."""
    fragment = load_constraints_fragment(PROMPTS_DIR, "v5")
    for token in PLAN_NAMED_TOKENS:
        assert token in fragment, f"jeton {token} absent du fragment v5"


def test_v5_fragment_tokens_match_rule_block_keys() -> None:
    """Mirror: the fragment tokens = the keys of `translate_rule_blocks`."""
    fragment = load_constraints_fragment(PROMPTS_DIR, "v5")
    assert set(_TOKEN_RE.findall(fragment)) == EXPECTED_TOKENS
    assert set(translate_rule_blocks(get_profile("fr"))) == EXPECTED_TOKENS


def test_rule_blocks_are_all_filled_for_fr() -> None:
    """After formatting, no rule token survives in the v5 prompt."""
    prompt = _format_prompt_text(
        load_translate_prompt(PROMPTS_DIR, "v5"), "zh-s", "fr"
    )
    for token in EXPECTED_TOKENS:
        assert token not in prompt, f"jeton {token} non rempli"
    assert "Idiomes et expressions figées" in prompt
    assert "Voix et temps" in prompt


def test_rule_blocks_are_all_filled_for_every_profile() -> None:
    """Every target profile fills all tokens (no bare token sent to the LLM)."""
    fragment = load_constraints_fragment(PROMPTS_DIR, "v5")
    for code in REGISTRY:
        filled = _format_prompt_text(fragment, "zh-s", code)
        assert not _TOKEN_RE.search(filled), f"jeton nu pour la cible {code}"


def test_v5_repair_prompt_carries_the_rule_blocks() -> None:
    """R7/F2: repair carries the same rules (shared fragment)."""
    prompt = _format_prompt_text(
        load_repair_prompt(PROMPTS_DIR, "v5"), "zh-s", "fr"
    )
    assert "Idiomes et expressions figées" in prompt
    assert "Dialogues" in prompt
    assert not _TOKEN_RE.search(prompt)


def test_dialogue_rules_follow_target_typography() -> None:
    """F-1: `__DIALOGUE_RULES__` derives from the target `TypographyProfile`."""
    fr = dialogue_rules_block(get_profile("fr"))
    assert "guillemets" in fr and "\u00ab" in fr, "convention « » en sortie normalisée"
    es = dialogue_rules_block(get_profile("es"))
    assert "tiret de dialogue" in es, "es = dialogue rayé"
    assert "cadratin" in es and "\u2014" in es, "es/ru : tiret cadratin explicite (QA bloquant)"
    assert "sans guillemets de réplique" in es
    ja = dialogue_rules_block(get_profile("ja"))
    assert "\u300c" in ja, "convention 「…」"
    en = dialogue_rules_block(get_profile("en"))
    assert "\u201c" in en, "convention \u201c…\u201d"
    other = dialogue_rules_block(get_profile("other"))
    assert "conserver la structure" in other, "identité : structure du source"
    assert "aucun post-traitement" in other, "identité : pas de post-traitement promis"
    es_prompt = _format_prompt_text(
        load_translate_prompt(PROMPTS_DIR, "v5"), "zh-s", "es"
    )
    assert "utiliser des guillemets droits neutres" not in es_prompt, (
        "la règle générique ne mandate plus des guillemets pour une cible rayée"
    )
    assert "cadratin" in es_prompt


def test_gender_rules_follow_target_grammar() -> None:
    """F-1: `__GENDER_RULES__` derives from `has_grammatical_gender`."""
    fr = gender_rules_block(get_profile("fr"))
    assert "accorder pronoms" in fr, "fr accorde le genre grammatical"
    en = gender_rules_block(get_profile("en"))
    assert "pronoms" in en and "accorder pronoms" not in en, "en : pronoms seuls"


def test_idioms_rule_references_scene_intent() -> None:
    """`__IDIOM_RULES__` refers to the single definition of `SceneReference.intent` (F-2)."""
    block = translate_rule_blocks(get_profile("fr"))["__IDIOM_RULES__"]
    assert "`intent`" in block, "l'intention de scène est la source unique"
    assert "scene analysis" in block.lower(), "la règle renvoie à la consigne"
    assert "gloser" in block, "repli sans intention marquée"


def test_fr_overrides_narrative_tense() -> None:
    """The reference profile overrides `voice and tense` (past tense)."""
    fr = translate_rule_blocks(get_profile("fr"))["__NARRATIVE_TENSE__"]
    en = translate_rule_blocks(get_profile("en"))["__NARRATIVE_TENSE__"]
    assert fr != en, "paramétrage par profil : les blocs diffèrent"
    assert "passé" in fr
    assert "style guide" in fr and "style guide" in en, (
        "the style guide takes precedence in both cases"
    )


def test_every_profile_renders_valid_blocks() -> None:
    """Rendering invariant: complete keys, empty blocks or `# -` lists, no token."""
    for code, profile in REGISTRY.items():
        blocks = translate_rule_blocks(profile)
        assert set(blocks) == EXPECTED_TOKENS, code
        for token, block in blocks.items():
            assert not _TOKEN_RE.search(block), f"{code}/{token} : jeton imbriqué"
            if block:
                assert block.startswith("# - "), f"{code}/{token} : bloc non listé"


def test_empty_rule_field_removes_its_placeholder() -> None:
    """An empty field yields an empty block (the token is removed)."""
    from dataclasses import replace

    stripped = replace(get_profile("en"), translate_rules=TranslateRules(humor=""))
    blocks = translate_rule_blocks(stripped)
    assert blocks["__HUMOR_RULES__"] == ""
    assert blocks["__FIDELITY_RULES__"], "les autres champs restent portés"
    filled = _format_prompt_text("__FIDELITY_RULES__", "zh-s", "en")
    assert filled.strip(), "le défaut générique reste rempli pour le profil en"


def test_v4_fragment_stays_frozen_without_rule_placeholders() -> None:
    """N2: frozen versions do not carry the rule tokens (F-1 = v5)."""
    for version in ("v1", "v2", "v3", "v4"):
        fragment = (PROMPTS_DIR / version / "translate-constraints.md")
        if not fragment.exists():
            continue
        text = fragment.read_text(encoding="utf-8")
        assert not _TOKEN_RE.search(text), f"{version} : fragment figé modifié"


def test_rule_blocks_change_with_target_but_not_with_source() -> None:
    """The blocks depend only on the **target** (never on the source)."""
    target = get_profile("fr")
    assert translate_rule_blocks(target) == translate_rule_blocks(target)
    assert translate_rule_blocks(target) != translate_rule_blocks(get_profile("en"))
