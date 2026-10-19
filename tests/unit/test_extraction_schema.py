"""Schéma d'extraction (rôle `extractor`) : tolérance de normalisation.

Le modèle confond parfois `type` et `role` (`role: "place"`) — la valeur est
normalisée en `mention` au lieu de faire échouer la sortie entière (champ
heuristique, jamais une décision).
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from factory.models.prepass import ExtractedEntity


def test_valid_roles_pass_unchanged() -> None:
    for role in ("protagonist", "antagonist", "secondary", "mention"):
        assert ExtractedEntity(form="X", type="character", role=role).role == role


def test_type_confused_with_role_is_normalized_to_mention() -> None:
    """Cas observé en production : `role: "place"` (un type, pas un rôle)."""
    entity = ExtractedEntity(form="洛阳城", type="place", role="place")
    assert entity.role == "mention"


def test_unknown_role_is_normalized_to_mention() -> None:
    assert ExtractedEntity(form="X", type="character", role="héros").role == "mention"
    assert ExtractedEntity(form="X", type="character", role="  Protagonist  ").role == "protagonist"


def test_non_string_role_still_rejected() -> None:
    with pytest.raises(ValidationError):
        ExtractedEntity(form="X", type="character", role=42)  # type: ignore[arg-type]
