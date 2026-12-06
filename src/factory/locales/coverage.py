"""Couverture des bundles d'interface : cles presentes, manquantes, perimees.

Quand l'interface evolue, les bundles traduits par le modele peuvent devenir
incomplets (cles ajoutees dans la source anglaise) ou perimes (la source a
change depuis la derniere traduction). Ce module compare les cles du bundle
source avec celles d'un bundle cible et expose :

- le nombre de cles source, de cles traduites et de cles manquantes ;
- un echantillon borne des cles manquantes (jamais de texte brut) ;
- un signal `source_changed` fonde sur l'empreinte de contenu du bundle source
  conservee dans le fichier d'etat (`source_digest`).

Le fichier d'etat ne stockait pas d'empreinte avant cette fonctionnalite : une
langue existante sans `source_digest` est donc consideree comme non perimee
(baseline inconnue), et la premiere traduction lancee apres cette evolution
etablit la reference pour les comparaisons suivantes.

La traduction incrementale ne traduit que les cles manquantes quand la source
n'a pas change (reprise d'une traduction interrompue). Si la source a change,
les valeurs des cles existantes peuvent avoir change sans que l'on sache
lesquelles : le bundle complet est alors re-traduit (cout assume, annonce a
l'utilisateur), faute d'empreinte par cle.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from factory.locales.bundle import Bundle
from factory.locales.translate import bundle_digest

#: Sections traduisibles d'un bundle, dans l'ordre d'affichage.
SECTIONS: tuple[str, ...] = ("strings", "labels", "help")

#: Nombre maximal de cles manquantes renvoyees en exemple.
SAMPLE_LIMIT = 5


@dataclass(frozen=True)
class Coverage:
    """Couverture d'une langue cible par rapport au bundle source."""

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
        """La langue est complete et la source n'a pas change depuis la baseline."""
        return self.missing == 0 and not self.source_changed


def _keys(bundle: Bundle, section: str) -> set[str]:
    if section == "strings":
        return set(bundle.strings)
    if section == "labels":
        return set(bundle.labels)
    return set(bundle.help)


def total_keys(bundle: Bundle) -> int:
    """Nombre total de cles traduisibles d'un bundle."""
    return sum(len(_keys(bundle, section)) for section in SECTIONS)


def missing_keys(source: Bundle, target: Bundle | None) -> dict[str, set[str]]:
    """Cles presentes dans la source mais absentes de la cible, par section."""
    result: dict[str, set[str]] = {}
    for section in SECTIONS:
        source_keys = _keys(source, section)
        target_keys = _keys(target, section) if target is not None else set()
        result[section] = source_keys - target_keys
    return result


def missing_count(missing: dict[str, set[str]]) -> int:
    """Nombre total de cles manquantes."""
    return sum(len(keys) for keys in missing.values())


def missing_sample(missing: dict[str, set[str]], limit: int = SAMPLE_LIMIT) -> list[str]:
    """Echantillon borne de cles manquantes (`section:cle`, jamais de texte)."""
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
    """Couverture d'une langue ; `target=None` = langue non encore traduite."""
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
    """Sous-bundle source limite aux cles manquantes (traduction incrementale).

    Les sujets d'aide referencés par une chaine manquante sont inclus pour que
    le modele dispose de leur contexte, meme s'ils existent deja dans la cible.
    Seules les cles manquantes seront fusionnees apres traduction : les sujets
    d'aide de contexte ne sont donc pas ecrases.

    Le sous-bundle est deterministe pour une cible donnee : les cles
    d'idempotence de `translate_bundle` (langue cible + empreinte du sous-bundle
    + version de prompt + index de lot) restent donc stables d'une reprise a
    l'autre. Elles different d'une traduction complete, qui utilise l'empreinte
    du bundle source entier : un lot incremental ne rejoue pas le cache d'un lot
    complet et inversement.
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
    """Fusionne dans la cible uniquement les cles qui etaient manquantes."""
    merged = target.model_copy(deep=True)
    # Ordre de la source conserve : le bundle ecrit reste deterministe.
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
