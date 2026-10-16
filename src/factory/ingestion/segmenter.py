"""Segmentation : construction de l'IR, IDs stables, typage, jetons inline.

Un segment = une ligne non vide du chapitre nettoyé. Les IDs sont stables :
`w{œuvre}.c{chapitre}.p{index}`. Le balisage inline (`<i>`, `<b>`, `<br/>`) est
vérifié en équilibre à la sortie.
"""

from __future__ import annotations

import re

from factory.models.ir import (
    AuthorNote,
    Chapter,
    Segment,
    SegmentType,
    segment_id,
    source_hash,
)

_INLINE_TAG_RE = re.compile(r"</?(?:i|b)>|<br/>")

_SYSTEM_RE = re.compile(r"系统|【.*?】|叮")
_POEM_HINT_RE = re.compile(r"吟|诗|词|歌|赋")


class InlineTagError(ValueError):
    """Balisage inline déséquilibré dans un segment."""


def validate_inline_tags(text: str, segment_id_: str) -> list[str]:
    """Vérifie l'équilibre du balisage inline ; retourne la liste des jetons."""
    tags = _INLINE_TAG_RE.findall(text)
    depth_i = 0
    depth_b = 0
    for tag in tags:
        if tag == "<i>":
            depth_i += 1
        elif tag == "</i>":
            depth_i -= 1
        elif tag == "<b>":
            depth_b += 1
        elif tag == "</b>":
            depth_b -= 1
        if depth_i < 0 or depth_b < 0:
            raise InlineTagError(f"segment {segment_id_}: balisage inline déséquilibré ({tags})")
    if depth_i != 0 or depth_b != 0:
        raise InlineTagError(f"segment {segment_id_}: balisage inline non fermé ({tags})")
    return tags


def classify_segment(text: str) -> SegmentType:
    stripped = text.strip()
    if not stripped:
        return SegmentType.NARRATION
    if _SYSTEM_RE.search(stripped):
        return SegmentType.SYSTEM
    if '"' in stripped:
        return SegmentType.DIALOGUE
    if len(stripped) <= 20 and _POEM_HINT_RE.search(stripped):
        return SegmentType.POEM
    return SegmentType.NARRATION


def segment_chapter(work_id: str, chapter_index: int, text: str) -> Chapter:
    """Segmente le texte nettoyé d'un chapitre en IR."""
    segments: list[Segment] = []
    for line in text.split("\n"):
        line = line.strip()
        if not line:
            continue
        sid = segment_id(work_id, chapter_index, len(segments) + 1)
        validate_inline_tags(line, sid)
        segments.append(
            Segment(
                id=sid,
                chapter_index=chapter_index,
                index=len(segments) + 1,
                source_text=line,
                source_hash=source_hash(line),
                char_count=len(line),
                type=classify_segment(line),
            )
        )
    return Chapter(
        index=chapter_index,
        char_count=sum(s.char_count for s in segments),
        segments=segments,
    )


def attach_author_notes(chapter: Chapter, notes: list[str]) -> Chapter:
    chapter.author_notes = [
        AuthorNote(chapter_index=chapter.index, text=note) for note in notes
    ]
    return chapter
