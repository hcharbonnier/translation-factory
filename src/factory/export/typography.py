"""Typographie française déterministe (invariant 7 : hors LLM).

Transforme la sortie brute du traducteur (guillemets droits neutres ``"..."``,
apostrophes droites) en typographie française éditoriale. Chaque fonction est pure
et testable unitairement, sans LLM. :func:`apply_typography` est idempotent.

Règles :
- guillemets ``« »`` (espace insécable intérieure, U+00A0) ; niveau imbriqué ``“ „"`` (U+202F) ;
- conversion des guillemets droits, curly et chinois (``" " " " « » 「 」``) ;
- espace insécable (U+00A0) avant ``:``, espace insécable fine (U+202F) avant ``; ! ?`` ;
- apostrophes typographiques U+2019 ;
- tirets : ``--``/``---`` → ``—`` ; espaces autour d'un tiret isolé entre lettres ;
- suspensions : ``...`` → ``…`` (U+2026) ;
- nombres : séparateur de milliers français (``1,234,567`` → ``1 234 567``) ;
- ordinaux anglais résiduels (``1st`` → ``1er``, ``Nth`` → ``Ne``) ;
- casse des titres (:func:`title_case`).

Le balisage inline de l'IR (``<i>``, ``<b>``, ``</b>``, ``<br/>``) est préservé : aucune
de ces fonctions n'agit sur les jetons ASCII de balisage.
"""

from __future__ import annotations

import re

# Espaces et caractères typographiques.
NBSP = "\u00a0"  # espace insécable
NNBSP = "\u202f"  # espace insécable fine (narrow no-break)
APOSTROPHE = "\u2019"  # '
EM_DASH = "\u2014"  # —
ELLIPSIS = "\u2026"  # …

# Guillemets français déjà en place (laisrés tels quels → idempotence).
_FRENCH_QUOTES = "\u00ab\u00bb\u201c\u201d"  # « » " "
# Guillemets explicites à convertir (ouverture / fermeture) autres que le guillemet droit.
_EXPLICIT_OPEN = "\u201c\u300c\u201e"  # " 「 „
_EXPLICIT_CLOSE = "\u201d\u300d"  # " 」

_LETTER = "A-Za-zÀ-ÖØ-öø-ÿ"
_APOS_RE = re.compile(rf"(?<=[{_LETTER}])'(?=[{_LETTER}])")
_NBSP_BEFORE = re.compile(r" (?=:(?!/))")  # espace avant ':' (sauf '://')
_THIN_BEFORE = re.compile(r" (?=[;!?»])")  # espace avant '; ! ? »'
_THOUSANDS_RE = re.compile(r"(?<!\d)(\d{1,3})(?:,\d{3}){2,}(?!\d)")
_ORDINAL_RE = re.compile(r"\b(\d+)(st|nd|rd|th)\b", re.IGNORECASE)
_DASH_SPAN_RE = re.compile(rf"(?<=[{_LETTER}])[–—](?=[{_LETTER}])")

_TITLE_FUNCTION_WORDS = {
    "a", "à", "au", "aux", "c", "ce", "cet", "cette", "ces", "de", "des", "du", "en",
    "dans", "sur", "sous", "par", "pour", "avec", "sans", "vers", "chez", "entre",
    "et", "ou", "ni", "le", "la", "les", "l", "d", "n", "s", "j", "y",
    "qu", "se", "son", "sa", "ses",
}


def fix_apostrophes(text: str) -> str:
    """Apostrophes droites entre deux lettres → apostrophe typographique U+2019."""
    return _APOS_RE.sub(APOSTROPHE, text)


def _is_opening_straight(text: str, i: int) -> bool:
    """Un guillemet droit est ouvrant s'il suit le début, une espace ou une ouverture."""
    if i == 0:
        return True
    prev = text[i - 1]
    if prev.isspace():
        return True
    return prev in "([{"


def convert_quotes(text: str) -> str:
    """Guillemets droits/curly/chinois → guillemets français imbriqués.

    Niveau 0 : ``« »`` (espace insécable U+00A0) ; niveau imbriqué : ``“ „"``
    (espace fine insécable U+202F). Les guillemets français déjà présents sont
    laissés tels quels (idempotence). Le balisage inline est inchangé.
    """
    out: list[str] = []
    depth = 0
    n = len(text)
    for i, ch in enumerate(text):
        if ch in _FRENCH_QUOTES:
            out.append(ch)
            continue
        if ch == '"':
            opening = _is_opening_straight(text, i)
        elif ch in _EXPLICIT_OPEN:
            opening = True
        elif ch in _EXPLICIT_CLOSE:
            opening = False
        else:
            out.append(ch)
            continue

        if opening:
            if depth == 0:
                out.append("\u00ab")
                if i + 1 < n and not text[i + 1].isspace():
                    out.append(NBSP)
                depth = 1
            else:
                out.append("\u201c")
                if i + 1 < n and not text[i + 1].isspace():
                    out.append(NNBSP)
                depth = min(depth + 1, 2)
        else:
            if depth >= 2:
                if out and not out[-1].isspace():
                    out.append(NNBSP)
                out.append("\u201d")
                depth = max(depth - 1, 1)
            else:
                if out and not out[-1].isspace():
                    out.append(NBSP)
                out.append("\u00bb")
                depth = 0
    return "".join(out)


def fix_spacing(text: str) -> str:
    """Espace insécable avant ``:``, fine insécable avant ``; ! ?``.

    N'agit que sur une espace existante (aucune insertion) : URLs (``://``),
    horodatages et nombres sont préservés.
    """
    text = _NBSP_BEFORE.sub(NBSP, text)
    text = _THIN_BEFORE.sub(NNBSP, text)
    return text


def normalize_dashes(text: str) -> str:
    """Tirets : ``--``/``---`` → ``—`` ; espace autour d'un tiret isolé entre lettres."""
    text = text.replace("---", EM_DASH).replace("--", EM_DASH)
    text = _DASH_SPAN_RE.sub(f" {EM_DASH} ", text)
    return text


def format_ellipsis(text: str) -> str:
    """Suspensions : ``...`` → ``…`` (U+2026)."""
    return text.replace("...", ELLIPSIS)


def format_numbers(text: str) -> str:
    """Séparateur de milliers français : ``1,234,567`` → ``1 234 567`` (U+202F)."""

    def _repl(m: re.Match[str]) -> str:
        return NNBSP.join(m.group(0).split(","))

    return _THOUSANDS_RE.sub(_repl, text)


def format_ordinals(text: str) -> str:
    """Ordinaux anglais résiduels → français : ``1st`` → ``1er``, ``Nth`` → ``Ne``."""

    def _repl(m: re.Match[str]) -> str:
        return f"{m.group(1)}er" if m.group(2).lower() == "st" else f"{m.group(1)}e"

    return _ORDINAL_RE.sub(_repl, text)


def title_case(title: str) -> str:
    """Casse des titres : majuscule sur chaque mot sauf les mots fonctionnels français."""
    title = title.strip()
    if not title:
        return title
    return " ".join(_title_word(word, idx == 0) for idx, word in enumerate(title.split()))


def _title_word(word: str, first: bool) -> str:
    core = _core_after_apostrophe(word).casefold()
    is_function = (not first) and (
        core in _TITLE_FUNCTION_WORDS or core[:2] in {"l'", "d'", "n'", "s'", "c'", "j'", "y'"}
    )
    return _first_letter_lower(word) if is_function else _first_letter_upper(word)


def _core_after_apostrophe(word: str) -> str:
    """Corps après un article contracté : ``l'épée`` → ``épée`` (sinon le mot entier)."""
    if len(word) >= 2 and word[1] in "'’":
        return word[2:]
    return word


def _first_letter_upper(s: str) -> str:
    for i, ch in enumerate(s):
        if ch.isalpha():
            return s[:i] + ch.upper() + s[i + 1 :]
    return s


def _first_letter_lower(s: str) -> str:
    for i, ch in enumerate(s):
        if ch.isalpha():
            return s[:i] + ch.lower() + s[i + 1 :]
    return s


def _apply_typography_fr(text: str, *, is_title: bool = False) -> str:
    """Pipeline de typographie française (invariant 7 : déterministe, idempotent).

    Ordre : apostrophes → guillemets → espaces → tirets → nombres → ordinaux
    (→ casse des titres si ``is_title``).
    """
    text = fix_apostrophes(text)
    text = convert_quotes(text)
    text = fix_spacing(text)
    text = normalize_dashes(text)
    text = format_ellipsis(text)
    text = format_numbers(text)
    text = format_ordinals(text)
    if is_title:
        text = title_case(text)
    return text


def apply_typography(text: str, language: str = "fr", *, is_title: bool = False) -> str:
    """Dispatch par profil de langue cible (invariant 7 : déterministe, idempotent).

    - ``fr`` → pipeline français complet (:func:`_apply_typography_fr`, inchangé).
    - tout autre code (``none`` / ``en`` / ``other`` / …) → identité (texte inchangé) ;
      un profil éditorial dédié pourra s'y brancher plus tard, profil par profil.

    L'identité est trivialement idempotente et le pipeline ``fr`` l'est aussi,
    donc la fonction est idempotente pour tout profil.
    """
    if language == "fr":
        return _apply_typography_fr(text, is_title=is_title)
    return text
