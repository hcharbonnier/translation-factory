"""F-2 tests: scene reading (SCENE ANALYSIS block).

The scene block injected to the translator becomes **binding** (T2): the
`intent` of each reference (`preserve`/`adapt`/`gloss`), the politeness per
speaker in the vocabulary of the address matrix (`Speaker.politeness`,
enumerated) and the surface form of unattached speakers (delta candidates,
D-9). The instructions live in the shared fragment `translate-constraints.md`
(R7/F2: translation and repair).
"""

from __future__ import annotations

import pathlib

import pytest
from pydantic import ValidationError

from factory.llm.structured import strict_json_schema
from factory.models.translation import SceneAnalysis, Speaker
from factory.prepass import delta as delta_mod
from factory.translation.pipeline import _format_prompt_text
from factory.translation.repair import load_repair_prompt
from factory.translation.scene import load_scene_prompt
from factory.translation.translator import load_constraints_fragment, load_translate_prompt

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
PROMPTS_DIR = REPO_ROOT / "prompts"

# Vocabulary of the address matrix: canonical T-V form + register level,
# plus the `unknown` fallback (never a decision).
MATRIX_POLITENESS = ("unknown", "tu", "vous", "familier", "neutre", "respectueux", "honorifique")

INTENT_LITERALS = ("preserve", "adapt", "gloss")


@pytest.mark.parametrize("value", MATRIX_POLITENESS)
def test_speaker_politeness_accepts_the_matrix_vocabulary(value: str) -> None:
    speaker = Speaker(segment_id="s1", entity="林黛玉", politeness=value)
    assert speaker.politeness == value


def test_speaker_politeness_defaults_to_unknown() -> None:
    assert Speaker(segment_id="s1", entity="林黛玉").politeness == "unknown"


@pytest.mark.parametrize("value", ["humble", "respectful", "", "tu/vous"])
def test_speaker_politeness_rejects_free_text(value: str) -> None:
    """F-2: politeness is enumerated - no more free text outside the vocabulary."""
    with pytest.raises(ValidationError):
        Speaker(segment_id="s1", entity="林黛玉", politeness=value)


def test_speaker_schema_advertises_the_enum_to_the_llm() -> None:
    """The strict schema sent to the model carries the enumeration (guided decoder)."""
    schema = strict_json_schema(Speaker)
    assert set(schema["properties"]["politeness"]["enum"]) == set(MATRIX_POLITENESS)


def test_scene_prompt_declares_the_contract() -> None:
    """`scene.md`: surface of the unattached, enumerated politeness, explicit `intent`."""
    prompt = load_scene_prompt(PROMPTS_DIR, "v5")
    assert "forme de surface" in prompt, "locuteurs non rattachés → surface (candidats delta)"
    assert "verbatim" in prompt, "surface = sous-chaîne exacte du texte source"
    assert "Li Yao" in prompt and "李耀" in prompt, "contre-exemple de romanisation"
    for value in ("tu", "vous", "familier", "neutre", "respectueux", "honorifique"):
        assert value in prompt, f"valeur de politesse {value} non déclarée"
    for literal in INTENT_LITERALS:
        assert f"`{literal}`" in prompt, f"intention `{literal}` non déclarée"


def test_constraints_fragment_binds_scene_reading() -> None:
    """The shared fragment carries the scene block reading instruction (T2)."""
    fragment = load_constraints_fragment(PROMPTS_DIR, "v5")
    for literal in INTENT_LITERALS:
        assert f"`{literal}`" in fragment, f"intention `{literal}` non contraignante"
    assert "Politesse par locuteur" in fragment


def test_scene_reading_rules_reach_translate_and_repair() -> None:
    """R7/F2: repair reads the same instructions as the translation pass."""
    for loader in (load_translate_prompt, load_repair_prompt):
        prompt = _format_prompt_text(loader(PROMPTS_DIR, "v5"), "zh-s", "fr")
        assert "Politesse par locuteur" in prompt, loader.__name__
        assert "`gloss`" in prompt, loader.__name__


def test_unattached_speaker_surface_becomes_delta_candidate() -> None:
    """F-2: unattached `speakers[].entity` -> delta candidate (D-9)."""
    scene = SceneAnalysis(
        speakers=[
            Speaker(segment_id="s1", entity="unknown"),
            Speaker(segment_id="s2", entity="洛璃"),
        ]
    )
    obs = delta_mod.speaker_observations(
        scene,
        chapter_index=3,
        source_text="洛璃说道。",
        source_language="zh-s",
    )
    candidates = delta_mod.candidate_entities(obs, known_forms={"林黛玉"})
    assert [c.canonical_form for c in candidates] == ["洛璃"]
    assert candidates[0].first_chapter == 3


def test_pronoun_speaker_surface_never_becomes_delta_candidate() -> None:
    """F-2: a pronoun is not a form - never a parasitic entity.

    A surface like `他` would otherwise be a substring alias present in the whole
    corpus (`new_entity_chapters` = all chapters).
    """
    scene = SceneAnalysis(
        speakers=[
            Speaker(segment_id="s1", entity="他"),
            Speaker(segment_id="s2", entity="elle"),
            Speaker(segment_id="s3", entity="洛璃"),
        ]
    )
    obs = delta_mod.speaker_observations(
        scene,
        chapter_index=4,
        source_text="洛璃说道。",
        source_language="zh-s",
    )
    assert [o.form for o in obs] == ["洛璃"]


def test_speaker_surface_must_be_verbatim_source_substring() -> None:
    """Defense in depth: a target response never enters the delta."""
    scene = SceneAnalysis(
        speakers=[
            Speaker(segment_id="s1", entity="Li Yao"),
            Speaker(segment_id="s2", entity="李耀"),
        ]
    )
    obs = delta_mod.speaker_observations(
        scene,
        chapter_index=2,
        source_text="李耀走了进来。",
        source_language="zh-s",
    )
    assert [o.form for o in obs] == ["李耀"]
