"""Bible data quality audit (read-only, warnings).

Four defect families explain most of the QA false positives:

1. **alias range vs occurrences** - a dated surface never appears in
   its range, or only outside it;
2. **decision validity vs first occurrence** - the current decision
   only takes effect after the entity's first appearance;
3. **target form script** - the target form borrows letters from a
   script that the target language profile does not expect;
4. **nested alias** - an alias exists only as a substring of a longer
   word (``Han`` in ``Hannah``), never as a standalone word.

No correction is made: the audit **signals**. The linguistic rules
(expected scripts, word boundaries) come exclusively from the
`LanguageProfile`; an unknown profile or one without a declared expectation makes the check
inert instead of inventing a rule.

Bounds: prefiltered forms (`QUALITY_SCAN_FORMS`), segments read
(`QUALITY_SEGMENT_SCAN_CAP`), sampled chapters
(`QUALITY_SAMPLE_CHAPTERS`), issues returned (`QUALITY_MAX_ISSUES`). No source
text is returned by the API; `truncated` signals any bound reached.
"""

from __future__ import annotations

import re
import unicodedata
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass

import ahocorasick
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from factory.context.alias_index import AliasIndex
from factory.db.orm import Chapter, Segment
from factory.languages import (
    SCRIPT_CHAR_CLASSES,
    ProfileStatus,
    alias_form_word_bounded,
    alias_match_word_bounded,
    get_profile,
)
from factory.models.bible import Bible

#: Maximum number of distinct forms prefiltered in SQL (also bounds the
#: number of bound parameters; beyond that, `truncated` is true).
QUALITY_SCAN_FORMS = 200

#: Cap of segments read (one source line at a time, never the whole corpus
#: in memory: batch reading).
QUALITY_SEGMENT_SCAN_CAP = 20000

#: Size of an SQL reading batch.
QUALITY_SCAN_BATCH = 200

#: Maximum number of issues returned (the counts are on the returned list).
QUALITY_MAX_ISSUES = 100

#: Maximum number of chapters cited in a sample.
QUALITY_SAMPLE_CHAPTERS = 5

SEVERITY_WARNING = "warning"

CODE_ALIAS_UNUSED = "alias_unused"
CODE_OCCURRENCE_OUTSIDE_ALIAS_RANGE = "occurrence_outside_alias_range"
CODE_DECISION_STARTS_AFTER_FIRST_USE = "decision_starts_after_first_use"
CODE_TARGET_FORM_FOREIGN_SCRIPT = "target_form_foreign_script"
CODE_ALIAS_NESTED_IN_LONGER_WORD = "alias_nested_in_longer_word"
CODE_TARGET_FORM_EMPTY = "target_form_empty"

#: Return order: the defects that explain a false positive come
#: before the noise of simply unused aliases.
_ISSUE_PRIORITY: dict[str, int] = {
    CODE_DECISION_STARTS_AFTER_FIRST_USE: 0,
    CODE_OCCURRENCE_OUTSIDE_ALIAS_RANGE: 1,
    CODE_TARGET_FORM_FOREIGN_SCRIPT: 2,
    CODE_ALIAS_NESTED_IN_LONGER_WORD: 3,
    CODE_TARGET_FORM_EMPTY: 4,
    CODE_ALIAS_UNUSED: 5,
}


@dataclass(frozen=True)
class QualityIssue:
    """A bible data defect, bounded and readable (no source text)."""

    code: str
    severity: str
    entity_id: str
    canonical_form: str
    target_form: str | None
    alias_form: str | None
    chapter_from: int | None
    chapter_to: int | None
    occurrence_count: int
    sample_chapters: tuple[int, ...]
    message: str


@dataclass(frozen=True)
class QualityReport:
    """Bounded report: issues returned, counters and truncation signal."""

    work_id: str
    issues: list[QualityIssue]
    counts_by_code: dict[str, int]
    counts_by_severity: dict[str, int]
    truncated: bool


@dataclass(frozen=True)
class _FormSpec:
    """A surface searched for an entity (canonical or alias)."""

    form: str
    from_chapter: int | None
    to_chapter: int | None


def _is_letter(char: str) -> bool:
    return unicodedata.category(char).startswith("L")


def _expected_script_pattern(expected_scripts: Iterable[str]) -> re.Pattern[str] | None:
    """Pattern of the letters allowed by the declared scripts (None = inert)."""
    classes = [
        SCRIPT_CHAR_CLASSES[name]
        for name in expected_scripts
        if name in SCRIPT_CHAR_CLASSES
    ]
    if not classes:
        return None
    return re.compile("[" + "".join(classes) + "]")


def foreign_script_chars(target_form: str, expected_scripts: Iterable[str]) -> list[str]:
    """Letters of the target form outside the expected scripts (stable order).

    Digits, spaces, punctuation and symbols are never
    "letters": they do not trigger the check. A profile without a declared
    script returns an empty list (no invented expectation).

    Assumed limitation: the check is on the **script**, not on the language. An
    English Latin form in a French work remains Latin, so is not
    signaled; the audit does not claim to detect a lexical borrowing.
    """
    pattern = _expected_script_pattern(expected_scripts)
    if pattern is None:
        return []
    seen: list[str] = []
    for char in target_form:
        if _is_letter(char) and not pattern.match(char) and char not in seen:
            seen.append(char)
    return seen


def _sample_chapters(chapters: Iterable[int]) -> tuple[int, ...]:
    return tuple(sorted(set(chapters))[:QUALITY_SAMPLE_CHAPTERS])


def _range_label(from_chapter: int | None, to_chapter: int | None) -> str:
    if from_chapter is None and to_chapter is None:
        return "the whole work"
    if from_chapter is None:
        return f"up to chapter {to_chapter}"
    if to_chapter is None:
        return f"from chapter {from_chapter}"
    return f"chapters {from_chapter}-{to_chapter}"


def _within_range(chapter: int, from_chapter: int | None, to_chapter: int | None) -> bool:
    if from_chapter is not None and chapter < from_chapter:
        return False
    return not (to_chapter is not None and chapter > to_chapter)


def _bare_strategy(strategie: str | None) -> str:
    """Bare strategy of a persisted decision (`namer : keep` -> `keep`).

    The council corrections carry the prefix `council : `: they are
    recognized like the namer's decisions (a keep remains a `keep`
    whatever author decided it).
    """
    value = (strategie or "").strip().lower()
    for prefix in ("namer : ", "council : "):
        if value.startswith(prefix):
            value = value[len(prefix) :].strip()
    return value


def _is_identity_like(
    target_form: str, strategie: str | None, canonical_form: str
) -> bool:
    """Target form deliberately identical to the source (`keep`).

    A keep is a traced choice (invariant 2), not a script defect:
    it must never be signaled as a foreign target form. The `keep`
    strategy is recognized (prefix `namer : ` included) and strict equality with
    the canonical form.
    """
    if target_form.strip() == canonical_form.strip():
        return True
    return _bare_strategy(strategie) == "keep"


def _entity_forms(bible: Bible) -> dict[str, dict[str, _FormSpec]]:
    """Forms per entity: canonical first, then aliases (the alias range wins).

    A canonical form without an alias line remains valid over the whole work. If
    an alias line carries the same surface as the canonical one, its range
    applies (same convention as `bible.occurrences`).
    """
    forms: dict[str, dict[str, _FormSpec]] = {}
    for entity in bible.entities:
        if entity.canonical_form:
            forms.setdefault(entity.id, {})[entity.canonical_form] = _FormSpec(
                entity.canonical_form, None, None
            )
    for alias in bible.aliases:
        if not alias.alias_form:
            continue
        forms.setdefault(alias.entity_id, {})[alias.alias_form] = _FormSpec(
            alias.alias_form, alias.from_chapter, alias.to_chapter
        )
    return forms


def _owners_by_form(forms: dict[str, dict[str, _FormSpec]]) -> dict[str, set[str]]:
    owners: dict[str, set[str]] = {}
    for entity_id, entity_forms in forms.items():
        for form in entity_forms:
            owners.setdefault(form, set()).add(entity_id)
    return owners


async def _scan_segments(
    session: AsyncSession,
    work_id: str,
    forms: list[str],
    owners: dict[str, set[str]],
    source_language: str | None,
) -> tuple[
    dict[tuple[str, str], Counter[int]],
    dict[str, Counter[int]],
    Counter[str],
    bool,
]:
    """Bounded sweep of the segments: accepted and raw occurrences.

    Return `(accepted, raw, nested, truncated)`:

    - ``accepted[(entity_id, form)][chapter]``: occurrences accepted by
      the alias automaton (word boundaries included);
    - ``raw[form][chapter]``: raw occurrences (substring), including
      nested ones - material for the nested alias check;
    - ``nested[form]``: raw occurrences refused by the boundary rule.

    The SQL prefilter is bounded; the automaton confirms. Without a form to
    search, no segment is read.
    """
    accepted: dict[tuple[str, str], Counter[int]] = {}
    raw: dict[str, Counter[int]] = {}
    nested: Counter[str] = Counter()
    if not forms:
        return accepted, raw, nested, False

    profile = get_profile(source_language)
    word_boundaries = profile.term_rules.word_boundaries

    index = AliasIndex([(form, "") for form in forms], source_language=source_language)
    automaton = ahocorasick.Automaton()
    for form in forms:
        automaton.add_word(form, form)
    automaton.make_automaton()

    criterion = or_(
        *(Segment.source_text.contains(form, autoescape=True) for form in forms)
    )
    base = (
        select(
            Segment.id.label("segment_id"),
            Segment.source_text.label("source_text"),
            Chapter.index.label("chapter_index"),
        )
        .select_from(Segment)
        .join(Chapter, Segment.chapter_id == Chapter.id)
        .where(Chapter.work_id == work_id, criterion)
        .order_by(Chapter.index, Segment.index, Segment.id)
    )

    truncated = False
    scanned = 0
    while scanned < QUALITY_SEGMENT_SCAN_CAP:
        batch = min(QUALITY_SCAN_BATCH, QUALITY_SEGMENT_SCAN_CAP - scanned)
        rows = (await session.execute(base.limit(batch).offset(scanned))).all()
        if not rows:
            break
        scanned += len(rows)
        for row in rows:
            text = str(row.source_text)
            chapter_index = int(row.chapter_index)
            for match in index.iter_matches(text):
                for entity_id in owners.get(match.form, ()):
                    counts = accepted.setdefault(
                        (entity_id, match.form), Counter()
                    )
                    counts[chapter_index] += 1
            for end, form in automaton.iter(text):
                start = end - len(form) + 1
                raw.setdefault(form, Counter())[chapter_index] += 1
                requires_boundaries = alias_match_word_bounded(
                    form, word_boundaries=word_boundaries
                )
                if requires_boundaries and not alias_form_word_bounded(
                    text, form, start
                ):
                    nested[form] += 1
        if len(rows) < batch:
            break
    if scanned >= QUALITY_SEGMENT_SCAN_CAP:
        more = (
            await session.execute(base.limit(1).offset(QUALITY_SEGMENT_SCAN_CAP))
        ).first()
        truncated = more is not None
    return accepted, raw, nested, truncated


def _first_occurrence_chapters(
    accepted: dict[tuple[str, str], Counter[int]],
) -> dict[str, int]:
    first: dict[str, int] = {}
    for (entity_id, _form), counts in accepted.items():
        if not counts:
            continue
        chapter = min(counts)
        if entity_id not in first or chapter < first[entity_id]:
            first[entity_id] = chapter
    return first


def _build_issues(
    bible: Bible,
    source_language: str | None,
    target_language: str | None,
    forms_by_entity: dict[str, dict[str, _FormSpec]],
    accepted: dict[tuple[str, str], Counter[int]],
    raw: dict[str, Counter[int]],
    nested: Counter[str],
    scanned_forms: set[str],
    shared_forms: set[str],
    absence_reliable: bool,
) -> list[QualityIssue]:
    profile = get_profile(source_language)
    boundaried_source = (
        profile.status is not ProfileStatus.IDENTITY
        and profile.term_rules.word_boundaries
    )
    target_profile = get_profile(target_language)
    decisions = {decision.entity_id: decision for decision in bible.decisions}
    first_occurrence = _first_occurrence_chapters(accepted)

    issues: list[QualityIssue] = []
    for entity in bible.entities:
        decision = decisions.get(entity.id)
        target_form = decision.target_form if decision is not None else None
        entity_forms = forms_by_entity.get(entity.id, {})
        declared_aliases = {
            alias.alias_form for alias in bible.aliases if alias.entity_id == entity.id
        }

        # A truncated sweep does not cover the whole corpus: any
        # absence conclusion ("never in range", "only outside", "always
        # nested") would be a false positive. They are silenced and `truncated` says so.
        for form, spec in (
            sorted(entity_forms.items()) if absence_reliable else ()
        ):
            if form not in declared_aliases or form not in scanned_forms:
                continue
            shared = form in shared_forms
            counts = accepted.get((entity.id, form), Counter())
            accepted_total = sum(counts.values())
            raw_total = sum(raw.get(form, Counter()).values())
            nested_total = nested.get(form, 0)

            if accepted_total == 0 and raw_total == 0:
                issues.append(
                    QualityIssue(
                        code=CODE_ALIAS_UNUSED,
                        severity=SEVERITY_WARNING,
                        entity_id=entity.id,
                        canonical_form=entity.canonical_form,
                        target_form=target_form,
                        alias_form=form,
                        chapter_from=spec.from_chapter,
                        chapter_to=spec.to_chapter,
                        occurrence_count=0,
                        sample_chapters=(),
                        message=(
                            f"Alias '{form}' has no occurrence in "
                            f"{_range_label(spec.from_chapter, spec.to_chapter)}."
                        ),
                    )
                )
                continue
            if (
                not shared
                and accepted_total == 0
                and boundaried_source
                and nested_total > 0
            ):
                issues.append(
                    QualityIssue(
                        code=CODE_ALIAS_NESTED_IN_LONGER_WORD,
                        severity=SEVERITY_WARNING,
                        entity_id=entity.id,
                        canonical_form=entity.canonical_form,
                        target_form=target_form,
                        alias_form=form,
                        chapter_from=spec.from_chapter,
                        chapter_to=spec.to_chapter,
                        occurrence_count=nested_total,
                        sample_chapters=_sample_chapters(raw.get(form, Counter())),
                        message=(
                            f"Alias '{form}' only occurs inside longer words."
                        ),
                    )
                )
                continue
            if accepted_total == 0:
                continue
            inside = {
                chapter: count
                for chapter, count in counts.items()
                if _within_range(chapter, spec.from_chapter, spec.to_chapter)
            }
            # A surface shared by several entities does not allow
            # attributing an out-of-range occurrence to a precise declaration:
            # we abstain rather than signal the wrong entity.
            if not shared and not inside:
                issues.append(
                    QualityIssue(
                        code=CODE_OCCURRENCE_OUTSIDE_ALIAS_RANGE,
                        severity=SEVERITY_WARNING,
                        entity_id=entity.id,
                        canonical_form=entity.canonical_form,
                        target_form=target_form,
                        alias_form=form,
                        chapter_from=spec.from_chapter,
                        chapter_to=spec.to_chapter,
                        occurrence_count=accepted_total,
                        sample_chapters=_sample_chapters(counts),
                        message=(
                            f"Alias '{form}' only occurs outside "
                            f"{_range_label(spec.from_chapter, spec.to_chapter)}."
                        ),
                    )
                )

        if decision is None:
            continue
        first_chapter = first_occurrence.get(entity.id)
        if (
            decision.valid_from_chapter is not None
            and first_chapter is not None
            and decision.valid_from_chapter > first_chapter
        ):
            issues.append(
                QualityIssue(
                    code=CODE_DECISION_STARTS_AFTER_FIRST_USE,
                    severity=SEVERITY_WARNING,
                    entity_id=entity.id,
                    canonical_form=entity.canonical_form,
                    target_form=decision.target_form,
                    alias_form=None,
                    chapter_from=first_chapter,
                    chapter_to=decision.valid_from_chapter,
                    occurrence_count=1,
                    sample_chapters=(first_chapter,),
                    message=(
                        f"Decision is valid from chapter "
                        f"{decision.valid_from_chapter} but the entity first "
                        f"appears in chapter {first_chapter}."
                    ),
                )
            )

        if not decision.target_form.strip():
            issues.append(
                QualityIssue(
                    code=CODE_TARGET_FORM_EMPTY,
                    severity=SEVERITY_WARNING,
                    entity_id=entity.id,
                    canonical_form=entity.canonical_form,
                    target_form=decision.target_form,
                    alias_form=None,
                    chapter_from=None,
                    chapter_to=None,
                    occurrence_count=0,
                    sample_chapters=(),
                    message="Target form is empty.",
                )
            )
            continue

        if _is_identity_like(
            decision.target_form, decision.strategie, entity.canonical_form
        ):
            continue

        foreign = foreign_script_chars(
            decision.target_form, target_profile.expected_scripts
        )
        if foreign:
            issues.append(
                QualityIssue(
                    code=CODE_TARGET_FORM_FOREIGN_SCRIPT,
                    severity=SEVERITY_WARNING,
                    entity_id=entity.id,
                    canonical_form=entity.canonical_form,
                    target_form=decision.target_form,
                    alias_form=None,
                    chapter_from=None,
                    chapter_to=None,
                    occurrence_count=len(foreign),
                    sample_chapters=(),
                    message=(
                        "Target form contains characters outside the expected "
                        f"script(s): {' '.join(foreign)}."
                    ),
                )
            )
    return issues


def _sort_key(issue: QualityIssue) -> tuple[int, str, str, str]:
    return (
        _ISSUE_PRIORITY.get(issue.code, len(_ISSUE_PRIORITY)),
        issue.canonical_form,
        issue.alias_form or "",
        issue.code,
    )


async def audit_bible_quality(
    session: AsyncSession,
    work_id: str,
    source_language: str | None,
    target_language: str | None,
    bible: Bible,
) -> QualityReport:
    """Bounded, read-only audit of the quality of bible data."""
    forms_by_entity = _entity_forms(bible)
    owners = _owners_by_form(forms_by_entity)
    all_forms = sorted({form for forms in forms_by_entity.values() for form in forms})
    scanned = all_forms[:QUALITY_SCAN_FORMS]
    truncated = len(all_forms) > len(scanned)

    accepted, raw, nested, scan_truncated = await _scan_segments(
        session, work_id, scanned, owners, source_language
    )
    truncated = truncated or scan_truncated
    shared_forms = {form for form, forms in owners.items() if len(forms) > 1}

    issues = _build_issues(
        bible,
        source_language,
        target_language,
        forms_by_entity,
        accepted,
        raw,
        nested,
        set(scanned),
        shared_forms,
        not scan_truncated,
    )
    issues.sort(key=_sort_key)
    if len(issues) > QUALITY_MAX_ISSUES:
        issues = issues[:QUALITY_MAX_ISSUES]
        truncated = True

    counts_by_code = dict(Counter(issue.code for issue in issues))
    counts_by_severity = dict(Counter(issue.severity for issue in issues))
    return QualityReport(
        work_id=work_id,
        issues=issues,
        counts_by_code=counts_by_code,
        counts_by_severity=counts_by_severity,
        truncated=truncated,
    )
