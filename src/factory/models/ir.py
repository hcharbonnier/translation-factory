"""Représentation intermédiaire (IR) : œuvre → arc → chapitre → segment.

Invariant : tout segment est adressé par un ID stable généré à l'ingestion
(`w{œuvre}.c{chapitre}.p{index}`) ; aucune requête ni clé de cache ne s'appuie
sur du texte brut.
"""

from __future__ import annotations

import hashlib
import re
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field

#: Identifiant d'œuvre : 1–32 car. `[A-Za-z0-9_-]` — jamais de séparateur de
#: chemin (les IDs composent des chemins de sortie et des clés de segments).
WORK_ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]{1,32}$")


class SegmentType(StrEnum):
    DIALOGUE = "dialogue"
    NARRATION = "narration"
    POEM = "poem"
    SYSTEM = "system"
    AUTHOR_NOTE = "author_note"
    TITLE = "title"  # titre de chapitre traduisible (E-4)


def segment_id(work_id: str, chapter_index: int, segment_index: int) -> str:
    return f"{work_id}.c{chapter_index:04d}.p{segment_index:05d}"


def source_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def chapter_hash(chapter: Chapter) -> str:
    """Empreinte d'un chapitre, calculée sur les hashes de ses segments (pas de texte brut)."""
    h = hashlib.sha256()
    for seg in chapter.segments:
        h.update(seg.source_hash.encode("utf-8"))
    return h.hexdigest()


class AuthorNote(BaseModel):
    """Paratexte retiré à l'ingestion, tracé (E-5b : rien supprimé sans trace).

    ``cause`` : ``rule`` (règle de profil) | ``repeated-header`` (repli
    structurel) — persistée telle quelle dans ``chapter_author_notes``.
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
    #: Politique de traduction (noms propres + conventions de mesures).
    #: ``None`` = ``auto`` sur les trois categories de noms et ``original`` sur
    #: les six dimensions de mesures (oeuvre anterieure).
    translation_policy: dict[str, Any] | None = None
    chapters: list[Chapter] = Field(default_factory=list)
    arcs: list[Arc] = Field(default_factory=list)

    def chapter_ids(self) -> list[str]:
        return [f"{self.id}.c{c.index:04d}" for c in self.chapters]

    def total_chars(self) -> int:
        return sum(c.char_count for c in self.chapters)
