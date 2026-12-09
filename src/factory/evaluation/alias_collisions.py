"""Deterministic measurement of residual alias collisions (no LLM).

Definitions used for the counting (frozen before the measurement):

- **table collision**: a same *current* alias form (latest version per
  `(entity_id, alias_form)`, like `factory.db.persist._latest_term_rows`) is
  carried by two or more distinct entity IDs in the same work;
- **span collision**: in a source segment, the exact span `[start, end)` is
  claimed by two or more distinct entity IDs.

Since an ambiguous form is the only way two IDs can claim the same exact span,
the span collision is a subset, observed in the corpus, of the table collision.
The two counters are reported separately. The forms are matched with the
runtime rules (`factory.context.alias_index`): word boundaries per source
profile or per script of the form.

The report keeps only counts, IDs, positions and short alias forms; no segment
text is written.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field

import ahocorasick

from factory.languages import alias_form_word_bounded, alias_match_word_bounded, get_profile


@dataclass(frozen=True)
class TableCollision:
    """A current alias form mapped to several entity IDs."""

    work_id: str
    form: str
    entity_ids: tuple[str, ...]


@dataclass(frozen=True)
class SpanCollision:
    """A corpus occurrence where the exact span is claimed by several IDs."""

    work_id: str
    segment_id: str
    chapter_index: int
    start: int
    end: int
    form: str
    entity_ids: tuple[str, ...]


@dataclass(frozen=True)
class WorkCollisionReport:
    """Measurement result for one work."""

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
    """Latest version per `(entity_id, alias_form)` -> `(alias_form, entity_id)`.

    `rows` carries `(entity_id, alias_form, version, author, id)`. The version
    order follows `factory.db.persist._latest_term_rows`: version, then `human`
    author, then row id. The result is sorted by form then ID, which makes the
    measurement reproducible.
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
    """Current forms carried by at least two distinct entity IDs."""

    by_form: dict[str, set[str]] = {}
    for form, entity_id in pairs:
        by_form.setdefault(form, set()).add(entity_id)
    return [
        TableCollision(work_id=work_id, form=form, entity_ids=tuple(sorted(entity_ids)))
        for form, entity_ids in sorted(by_form.items())
        if len(entity_ids) > 1
    ]


def ambiguous_forms(pairs: Iterable[tuple[str, str]]) -> dict[str, tuple[str, ...]]:
    """Form -> distinct IDs, only for ambiguous forms."""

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
    """Corpus occurrences where an ambiguous form claims an exact span.

    `segments` carries `(segment_id, chapter_index, source_text)`. Only
    ambiguous forms feed the automaton; a non-ambiguous form cannot produce a
    span collision. Returns the collisions and the number of occurrences
    accepted per ambiguous form.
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
    """Measure the table and span collisions of a work."""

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
