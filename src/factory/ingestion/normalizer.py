"""Normalization of the source text, driven by the language profile.

Universal: Unicode NFC, line-ending unification, removal of leading/trailing
whitespace per line.
CJK-specific (``is_cjk`` profile): full-width -> half-width conversion and
CJK punctuation -> half-width equivalents.
``zh-t``-specific: OpenCC traditional->simplified (lazy import, so that an
environment without ``opencc`` can process other language pairs).
Spaced languages (``space_aware``): intra-line spaces are preserved; otherwise
(zh) multiple intra-line spaces are reduced to one (Chinese text has none).

Idempotent: ``normalize(normalize(x)) == normalize(x)``.
"""

from __future__ import annotations

import unicodedata
from typing import Any

from factory.languages import convert_fullwidth, detect_source_language, get_profile, translate_cjk_punct

_t2s: Any = None


def _get_t2s() -> Any:
    """Instantiate (and cache) the OpenCC traditional->simplified converter."""
    global _t2s
    if _t2s is None:
        from opencc import OpenCC

        _t2s = OpenCC("t2s")
    return _t2s


def detect_language(text: str) -> str:
    """Source language detection (by script) - delegated to ``languages``."""
    return detect_source_language(text)


def normalize(text: str, language: str = "zh-s") -> str:
    profile = get_profile(language)
    text = unicodedata.normalize("NFC", text)
    if profile.code == "zh-t":
        text = _get_t2s().convert(text)
    if profile.is_cjk:
        text = convert_fullwidth(text)
        text = translate_cjk_punct(text)
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    lines = [line.strip() for line in text.split("\n")]
    if not profile.space_aware:
        lines = [" ".join(line.split()) for line in lines]
    return "\n".join(lines)
