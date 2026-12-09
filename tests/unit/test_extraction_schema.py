"""Extraction schema (`extractor` role): normalization tolerance.

The model sometimes confuses `type` and `role` (`role: "place"`) - the value is
normalized to `mention` instead of failing the whole output (heuristic
field, never a decision).
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from factory.models.prepass import ExtractedEntity, StyleGuideContent


def test_valid_roles_pass_unchanged() -> None:
    for role in ("protagonist", "antagonist", "secondary", "mention"):
        assert ExtractedEntity(form="X", type="character", role=role).role == role


def test_type_confused_with_role_is_normalized_to_mention() -> None:
    """Case observed in production: `role: "place"` (a type, not a role)."""
    entity = ExtractedEntity(form="洛阳城", type="place", role="place")
    assert entity.role == "mention"


def test_unknown_role_is_normalized_to_mention() -> None:
    assert ExtractedEntity(form="X", type="character", role="héros").role == "mention"
    assert ExtractedEntity(form="X", type="character", role="  Protagonist  ").role == "protagonist"


def test_non_string_role_still_rejected() -> None:
    with pytest.raises(ValidationError):
        ExtractedEntity(form="X", type="character", role=42)  # type: ignore[arg-type]


def test_style_guide_register_by_scene_stringified_dict_is_coerced() -> None:
    """Observed case: the model renders the dictionary serialized as a JSON string."""
    content = StyleGuideContent(
        voice="voix",
        tense="passe",
        register_by_scene='{"dialogue": "familier", "narration": "neutre"}',
    )
    assert content.register_by_scene == {"dialogue": "familier", "narration": "neutre"}


def test_style_guide_register_by_scene_empty_string_is_empty_dict() -> None:
    content = StyleGuideContent(voice="voix", tense="passe", register_by_scene="")
    assert content.register_by_scene == {}


def test_style_guide_register_by_scene_plain_dict_is_unchanged() -> None:
    content = StyleGuideContent(
        voice="voix",
        tense="passe",
        register_by_scene={"dialogue": "familier"},
    )
    assert content.register_by_scene == {"dialogue": "familier"}


def test_style_guide_register_by_scene_json_list_still_rejected() -> None:
    with pytest.raises(ValidationError):
        StyleGuideContent(
            voice="voix",
            tense="passe",
            register_by_scene='["dialogue", "familier"]',
        )


def test_style_guide_register_by_scene_none_still_rejected() -> None:
    with pytest.raises(ValidationError):
        StyleGuideContent(voice="voix", tense="passe", register_by_scene=None)  # type: ignore[arg-type]


def test_style_guide_register_by_scene_invalid_string_still_rejected() -> None:
    with pytest.raises(ValidationError):
        StyleGuideContent(voice="voix", tense="passe", register_by_scene="pas du JSON")
