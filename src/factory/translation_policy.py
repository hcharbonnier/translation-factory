"""Translation policy, per work: proper names and unit conventions.

Three categories of proper names (characters, organizations, places) each carry
a value:

- ``auto``: no global constraint, the bible and the ``namer`` decide
  (historical behavior, default value for existing works);
- ``translate``: translate the name into the target language;
- ``keep``: keep the source form (explicit and traced choice, invariant 2);
- ``meaningful``: translate only if the name carries meaning (nickname, title,
  pun), otherwise keep/transliterate.

Six measurement dimensions carry a conversion convention:

- ``distance`` (distance and length), ``weight``, ``volume``, ``area``,
  ``speed``: ``metric`` | ``imperial`` | ``original``;
- ``temperature``: ``celsius`` | ``fahrenheit`` | ``original``.

``original`` keeps the source unit without conversion (li, chi, cun, jin, liang,
du...). All dimensions default to ``original``: an existing work, or a policy
stored without ``measurements``, changes neither the prefix nor the
``context_hash`` until an explicit choice is made.

A single time convention carries the time format:

- ``auto`` (default) resolves from the target language profile (English:
  ``12h``, other registered targets: ``24h``, fallback to ``24h``);
- ``12h`` forces digits with AM/PM (for example ``2:30 PM``);
- ``24h`` forces digits with a colon (for example ``14:30``).

The time block is **always** injected into the translator (universal rule: a
time is always written in digits, never spelled out). It therefore changes the
stable prefix and the ``context_hash`` of every work - deliberate re-translation,
not a regression. The time choice is **local to the work** and is never inherited
from a series.

The name policy guides the **new** decisions of the pre-pass: it never overrides
an already persisted decision (invariant 2/9). A copy inherited from the series
never replaces a local choice (non-``auto`` value for a name, non-``original``
value for a measurement, non-``auto`` value for times).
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
    """Time convention of a work.

    ``auto`` resolves from the target language profile; ``12h`` and ``24h``
    fix the format. Times are always written in digits.
    """

    AUTO = "auto"
    HOUR_12 = "12h"
    HOUR_24 = "24h"


#: Canonical order of name categories (API, UI, fingerprint).
DIMENSIONS: tuple[PolicyDimension, ...] = (
    PolicyDimension.CHARACTERS,
    PolicyDimension.ORGANIZATIONS,
    PolicyDimension.PLACES,
)

#: Canonical order of measurement dimensions (API, UI, fingerprint).
MEASUREMENT_DIMENSIONS: tuple[MeasurementDimension, ...] = (
    MeasurementDimension.DISTANCE,
    MeasurementDimension.WEIGHT,
    MeasurementDimension.VOLUME,
    MeasurementDimension.AREA,
    MeasurementDimension.SPEED,
    MeasurementDimension.TEMPERATURE,
)

#: Accepted values for the time convention (API, UI, validation).
TIME_FORMATS: tuple[TimeFormat, ...] = (
    TimeFormat.AUTO,
    TimeFormat.HOUR_12,
    TimeFormat.HOUR_24,
)

#: Neutral value of a measurement dimension: the source unit is kept.
MEASUREMENT_ORIGINAL = "original"

#: Accepted values per dimension (temperature accepts neither metric nor imperial).
_MEASUREMENT_VALUES: dict[MeasurementDimension, tuple[str, ...]] = {
    MeasurementDimension.DISTANCE: ("metric", "imperial", MEASUREMENT_ORIGINAL),
    MeasurementDimension.WEIGHT: ("metric", "imperial", MEASUREMENT_ORIGINAL),
    MeasurementDimension.VOLUME: ("metric", "imperial", MEASUREMENT_ORIGINAL),
    MeasurementDimension.AREA: ("metric", "imperial", MEASUREMENT_ORIGINAL),
    MeasurementDimension.SPEED: ("metric", "imperial", MEASUREMENT_ORIGINAL),
    MeasurementDimension.TEMPERATURE: ("celsius", "fahrenheit", MEASUREMENT_ORIGINAL),
}

#: Bible entity type -> policy category. Types outside these three
#: categories (objects, techniques, titles) remain unconstrained.
_ENTITY_DIMENSION: dict[EntityType, PolicyDimension] = {
    EntityType.CHARACTER: PolicyDimension.CHARACTERS,
    EntityType.FACTION: PolicyDimension.ORGANIZATIONS,
    EntityType.PLACE: PolicyDimension.PLACES,
}

_VALUE_LABELS: dict[PolicyValue, str] = {
    PolicyValue.AUTO: "automatic (no constraint)",
    PolicyValue.TRANSLATE: "translate into the target language",
    PolicyValue.KEEP: "keep the source form (explicit and traced choice)",
    PolicyValue.MEANINGFUL: (
        "translate only if the name carries meaning (nickname, title, pun), "
        "otherwise keep or transliterate"
    ),
}

_DIMENSION_LABELS: dict[PolicyDimension, str] = {
    PolicyDimension.CHARACTERS: "characters",
    PolicyDimension.ORGANIZATIONS: "organizations",
    PolicyDimension.PLACES: "places",
}

_MEASUREMENT_LABELS: dict[MeasurementDimension, str] = {
    MeasurementDimension.DISTANCE: "distance and length",
    MeasurementDimension.WEIGHT: "weight",
    MeasurementDimension.VOLUME: "volume",
    MeasurementDimension.AREA: "area",
    MeasurementDimension.SPEED: "speed",
    MeasurementDimension.TEMPERATURE: "temperature",
}

_MEASUREMENT_VALUE_LABELS: dict[str, str] = {
    "metric": "metric system (conversion required)",
    "imperial": "imperial system (conversion required)",
    MEASUREMENT_ORIGINAL: "keep the source unit, no conversion",
    "celsius": "degrees Celsius (conversion required)",
    "fahrenheit": "degrees Fahrenheit (conversion required)",
}


def default_policy() -> dict[str, str]:
    """Default name policy: ``auto`` on the three categories."""
    return {dimension.value: PolicyValue.AUTO.value for dimension in DIMENSIONS}


def default_measurements() -> dict[str, str]:
    """Default measurement conventions: ``original`` on the six dimensions."""
    return {dimension.value: MEASUREMENT_ORIGINAL for dimension in MEASUREMENT_DIMENSIONS}


def default_times() -> str:
    """Default time convention: ``auto`` (resolved by the target profile)."""
    return TimeFormat.AUTO.value


def normalize_times(raw: Any) -> str:
    """Normalize the time convention to ``auto`` | ``12h`` | ``24h``.

    Accepts the stored form (string) and a possible object form
    ``{"format": ...}``; any missing or unknown value falls back to ``auto``
    (safe degradation, never an invented convention).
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
    """Normalize measurements: all dimensions present, safe values.

    A missing dimension, an unknown value, or a value outside the list accepted
    for the dimension falls back to ``original`` (no conversion).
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
    """Normalize a stored or API-received policy.

    Returns the three name categories at the top level, a ``measurements``
    object (six dimensions always present) and a ``times`` convention
    (``auto`` | ``12h`` | ``24h``, ``auto`` by default). A missing or unknown
    name value falls back to ``auto``; a missing or unknown measurement falls
    back to ``original``; a missing or unknown time convention falls back to
    ``auto`` (safe degradation: an unreadable policy constrains nothing).
    Unknown keys are ignored. A stored policy without ``measurements`` therefore
    normalizes to ``original`` everywhere.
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
    """Normalized measurement conventions of a policy."""
    return normalize_measurements(normalize_policy(policy).get("measurements"))


def times_for(policy: Mapping[str, Any] | None) -> str:
    """Normalized time convention of a policy (``auto`` by default)."""
    return normalize_times(normalize_policy(policy).get("times"))


def resolve_time_format(policy: Mapping[str, Any] | None, target_language: str | None) -> str:
    """Effective time format: explicit choice, otherwise the target profile.

    The profile carries the default convention of the target language (English:
    ``12h``, other registered profiles: ``24h``). An unexpected profile value, a
    missing/empty target language or an unknown profile falls back to
    ``24h``.
    """
    setting = times_for(policy)
    if setting != TimeFormat.AUTO.value:
        return setting
    profile_format = get_profile(target_language).time_format
    if profile_format == TimeFormat.HOUR_12.value:
        return TimeFormat.HOUR_12.value
    return TimeFormat.HOUR_24.value


def has_time_policy(policy: Mapping[str, Any] | None) -> bool:
    """True if the time convention is an explicit choice (non-``auto``)."""
    return times_for(policy) != TimeFormat.AUTO.value


def has_measurement_policy(policy: Mapping[str, Any] | None) -> bool:
    """True if at least one measurement dimension is not ``original``."""
    return any(value != MEASUREMENT_ORIGINAL for value in measurements_for(policy).values())


def is_explicit(policy: Mapping[str, Any] | None) -> bool:
    """True if the policy carries a local choice (name, measurement or times).

    An explicit name is a non-``auto`` category; an explicit measurement is a
    non-``original`` dimension; an explicit time convention is a non-``auto``
    value. Used for series inheritance: a local choice, even only on
    measurements or times, is never overridden.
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
    """Stable fingerprint of the complete policy, measurements and times included.

    Used by keys that must follow the whole policy (configuration identity). For
    the pre-pass, which depends only on names, use `name_policy_fingerprint`: a
    measurement or time convention must not replay naming.
    """
    payload = json.dumps(normalize_policy(policy), sort_keys=True, ensure_ascii=True)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:24]


def name_policy_fingerprint(policy: Mapping[str, Any] | None) -> str:
    """Stable fingerprint of the name categories only (pre-pass).

    Measurements and the time convention do not enter this fingerprint: they
    concern translation only. A measurement or time change therefore replays
    neither naming, nor review, nor council; the translation `context_hash`
    covers them.
    """
    normalized = normalize_policy(policy)
    payload = json.dumps(
        {dimension.value: normalized[dimension.value] for dimension in DIMENSIONS},
        sort_keys=True,
        ensure_ascii=True,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:24]


def entity_dimension(entity_type: EntityType) -> PolicyDimension | None:
    """Policy category of an entity type, or ``None`` (unconstrained)."""
    return _ENTITY_DIMENSION.get(entity_type)


def value_for_entity(
    policy: Mapping[str, Any] | None, entity_type: EntityType
) -> PolicyValue:
    """Policy value applicable to an entity type (``auto`` by default)."""
    dimension = entity_dimension(entity_type)
    if dimension is None:
        return PolicyValue.AUTO
    return PolicyValue(normalize_policy(policy)[dimension.value])


def policy_block(policy: Mapping[str, Any] | None) -> str:
    """Explicit textual block injected into the namer/reviewer context.

    Measurements never enter it: they concern the translator, not naming
    decisions.
    """
    normalized = normalize_policy(policy)
    lines = [
        "Name translation policy for this work (per-work choice, "
        "binding for new decisions):"
    ]
    for dimension in DIMENSIONS:
        value = PolicyValue(normalized[dimension.value])
        lines.append(f"- {_DIMENSION_LABELS[dimension]}: {_VALUE_LABELS[value]}")
    lines.extend(
        [
            "Rules:",
            "1. `auto` constrains nothing: apply the usual editorial judgment.",
            "2. `keep` is an explicit and traced choice: retain it only if the "
            "source form is the right target form (acronym, name already in the target "
            "language, established usage) and justify it.",
            "3. `translate` imposes a translated target form, not a transcription.",
            "4. `translate if meaningful` requires a justification based on the meaning "
            "of the name (nickname, title, pun); without meaning, keep or transliterate.",
            "5. These rules never re-decide an already persisted decision: the "
            "pre-pass only handles entities still undecided.",
        ]
    )
    return "\n".join(lines)


def measurement_policy_block(policy: Mapping[str, Any] | None) -> str:
    """Binding unit conventions block, injected into the translator.

    Each dimension is listed with its chosen convention. ``original`` keeps the
    source unit without conversion; ``metric``/``imperial`` and
    ``celsius``/``fahrenheit`` require an explicit conversion.
    """
    measurements = measurements_for(policy)
    lines = [
        "== UNIT CONVENTIONS (binding for this work) ==",
        "Apply these conventions to every measurement in the source text:",
    ]
    for dimension in MEASUREMENT_DIMENSIONS:
        value = measurements[dimension.value]
        lines.append(
            f"- {_MEASUREMENT_LABELS[dimension]}: {_MEASUREMENT_VALUE_LABELS[value]}"
        )
    lines.extend(
        [
            "Rules:",
            "1. `original` keeps the source unit as-is, without conversion "
            "(for example li, chi, cun, jin, liang, du).",
            "2. `metric`, `imperial`, `celsius` and `fahrenheit` require an explicit "
            "conversion of the value to the chosen convention; leave no "
            "source unit in the translation for these dimensions.",
            "3. A conversion must remain exact and consistent throughout the work.",
        ]
    )
    return "\n".join(lines)


def policy_payload(policy: Mapping[str, Any] | None) -> dict[str, str]:
    """Serializable form of the name policy (three categories present).

    Measurements and times are deliberately excluded: this payload feeds the
    namer prompt, which must never receive conversion conventions nor a time
    format.
    """
    normalized = normalize_policy(policy)
    return {dimension.value: normalized[dimension.value] for dimension in DIMENSIONS}


def time_policy_block(
    policy: Mapping[str, Any] | None, target_language: str | None
) -> str:
    """Binding time convention block, injected into the translator.

    Always non-empty: the rule "a time is always written in digits" is
    universal, even when the convention is ``auto``. The effective format
    (``12h`` or ``24h``) is resolved from the target language profile.
    """
    setting = times_for(policy)
    resolved = resolve_time_format(policy, target_language)
    if resolved == TimeFormat.HOUR_12.value:
        format_line = "12-hour, digits with AM/PM (for example 2:30 PM)"
    else:
        format_line = "24-hour, digits with a colon (for example 14:30)"
    origin = (
        "automatic, inferred from the target language profile"
        if setting == TimeFormat.AUTO.value
        else "explicit choice of the work"
    )
    return "\n".join(
        [
            "== TIME CONVENTIONS (binding for this work) ==",
            f"Effective format: {format_line} ({origin}).",
            "Rules:",
            "1. Always write a time with digits, never spelled out.",
            "2. A time in the source text written in words (for example two thirty, "
            "noon) must be rendered in digits.",
            "3. The style guide and typography may adjust spacing, "
            "but digits are mandatory.",
        ]
    )
