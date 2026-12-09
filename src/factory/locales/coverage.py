"""Coverage of UI bundles: present, missing, stale keys.

When the interface evolves, the model-translated bundles may become
incomplete (keys added in the English source) or stale (the source has
changed since the last translation). This module compares the keys of the source
bundle with those of a target bundle and exposes:

- the number of source keys, translated keys and missing keys;
- a bounded sample of the missing keys (never raw text);
- a `source_changed` signal based on the content fingerprint of the source bundle
  kept in the state file (`source_digest`).

The state file did not store a fingerprint before this feature: an existing
language without `source_digest` is therefore considered not stale
(unknown baseline), and the first translation launched after this evolution
establishes the reference for the following comparisons.

Incremental translation only translates the missing keys when the source
has not changed (resume of an interrupted translation). If the source has changed,
the values of the existing keys may have changed without knowing
which ones: the whole bundle is then re-translated (cost assumed, announced to
the user), for lack of a per-key fingerprint.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from factory.locales.bundle import Bundle
from factory.locales.translate import bundle_digest

#: Translatable sections of a bundle, in display order.
SECTIONS: tuple[str, ...] = ("strings", "labels", "help")

#: Maximum number of missing keys returned as a sample.
SAMPLE_LIMIT = 5


@dataclass(frozen=True)
class Coverage:
    """Coverage of a target language relative to the source bundle."""

    code: str
    label: str
    origin: str
    total: int
    translated: int
    missing: int
    missing_keys: list[str] = field(default_factory=list)
    source_changed: bool = False

    @property
    def up_to_date(self) -> bool:
        """The language is complete and the source has not changed since the baseline."""
        return self.missing == 0 and not self.source_changed


def _keys(bundle: Bundle, section: str) -> set[str]:
    if section == "strings":
        return set(bundle.strings)
    if section == "labels":
        return set(bundle.labels)
    return set(bundle.help)


def total_keys(bundle: Bundle) -> int:
    """Total number of translatable keys of a bundle."""
    return sum(len(_keys(bundle, section)) for section in SECTIONS)


def missing_keys(source: Bundle, target: Bundle | None) -> dict[str, set[str]]:
    """Keys present in the source but absent from the target, per section."""
    result: dict[str, set[str]] = {}
    for section in SECTIONS:
        source_keys = _keys(source, section)
        target_keys = _keys(target, section) if target is not None else set()
        result[section] = source_keys - target_keys
    return result


def missing_count(missing: dict[str, set[str]]) -> int:
    """Total number of missing keys."""
    return sum(len(keys) for keys in missing.values())


def missing_sample(missing: dict[str, set[str]], limit: int = SAMPLE_LIMIT) -> list[str]:
    """Bounded sample of missing keys (`section:key`, never text)."""
    sample: list[str] = []
    for section in SECTIONS:
        for key in sorted(missing[section]):
            if len(sample) >= limit:
                return sample
            sample.append(f"{section}:{key}")
    return sample


def compute_coverage(
    source: Bundle,
    target: Bundle | None,
    *,
    code: str,
    label: str,
    origin: str,
    state: dict[str, Any] | None = None,
) -> Coverage:
    """Coverage of a language; `target=None` = language not yet translated."""
    total = total_keys(source)
    missing = missing_keys(source, target)
    count = missing_count(missing)
    stored_digest = (state or {}).get("source_digest")
    source_changed = (
        isinstance(stored_digest, str)
        and bool(stored_digest)
        and stored_digest != bundle_digest(source)
    )
    return Coverage(
        code=code,
        label=label or code,
        origin=origin,
        total=total,
        translated=total - count,
        missing=count,
        missing_keys=missing_sample(missing),
        source_changed=source_changed,
    )


def incremental_source(source: Bundle, target: Bundle) -> tuple[Bundle, dict[str, set[str]]]:
    """Source sub-bundle limited to the missing keys (incremental translation).

    The help topics referenced by a missing string are included so that
    the model has their context, even if they already exist in the target.
    Only the missing keys will be merged after translation: the context help
    topics are therefore not overwritten.

    The sub-bundle is deterministic for a given target: the idempotency keys
    of `translate_bundle` (target language + sub-bundle fingerprint
    + prompt version + batch index) therefore remain stable from one resume to
    the next. They differ from a full translation, which uses the fingerprint
    of the whole source bundle: an incremental batch does not replay the cache of a full
    batch and vice versa.
    """
    missing = missing_keys(source, target)
    help_keys = set(missing["help"])
    for key in missing["strings"]:
        topic = source.strings[key].help
        if topic:
            help_keys.add(topic)
    subset = Bundle(
        locale=source.locale,
        label=source.label,
        source_locale=source.source_locale,
        strings={
            key: source.strings[key]
            for key in source.strings
            if key in missing["strings"]
        },
        labels={
            key: source.labels[key]
            for key in source.labels
            if key in missing["labels"]
        },
        help={
            key: source.help[key] for key in source.help if key in help_keys
        },
    )
    return subset, missing


def merge_missing(
    target: Bundle,
    translated: Bundle,
    missing: dict[str, set[str]],
    *,
    source: Bundle,
) -> Bundle:
    """Merge into the target only the keys that were missing."""
    merged = target.model_copy(deep=True)
    # Source order preserved: the written bundle remains deterministic.
    for key in source.strings:
        if key not in missing["strings"]:
            continue
        string_entry = translated.strings.get(key)
        if string_entry is not None:
            merged.strings[key] = string_entry
    for key in source.labels:
        if key not in missing["labels"]:
            continue
        label_entry = translated.labels.get(key)
        if label_entry is not None:
            merged.labels[key] = label_entry
    for key in source.help:
        if key not in missing["help"]:
            continue
        help_entry = translated.help.get(key)
        if help_entry is not None:
            merged.help[key] = help_entry
    merged.locale = target.locale
    merged.label = target.label or translated.label
    merged.source_locale = source.locale
    merged.generator = translated.generator
    merged.generated_at = ""
    return merged
