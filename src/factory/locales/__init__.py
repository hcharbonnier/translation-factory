"""Internationalisation de l'interface : bundle JSON par langue + traduction LLM."""

from factory.locales.bundle import (
    SOURCE_LOCALE,
    Bundle,
    BundleError,
    BundleHelp,
    BundleLabel,
    BundleString,
    TranslationItem,
    apply_items,
    bundle_items,
    bundle_path,
    chunk_items,
    load_bundle,
    save_bundle,
    validate_locale_code,
)

__all__ = [
    "SOURCE_LOCALE",
    "Bundle",
    "BundleError",
    "BundleHelp",
    "BundleLabel",
    "BundleString",
    "TranslationItem",
    "apply_items",
    "bundle_items",
    "bundle_path",
    "chunk_items",
    "load_bundle",
    "save_bundle",
    "validate_locale_code",
]
