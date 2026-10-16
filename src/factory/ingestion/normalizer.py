"""Normalisation du texte source, pilotée par le profil de langue.

Universel : Unicode NFC, unification des fins de ligne, suppression des espaces en
début/fin de ligne.
Spécifique CJK (profil ``is_cjk``) : conversion pleine largeur → demi-large et
ponctuation CJK → équivalents demi-large.
Spécifique ``zh-t`` : OpenCC traditionnel→simplifié (import paresseux, de sorte qu'un
environnement sans ``opencc`` puisse traiter d'autres paires de langues).
Langues espacées (``space_aware``) : les espaces intra-ligne sont préservés ; sinon
(zh) les espaces multiples intra-ligne sont réduits à un (le texte chinois n'en a pas).

Idempotent : ``normalize(normalize(x)) == normalize(x)``.
"""

from __future__ import annotations

import unicodedata
from typing import Any

from factory.languages import convert_fullwidth, detect_source_language, get_profile, translate_cjk_punct

_t2s: Any = None


def _get_t2s() -> Any:
    """Instancie (et met en cache) le convertisseur OpenCC traditionnel→simplifié."""
    global _t2s
    if _t2s is None:
        from opencc import OpenCC

        _t2s = OpenCC("t2s")
    return _t2s


def detect_language(text: str) -> str:
    """Détection de la langue source (par script) — délégué à ``languages``."""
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
