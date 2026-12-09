"""Intermediate representation (IR): work -> arc -> chapter -> segment.

Invariant: every segment is addressed by a stable ID generated at ingestion
(`w{work}.c{chapter}.p{index}`); no query or cache key relies
on raw text.
"""

from __future__ import annotations

import hashlib
import re
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field

#: Work identifier: 1-32 chars. `[A-Za-z0-9_-]` - never a path
#: separator (IDs compose output paths and segment keys).
WORK_ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]{1,32}$")


class SegmentType(StrEnum):
    DIALOGUE = "dialogue"
    NARRATION = "narration"
    POEM = "poem"
    SYSTEM = "system"
    AUTHOR_NOTE = "author_note"
    TITLE = "title"  # translatable chapter title (E-4)


def segment_id(work_id: str, chapter_index: int, segment_index: int) -> str:
    return f"{work_id}.c{chapter_index:04d}.p{segment_index:05d}"


def source_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def chapter_hash(chapter: Chapter) -> str:
    """Fingerprint of a chapter, computed on the hashes of its segments (no raw text)."""
    h = hashlib.sha256()
    for seg in chapter.segments:
        h.update(seg.source_hash.encode("utf-8"))
    return h.hexdigest()


class AuthorNote(BaseModel):
    """Paratext removed at ingestion, traced (E-5b: nothing removed without trace).

    ``cause``: ``rule`` (profile rule) | ``repeated-header`` (structural
    fallback) - persisted as is in ``chapter_author_notes``.
    """

    chapter_index: int
    text: str
    cause: str = "rule"


class Segment(BaseModel):
    id: str
    chapter_index: int
    index: int
    source_text: str
    source_hash: str
    char_count: int
    type: SegmentType = SegmentType.NARRATION


class Chapter(BaseModel):
    index: int
    title: str | None = None
    char_count: int = 0
    segments: list[Segment] = Field(default_factory=list)
    author_notes: list[AuthorNote] = Field(default_factory=list)


class Arc(BaseModel):
    index: int
    name: str | None = None
    chapter_start: int
    chapter_end: int


class Work(BaseModel):
    id: str
    title: str
    author: str | None = None
    source_language: str = "zh-s"
    target_language: str = "fr"
    source_file: str | None = None
    source_sha256: str | None = None
    #: Translation policy (proper names + measurement conventions).
    #: ``None`` = ``auto`` on the three name categories and ``original`` on
    #: the six measurement dimensions (previous work).
    translation_policy: dict[str, Any] | None = None
    chapters: list[Chapter] = Field(default_factory=list)
    arcs: list[Arc] = Field(default_factory=list)

    def chapter_ids(self) -> list[str]:
        return [f"{self.id}.c{c.index:04d}" for c in self.chapters]

    def total_chars(self) -> int:
        return sum(c.char_count for c in self.chapters)
