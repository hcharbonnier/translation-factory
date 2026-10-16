"""Normalisation du texte source : Unicode NFC, OpenCC (traditionnel→simplifié),
ponctuation pleine largeur → demi-large.

La normalisation est déterministe et idempotente : normalizer(normalizer(x)) == normalizer(x).
"""

from __future__ import annotations

import unicodedata

from opencc import OpenCC

_t2s = OpenCC("t2s")

# Ponctuation CJK pleine largeur → équivalents demi-large (QA et typographie en aval).
_PUNCT_TABLE: dict[int, str] = {
    ord(k): v
    for k, v in {
        "，": ",",
        "。": ".",
        "？": "?",
        "！": "!",
        "：": ":",
        "；": ";",
        "（": "(",
        "）": ")",
        "「": '"',
        "」": '"',
        "『": '"',
        "』": '"',
        "“": '"',
        "”": '"',
        "‘": "'",
        "’": "'",
        "～": "~",
        "…": "...",
        "—": "-",
        "·": ".",
    }.items()
}


def detect_language(text: str) -> str:
    """Heuristique simplifié/traditionnel sur un échantillon (fréquence de caractères
    typiquement traditionnels)."""
    sample = text[:20_000]
    traditional_markers = "為國學時書長門問話語說發點對開關後會機發變讓問讀寫聽話讓進遠"
    simplified_markers = "为国学时书长门问话语说发点对开关后会机发变让问读写听话让进远"
    t_score = sum(sample.count(c) for c in set(traditional_markers))
    s_score = sum(sample.count(c) for c in set(simplified_markers))
    return "zh-t" if t_score > s_score else "zh-s"


def normalize(text: str, language: str = "zh-s") -> str:
    text = unicodedata.normalize("NFC", text)
    if language == "zh-t":
        text = _t2s.convert(text)
    text = _convert_fullwidth(text)
    text = text.translate(_PUNCT_TABLE)
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    lines = [line.strip() for line in text.split("\n")]
    # Suppression des espaces multiples intra-ligne (le texte chinois n'en a pas besoin).
    lines = [" ".join(line.split()) for line in lines]
    return "\n".join(lines)


def _convert_fullwidth(text: str) -> str:
    """Caractères pleine largeur (lettres/chiffres U+FF01–U+FF5E) → demi-large."""
    out: list[str] = []
    for ch in text:
        code = ord(ch)
        if 0xFF01 <= code <= 0xFF5E:
            out.append(chr(code - 0xFEE0))
        elif ch == "\u3000":
            out.append(" ")
        else:
            out.append(ch)
    return "".join(out)
