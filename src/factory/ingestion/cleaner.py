"""Nettoyage : pubs, filigranes, liens, demandes de votes, notes d'auteur.

Piloté par le profil de langue : les patterns de pubs / filigranes / notes d'auteur
sont ceux du profil (profils ``zh-s``/``zh-t`` conservés tels quels ; profils vides
pour les autres langues). Les URLs sont retirées quel que soit le profil (règle
universelle). Les notes d'auteur (作者说 / 作者的话 / 后记 / 本章说…) sont extraites
dans ``author_notes`` et ne sont pas traduites.
"""

from __future__ import annotations

import re

from factory.languages import get_profile

_URL_RE = re.compile(r"https?://\S+|www\.\S+")


def clean(text: str, language: str = "zh-s") -> tuple[str, list[str]]:
    """Retourne (texte nettoyé, notes d'auteur) selon le profil de langue."""
    rules = get_profile(language).cleaner
    author_notes: list[str] = []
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
                rest = line[note_match.end():]
                if rest:
                    author_notes.append(rest)
                continue
        if in_author_note:
            author_notes.append(line)
            continue

        if rules is not None and rules.watermark is not None:
            line = rules.watermark.sub("", line).strip()
        if line:
            kept_lines.append(line)

    return "\n".join(kept_lines), author_notes
