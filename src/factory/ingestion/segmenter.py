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

#: Paires de guillemets connues (ouvrante → fermante) : un dialogue est délimité
#: par une **paire**, pas par la présence isolée d'un guillemet (w002, point 4).
_QUOTE_PAIRS: dict[str, str] = {
    "“": "”",
    "‘": "’",
    "「": "」",
    "『": "』",
    "«": "»",
    "‹": "›",
}

#: Guillemets symétriques (même caractère à l'ouverture et à la fermeture).
_SYMMETRIC_QUOTES: frozenset[str] = frozenset({'"'})

#: Ponctuation qui clôt une incise d'attribution (« il dit : », « elle demanda, »).
_ATTRIBUTION_ENDS: frozenset[str] = frozenset({":", "：", ",", "，", "—", "-"})

#: Verbes d'énonciation fréquents : une incise courte qui en porte un est une
#: attribution de dialogue, pas une citation noyée dans la narration.
_DIALOGUE_VERBS: tuple[str, ...] = (
    "说",
    "道",
    "问",
    "答",
    "喊",
    "叫",
    "吼",
    "嚷",
    "笑",
    "曰",
    "低声",
    "大声",
    "开口",
)

#: Longueur maximale de la partie non ponctuelle d'une incise d'attribution.
_ATTRIBUTION_STEM_MAX = 20

#: Fenêtre de fin d'incise où doit figurer le verbe d'énonciation (« il dit »,
#: « elle demanda ») — un verbe noyé plus tôt est une narration citante.
_ATTRIBUTION_VERB_WINDOW = 4

#: Part minimale du texte couverte par des guillemets pour conclure au dialogue.
_DIALOGUE_MIN_SHARE = 0.5

#: Ponctuation interne qui signe une prise de parole (une citation de terme nue,
#: en tête de ligne, ne suffit pas — w002 point 4).
_DIALOGUE_MARKS: frozenset[str] = frozenset("。！？!?…,，.;；:：")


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


def _quoted_spans(text: str, quotes: tuple[str, ...]) -> list[tuple[int, int]]:
    """Bornes `(ouverture, fermeture)` des paires de guillemets de `text`.

    Les paires explicites (``“ ”``, ``「 」``…) sont appariées par une pile ; les
    guillemets symétriques (``"``) alternent ouverture/fermeture. Un guillemet
    isolé ne produit aucune paire : il n'est jamais un signal de dialogue.
    """
    allowed = set(quotes)
    pairs = {
        opener: closer
        for opener, closer in _QUOTE_PAIRS.items()
        if opener in allowed or closer in allowed
    }
    closers = {closer: opener for opener, closer in pairs.items()}
    stack: list[tuple[str, int]] = []
    spans: list[tuple[int, int]] = []
    for position, char in enumerate(text):
        if char in pairs:
            stack.append((char, position))
            continue
        if char in closers:
            opener = closers[char]
            for depth in range(len(stack) - 1, -1, -1):
                if stack[depth][0] == opener:
                    _, start = stack.pop(depth)
                    spans.append((start, position))
                    break
            continue
        if char in allowed and char in _SYMMETRIC_QUOTES:
            for depth in range(len(stack) - 1, -1, -1):
                if stack[depth][0] == char:
                    _, start = stack.pop(depth)
                    spans.append((start, position))
                    break
            else:
                stack.append((char, position))
    return spans


def _is_attribution(prefix: str) -> bool:
    """Incise d'attribution de dialogue (`Il dit :`, `她低声道，`).

    Une narration qui **cite** un terme ou une phrase peut finir par deux-points ;
    seule une incise courte dont le verbe d'énonciation est en fin de groupe
    compte comme attribution. Un verbe noyé plus tôt (« il se rappelait ce que
    son père disait : ») ne suffit pas.
    """
    if not prefix:
        return False
    stem = prefix[:-1].strip() if prefix[-1] in _ATTRIBUTION_ENDS else prefix
    if len(stem) > _ATTRIBUTION_STEM_MAX:
        return False
    tail = stem[-_ATTRIBUTION_VERB_WINDOW:]
    return any(verb in tail for verb in _DIALOGUE_VERBS)


def _looks_like_dialogue(text: str, quotes: tuple[str, ...]) -> bool:
    """Le segment est-il un dialogue ? Heuristique de paires, pas de présence.

    w002 (point 4) : la simple présence d'un guillemet classait en dialogue toute
    narration citant un terme. Un dialogue exige soit une paire qui **ouvre** le
    segment, soit une part citée majoritaire, soit une courte incise
    d'attribution (verbe d'énonciation ou ponctuation) autour de la citation.
    """
    if not quotes or not any(quote in text for quote in quotes):
        return False
    spans = _quoted_spans(text, quotes)
    if not spans:
        # Guillemet isolé en tête : continuation de dialogue, jamais une paire.
        return bool(text) and text[0] in quotes
    opening_span = next(((start, end) for start, end in spans if start == 0), None)
    if opening_span is not None:
        start, end = opening_span
        quoted_text = text[start + 1 : end]
        suffix = text[end + 1 :].strip()
        if (
            not suffix
            or _is_attribution(suffix)
            or any(mark in quoted_text for mark in _DIALOGUE_MARKS)
        ):
            return True
    total = len(text)
    quoted = sum(end - start - 1 for start, end in spans)
    if total and quoted / total >= _DIALOGUE_MIN_SHARE:
        return True
    first_start = min(start for start, _ in spans)
    last_end = max(end for _, end in spans)
    prefix = text[:first_start].strip()
    suffix = text[last_end + 1 :].strip()
    return _is_attribution(prefix) and len(suffix) <= _ATTRIBUTION_STEM_MAX


def classify_segment(text: str, language: str = "zh-s") -> SegmentType:
    profile = get_profile(language)
    rules = profile.segment_rules
    stripped = text.strip()
    if not stripped:
        return SegmentType.NARRATION
    if rules is not None and rules.system is not None and rules.system.search(stripped):
        return SegmentType.SYSTEM
    if _looks_like_dialogue(stripped, profile.dialog_quotes):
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
