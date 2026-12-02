"""Politique de traduction des noms propres, par oeuvre.

Trois categories independantes (personnages, organisations, lieux) portent
chacune une valeur :

- ``auto`` : aucune contrainte globale, la bible et le ``namer`` decident
  (comportement historique, valeur par defaut des oeuvres existantes) ;
- ``translate`` : traduire le nom dans la langue cible ;
- ``keep`` : conserver la forme source (choix explicite et trace, invariant 2) ;
- ``meaningful`` : traduire seulement si le nom porte un sens (surnom, titre,
  calembour), sinon conserver/transliterer.

La politique guide les decisions **nouvelles** de la pre-passe : elle n'ecrase
jamais une decision deja persistee (invariant 2/9). Une copie heritee de la
serie ne remplace jamais un choix local (valeur non ``auto``).
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from enum import StrEnum
from typing import Any

from factory.models.bible import EntityType


class PolicyValue(StrEnum):
    AUTO = "auto"
    TRANSLATE = "translate"
    KEEP = "keep"
    MEANINGFUL = "meaningful"


class PolicyDimension(StrEnum):
    CHARACTERS = "characters"
    ORGANIZATIONS = "organizations"
    PLACES = "places"


#: Ordre canonique des categories (API, UI, empreinte).
DIMENSIONS: tuple[PolicyDimension, ...] = (
    PolicyDimension.CHARACTERS,
    PolicyDimension.ORGANIZATIONS,
    PolicyDimension.PLACES,
)

#: Type d'entite de la bible -> categorie de politique. Les types hors de ces
#: trois categories (objets, techniques, titres) restent sans contrainte.
_ENTITY_DIMENSION: dict[EntityType, PolicyDimension] = {
    EntityType.CHARACTER: PolicyDimension.CHARACTERS,
    EntityType.FACTION: PolicyDimension.ORGANIZATIONS,
    EntityType.PLACE: PolicyDimension.PLACES,
}

_VALUE_LABELS: dict[PolicyValue, str] = {
    PolicyValue.AUTO: "automatique (aucune contrainte)",
    PolicyValue.TRANSLATE: "traduire dans la langue cible",
    PolicyValue.KEEP: "conserver la forme source (choix explicite et trace)",
    PolicyValue.MEANINGFUL: (
        "traduire seulement si le nom porte un sens (surnom, titre, calembour), "
        "sinon conserver ou transliterer"
    ),
}

_DIMENSION_LABELS: dict[PolicyDimension, str] = {
    PolicyDimension.CHARACTERS: "personnages",
    PolicyDimension.ORGANIZATIONS: "organisations",
    PolicyDimension.PLACES: "lieux",
}


def default_policy() -> dict[str, str]:
    """Politique par defaut : ``auto`` sur les trois categories."""
    return {dimension.value: PolicyValue.AUTO.value for dimension in DIMENSIONS}


def normalize_policy(raw: Mapping[str, Any] | None) -> dict[str, str]:
    """Normalise une politique stockee ou recue de l'API.

    Une valeur absente ou inconnue retombe sur ``auto`` (degradation sure : une
    politique illisible ne contraint rien). Les cles inconnues sont ignorees.
    """
    policy = default_policy()
    if not raw:
        return policy
    for dimension in DIMENSIONS:
        value = raw.get(dimension.value)
        if isinstance(value, str):
            try:
                policy[dimension.value] = PolicyValue(value).value
            except ValueError:
                policy[dimension.value] = PolicyValue.AUTO.value
    return policy


def is_explicit(policy: Mapping[str, Any] | None) -> bool:
    """Vrai si au moins une categorie porte une contrainte non ``auto``."""
    normalized = normalize_policy(policy)
    return any(value != PolicyValue.AUTO.value for value in normalized.values())


def policy_fingerprint(policy: Mapping[str, Any] | None) -> str:
    """Empreinte stable de la politique, pour les cles d'idempotence (invariant 6)."""
    payload = json.dumps(normalize_policy(policy), sort_keys=True, ensure_ascii=True)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:24]


def entity_dimension(entity_type: EntityType) -> PolicyDimension | None:
    """Categorie de politique d'un type d'entite, ou ``None`` (sans contrainte)."""
    return _ENTITY_DIMENSION.get(entity_type)


def value_for_entity(
    policy: Mapping[str, Any] | None, entity_type: EntityType
) -> PolicyValue:
    """Valeur de politique applicable a un type d'entite (``auto`` par defaut)."""
    dimension = entity_dimension(entity_type)
    if dimension is None:
        return PolicyValue.AUTO
    return PolicyValue(normalize_policy(policy)[dimension.value])


def policy_block(policy: Mapping[str, Any] | None) -> str:
    """Bloc textuel explicite injecte dans le contexte du namer/relecteur."""
    normalized = normalize_policy(policy)
    lines = [
        "Politique de traduction des noms de cette oeuvre (choix du travail, "
        "contraignante pour les nouvelles decisions) :"
    ]
    for dimension in DIMENSIONS:
        value = PolicyValue(normalized[dimension.value])
        lines.append(f"- {_DIMENSION_LABELS[dimension]} : {_VALUE_LABELS[value]}")
    lines.extend(
        [
            "Regles :",
            "1. `auto` ne contraint rien : applique le jugement editorial habituel.",
            "2. `conserver` est un choix explicite et trace : ne le retiens que si la "
            "forme source est la bonne forme cible (sigle, nom deja dans la langue "
            "cible, usage etabli) et justifie-le.",
            "3. `traduire` impose une forme cible traduite, pas une transcription.",
            "4. `traduire si significatif` exige une justification fondee sur le sens "
            "du nom (surnom, titre, calembour) ; sans sens, conserve ou translitere.",
            "5. Ces regles ne re-tranchent jamais une decision deja persistee : la "
            "pre-passe ne traite que les entites encore non decidees.",
        ]
    )
    return "\n".join(lines)


def policy_payload(policy: Mapping[str, Any] | None) -> dict[str, str]:
    """Forme serialisable de la politique (toutes les categories presentes)."""
    return normalize_policy(policy)
