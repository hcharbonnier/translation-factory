"""Nettoyage : pubs, filigranes, liens, demandes de votes, notes d'auteur.

Les notes d'auteur (作者说 / 作者的话 / 后记 / 本章说…) sont extraites dans
`author_notes` et ne sont pas traduites.
"""

from __future__ import annotations

import re

_URL_RE = re.compile(r"https?://\S+|www\.\S+")

# Lignes entières qui sont de la publicité / du remplissage (case-insensitive).
_AD_LINE_RE = re.compile(
    r"^(月票|推荐票|求票|求订阅|求收藏|求打赏|求鲜花|求月票|求推荐|本章完|加入书签|投推荐票"
    r"|更新最快|手机站|手机版|最新章节|天才一秒记住|请记住本站"
    r"|笔趣阁|顶点小说|顶点笔趣阁|起点中文网|起点读书|纵横中文网|17k|69书吧|书海阁"
    r"|www\.\S+|com|net|org)[!！?？.。]*$",
    re.IGNORECASE,
)

# Filigranes en début/fin de ligne (site, numéro de page).
_WATERMARK_RE = re.compile(
    r"(笔趣阁|顶点小说|笔趣阁|顶点笔趣阁|天才一秒记住|请记住本站|www\.\S+\.?\S*|第\s*\d+\s*页)",
    re.IGNORECASE,
)

# Début de note d'auteur (début de paragraphe).
_AUTHOR_NOTE_RE = re.compile(r"^(作者说|作者的话|作者有话说|作者的话|后记|本章说|本章说|编后记)[:：]?\s*")


def clean(text: str) -> tuple[str, list[str]]:
    """Retourne (texte nettoyé, notes d'auteur)."""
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
        if _AD_LINE_RE.match(line):
            continue

        note_match = _AUTHOR_NOTE_RE.match(line)
        if note_match:
            in_author_note = True
            rest = line[note_match.end():]
            if rest:
                author_notes.append(rest)
            continue
        if in_author_note:
            author_notes.append(line)
            continue

        line = _WATERMARK_RE.sub("", line).strip()
        if line:
            kept_lines.append(line)

    return "\n".join(kept_lines), author_notes
