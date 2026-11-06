"""Segmentation : construction de l'IR, IDs stables, typage, jetons inline.

Un segment = une ligne non vide du chapitre nettoyé. Les IDs sont stables :
``w{œuvre}.c{chapitre}.p{index}``. Le balisage inline (``<i>``, ``<b>``, ``<br/>``)
est vérifié en équilibre à la sortie. Le typage (système / dialogue / poème) est
piloté par le profil de langue (patterns système/poème par profil ; détection du
dialogue par les guillemets du profil).
"""

from __future__ import annotations

import re
from collections.abc import Iterable

from factory.ingestion.cleaner import RemovedLine
from factory.languages import get_profile
from factory.models.ir import (
    AuthorNote,
    Chapter,
    Segment,
    SegmentType,
    segment_id,
    source_hash,
)

_INLINE_TAG_RE = re.compile(r"</?(?:i|b)>|<br/>")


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


def classify_segment(text: str, language: str = "zh-s") -> SegmentType:
    profile = get_profile(language)
    rules = profile.segment_rules
    stripped = text.strip()
    if not stripped:
        return SegmentType.NARRATION
    if rules is not None and rules.system is not None and rules.system.search(stripped):
        return SegmentType.SYSTEM
    if any(q in stripped for q in profile.dialog_quotes):
        return SegmentType.DIALOGUE
    if (
        rules is not None
        and rules.poem_hint is not None
        and len(stripped) <= rules.poem_max_chars
        and rules.poem_hint.search(stripped)
    ):
        return SegmentType.POEM
    return SegmentType.NARRATION


def segment_chapter(work_id: str, chapter_index: int, text: str, language: str = "zh-s") -> Chapter:
    """Segmente le texte nettoyé d'un chapitre en IR (typage selon le profil)."""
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
                type=classify_segment(line, language),
            )
        )
    return Chapter(
        index=chapter_index,
        char_count=sum(s.char_count for s in segments),
        segments=segments,
    )


def attach_author_notes(chapter: Chapter, notes: Iterable[RemovedLine]) -> Chapter:
    chapter.author_notes = [
        AuthorNote(chapter_index=chapter.index, text=note.text, cause=note.cause)
        for note in notes
    ]
    return chapter


def attach_title_segment(work_id: str, chapter: Chapter) -> Segment | None:
    """Segment `title` (E-4) : le titre du chapitre devient un segment traduisible.

    Index 0 (``p00000``) : les segments existants gardent leurs IDs — aucune
    renumérotation (invariant 1). Le segment suit le pipeline normal (bible,
    juge, hash) ; absence de titre → aucun segment. Créé à l'ingestion ; les
    œuvres déjà ingérées passent par la commande de migration (`cli`).
    """
    title = (chapter.title or "").strip()
    if not title:
        return None
    if any(seg.index == 0 for seg in chapter.segments):
        return None
    seg = Segment(
        id=segment_id(work_id, chapter.index, 0),
        chapter_index=chapter.index,
        index=0,
        source_text=title,
        source_hash=source_hash(title),
        char_count=len(title),
        type=SegmentType.TITLE,
    )
    chapter.segments.insert(0, seg)
    chapter.char_count += seg.char_count
    return seg
