"""Exemples d'usage source d'une entité (occurrences) — lecture seule (W3/W6).

Le matching est celui de l'invariant 3 : Aho-Corasick sur la table d'alias de
l'entité, jamais une recherche approximative ni `segment_terms` (qui ne couvre
que les fenêtres déjà traduites). Un balayage des `segments.source_text` de
l'œuvre est préfiltré par les formes les plus fréquentes de l'entité (SQL
`contains`, borné), puis confirmé par l'automate — le préfiltre ne décide jamais
à lui seul, il évite seulement de charger tout le corpus.

**Dates d'alias** : quand la surface trouvée porte une plage
`from_chapter`/`to_chapter` dans la table d'alias, la plage s'applique : une
occurrence hors plage est ignorée. La forme canonique sans ligne d'alias datée
reste valable sur toute l'œuvre. C'est le choix retenu ici : on préfère un
exemple manquant à un exemple attribué à une entité avant qu'elle ne porte ce
nom dans le récit.

Borne : une seule occurrence par segment (la première dans le texte), `total`
plafonné à `OCCURRENCE_TOTAL_CAP` (annoncé par `truncated`), lignes lues
plafonnées à `OCCURRENCE_SCAN_CAP` (même signal), résultats paginés
(`limit`/`offset`) et plafonnés par chapitre (`per_chapter`). Aucune écriture,
aucun log d'extrait.
"""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from factory.context.alias_index import AliasIndex
from factory.db.orm import Chapter, Segment, Translation
from factory.db.persist import FINAL_STATUSES
from factory.models.bible import Bible

#: Nombre de formes retenues pour le préfiltre SQL (les plus fréquentes).
OCCURRENCE_SCAN_FORMS = 32

#: Plafond du `total` annoncé : le comptage s'arrête à cette borne et
#: `truncated` le signale (endpoint borné, jamais un parcours complet infini).
OCCURRENCE_TOTAL_CAP = 1000

#: Plafond de lignes préfiltrées lues : borne le coût d'un balayage où le
#: préfiltre SQL matche largement mais où l'automate, les dates d'alias ou
#: `per_chapter` rejettent. `truncated` signale l'arrêt anticipé.
OCCURRENCE_SCAN_CAP = 20000

#: Nombre de segments lus par lot SQL (borne la mémoire du balayage).
_OCCURRENCE_BATCH = 200


@dataclass(frozen=True)
class Occurrence:
    """Une occurrence source, ancrée dans son extrait (lecture seule)."""

    segment_id: str
    chapter_index: int
    chapter_title: str | None
    segment_index: int
    form: str
    excerpt: str
    match_start: int
    match_end: int
    translation_text: str | None
    translation_status: str | None


@dataclass(frozen=True)
class OccurrencePage:
    """Page d'occurrences + bornes (`total`/`truncated`)."""

    entity_id: str
    canonical_form: str
    total: int
    truncated: bool
    limit: int
    offset: int
    items: list[Occurrence]


def _alias_forms(
    bible: Bible, entity_id: str, canonical_form: str
) -> tuple[list[str], dict[str, tuple[int | None, int | None]]]:
    """Formes de recherche bornées (canonique incluse) et plages de validité.

    Les lignes d'alias sont triées par version décroissante : la version la plus
    récente d'une surface fixe sa plage. La forme canonique reste toujours dans
    le préfiltre, même si sa fréquence est faible (c'est le repère de l'entité).
    """
    rows = sorted(
        (a for a in bible.aliases if a.entity_id == entity_id),
        key=lambda a: (a.alias_form, -a.version),
    )
    frequency: dict[str, int] = {}
    dates: dict[str, tuple[int | None, int | None]] = {}
    for row in rows:
        if row.alias_form in dates:
            continue
        dates[row.alias_form] = (row.from_chapter, row.to_chapter)
        frequency[row.alias_form] = max(frequency.get(row.alias_form, 0), row.frequency)

    ranked = sorted(frequency.items(), key=lambda item: (-item[1], item[0]))
    forms = [form for form, _ in ranked[:OCCURRENCE_SCAN_FORMS]]
    if canonical_form not in forms:
        forms = forms[: OCCURRENCE_SCAN_FORMS - 1] + [canonical_form]
    forms = list(dict.fromkeys(form for form in forms if form))
    return forms, dates


def _valid_at(
    dates: dict[str, tuple[int | None, int | None]], form: str, chapter: int
) -> bool:
    """La surface est-elle valable au chapitre donné (plage d'alias si datée)."""
    window = dates.get(form)
    if window is None:
        return True
    from_chapter, to_chapter = window
    return not (
        (from_chapter is not None and chapter < from_chapter)
        or (to_chapter is not None and chapter > to_chapter)
    )


def _centered_excerpt(
    text: str, start: int, end: int, max_chars: int
) -> tuple[str, int, int]:
    """Extrait centré sur le match, ancres relatives à l'extrait.

    L'extrait contient toujours la forme entière (`excerpt[match_start:match_end]
    == form`) ; si `max_chars` est plus court que la forme, l'extrait est la forme
    seule. Le budget de contexte est réparti de part et d'autre du match, puis
    décalé aux bords pour remplir la fenêtre.
    """
    length = end - start
    target = max(max_chars, length)
    left = (target - length) // 2
    excerpt_start = max(0, start - left)
    excerpt_end = min(len(text), excerpt_start + target)
    excerpt_start = max(0, excerpt_end - target)
    excerpt = text[excerpt_start:excerpt_end]
    return excerpt, start - excerpt_start, end - excerpt_start


async def find_occurrences(
    session: AsyncSession,
    work_id: str,
    source_language: str,
    bible: Bible,
    entity_id: str,
    *,
    limit: int = 20,
    offset: int = 0,
    per_chapter: int = 3,
    max_chars: int = 240,
) -> OccurrencePage:
    """Exemples d'usage source d'une entité (lecture seule, borné).

    Voir le module : préfiltre borné, confirmation Aho-Corasick, dates d'alias,
    une occurrence par segment, ordre `(chapitre, segment, position)`.
    """
    entity = next((e for e in bible.entities if e.id == entity_id), None)
    if entity is None:
        return OccurrencePage(entity_id, "", 0, False, limit, offset, [])

    forms, dates = _alias_forms(bible, entity_id, entity.canonical_form)
    if not forms:
        return OccurrencePage(entity_id, entity.canonical_form, 0, False, limit, offset, [])

    index = AliasIndex(
        [(form, entity_id) for form in forms],
        source_language=source_language,
    )
    work_segments = (
        select(Segment.id)
        .join(Chapter, Segment.chapter_id == Chapter.id)
        .where(Chapter.work_id == work_id)
    )
    current_tr = (
        select(
            Translation.segment_id,
            Translation.texte,
            Translation.status,
            func.row_number()
            .over(
                partition_by=Translation.segment_id,
                order_by=(Translation.attempt.desc(), Translation.id.desc()),
            )
            .label("rn"),
        )
        .where(
            Translation.status.in_(FINAL_STATUSES),
            Translation.segment_id.in_(work_segments),
        )
        .subquery()
    )
    latest_tr = (
        select(
            current_tr.c.segment_id.label("tr_segment_id"),
            current_tr.c.texte.label("tr_texte"),
            current_tr.c.status.label("tr_status"),
        )
        .where(current_tr.c.rn == 1)
        .subquery()
    )
    criterion = or_(
        *(Segment.source_text.contains(form, autoescape=True) for form in forms)
    )
    base = (
        select(
            Segment.id.label("segment_id"),
            Segment.index.label("segment_index"),
            Segment.source_text.label("source_text"),
            Chapter.index.label("chapter_index"),
            Chapter.title.label("chapter_title"),
            latest_tr.c.tr_texte.label("tr_texte"),
            latest_tr.c.tr_status.label("tr_status"),
        )
        .select_from(Segment)
        .join(Chapter, Segment.chapter_id == Chapter.id)
        .outerjoin(latest_tr, latest_tr.c.tr_segment_id == Segment.id)
        .where(Chapter.work_id == work_id, criterion)
        .order_by(Chapter.index, Segment.index, Segment.id)
    )

    items: list[Occurrence] = []
    total = 0
    truncated = False
    per_chapter_counts: dict[int, int] = {}
    scanned = 0
    while True:
        # Borne dure : au-delà du plafond, une sonde d'une ligne distingue un
        # arrêt complet d'un arrêt anticipé (jamais de lecture d'un lot de plus).
        if scanned >= OCCURRENCE_SCAN_CAP:
            more = (
                await session.execute(base.limit(1).offset(scanned))
            ).first()
            truncated = more is not None
            break
        batch = min(_OCCURRENCE_BATCH, OCCURRENCE_SCAN_CAP - scanned)
        rows = (await session.execute(base.limit(batch).offset(scanned))).all()
        if not rows:
            break
        scanned += len(rows)
        for row in rows:
            text = str(row.source_text)
            chapter_index = int(row.chapter_index)
            matches = sorted(
                (m for m in index.iter_matches(text) if m.entity_id == entity_id),
                key=lambda m: (m.start, m.end),
            )
            chosen = next(
                (
                    m
                    for m in matches
                    if _valid_at(dates, m.form, chapter_index)
                ),
                None,
            )
            if chosen is None:
                continue
            if per_chapter_counts.get(chapter_index, 0) >= per_chapter:
                continue
            per_chapter_counts[chapter_index] = per_chapter_counts.get(chapter_index, 0) + 1
            total += 1
            if total > OCCURRENCE_TOTAL_CAP:
                total = OCCURRENCE_TOTAL_CAP
                truncated = True
                break
            if total <= offset or len(items) >= limit:
                continue
            excerpt, match_start, match_end = _centered_excerpt(
                text, chosen.start, chosen.end, max_chars
            )
            items.append(
                Occurrence(
                    segment_id=str(row.segment_id),
                    chapter_index=chapter_index,
                    chapter_title=(
                        str(row.chapter_title) if row.chapter_title is not None else None
                    ),
                    segment_index=int(row.segment_index),
                    form=chosen.form,
                    excerpt=excerpt,
                    match_start=match_start,
                    match_end=match_end,
                    translation_text=(
                        row.tr_texte if row.tr_texte is not None else None
                    ),
                    translation_status=(
                        row.tr_status if row.tr_status is not None else None
                    ),
                )
            )
        if truncated or len(rows) < batch:
            break
        if scanned >= OCCURRENCE_SCAN_CAP:
            truncated = True
            break

    return OccurrencePage(
        entity_id=entity_id,
        canonical_form=entity.canonical_form,
        total=total,
        truncated=truncated,
        limit=limit,
        offset=offset,
        items=items,
    )
