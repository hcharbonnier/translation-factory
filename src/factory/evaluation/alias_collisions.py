"""Mesure deterministe des collisions d'alias residuelles (aucun LLM).

Definitions utilisees pour le comptage (figees avant la mesure) :

- **collision de table** : une meme forme d'alias *courante* (derniere version
  par `(entity_id, alias_form)`, comme `factory.db.persist._latest_term_rows`)
  est portee par deux IDs d'entite distincts ou plus dans la meme oeuvre ;
- **collision d'etendue** : dans un segment source, l'etendue exacte
  `[start, end)` est revendiquee par deux IDs d'entite distincts ou plus.

Une forme ambigue etant la seule maniere dont deux IDs peuvent revendiquer la
meme etendue exacte, la collision d'etendue est un sous-ensemble observe dans
le corpus de la collision de table. Les deux compteurs sont rapportes
separement. Les formes sont appariees avec les regles de runtime
(`factory.context.alias_index`) : frontieres de mots par profil source ou par
script de la forme.

Le rapport ne conserve que des comptes, des IDs, des positions et des formes
d'alias courtes ; aucun texte de segment n'est ecrit.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field

import ahocorasick

from factory.languages import alias_form_word_bounded, alias_match_word_bounded, get_profile


@dataclass(frozen=True)
class TableCollision:
    """Une forme d'alias courante mappee sur plusieurs IDs d'entite."""

    work_id: str
    form: str
    entity_ids: tuple[str, ...]


@dataclass(frozen=True)
class SpanCollision:
    """Une occurrence corpus ou l'etendue exacte est revendiquee par plusieurs IDs."""

    work_id: str
    segment_id: str
    chapter_index: int
    start: int
    end: int
    form: str
    entity_ids: tuple[str, ...]


@dataclass(frozen=True)
class WorkCollisionReport:
    """Resultat de mesure pour une oeuvre."""

    work_id: str
    source_language: str
    alias_rows: int
    distinct_forms: int
    entities: int
    segments: int
    table_collisions: tuple[TableCollision, ...] = ()
    span_collisions: tuple[SpanCollision, ...] = ()
    ambiguous_occurrences: dict[str, int] = field(default_factory=dict)
    canonical_forms_not_in_aliases: int = 0

    @property
    def table_collision_count(self) -> int:
        return len(self.table_collisions)

    @property
    def span_collision_count(self) -> int:
        return len(self.span_collisions)

    @property
    def has_collisions(self) -> bool:
        return bool(self.table_collisions or self.span_collisions)


def current_alias_rows(
    rows: Iterable[tuple[str, str, int, str, int]],
) -> list[tuple[str, str]]:
    """Derniere version par `(entity_id, alias_form)` -> `(alias_form, entity_id)`.

    `rows` porte `(entity_id, alias_form, version, auteur, id)`. L'ordre de
    version suit `factory.db.persist._latest_term_rows` : version, puis auteur
    `human`, puis id de ligne. Le resultat est trie par forme puis ID, ce qui
    rend la mesure reproductible.
    """

    latest: dict[tuple[str, str], tuple[tuple[int, bool, int], str]] = {}
    for entity_id, form, version, auteur, row_id in rows:
        if not form:
            continue
        key = (entity_id, form)
        rank = (version, auteur == "human", row_id)
        current = latest.get(key)
        if current is None or rank > current[0]:
            latest[key] = (rank, entity_id)
    pairs = [(form, entity_id) for (entity_id, form), (_, entity_id) in latest.items()]
    return sorted(pairs, key=lambda pair: (pair[0], pair[1]))


def find_table_collisions(
    work_id: str, pairs: Iterable[tuple[str, str]]
) -> list[TableCollision]:
    """Formes courantes portees par au moins deux IDs d'entite distincts."""

    by_form: dict[str, set[str]] = {}
    for form, entity_id in pairs:
        by_form.setdefault(form, set()).add(entity_id)
    return [
        TableCollision(work_id=work_id, form=form, entity_ids=tuple(sorted(entity_ids)))
        for form, entity_ids in sorted(by_form.items())
        if len(entity_ids) > 1
    ]


def ambiguous_forms(pairs: Iterable[tuple[str, str]]) -> dict[str, tuple[str, ...]]:
    """Forme -> IDs distincts, uniquement pour les formes ambigues."""

    by_form: dict[str, set[str]] = {}
    for form, entity_id in pairs:
        by_form.setdefault(form, set()).add(entity_id)
    return {
        form: tuple(sorted(entity_ids))
        for form, entity_ids in sorted(by_form.items())
        if len(entity_ids) > 1
    }


def scan_span_collisions(
    work_id: str,
    pairs: Iterable[tuple[str, str]],
    segments: Iterable[tuple[str, int, str]],
    source_language: str,
) -> tuple[list[SpanCollision], dict[str, int]]:
    """Occurrences corpus ou une forme ambigue revendique une etendue exacte.

    `segments` porte `(segment_id, chapter_index, source_text)`. Seules les
    formes ambigues alimentent l'automate ; une forme non ambigue ne peut pas
    produire de collision d'etendue. Retourne les collisions et le nombre
    d'occurrences acceptees par forme ambigue.
    """

    forms = ambiguous_forms(pairs)
    if not forms:
        return [], {}

    automaton = ahocorasick.Automaton()
    for form, entity_ids in forms.items():
        automaton.add_word(form, (form, entity_ids))
    automaton.make_automaton()

    word_boundaries = get_profile(source_language).term_rules.word_boundaries
    collisions: list[SpanCollision] = []
    occurrences: Counter[str] = Counter()
    for segment_id, chapter_index, text in segments:
        for end_idx, (form, entity_ids) in automaton.iter(text):
            start = end_idx - len(form) + 1
            if alias_match_word_bounded(form, word_boundaries=word_boundaries) and not (
                alias_form_word_bounded(text, form, start)
            ):
                continue
            occurrences[form] += 1
            collisions.append(
                SpanCollision(
                    work_id=work_id,
                    segment_id=segment_id,
                    chapter_index=chapter_index,
                    start=start,
                    end=end_idx + 1,
                    form=form,
                    entity_ids=entity_ids,
                )
            )
    return collisions, dict(occurrences)


def measure_work(
    work_id: str,
    source_language: str,
    entities: int,
    alias_rows: Iterable[tuple[str, str, int, str, int]],
    segments: Iterable[tuple[str, int, str]],
    *,
    canonical_forms_not_in_aliases: int = 0,
) -> WorkCollisionReport:
    """Mesure les collisions de table et d'etendue d'une oeuvre."""

    segment_list = list(segments)
    pairs = current_alias_rows(alias_rows)
    table = find_table_collisions(work_id, pairs)
    span, occurrences = scan_span_collisions(work_id, pairs, segment_list, source_language)
    return WorkCollisionReport(
        work_id=work_id,
        source_language=source_language,
        alias_rows=len(pairs),
        distinct_forms=len({form for form, _entity_id in pairs}),
        entities=entities,
        segments=len(segment_list),
        table_collisions=tuple(table),
        span_collisions=tuple(span),
        ambiguous_occurrences=occurrences,
        canonical_forms_not_in_aliases=canonical_forms_not_in_aliases,
    )
