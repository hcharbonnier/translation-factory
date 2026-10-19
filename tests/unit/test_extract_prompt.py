"""Tests du prompt d'extraction versionné (`prompts/{version}/extract.md`)."""

from __future__ import annotations

from pathlib import Path

from factory.models.ir import Chapter
from factory.prepass import map as map_mod

REPO_ROOT = Path(__file__).resolve().parents[2]
PROMPTS_DIR = REPO_ROOT / "prompts"


def test_system_prompt_loaded_from_versioned_file() -> None:
    prompt = map_mod.system_prompt_for(PROMPTS_DIR, "v3", "zh-s", "fr")
    assert "extracteur" in prompt
    assert "chinois simplifié" in prompt and "français" in prompt
    assert "__SOURCE_LANGUAGE__" not in prompt, "placeholders remplacés"


def test_extract_prompt_fr_declares_t_v_labels() -> None:
    prompt = map_mod.system_prompt_for(PROMPTS_DIR, "v3", "zh-s", "fr")
    assert "« tu »" in prompt and "« vous »" in prompt
    assert "tutoiement ou vouvoiement" not in prompt, "formulation neutre, pas fr-only"


def test_extract_prompt_en_without_politeness() -> None:
    prompt = map_mod.system_prompt_for(PROMPTS_DIR, "v3", "en", "en")
    assert "n'en a pas" in prompt
    assert "liste vide" in prompt


def test_version_without_prompt_file_falls_back_to_builtin(tmp_path: Path) -> None:
    """Repli v1/v2 : sans `extract.md`, le prompt système historique est utilisé."""
    (tmp_path / "v9").mkdir()
    prompt = map_mod.system_prompt_for(tmp_path, "v9", "zh-s", "fr")
    assert prompt.startswith("Tu es un extracteur")


def test_build_map_messages_uses_provided_system_prompt() -> None:
    chapter = Chapter(index=1, char_count=3, segments=[])
    messages = map_mod.build_map_messages(
        chapter, "zh-s", "fr", system_prompt="PROMPT TEST"
    )
    assert messages[0] == {"role": "system", "content": "PROMPT TEST"}
    user = messages[1]["content"]
    assert "Chapitre 1" in user
    assert "Schéma JSON attendu" not in user, (
        "le schéma est porté par le tool extractor_output, pas inliné "
        "(dérive JSON + ~1k tokens de préfixe par chapitre)"
    )


def test_extract_json_address_forms_optional() -> None:
    import json

    schema = json.loads((PROMPTS_DIR / "v3" / "extract.json").read_text(encoding="utf-8"))
    assert "address_forms" not in schema["required"], "optionnel : liste vide si source sans T-V"
    form_schema = schema["properties"]["address_forms"]["items"]["properties"]["form"]
    assert form_schema["enum"] == ["tu", "vous"]
