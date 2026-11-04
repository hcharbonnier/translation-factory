"""Nettoyage : pubs, filigranes, liens, demandes de votes, paratexte.

Piloté par le profil de langue : les patterns de pubs / filigranes / notes
d'auteur / crédits sont ceux du profil (profils ``zh-s``/``zh-t`` conservés tels
quels ; crédits sur ``en``/``fr`` ; profils vides pour les autres langues). Les
URLs sont retirées quel que soit le profil (règle universelle). Les notes
d'auteur (作者说 / 作者的话 / 后记 / 本章说…) et le paratexte de
traducteur/éditeur (E-5b : `Translator:` / `Traduit par`…) sont extraits dans
``RemovedLine`` (texte + cause) — **rien n'est supprimé sans trace**.

Le repli structurel (E-5b) est agnostique du script : une même ligne courte
répétée en tête de ``≥ min_ratio`` des chapitres est du paratexte
(cause ``repeated-header``). Détection sur les textes **après** les règles de
profil (``clean``), retrait par ``strip_repeated_headers``, seul le retrait
porte la trace.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Collection, Iterable
from dataclasses import dataclass

from factory.languages import get_profile

_URL_RE = re.compile(r"https?://\S+|www\.\S+")

#: Jetons de balisage inline neutralisés dans les vues de comparaison — mêmes
#: jetons que ``segmenter._INLINE_TAG_RE`` (``<i>``, ``<b>``, ``<br/>``).
_INLINE_TAG_RE = re.compile(r"</?(?:i|b)>|<br/>")

#: Causes de retrait du paratexte (table ``chapter_author_notes``, E-5b).
CAUSE_RULE = "rule"
CAUSE_REPEATED = "repeated-header"

#: Seuil de répétition structurelle (E-5b, plan §6.3) : une même ligne de tête
#: présente dans ≥ 80 % des chapitres est du paratexte. Valeur de départ
#: pré-enregistrée (27/10/2026), exposée dans ``Settings.paratext_repeat_ratio``
#: et confirmée par la sonde V-14.
PARATEXT_REPEAT_RATIO_DEFAULT = 0.80

#: « Ligne courte » (E-5b) : au-delà, une ligne n'est pas un crédit.
PARATEXT_MAX_CHARS = 160

#: « En tête » (E-5b) : les premières lignes non vides d'un chapitre.
PARATEXT_HEAD_LINES = 3


@dataclass(frozen=True)
class RemovedLine:
    """Ligne de paratexte retirée, tracée avec sa cause (``rule`` | ``repeated-header``)."""

    text: str
    cause: str


def header_key(line: str) -> str:
    """Clef de comparaison d'une ligne de tête.

    Le balisage inline et les espaces invisibles (NBSP, fines insécables) sont
    neutralisés : une variante balisée ``<b>…</b>`` d'un même crédit partage la
    clef de la forme nue (constaté sur ``example/``, chapitre 3).
    """
    view = _INLINE_TAG_RE.sub("", line)
    for space in ("\u00a0", "\u202f", "\u2009"):
        view = view.replace(space, " ")
    return " ".join(view.split())


def _credit_view(line: str) -> str:
    """Vue de matching de la règle de crédits : balisage et NBSP neutralisés."""
    return header_key(line)


def _matches_credit(rules_credit: re.Pattern[str] | None, line: str) -> bool:
    """Règle de profil (E-5b) : ancrée en début de ligne, ligne courte."""
    if rules_credit is None:
        return False
    view = _credit_view(line)
    if not view or len(view) > PARATEXT_MAX_CHARS:
        return False
    return rules_credit.match(view) is not None


def clean(text: str, language: str = "zh-s") -> tuple[str, list[RemovedLine]]:
    """Retourne (texte nettoyé, paratexte retiré avec cause) selon le profil.

    Les retraits de règles (URLs et pubs : sans trace, hors paratexte ; notes
    d'auteur et crédits : ``RemovedLine(cause=rule)``) sont ligne à ligne.
    Idempotent : ``clean(clean(x)[0]) == clean(x)``.
    """
    rules = get_profile(language).cleaner
    removed: list[RemovedLine] = []
    kept_lines: list[str] = []

    in_author_note = False
    for raw_line in text.split("\n"):
        line = raw_line.strip()
        if not line:
            if in_author_note:
                in_author_note = False
            continue

        if _URL_RE.search(line):
            continue
        if rules is not None and rules.ad_line is not None and rules.ad_line.match(line):
            continue

        if rules is not None and rules.author_note is not None:
            note_match = rules.author_note.match(line)
            if note_match:
                in_author_note = True
                # Trace : le texte après le marqueur, ou la ligne du marqueur
                # elle-même — jamais de retrait sans trace (E-5).
                rest = line[note_match.end():].strip()
                removed.append(RemovedLine(rest or line, CAUSE_RULE))
                continue
        if in_author_note:
            removed.append(RemovedLine(line, CAUSE_RULE))
            continue

        if _matches_credit(rules.credit if rules is not None else None, line):
            removed.append(RemovedLine(line, CAUSE_RULE))
            continue

        if rules is not None and rules.watermark is not None:
            line = rules.watermark.sub("", line).strip()
        if line:
            kept_lines.append(line)

    return "\n".join(kept_lines), removed


def _head_lines(text: str, head_lines: int) -> list[str]:
    """Premières lignes non vides d'un chapitre (« en tête », E-5b)."""
    heads: list[str] = []
    for raw_line in text.split("\n"):
        line = raw_line.strip()
        if not line:
            continue
        heads.append(line)
        if len(heads) >= head_lines:
            break
    return heads


def detect_repeated_headers(
    chapter_texts: Iterable[str],
    *,
    min_ratio: float = PARATEXT_REPEAT_RATIO_DEFAULT,
    max_chars: int = PARATEXT_MAX_CHARS,
    head_lines: int = PARATEXT_HEAD_LINES,
) -> set[str]:
    """Repli structurel (E-5b) : clefs de tête courtes répétées (cause
    ``repeated-header``).

    Une même ligne (au sens de :func:`header_key`) présente parmi les
    ``head_lines`` premières lignes non vides d'au moins ``min_ratio`` des
    chapitres **et** d'au moins deux chapitres est du paratexte. Seuil fixé
    avant mesure (80 %, plan §6.3) : 20/20 chapitres détecté, 2/20 non. La
    détection opère sur les textes **après** les règles de profil : une ligne
    déjà retirée par ``clean`` (cause ``rule``) n'a pas besoin de ce repli.
    """
    counts: Counter[str] = Counter()
    total = 0
    for text in chapter_texts:
        total += 1
        keys: set[str] = set()
        for line in _head_lines(text, head_lines):
            key = header_key(line)
            if key and len(key) <= max_chars:
                keys.add(key)
        counts.update(keys)
    if total == 0:
        return set()
    return {
        key
        for key, count in counts.items()
        if count >= 2 and count / total >= min_ratio
    }


def strip_repeated_headers(
    text: str,
    repeated: Collection[str],
    *,
    head_lines: int = PARATEXT_HEAD_LINES,
) -> tuple[str, list[RemovedLine]]:
    """Retire du **seul** en-tête les lignes dont la clef est dans ``repeated``
    (cause ``repeated-header``) ; une occurrence plus bas dans le récit est
    conservée."""
    if not repeated:
        return text, []
    removed: list[RemovedLine] = []
    kept_lines: list[str] = []
    seen = 0
    for raw_line in text.split("\n"):
        line = raw_line.strip()
        if not line:
            continue
        seen += 1
        if seen <= head_lines and header_key(line) in repeated:
            removed.append(RemovedLine(line, CAUSE_REPEATED))
            continue
        kept_lines.append(line)
    return "\n".join(kept_lines), removed
