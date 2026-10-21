"""Bundle d'interface : une langue = un fichier JSON.

Le bundle est la source de vérité de l'interface : chaînes, libellés
simple/technique et sujets d'aide contextuelle. Chaque chaîne porte son
contexte d'usage et, pour les libellés d'action, le lien vers l'aide
contextuelle associée — c'est ce lien qui permet au modèle de traduction de
rendre un texte de qualité (il sait dans quel cas la chaîne est employée).

Le fichier d'origine est l'anglais (`locales/en.json`) ; toute autre langue est
produite par le modèle de traduction et écrite à côté.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

#: Langue source des bundles (invariant : l'anglais).
SOURCE_LOCALE = "en"

#: Code de langue accepté : `fr`, `en`, `pt-BR`…
LOCALE_CODE_RE = re.compile(r"^[a-z]{2,3}(-[A-Za-z0-9]{2,8})?$")

ItemKind = Literal["string", "label", "help"]


class BundleError(ValueError):
    """Bundle illisible ou incohérent."""


class BundleString(BaseModel):
    """Chaîne d'interface : texte, contexte d'usage, aide liée."""

    text: str
    context: str = ""
    help: str | None = None


class BundleLabel(BaseModel):
    """Libellé à deux formulations (langage courant / technique)."""

    simple: str
    tech: str
    context: str = ""


class BundleHelp(BaseModel):
    """Sujet d'aide contextuelle."""

    title: str
    plain: str
    steps: list[str] = Field(default_factory=list)
    technical: str = ""
    warning: str = ""
    related: list[str] = Field(default_factory=list)


class Bundle(BaseModel):
    """Bundle complet d'une langue."""

    locale: str
    label: str = ""
    source_locale: str = ""
    generated_at: str = ""
    generator: str = ""
    strings: dict[str, BundleString] = Field(default_factory=dict)
    labels: dict[str, BundleLabel] = Field(default_factory=dict)
    help: dict[str, BundleHelp] = Field(default_factory=dict)


class TranslationItem(BaseModel):
    """Élément à traduire (chaîne, libellé ou sujet d'aide)."""

    kind: ItemKind
    key: str
    text: str = ""
    simple: str = ""
    tech: str = ""
    title: str = ""
    plain: str = ""
    steps: list[str] = Field(default_factory=list)
    technical: str = ""
    warning: str = ""
    related: list[str] = Field(default_factory=list)
    # Contexte d'usage (jamais traduit) et aide liée (jamais traduite ici :
    # elle est traduite comme un sujet à part entier).
    context: str = ""
    help_title: str = ""
    help_plain: str = ""


def validate_locale_code(code: str) -> str:
    """Normalise et valide un code de langue (jamais de chemin arbitraire)."""
    normalized = code.strip().lower().replace("_", "-")
    if not LOCALE_CODE_RE.match(normalized):
        raise BundleError(f"code de langue invalide : {code!r}")
    return normalized


def bundle_path(locales_dir: str | Path, code: str) -> Path:
    """Chemin du fichier d'une langue (le code est validé : pas de traversée)."""
    return Path(locales_dir) / f"{validate_locale_code(code)}.json"


def load_bundle(path: str | Path) -> Bundle:
    """Lit un bundle depuis le disque (JSON strict)."""
    file = Path(path)
    if not file.is_file():
        raise BundleError(f"bundle introuvable : {file}")
    try:
        payload: Any = json.loads(file.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise BundleError(f"bundle illisible : {file} ({exc})") from exc
    if not isinstance(payload, dict):
        raise BundleError(f"bundle invalide (objet attendu) : {file}")
    return Bundle.model_validate(payload)


def save_bundle(path: str | Path, bundle: Bundle) -> None:
    """Écrit un bundle (UTF-8, JSON indenté, clé de fin de ligne)."""
    file = Path(path)
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(
        json.dumps(bundle.model_dump(mode="json"), ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def bundle_items(bundle: Bundle) -> list[TranslationItem]:
    """Aplatit un bundle en éléments traduisibles (ordre stable)."""
    items: list[TranslationItem] = []
    for key, string_entry in bundle.strings.items():
        help_title = ""
        help_plain = ""
        if string_entry.help:
            topic = bundle.help.get(string_entry.help)
            if topic is not None:
                help_title = topic.title
                help_plain = topic.plain
        items.append(
            TranslationItem(
                kind="string",
                key=key,
                text=string_entry.text,
                context=string_entry.context,
                help_title=help_title,
                help_plain=help_plain,
            )
        )
    for key, label_entry in bundle.labels.items():
        items.append(
            TranslationItem(
                kind="label",
                key=key,
                simple=label_entry.simple,
                tech=label_entry.tech,
                context=label_entry.context,
            )
        )
    for key, help_entry in bundle.help.items():
        items.append(
            TranslationItem(
                kind="help",
                key=key,
                title=help_entry.title,
                plain=help_entry.plain,
                steps=list(help_entry.steps),
                technical=help_entry.technical,
                warning=help_entry.warning,
                related=list(help_entry.related),
            )
        )
    return items


def apply_items(bundle: Bundle, items: list[TranslationItem]) -> Bundle:
    """Applique des éléments traduits à une copie du bundle."""
    result = bundle.model_copy(deep=True)
    for item in items:
        if item.kind == "string":
            string_entry = result.strings.get(item.key)
            if string_entry is not None:
                string_entry.text = item.text
        elif item.kind == "label":
            label_entry = result.labels.get(item.key)
            if label_entry is not None:
                label_entry.simple = item.simple
                label_entry.tech = item.tech
        else:
            help_entry = result.help.get(item.key)
            if help_entry is not None:
                help_entry.title = item.title
                help_entry.plain = item.plain
                help_entry.steps = list(item.steps)
                help_entry.technical = item.technical
                help_entry.warning = item.warning
    return result


def chunk_items(
    items: list[TranslationItem], *, max_chars: int = 12000, max_items: int = 40
) -> list[list[TranslationItem]]:
    """Découpe les éléments en lots (taille de l'invocation LLM bornée)."""
    chunks: list[list[TranslationItem]] = []
    current: list[TranslationItem] = []
    size = 0
    for item in items:
        weight = len(item.text) + len(item.plain) + len(item.technical) + len(item.warning)
        weight += sum(len(step) for step in item.steps)
        if current and (size + weight > max_chars or len(current) >= max_items):
            chunks.append(current)
            current = []
            size = 0
        current.append(item)
        size += weight
    if current:
        chunks.append(current)
    return chunks
