"""Tolerance of short name forms, shared by QA and the audit.

The deterministic QA (`qa.deterministic.check_names`) and the consistency audit
(`audit.arc_audit.check_term_variants`) must apply **the same** rule
when a source segment uses an alias strictly shorter than the
canonical form of the entity. This module hosts the external forms matcher and
the target edge helpers, without dependency on the pipeline or the LLM.

Rule (invariant 2: the bible decides): tolerance opens only if
**all** the matched source forms are strictly shorter than the
canonical form. A contiguous edge (prefix or suffix) of the target form is
then allowed, with at least two full words; a target profile without stopwords
(uncalibrated) or a target with a space-less script (CJK) disables tolerance.
No invented form, no assembly of disjoint tokens.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Sequence

from factory.context.alias_index import AliasMatch
from factory.languages import NameQaRules, form_uses_spaces
from factory.models.bible import Entity, TermDecision
from factory.qa import term_check

#: Unicode alphabetic tokens (letters only) of a target form.
NAME_TOKEN_RE = re.compile(r"[^\W\d_]+", re.UNICODE)

#: Maximum number of tokens of a short run: a "short form" does not extend
#: over a long enumeration; bounds the cost on very long target forms.
SHORT_RUN_MAX_TOKENS = 8


def outermost_match_forms(matches: Sequence[AliasMatch]) -> list[AliasMatch]:
    """Outermost matches, keeping the **form** of each occurrence.

    Same inclusion semantics as `outermost_matches`: only the matches
    **strictly included** in a match of larger span are removed;
    standalone occurrences remain checked, two entities of **equal** span
    on the same span do not remove each other, a partial overlap
    is not an inclusion and is kept. Deduplication by pair
    (entity, form) in order of appearance: the same entity can therefore carry
    several forms in a segment (canonical form **and** short alias).
    """
    kept: list[AliasMatch] = []
    seen: set[tuple[str, str]] = set()
    for match in matches:
        match_len = match.end - match.start
        if any(
            other.end - other.start > match_len
            and other.start <= match.start
            and other.end >= match.end
            for other in matches
        ):
            continue
        key = (match.entity_id, match.form)
        if key not in seen:
            seen.add(key)
            kept.append(match)
    return kept


def outermost_matches(matches: Sequence[AliasMatch]) -> list[str]:
    """Entities of the matches, ignoring the aliases **included** in a longer one.

    Only the matches **strictly included** in a match of larger span
    are removed. Standalone occurrences of the same alias remain checked;
    two entities of **equal** span on the same span do not remove each
    other; a partial overlap is not an inclusion and is kept.
    Deduplication in order of appearance.
    """
    kept: list[str] = []
    seen: set[str] = set()
    for match in outermost_match_forms(matches):
        if match.entity_id not in seen:
            seen.add(match.entity_id)
            kept.append(match.entity_id)
    return kept


def distinctive_tokens(form: str, rules: NameQaRules) -> list[str]:
    """Distinctive tokens of a target form (generic fallback, profile-driven).

    Spaced script: full words outside ``stopwords`` and beyond
    ``min_distinctive_len``; failing that, words of at least two letters. Space-less
    script (CJK): the whole form is the token (the match there is
    already a normalized substring). An unknown profile has neither stopwords nor
    an overridden threshold: the long tokens remain a safe fallback.
    """
    normalized = term_check.normalize(form)
    if not form_uses_spaces(form):
        return [normalized] if normalized else []
    tokens = [
        token
        for token in NAME_TOKEN_RE.findall(normalized)
        if token not in rules.stopwords
    ]
    distinctive = [token for token in tokens if len(token) >= rules.min_distinctive_len]
    if distinctive:
        return distinctive
    return [token for token in tokens if len(token) >= 2]


def short_form_key(form: str) -> str:
    """Compact key of a source form, to compare lengths.

    NFC (equivalent composed/decomposed forms), case folded, diacritics
    removed, then only the alphanumeric characters kept: the variants
    of spacing, hyphen, apostrophe or accentuation of the same name
    share the same key. A strictly shorter alias must also be so on
    this key, otherwise a simple spelling variant would open the tolerance.
    """
    text = unicodedata.normalize("NFC", form).casefold()
    decomposed = unicodedata.normalize("NFD", text)
    return "".join(
        char
        for char in decomposed
        if not unicodedata.combining(char) and char.isalnum()
    )


def is_strict_short_form(source_form: str, canonical_form: str) -> bool:
    """`source_form` is an alias **strictly shorter** than the canonical form.

    Comparison on a compact key (`short_form_key`): case, spaces,
    hyphens, apostrophes, accents and Unicode normalization do not create
    a false length difference. A mention of the full canonical form,
    or of an alias of equal or greater length, does **not** open the
    short form tolerance: recall on explicit mentions of the full name
    remains unchanged.
    """
    short = short_form_key(source_form)
    canonical = short_form_key(canonical_form)
    return 0 < len(short) < len(canonical)


def short_target_runs(target_form: str, rules: NameQaRules) -> list[str]:
    """Contiguous edges (prefix/suffix) of the target form, at least two full words.

    A run is a **literal edge** of the decided form: a contiguous sequence of
    its tokens, prefix or suffix, never an assembly of disjoint tokens nor
    an invented form. It must carry at least two tokens outside ``stopwords``:
    an edge made only of function words is not enough. The internal
    separators (comma, hyphen, apostrophe) are kept by the slice
    of the normalized form. The length of a run is bounded by
    ``SHORT_RUN_MAX_TOKENS``, which also bounds their number (a short form
    does not cover a long enumeration). A target profile without ``stopwords``
    (uncalibrated) or a target form with a space-less script (CJK) produces
    no run: the strict behavior remains in force, no language rule
    is invented.
    """
    normalized = term_check.normalize(target_form)
    if not rules.stopwords or not form_uses_spaces(target_form):
        return []
    tokens = [
        (m.start(), m.end(), m.group(0))
        for m in NAME_TOKEN_RE.finditer(normalized)
    ]
    count = len(tokens)
    if count < 2:
        return []
    runs: list[str] = []
    seen: set[str] = set()
    last_length = min(count - 1, SHORT_RUN_MAX_TOKENS)
    for length in range(2, last_length + 1):
        for start_index in (0, count - length):
            window = tokens[start_index : start_index + length]
            if (
                sum(1 for _, _, token in window if token not in rules.stopwords)
                < 2
            ):
                continue
            run = normalized[window[0][0] : window[-1][1]]
            if run not in seen:
                seen.add(run)
                runs.append(run)
    return runs


def present_short_runs(
    decision: TermDecision,
    entity: Entity | None,
    text: str,
    target_language: str,
    mode: term_check.MatchMode,
    rules: NameQaRules,
    source_forms: Sequence[str],
) -> list[str]:
    """Present short runs, if the source uses only **shorter** aliases.

    The tolerance requires that **all** the matched source forms be
    strictly shorter than the canonical form: a full mention (or
    an alias of equal/greater length) keeps the strict behavior, even
    if a short alias also appears in the segment. **Target** condition: a
    contiguous edge of the decided form (prefix/suffix, at least two full
    words) is present according to the entity's mode. No other tolerance.
    """
    if entity is None or not source_forms:
        return []
    if not all(
        is_strict_short_form(form, entity.canonical_form) for form in source_forms
    ):
        return []
    return [
        run
        for run in short_target_runs(decision.target_form, rules)
        if term_check.term_present(run, text, mode, target_language=target_language)
    ]


def short_alias_present(
    decision: TermDecision,
    entity: Entity | None,
    text: str,
    target_language: str,
    mode: term_check.MatchMode,
    rules: NameQaRules,
    source_forms: Sequence[str],
) -> bool:
    """A short edge of the target form is allowed if the source shortened the name."""
    return bool(
        present_short_runs(
            decision, entity, text, target_language, mode, rules, source_forms
        )
    )

