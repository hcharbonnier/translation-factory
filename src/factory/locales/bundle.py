"""UI bundle: one language = one JSON file.

The bundle is the source of truth of the interface: strings, simple/technical
labels and contextual help topics. Each string carries its usage
context and, for action labels, the link to the associated contextual
help - it is this link that allows the translation model to
render quality text (it knows in which case the string is used).

The source file is English (`locales/en.json`); any other language is
produced by the translation model and written next to it.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

#: Source language of the bundles (invariant: English).
SOURCE_LOCALE = "en"

#: Accepted language code: `fr`, `en`, `pt-BR`...
LOCALE_CODE_RE = re.compile(r"^[a-z]{2,3}(-[A-Za-z0-9]{2,8})?$")

ItemKind = Literal["string", "label", "help"]


class BundleError(ValueError):
    """Unreadable or inconsistent bundle."""


class BundleString(BaseModel):
    """UI string: text, usage context, linked help."""

    text: str
    context: str = ""
    help: str | None = None


class BundleLabel(BaseModel):
    """Label with two formulations (plain / technical language)."""

    simple: str
    tech: str
    context: str = ""


class BundleHelp(BaseModel):
    """Contextual help topic."""

    title: str
    plain: str
    steps: list[str] = Field(default_factory=list)
    technical: str = ""
    warning: str = ""
    related: list[str] = Field(default_factory=list)


class Bundle(BaseModel):
    """Complete bundle of a language."""

    locale: str
    label: str = ""
    source_locale: str = ""
    generated_at: str = ""
    generator: str = ""
    strings: dict[str, BundleString] = Field(default_factory=dict)
    labels: dict[str, BundleLabel] = Field(default_factory=dict)
    help: dict[str, BundleHelp] = Field(default_factory=dict)


class TranslationItem(BaseModel):
    """Item to translate (string, label or help topic)."""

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
    # Usage context (never translated) and linked help (never translated here:
    # it is translated as a topic in its own right).
    context: str = ""
    help_title: str = ""
    help_plain: str = ""


def validate_locale_code(code: str) -> str:
    """Normalize and validate a language code (never an arbitrary path)."""
    normalized = code.strip().lower().replace("_", "-")
    if not LOCALE_CODE_RE.match(normalized):
        raise BundleError(f"code de langue invalide : {code!r}")
    return normalized


def bundle_path(locales_dir: str | Path, code: str) -> Path:
    """Path of a language file (the code is validated: no traversal)."""
    return Path(locales_dir) / f"{validate_locale_code(code)}.json"


def load_bundle(path: str | Path) -> Bundle:
    """Read a bundle from disk (strict JSON)."""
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
    """Write a bundle (UTF-8, indented JSON, trailing newline)."""
    file = Path(path)
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(
        json.dumps(bundle.model_dump(mode="json"), ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def bundle_items(bundle: Bundle) -> list[TranslationItem]:
    """Flatten a bundle into translatable items (stable order)."""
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
    """Apply translated items to a copy of the bundle."""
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
    """Split the items into batches (bounded LLM invocation size)."""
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
