"""Couverture des bundles d'interface : cles manquantes, peremption, incrementale.

Tests unitaires du module `factory.locales.coverage` : comparaison des cles,
signal `source_changed` fonde sur l'empreinte d'etat, et fusion incrementale qui
ne touche pas aux traductions existantes.
"""

from __future__ import annotations

from factory.locales.bundle import Bundle, BundleHelp, BundleLabel, BundleString
from factory.locales.coverage import (
    compute_coverage,
    incremental_source,
    merge_missing,
    missing_count,
    missing_keys,
    total_keys,
)
from factory.locales.translate import bundle_digest


def source_bundle() -> Bundle:
    return Bundle(
        locale="en",
        label="English",
        generator="source",
        strings={
            "app.title": BundleString(text="translation-factory"),
            "app.logout": BundleString(text="Sign out", help="app"),
        },
        labels={"nav.dashboard": BundleLabel(simple="My books", tech="Dashboard")},
        help={"app": BundleHelp(title="What this app does", plain="Translates books.")},
    )


def complete_target() -> Bundle:
    return Bundle(
        locale="fr",
        label="Français",
        source_locale="en",
        generator="llm:stub",
        strings={
            "app.title": BundleString(text="fr:translation-factory"),
            "app.logout": BundleString(text="fr:Sign out", help="app"),
        },
        labels={"nav.dashboard": BundleLabel(simple="fr:My books", tech="fr:Dashboard")},
        help={"app": BundleHelp(title="fr:What this app does", plain="fr:Translates books.")},
    )


def test_complete_target_is_up_to_date() -> None:
    source = source_bundle()
    coverage = compute_coverage(
        source,
        complete_target(),
        code="fr",
        label="Français",
        origin="llm",
        state={"source_digest": bundle_digest(source)},
    )
    assert total_keys(source) == 4
    assert coverage.translated == 4
    assert coverage.missing == 0
    assert coverage.missing_keys == []
    assert coverage.source_changed is False
    assert coverage.up_to_date is True


def test_missing_keys_are_reported_and_sampled() -> None:
    target = complete_target()
    del target.strings["app.logout"]
    del target.labels["nav.dashboard"]

    missing = missing_keys(source_bundle(), target)
    assert missing["strings"] == {"app.logout"}
    assert missing["labels"] == {"nav.dashboard"}
    assert missing["help"] == set()
    assert missing_count(missing) == 2

    coverage = compute_coverage(
        source_bundle(),
        target,
        code="fr",
        label="Français",
        origin="llm",
    )
    assert coverage.missing == 2
    assert coverage.translated == 2
    assert coverage.up_to_date is False
    assert "labels:nav.dashboard" in coverage.missing_keys
    assert "strings:app.logout" in coverage.missing_keys


def test_empty_target_is_fully_missing() -> None:
    coverage = compute_coverage(
        source_bundle(),
        Bundle(locale="fr", label="Français"),
        code="fr",
        label="Français",
        origin="llm",
    )
    assert coverage.translated == 0
    assert coverage.missing == 4
    assert coverage.up_to_date is False


def test_source_changed_requires_a_stored_digest() -> None:
    source = source_bundle()
    target = complete_target()

    changed = compute_coverage(
        source, target, code="fr", label="Français", origin="llm", state={"source_digest": "old"}
    )
    assert changed.source_changed is True
    assert changed.up_to_date is False

    # Sans empreinte enregistree, la baseline est inconnue : pas de faux signal.
    unknown = compute_coverage(source, target, code="fr", label="Français", origin="llm", state={})
    assert unknown.source_changed is False
    assert unknown.up_to_date is True


def test_incremental_source_contains_only_missing_keys_plus_help_context() -> None:
    target = complete_target()
    del target.strings["app.logout"]

    subset, missing = incremental_source(source_bundle(), target)

    assert missing["strings"] == {"app.logout"}
    assert set(subset.strings) == {"app.logout"}
    assert set(subset.labels) == set()
    # Le sujet d'aide est inclus comme contexte meme s'il existe deja dans la cible.
    assert set(subset.help) == {"app"}


def test_merge_missing_preserves_existing_translations() -> None:
    target = complete_target()
    del target.strings["app.logout"]

    subset, missing = incremental_source(source_bundle(), target)
    translated = subset.model_copy(deep=True)
    translated.strings["app.logout"].text = "fr:new sign out"
    translated.help["app"].title = "fr:new help title"

    merged = merge_missing(target, translated, missing, source=source_bundle())

    assert merged.strings["app.logout"].text == "fr:new sign out"
    # Les cles deja presentes ne sont pas ecrasees, meme si le contexte a ete traduit.
    assert merged.strings["app.title"].text == "fr:translation-factory"
    assert merged.help["app"].title == "fr:What this app does"
    assert merged.locale == "fr"
    assert merged.source_locale == "en"
