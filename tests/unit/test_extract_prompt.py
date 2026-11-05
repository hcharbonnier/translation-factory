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


# --- C-1 : genre, honorifiques, auto-désignations (schéma v5) ----------------


def test_extract_prompt_gender_placeholders_follow_profile_flags() -> None:
    """C-1 : les drapeaux de profil pilotent le prompt (jamais la paire)."""
    text = (PROMPTS_DIR / "v5" / "extract.md").read_text(encoding="utf-8")
    assert "__GENDERED_SOURCE__" in text
    assert "__HAS_GRAMMATICAL_GENDER__" in text
    zh_fr = map_mod.format_extract_prompt(text, "zh-s", "fr")
    assert "__GENDERED_SOURCE__" not in zh_fr
    assert "marque le genre" in zh_fr, "gendered_source (zh-s) = True"
    assert "accorde le genre" in zh_fr, "has_grammatical_gender (fr) = True"
    zh_en = map_mod.format_extract_prompt(text, "zh-s", "en")
    assert "n'accorde pas le genre grammatical" in zh_en
    sv_fr = map_mod.format_extract_prompt(text, "sv", "fr")
    assert "ne marque pas le genre de façon fiable" in sv_fr, "repli `other` : ne pas deviner"


def test_extract_json_mirrors_c1_d4_d5_fields() -> None:
    """Le miroir `extract.json` porte les champs du schéma d'extraction (C-1/D-4/D-5)."""
    import json

    schema = json.loads((PROMPTS_DIR / "v5" / "extract.json").read_text(encoding="utf-8"))
    entity_props = schema["properties"]["entities"]["items"]["properties"]
    assert entity_props["gender"]["enum"] == [
        "masculine",
        "feminine",
        "neuter",
        "plural",
        "unknown",
    ]
    assert "gender_evidence" in entity_props
    assert "disambiguator" in entity_props
    assert "alias_of" in entity_props
    fact_props = schema["properties"]["facts"]["items"]["properties"]
    assert {"statut", "camp"} <= set(fact_props)
    address_props = schema["properties"]["address_forms"]["items"]["properties"]
    assert "honorific" in address_props
    assert "self_refs" in schema["properties"]
    self_ref_props = schema["properties"]["self_refs"]["items"]["properties"]
    assert {"entity", "form", "register"} <= set(self_ref_props)
    # Miroir du modèle Pydantic réellement consommé par le map (outil structuré).
    from typing import get_args

    from factory.models.prepass import ChapterExtraction

    fields = ChapterExtraction.model_fields
    assert {"entities", "relations", "facts", "address_forms", "self_refs"} <= set(fields)
    entity_model = get_args(fields["entities"].annotation)[0]
    for field in ("gender", "gender_evidence", "disambiguator", "alias_of"):
        assert field in entity_model.model_fields
    # L'énum de genre est dupliquée (JSON miroir ↔ `Literal` du modèle consommé) :
    # les deux bords sont épinglés, sinon une dérive d'un seul côté passe inaperçue
    # et casse (ou accepte) des sorties d'extraction entières.
    gender_args = list(get_args(entity_model.model_fields["gender"].annotation))
    assert gender_args == entity_props["gender"]["enum"], (
        "le Literal du modèle et l'énum du JSON miroir divergent"
    )
    self_ref_model = get_args(fields["self_refs"].annotation)[0]
    assert self_ref_model.model_fields["register_info"].alias == "register", (
        "le JSON miroir expose `register` — l'alias du modèle doit le refléter"
    )


# --- D-9 : balayage delta (`delta-extract.json` ↔ `DeltaExtraction`) --------


def test_delta_extract_json_mirrors_model() -> None:
    """Le miroir `delta-extract.json` épingle le schéma du balayage delta (D-9)."""
    import json

    schema = json.loads((PROMPTS_DIR / "v5" / "delta-extract.json").read_text(encoding="utf-8"))
    assert schema["title"] == "DeltaExtraction"
    assert schema["required"] == ["entities"]
    item = schema["properties"]["entities"]["items"]
    assert item["required"] == ["form", "type"]
    assert item["properties"]["type"]["enum"] == [
        "character",
        "place",
        "faction",
        "item",
        "technique",
        "title",
    ]

    from factory.models.prepass import DeltaExtraction

    fields = DeltaExtraction.model_fields
    assert "entities" in fields
    from typing import get_args

    entity_model = get_args(fields["entities"].annotation)[0]
    assert set(entity_model.model_fields) == {"form", "type"}
    from factory.models.bible import EntityType

    assert [t.value for t in EntityType] == item["properties"]["type"]["enum"], (
        "l'énum du JSON miroir et `EntityType` divergent"
    )


def test_delta_prompt_ships_and_formats_languages() -> None:
    from factory.prepass.delta import format_delta_prompt, load_delta_extract_prompt

    text = load_delta_extract_prompt(PROMPTS_DIR, "v5")
    assert text is not None
    assert "Balayage delta" in text
    formatted = format_delta_prompt(text, "zh-s", "fr")
    assert "__SOURCE_LANGUAGE__" not in formatted
    assert "chinois simplifié" in formatted and "français" in formatted
