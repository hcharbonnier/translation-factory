"""Tests F-2 : lecture de la scène (bloc ANALYSE DE SCÈNE).

Le bloc scène injecté au traducteur devient **contraignant** (T2) : l'intention
`intent` de chaque référence (`preserve`/`adapt`/`gloss`), la politesse par
locuteur dans le vocabulaire de la matrice d'appel (`Speaker.politeness`,
énuméré) et la forme de surface des locuteurs non rattachés (candidats delta,
D-9). Les consignes vivent dans le fragment partagé `translate-constraints.md`
(R7/F2 : traduction et réparation).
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

# Vocabulaire de la matrice d'appel : forme T-V canonique + niveau de registre,
# plus le repli `unknown` (jamais une décision).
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
    """F-2 : la politesse est énumérée — plus de texte libre hors vocabulaire."""
    with pytest.raises(ValidationError):
        Speaker(segment_id="s1", entity="林黛玉", politeness=value)


def test_speaker_schema_advertises_the_enum_to_the_llm() -> None:
    """Le schéma strict envoyé au modèle porte l'énumération (décodeur guidé)."""
    schema = strict_json_schema(Speaker)
    assert set(schema["properties"]["politeness"]["enum"]) == set(MATRIX_POLITENESS)


def test_scene_prompt_declares_the_contract() -> None:
    """`scene.md` : surface des non rattachés, politesse énumérée, `intent` explicite."""
    prompt = load_scene_prompt(PROMPTS_DIR, "v5")
    assert "forme de surface" in prompt, "locuteurs non rattachés → surface (candidats delta)"
    assert "verbatim" in prompt, "surface = sous-chaîne exacte du texte source"
    assert "Li Yao" in prompt and "李耀" in prompt, "contre-exemple de romanisation"
    for value in ("tu", "vous", "familier", "neutre", "respectueux", "honorifique"):
        assert value in prompt, f"valeur de politesse {value} non déclarée"
    for literal in INTENT_LITERALS:
        assert f"`{literal}`" in prompt, f"intention `{literal}` non déclarée"


def test_constraints_fragment_binds_scene_reading() -> None:
    """Le fragment partagé porte la consigne de lecture du bloc scène (T2)."""
    fragment = load_constraints_fragment(PROMPTS_DIR, "v5")
    for literal in INTENT_LITERALS:
        assert f"`{literal}`" in fragment, f"intention `{literal}` non contraignante"
    assert "Politesse par locuteur" in fragment


def test_scene_reading_rules_reach_translate_and_repair() -> None:
    """R7/F2 : la réparation lit les mêmes consignes que la passe de traduction."""
    for loader in (load_translate_prompt, load_repair_prompt):
        prompt = _format_prompt_text(loader(PROMPTS_DIR, "v5"), "zh-s", "fr")
        assert "Politesse par locuteur" in prompt, loader.__name__
        assert "`gloss`" in prompt, loader.__name__


def test_unattached_speaker_surface_becomes_delta_candidate() -> None:
    """F-2 : `speakers[].entity` non rattaché → candidat du delta (D-9)."""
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
    """F-2 : un pronom n'est pas une forme — jamais une entité parasite.

    Une surface comme `他` serait sinon un alias sous-chaîne présent dans tout
    le corpus (`new_entity_chapters` = tous les chapitres).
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
    """Defense en profondeur : une reponse cible n'entre jamais dans le delta."""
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
