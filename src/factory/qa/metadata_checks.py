"""Deterministic checks of work metadata (E-4).

The title and the author line go through a dedicated LLM step
(`factory.translation.metadata`): their numbers and quantities must survive the
translation, without wrong unit conversion (「万」 = 10,000, never 4,000 for
「四万」). This module reuses the deterministic QA logic (`check_numbers`,
`chinese_to_int` via the language profiles) by building a synthetic segment
of type `title`, without modifying `qa.deterministic`.

It also carries the **deterministic repair** of a wrong quantity: the erroneous
target numeric expression is localized with the same parser (digits, compound
words, ideographic numerals, profile Roman numerals) then replaced by the
formatted source value, without touching the rest of the title. When the repair is
impossible or ambiguous, the caller falls back on the bible decision then on the
source title: never a wrong number.

It also carries the search for the bible decision that governs the title of
the work: an entity of type `title` whose canonical form (or an alias) is the
work title. The metadata step and the export prefer this decision to the
text produced by the model or to `work_metadata`.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal

from factory.context.assembler import Window
from factory.languages import (
    TYPOGRAPHY_REGISTRY,
    LanguageProfile,
    NumberQaRules,
    ProfileStatus,
    chinese_to_int,
    compact_form_key,
    get_profile,
    roman_to_int,
)
from factory.models.bible import Bible, EntityType, TermDecision
from factory.models.ir import Segment, SegmentType, source_hash
from factory.models.qa import DeterministicCheck
from factory.qa.deterministic import (
    ROMAN_RE,
    _composed_values,
    _decimal_sep,
    _digit_values,
    _ideographic_pattern,
    _ideographic_values,
    _roman_values,
    _separator_pat,
    _to_decimal,
    _unit_alternatives,
    _valid_ideographic_grammar,
    _word_number_pattern,
    _word_number_runs,
    check_numbers,
)
from factory.qa.scripts import augment_number_separators, roman_numerals_for_target


def _metadata_window(field: str, source_text: str) -> Window:
    """Minimal synthetic window: a `title` segment carries the source text."""
    segment = Segment(
        id=f"metadata.{field}",
        chapter_index=0,
        index=0,
        source_text=source_text,
        source_hash=source_hash(source_text),
        char_count=len(source_text),
        type=SegmentType.TITLE,
    )
    return Window(work_id="metadata", chapter_index=0, segments=(segment,))


def check_metadata_numbers(
    source_text: str,
    target_text: str,
    source_language: str = "zh-s",
    target_language: str = "fr",
    *,
    field: str = "title",
) -> DeterministicCheck:
    """Verify that the source numbers/quantities appear in the target.

    Reuses `qa.deterministic.check_numbers` (boundaries, source profile graphemes,
    ideographic numerals via `chinese_to_int`, target words/Roman numerals,
    convertible units). A source title without a number always passes:
    the check only judges the conservation of quantities, never the editorial
    quality of the translation.
    """
    window = _metadata_window(field, source_text)
    return check_numbers(
        window,
        {window.segments[0].id: target_text},
        source_language,
        target_language,
    )


@dataclass(frozen=True)
class NumberRepair:
    """Result of a deterministic quantity repair.

    ``repaired`` is false when the target was already consistent, when no
    erroneous numeric expression is localizable, or when the substitution
    was not enough to satisfy the check: the caller then falls back on the
    bible decision or on the source title (never a wrong number).
    """

    text: str
    repaired: bool = False
    details: str = ""


@dataclass(frozen=True)
class _NumberExpression:
    """Numeric expression localized in a target text (value and bounds)."""

    value: Decimal
    start: int
    end: int


def _digit_expressions(
    text: str,
    separators: tuple[str, ...],
    decimal_sep: str,
) -> list[_NumberExpression]:
    """Digit expressions of the target profile, with their bounds."""
    characters = tuple(sep for sep in (*separators, decimal_sep) if sep)
    if not characters:
        return []
    char_class = "".join(re.escape(sep) for sep in characters)
    pattern = re.compile(rf"(?<!\d)\d+(?:[{char_class}]\d+)*(?!\d)")
    group_seps = tuple(sep for sep in separators if sep != decimal_sep)
    strip = _separator_pat(group_seps)
    out: list[_NumberExpression] = []
    for match in pattern.finditer(text):
        token = match.group()
        cleaned = strip.sub("", token) if strip is not None else token
        value = _to_decimal(cleaned, decimal_sep)
        if value is not None:
            out.append(_NumberExpression(value, match.start(), match.end()))
    return out


def _word_expressions(
    text: str, words: dict[str, int]
) -> list[_NumberExpression]:
    """Compound word-number expressions, with their bounds.

    Reuses the pattern and composition of the generic check
    (`_word_number_pattern`, `_composed_values`); only the grouping into runs
    is reproduced to keep the bounds needed for substitution.
    """
    if not words:
        return []
    pattern = _word_number_pattern(tuple(sorted(words, key=len, reverse=True)))
    runs: list[list[tuple[int, int, int]]] = []
    current: list[tuple[int, int, int]] = []
    last_end = -1
    for match in pattern.finditer(text):
        gap = text[last_end : match.start()] if last_end >= 0 else None
        separate = gap is not None and gap.strip(" -") not in ("", "et")
        if separate or not current:
            if current:
                runs.append(current)
            current = []
        current.append((match.start(), match.end(), words[match.group().lower()]))
        last_end = match.end()
    if current:
        runs.append(current)
    out: list[_NumberExpression] = []
    for run in runs:
        values = _composed_values([[value for _start, _end, value in run]])
        if not values:
            continue
        out.append(_NumberExpression(max(values), run[0][0], run[-1][1]))
    return out


def _ideographic_expressions(
    text: str, rules: NumberQaRules
) -> list[_NumberExpression]:
    """Ideographic numerals of the target profile (same grammar as the check)."""
    pattern = _ideographic_pattern(rules)
    if pattern is None:
        return []
    out: list[_NumberExpression] = []
    for match in pattern.finditer(text):
        token = match.group()
        if token in rules.ideographic_stoplist:
            continue
        following = text[match.end() : match.end() + 1]
        if token + following in rules.ideographic_stoplist:
            continue
        if not any(unit in token for unit in rules.ideographic_units):
            continue
        if not any(digit in token for digit in rules.ideographic_digits):
            continue
        if not _valid_ideographic_grammar(token, rules):
            continue
        value = chinese_to_int(token)
        if value is not None and value > 0:
            out.append(_NumberExpression(Decimal(value), match.start(), match.end()))
    return out


def _roman_expressions(text: str) -> list[_NumberExpression]:
    """Canonical Roman numerals of the Latin target, with their bounds."""
    out: list[_NumberExpression] = []
    for match in ROMAN_RE.finditer(text):
        value = roman_to_int(match.group(1))
        if value is not None:
            out.append(_NumberExpression(Decimal(value), match.start(), match.end()))
    return out


def _target_expressions(
    text: str,
    profile: LanguageProfile,
    rules: NumberQaRules,
    separators: tuple[str, ...],
    decimal_sep: str,
    target_language: str,
) -> list[_NumberExpression]:
    """All localizable numeric expressions of the target.

    The order is that of the text; an expression nested in a longer one
    is removed so as never to substitute a fragment of a number.
    """
    expressions = _digit_expressions(text, separators, decimal_sep)
    word_table = rules.words or profile.number_words
    expressions.extend(_word_expressions(text, word_table))
    expressions.extend(_ideographic_expressions(text, rules))
    if roman_numerals_for_target(target_language):
        expressions.extend(_roman_expressions(text))
    expressions.sort(key=lambda expr: (expr.start, -(expr.end - expr.start)))
    kept: list[_NumberExpression] = []
    for expression in expressions:
        if kept and expression.start < kept[-1].end:
            continue
        kept.append(expression)
    return kept


def _format_number(value: Decimal, profile: LanguageProfile) -> str:
    """Format a value in Arabic digits with the target grouping."""
    typography = TYPOGRAPHY_REGISTRY.get(profile.typography)
    if value != value.to_integral_value():
        text = format(value.normalize(), "f")
        decimal_sep = typography.number_decimal_sep if typography is not None else "."
        return text.replace(".", decimal_sep) if decimal_sep != "." else text
    digits = str(abs(int(value)))
    separator = typography.number_thousands_sep if typography is not None else None
    if separator is None:
        separator = " "
    groups: list[str] = []
    while len(digits) > 3:
        groups.insert(0, digits[-3:])
        digits = digits[:-3]
    groups.insert(0, digits)
    sign = "-" if value < 0 else ""
    return sign + separator.join(groups)


def repair_metadata_numbers(
    source_text: str,
    target_text: str,
    source_language: str = "zh-s",
    target_language: str = "fr",
    *,
    field: str = "title",
) -> NumberRepair:
    """Repair a wrong target quantity by substituting the faulty expression.

    When the number check fails, the missing source values and the target
    expressions foreign to these values are paired: if there is
    exactly one missing value and one faulty expression, the latter is
    replaced by the formatted source value (Arabic digits, target grouping),
    the rest of the title being kept (words, chapter range). The
    result is retained only if it satisfies the check again.

    Otherwise the target is returned unchanged, without a repair flag: no
    localizable expression, several ambiguous candidates or insufficient
    substitution. The caller then decides the fallback (bible, then source).
    """
    check = check_metadata_numbers(
        source_text, target_text, source_language, target_language, field=field
    )
    if check.passed:
        return NumberRepair(target_text)
    source_profile = get_profile(source_language)
    target_profile = get_profile(target_language)
    if target_profile.status is ProfileStatus.IDENTITY:
        return NumberRepair(target_text)
    source_rules = source_profile.qa.numbers
    target_rules = target_profile.qa.numbers
    skippable = source_rules.skippable_markers
    source_values = _digit_values(
        source_text,
        augment_number_separators(source_profile),
        _decimal_sep(source_profile),
        skippable,
    )
    source_values |= _ideographic_values(source_text, source_rules, skippable)
    alternatives = (
        _unit_alternatives(source_text, source_rules)
        if source_rules.unit_factors
        else {}
    )
    expressions = _target_expressions(
        target_text,
        target_profile,
        target_rules,
        augment_number_separators(target_profile),
        _decimal_sep(target_profile),
        target_language,
    )
    # Target values exactly like `check_numbers`: the components of a word
    # run count (a source value present in the target must never
    # be seen as missing by the repair).
    target_separators = augment_number_separators(target_profile)
    target_decimal = _decimal_sep(target_profile)
    target_values = _digit_values(target_text, target_separators, target_decimal)
    word_table = target_rules.words or target_profile.number_words
    if word_table:
        target_values |= _composed_values(_word_number_runs(target_text, word_table))
    if roman_numerals_for_target(target_language):
        target_values |= _roman_values(target_text)
    target_values |= _ideographic_values(target_text, target_rules)
    missing: list[Decimal] = []
    for value in source_values:
        if value in target_values:
            continue
        converted = alternatives.get(value)
        if converted is not None and converted & target_values:
            continue
        missing.append(value)
    missing.sort()
    legitimate = set(source_values)
    for converted in alternatives.values():
        legitimate |= converted
    surplus = [
        expression
        for expression in expressions
        if expression.value not in legitimate
    ]
    if len(missing) != 1 or len(surplus) != 1:
        return NumberRepair(target_text)
    replacement = _format_number(missing[0], target_profile)
    expression = surplus[0]
    repaired_text = (
        f"{target_text[:expression.start]}{replacement}{target_text[expression.end:]}"
    )
    recheck = check_metadata_numbers(
        source_text, repaired_text, source_language, target_language, field=field
    )
    if not recheck.passed:
        return NumberRepair(target_text)
    return NumberRepair(
        repaired_text,
        repaired=True,
        details=f"{expression.value} -> {replacement}",
    )


def title_decision(bible: Bible | None, work_title: str) -> TermDecision | None:
    """Bible decision of the work title, if it exists.

    Deterministic match: an entity of type `title` whose canonical form or an
    alias exactly designates the work title (compact key of the variant profile,
    case and spaces not significant depending on the script). The retained
    decision is that of the entity whose canonical form is the longest
    (the most specific), then the smallest decision ID: two nested titles
    are never separated by the database read order.
    """
    if bible is None or not work_title.strip():
        return None
    key = compact_form_key(work_title)
    if not key:
        return None
    decision_by_entity = {d.entity_id: d for d in bible.decisions}
    aliases_by_entity: dict[str, list[str]] = {}
    for alias in bible.aliases:
        aliases_by_entity.setdefault(alias.entity_id, []).append(alias.alias_form)
    matches: list[tuple[int, str, TermDecision]] = []
    for entity in bible.entities:
        if entity.type is not EntityType.TITLE:
            continue
        decision = decision_by_entity.get(entity.id)
        if decision is None or not decision.target_form.strip():
            continue
        forms = [entity.canonical_form, *aliases_by_entity.get(entity.id, [])]
        if any(compact_form_key(form) == key for form in forms):
            matches.append((len(entity.canonical_form), decision.id, decision))
    if not matches:
        return None
    matches.sort(key=lambda item: (-item[0], item[1]))
    return matches[0][2]
