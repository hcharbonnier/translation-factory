"""Politique de traduction, par oeuvre : noms propres et conventions d'unites.

Trois categories de noms propres (personnages, organisations, lieux) portent
chacune une valeur :

- ``auto`` : aucune contrainte globale, la bible et le ``namer`` decident
  (comportement historique, valeur par defaut des oeuvres existantes) ;
- ``translate`` : traduire le nom dans la langue cible ;
- ``keep`` : conserver la forme source (choix explicite et trace, invariant 2) ;
- ``meaningful`` : traduire seulement si le nom porte un sens (surnom, titre,
  calembour), sinon conserver/transliterer.

Six dimensions de mesures portent une convention de conversion :

- ``distance`` (distance et longueur), ``weight``, ``volume``, ``area``,
  ``speed`` : ``metric`` | ``imperial`` | ``original`` ;
- ``temperature`` : ``celsius`` | ``fahrenheit`` | ``original``.

``original`` conserve l'unite source sans conversion (li, chi, cun, jin, liang,
du...). Toutes les dimensions valent ``original`` par defaut : une oeuvre
existante, ou une politique stockee sans ``measurements``, ne change ni de
prefixe ni de ``context_hash`` tant qu'un choix explicite n'est pas pose.

Une convention horaire unique porte le format des heures :

- ``auto`` (defaut) resout depuis le profil de la langue cible (anglais :
  ``12h``, autres cibles enregistrees : ``24h``, repli sur ``24h``) ;
- ``12h`` impose les chiffres avec AM/PM (par exemple ``2:30 PM``) ;
- ``24h`` impose les chiffres avec deux-points (par exemple ``14:30``).

Le bloc horaire est **toujours** injecte au traducteur (regle universelle : une
heure s'ecrit toujours en chiffres, jamais en toutes lettres). Il change donc
le prefixe stable et le ``context_hash`` de toute oeuvre - re-traduction
deliberee, pas une regression. Le choix horaire est **local a l'oeuvre** et
n'est jamais herite d'une serie.

La politique de noms guide les decisions **nouvelles** de la pre-passe : elle
n'ecrase jamais une decision deja persistee (invariant 2/9). Une copie heritee
de la serie ne remplace jamais un choix local (valeur non ``auto`` pour un nom,
valeur non ``original`` pour une mesure, valeur non ``auto`` pour les heures).
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from enum import StrEnum
from typing import Any

from factory.languages import get_profile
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


class MeasurementDimension(StrEnum):
    DISTANCE = "distance"
    WEIGHT = "weight"
    VOLUME = "volume"
    AREA = "area"
    SPEED = "speed"
    TEMPERATURE = "temperature"


class TimeFormat(StrEnum):
    """Convention horaire d'une oeuvre.

    ``auto`` resout depuis le profil de la langue cible ; ``12h`` et ``24h``
    fixent le format. Les heures s'ecrivent toujours en chiffres.
    """

    AUTO = "auto"
    HOUR_12 = "12h"
    HOUR_24 = "24h"


#: Ordre canonique des categories de noms (API, UI, empreinte).
DIMENSIONS: tuple[PolicyDimension, ...] = (
    PolicyDimension.CHARACTERS,
    PolicyDimension.ORGANIZATIONS,
    PolicyDimension.PLACES,
)

#: Ordre canonique des dimensions de mesures (API, UI, empreinte).
MEASUREMENT_DIMENSIONS: tuple[MeasurementDimension, ...] = (
    MeasurementDimension.DISTANCE,
    MeasurementDimension.WEIGHT,
    MeasurementDimension.VOLUME,
    MeasurementDimension.AREA,
    MeasurementDimension.SPEED,
    MeasurementDimension.TEMPERATURE,
)

#: Valeurs admises pour la convention horaire (API, UI, validation).
TIME_FORMATS: tuple[TimeFormat, ...] = (
    TimeFormat.AUTO,
    TimeFormat.HOUR_12,
    TimeFormat.HOUR_24,
)

#: Valeur neutre d'une dimension de mesure : l'unite source est conservee.
MEASUREMENT_ORIGINAL = "original"

#: Valeurs admises par dimension (temperature n'accepte ni metric ni imperial).
_MEASUREMENT_VALUES: dict[MeasurementDimension, tuple[str, ...]] = {
    MeasurementDimension.DISTANCE: ("metric", "imperial", MEASUREMENT_ORIGINAL),
    MeasurementDimension.WEIGHT: ("metric", "imperial", MEASUREMENT_ORIGINAL),
    MeasurementDimension.VOLUME: ("metric", "imperial", MEASUREMENT_ORIGINAL),
    MeasurementDimension.AREA: ("metric", "imperial", MEASUREMENT_ORIGINAL),
    MeasurementDimension.SPEED: ("metric", "imperial", MEASUREMENT_ORIGINAL),
    MeasurementDimension.TEMPERATURE: ("celsius", "fahrenheit", MEASUREMENT_ORIGINAL),
}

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

_MEASUREMENT_LABELS: dict[MeasurementDimension, str] = {
    MeasurementDimension.DISTANCE: "distance et longueur",
    MeasurementDimension.WEIGHT: "poids",
    MeasurementDimension.VOLUME: "volume",
    MeasurementDimension.AREA: "surface",
    MeasurementDimension.SPEED: "vitesse",
    MeasurementDimension.TEMPERATURE: "temperature",
}

_MEASUREMENT_VALUE_LABELS: dict[str, str] = {
    "metric": "systeme metrique (conversion requise)",
    "imperial": "systeme imperial (conversion requise)",
    MEASUREMENT_ORIGINAL: "conserver l'unite source, sans conversion",
    "celsius": "degres Celsius (conversion requise)",
    "fahrenheit": "degres Fahrenheit (conversion requise)",
}


def default_policy() -> dict[str, str]:
    """Politique de noms par defaut : ``auto`` sur les trois categories."""
    return {dimension.value: PolicyValue.AUTO.value for dimension in DIMENSIONS}


def default_measurements() -> dict[str, str]:
    """Conventions de mesures par defaut : ``original`` sur les six dimensions."""
    return {dimension.value: MEASUREMENT_ORIGINAL for dimension in MEASUREMENT_DIMENSIONS}


def default_times() -> str:
    """Convention horaire par defaut : ``auto`` (resolue par le profil cible)."""
    return TimeFormat.AUTO.value


def normalize_times(raw: Any) -> str:
    """Normalise la convention horaire en ``auto`` | ``12h`` | ``24h``.

    Accepte la forme stockee (chaine) et une eventuelle forme objet
    ``{"format": ...}`` ; toute valeur absente ou inconnue retombe sur ``auto``
    (degradation sure, jamais une convention inventee).
    """
    value: Any = raw.get("format") if isinstance(raw, Mapping) else raw
    if isinstance(value, TimeFormat):
        return value.value
    if isinstance(value, str):
        try:
            return TimeFormat(value).value
        except ValueError:
            return TimeFormat.AUTO.value
    return TimeFormat.AUTO.value


def normalize_measurements(raw: Mapping[str, Any] | None) -> dict[str, str]:
    """Normalise les mesures : toutes les dimensions presentes, valeurs sures.

    Une dimension absente, une valeur inconnue ou une valeur hors de la liste
    admise pour la dimension retombe sur ``original`` (aucune conversion).
    """
    normalized = default_measurements()
    if not isinstance(raw, Mapping):
        return normalized
    for dimension in MEASUREMENT_DIMENSIONS:
        value = raw.get(dimension.value)
        if isinstance(value, str) and value in _MEASUREMENT_VALUES[dimension]:
            normalized[dimension.value] = value
    return normalized


def normalize_policy(raw: Mapping[str, Any] | None) -> dict[str, Any]:
    """Normalise une politique stockee ou recue de l'API.

    Retourne les trois categories de noms au premier niveau, un objet
    ``measurements`` (six dimensions toujours presentes) et une convention
    ``times`` (``auto`` | ``12h`` | ``24h``, ``auto`` par defaut). Une valeur de
    nom absente ou inconnue retombe sur ``auto`` ; une mesure absente ou
    inconnue retombe sur ``original`` ; une convention horaire absente ou
    inconnue retombe sur ``auto`` (degradation sure : une politique illisible
    ne contraint rien). Les cles inconnues sont ignorees. Une politique stockee
    sans ``measurements`` normalise donc vers ``original`` partout.
    """
    source: Mapping[str, Any] = raw if isinstance(raw, Mapping) else {}
    policy: dict[str, Any] = default_policy()
    for dimension in DIMENSIONS:
        value = source.get(dimension.value)
        if isinstance(value, str):
            try:
                policy[dimension.value] = PolicyValue(value).value
            except ValueError:
                policy[dimension.value] = PolicyValue.AUTO.value
    policy["measurements"] = normalize_measurements(source.get("measurements"))
    policy["times"] = normalize_times(source.get("times"))
    return policy


def measurements_for(policy: Mapping[str, Any] | None) -> dict[str, str]:
    """Conventions de mesures normalisees d'une politique."""
    return normalize_measurements(normalize_policy(policy).get("measurements"))


def times_for(policy: Mapping[str, Any] | None) -> str:
    """Convention horaire normalisee d'une politique (``auto`` par defaut)."""
    return normalize_times(normalize_policy(policy).get("times"))


def resolve_time_format(policy: Mapping[str, Any] | None, target_language: str) -> str:
    """Format horaire effectif : choix explicite, sinon profil de la cible.

    Le profil porte la convention par defaut de la langue cible (anglais :
    ``12h``, autres profils enregistres : ``24h``). Une valeur de profil
    inattendue ou un profil inconnu retombe sur ``24h`` (repli sur).
    """
    setting = times_for(policy)
    if setting != TimeFormat.AUTO.value:
        return setting
    profile_format = get_profile(target_language).time_format
    if profile_format == TimeFormat.HOUR_12.value:
        return TimeFormat.HOUR_12.value
    return TimeFormat.HOUR_24.value


def has_time_policy(policy: Mapping[str, Any] | None) -> bool:
    """Vrai si la convention horaire est un choix explicite (non ``auto``)."""
    return times_for(policy) != TimeFormat.AUTO.value


def has_measurement_policy(policy: Mapping[str, Any] | None) -> bool:
    """Vrai si au moins une dimension de mesure n'est pas ``original``."""
    return any(value != MEASUREMENT_ORIGINAL for value in measurements_for(policy).values())


def is_explicit(policy: Mapping[str, Any] | None) -> bool:
    """Vrai si la politique porte un choix local (nom, mesure ou heures).

    Un nom explicite est une categorie non ``auto`` ; une mesure explicite est
    une dimension non ``original`` ; une convention horaire explicite est une
    valeur non ``auto``. Sert a l'heritage de serie : un choix local, meme
    uniquement sur les mesures ou les heures, n'est jamais ecrase.
    """
    normalized = normalize_policy(policy)
    if any(normalized[dimension.value] != PolicyValue.AUTO.value for dimension in DIMENSIONS):
        return True
    if normalized["times"] != TimeFormat.AUTO.value:
        return True
    return any(
        value != MEASUREMENT_ORIGINAL
        for value in normalized["measurements"].values()
    )


def policy_fingerprint(policy: Mapping[str, Any] | None) -> str:
    """Empreinte stable de la politique complete, mesures et heures incluses.

    Sert aux cles qui doivent suivre toute la politique (identite de
    configuration). Pour la pre-passe, qui ne depend que des noms, utiliser
    `name_policy_fingerprint` : une convention de mesure ou d'heures ne doit pas
    rejouer le nommage.
    """
    payload = json.dumps(normalize_policy(policy), sort_keys=True, ensure_ascii=True)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:24]


def name_policy_fingerprint(policy: Mapping[str, Any] | None) -> str:
    """Empreinte stable des seules categories de noms (pre-passe).

    Les mesures et la convention horaire n'entrent pas dans cette empreinte :
    elles ne concernent que la traduction. Un changement de mesure ou d'heures
    ne rejoue donc ni le nommage, ni la relecture, ni le conseil ; le
    `context_hash` de traduction les couvre.
    """
    normalized = normalize_policy(policy)
    payload = json.dumps(
        {dimension.value: normalized[dimension.value] for dimension in DIMENSIONS},
        sort_keys=True,
        ensure_ascii=True,
    )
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
    """Bloc textuel explicite injecte dans le contexte du namer/relecteur.

    Les mesures n'y entrent jamais : elles concernent le traducteur, pas les
    decisions de nommage.
    """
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


def measurement_policy_block(policy: Mapping[str, Any] | None) -> str:
    """Bloc de conventions d'unites, contraignant, injecte au traducteur.

    Chaque dimension est listee avec sa convention choisie. ``original``
    conserve l'unite source sans conversion ; ``metric``/``imperial`` et
    ``celsius``/``fahrenheit`` exigent une conversion explicite.
    """
    measurements = measurements_for(policy)
    lines = [
        "== CONVENTIONS D'UNITES (contraignantes pour cette oeuvre) ==",
        "Applique ces conventions a toute mesure du texte source :",
    ]
    for dimension in MEASUREMENT_DIMENSIONS:
        value = measurements[dimension.value]
        lines.append(
            f"- {_MEASUREMENT_LABELS[dimension]} : {_MEASUREMENT_VALUE_LABELS[value]}"
        )
    lines.extend(
        [
            "Regles :",
            "1. `original` conserve l'unite source telle quelle, sans conversion "
            "(par exemple li, chi, cun, jin, liang, du).",
            "2. `metric`, `imperial`, `celsius` et `fahrenheit` exigent une conversion "
            "explicite de la valeur vers la convention choisie ; ne laisse aucune "
            "unite source dans la traduction pour ces dimensions.",
            "3. Une conversion doit rester exacte et coherente dans toute l'oeuvre.",
        ]
    )
    return "\n".join(lines)


def policy_payload(policy: Mapping[str, Any] | None) -> dict[str, str]:
    """Forme serialisable de la politique de noms (trois categories presentes).

    Les mesures et les heures sont volontairement exclues : ce payload alimente
    le prompt du namer, qui ne doit jamais recevoir de conventions de conversion
    ni de format horaire.
    """
    normalized = normalize_policy(policy)
    return {dimension.value: normalized[dimension.value] for dimension in DIMENSIONS}


def time_policy_block(
    policy: Mapping[str, Any] | None, target_language: str
) -> str:
    """Bloc de convention horaire, contraignant, injecte au traducteur.

    Toujours non vide : la regle "une heure s'ecrit toujours en chiffres" est
    universelle, meme quand la convention vaut ``auto``. Le format effectif
    (``12h`` ou ``24h``) est resolu depuis le profil de la langue cible.
    """
    setting = times_for(policy)
    resolved = resolve_time_format(policy, target_language)
    if resolved == TimeFormat.HOUR_12.value:
        format_line = (
            "format 12 heures avec AM/PM (par exemple 2:30 PM), chiffres "
            "obligatoires"
        )
    else:
        format_line = (
            "format 24 heures avec deux-points (par exemple 14:30), chiffres "
            "obligatoires"
        )
    origin = (
        "automatique, deduite du profil de la langue cible"
        if setting == TimeFormat.AUTO.value
        else "choix explicite de l'oeuvre"
    )
    return "\n".join(
        [
            "== CONVENTIONS HORAIRES (contraignantes pour cette oeuvre) ==",
            f"Format des heures : {format_line} ({origin}).",
            "Regles :",
            "1. Ecris toujours une heure avec des chiffres, jamais en toutes lettres.",
            "2. Une heure du texte source ecrite en mots doit etre rendue en chiffres.",
            "3. Le guide de style et la typographie peuvent ajuster les espaces, "
            "mais les chiffres sont obligatoires.",
        ]
    )
