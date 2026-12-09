"""Mechanical verification of bible terms (SOTA audit report, C1.5).

Replaces substring search (false positives: "Art" in "partager",
"Secte" in "respect") with **word-boundary** matching, with
three flexibility modes modeled on glossary rules:

- ``exact``       - the decided form, verbatim (except case/spaces/apostrophes);
- ``inflectable`` - ``exact`` + simple inflections, suffixes provided by the
  **target language** profile (`LanguageProfile.term_rules`);
- ``preferred``   - ``inflectable`` + diacritics and separators folding
  (``Methode`` ~ ``Methode``, ``Arc-en-ciel`` ~ ``Arc en ciel``).

All rules come from the target language profile: CJK targets have neither
word boundaries nor inflection (normalized substring), French tolerates
plurals, English simple plurals. No rule is hardcoded per
language pair - the tool translates from any language to any language.

Short tokens carry **plural** inflections when word boundaries allow
("Art" ~ "Arts", "Jeu" ~ "Jeux"); two-character function words
remain strict ("de" != "des").

Also flags **parasitic insertions** (NeTTIT 2026: the right term added without
the wrong one being removed): a **known alias variant** of the entity
(alias table) that is not the decided form reappears outside any
occurrence of that form - e.g. "Daiyu" when the decided form is
"Lin Daiyu". An unknown bare word (common noun: "flower" next to
"Flower of Life") is **never** a parasite.

The per-entity mode (`mode_for`) respects invariant 2: for proper names
(characters, places) the slightest variation is a consistency defect (`exact`);
concepts (items, techniques) tolerate variants and inflections (`preferred`).
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from enum import StrEnum

from factory.languages import TermRules, get_profile
from factory.models.bible import EntityType

# Equivalent separators in `preferred` mode (typographic hyphens).
_SEPARATORS = "\u2010-\u2015\u2212-"

# Minimum length of a short token to carry an inflection: below it
# ("de", "le"...), no inflection - a suffix would create a neighboring function word.
_MIN_SHORT_TOKEN_LEN = 3
# Plural markers accepted on short tokens ("Arts", "Jeux"); a
# single-character non-plural ending (French feminine "e") is
# excluded so as not to fabricate ghost forms ("Arte").
_PLURAL_SINGLE = frozenset({"s", "x"})


class MatchMode(StrEnum):
    EXACT = "exact"
    INFLECTABLE = "inflectable"
    PREFERRED = "preferred"


@dataclass(frozen=True)
class TermMatch:
    """An occurrence of the decided form in the normalized text."""

    form: str
    start: int
    end: int


@dataclass(frozen=True)
class StrayForm:
    """A known alias variant found outside any decided occurrence."""

    core: str
    start: int
    end: int


def normalize(text: str) -> str:
    """Comparison normalization: apostrophes, case, spaces.

    Like the old QA `_normalize` (non-regression), plus the reduction of
    typographic apostrophes.
    """
    text = text.replace("\u2019", "'").replace("\u02bc", "'")
    return re.sub(r"\s+", " ", text).strip().casefold()


def fold(text: str) -> str:
    """`preferred` folding: normalization + diacritics removal and
    separator equalization (hyphens -> spaces)."""
    text = normalize(text)
    text = re.sub(f"[{_SEPARATORS}]", " ", text)
    decomposed = unicodedata.normalize("NFD", text)
    return "".join(c for c in decomposed if not unicodedata.combining(c))


def _suffix_pattern(rules: TermRules, *, plural_only: bool = False) -> str:
    if not rules.inflections:
        return ""
    suffixes = rules.inflections
    if plural_only:
        suffixes = tuple(s for s in suffixes if len(s) > 1 or s in _PLURAL_SINGLE)
        if not suffixes:
            return ""
    escaped = sorted((re.escape(s) for s in suffixes), key=len, reverse=True)
    return f"(?:{'|'.join(escaped)})?"


def _plural_alternate(token: str, rules: TermRules) -> str | None:
    """Plural stem rewrite of a component ("cristal" -> "cristaux")."""
    for ending, replacement in rules.plural_alternations:
        if len(token) > len(ending) and token.endswith(ending):
            return re.escape(token[: -len(ending)] + replacement)
    return None


def _token_pattern(token: str, mode: MatchMode, rules: TermRules) -> str:
    escaped = re.escape(token)
    if mode is MatchMode.EXACT:
        return escaped
    if len(token) >= rules.min_core_len:
        suffix = _suffix_pattern(rules)
        alternate = _plural_alternate(token, rules)
        if alternate is None:
            return escaped + suffix
        return f"(?:{escaped}{suffix}|{alternate})"
    if len(token) >= _MIN_SHORT_TOKEN_LEN and rules.word_boundaries:
        # Usable short token: plural inflections tolerated ("Art"/"Arts",
        # "Jeu"/"Jeux"), never for 2-character function words.
        return escaped + _suffix_pattern(rules, plural_only=True)
    return escaped


def _article_variants(token: str, rules: TermRules) -> list[str]:
    """Contracted surfaces accepted for the first token of a target form.

    A decided form with a definite article ("le Vieux") is recognized in its
    grammatical contraction ("du Vieux", "au Vieux"): the QA contract
    verifies the term, not the French preposition. The bare form of the token is
    carried by `_token_pattern`, never duplicated here.
    """
    variants = [
        surface for head, surface in rules.article_contractions if head == token
    ]
    # Longest alternation first ("de la" before "la").
    variants.sort(key=len, reverse=True)
    return variants


def _phrase_pattern(
    target_form: str, mode: MatchMode, rules: TermRules
) -> re.Pattern[str]:
    prepare = fold if mode is MatchMode.PREFERRED else normalize
    tokens = prepare(target_form).split()
    if not tokens:
        return re.compile(r"(?!)")  # never a match
    first_pattern = _token_pattern(tokens[0], mode, rules)
    contractions = _article_variants(tokens[0], rules)
    if contractions:
        alternatives = [first_pattern, *(re.escape(v) for v in contractions)]
        first_pattern = "(?:" + "|".join(alternatives) + ")"
    rest = [_token_pattern(token, mode, rules) for token in tokens[1:]]
    body = first_pattern + (r"\s+" + r"\s+".join(rest) if rest else "")
    if rules.word_boundaries:
        return re.compile(rf"(?<!\w){body}(?!\w)")
    return re.compile(body)


def _rules_for(target_language: str | None) -> TermRules:
    return get_profile(target_language).term_rules


def find_term(
    target_form: str,
    text: str,
    mode: MatchMode = MatchMode.INFLECTABLE,
    *,
    target_language: str | None = "fr",
) -> TermMatch | None:
    """Return the first occurrence of `target_form` in `text`, or `None`.

    Word-boundary matching (target profile): "Art" does not match
    "partager", "Secte" does not match "respect"; "Lin Daiyu" matches
    "de Lin Daiyu". CJK target: normalized substring, without boundaries.
    """
    rules = _rules_for(target_language)
    prepare = fold if mode is MatchMode.PREFERRED else normalize
    m = _phrase_pattern(target_form, mode, rules).search(prepare(text))
    if m is None:
        return None
    return TermMatch(form=m.group(0), start=m.start(), end=m.end())


def term_present(
    target_form: str,
    text: str,
    mode: MatchMode = MatchMode.INFLECTABLE,
    *,
    target_language: str | None = "fr",
) -> bool:
    """`True` if the decided form appears in `text` according to `mode`."""
    return find_term(target_form, text, mode, target_language=target_language) is not None


def find_stray_forms(
    target_form: str,
    text: str,
    other_forms: tuple[str, ...] = (),
    *,
    target_language: str | None = "fr",
    mode: MatchMode = MatchMode.INFLECTABLE,
    alias_forms: tuple[str, ...] = (),
) -> list[StrayForm]:
    """Parasitic insertions: known alias variants outside the decided form.

    "The right term added, the wrong one not removed": `Secte de Qingyun` is
    present, but the known variant `Qingyun` reappears alone - it is a
    parasite **if `Qingyun` is part of the known aliases of the entity**
    (`alias_forms`, alias table). An unknown bare word (common noun) is never
    flagged: without alias knowledge, no parasite is invented. An
    occurrence covered by the decided form or by another decided form
    (`other_forms`, e.g. "Mont Qingyun") is not a parasite, and an alias
    strictly equal to the decided form neither.

    Normalization and inflections follow the entity `mode`, like
    `term_present`: in `preferred` mode, variants without accent or hyphen
    are folded and therefore covered by the decided form.
    """
    rules = _rules_for(target_language)
    prepare = fold if mode is MatchMode.PREFERRED else normalize
    haystack = prepare(text)
    covered: list[tuple[int, int]] = []
    for form in (target_form, *other_forms):
        for m in _phrase_pattern(form, mode, rules).finditer(haystack):
            covered.append((m.start(), m.end()))

    decided_norm = prepare(target_form)
    strays: list[StrayForm] = []
    seen_spans: set[tuple[int, int]] = set()
    for alias in alias_forms:
        prepared_alias = prepare(alias)
        if not prepared_alias or prepared_alias == decided_norm:
            continue
        for m in _phrase_pattern(alias, mode, rules).finditer(haystack):
            span = (m.start(), m.end())
            if span in seen_spans:
                continue
            if any(m.start() < end and m.end() > start for start, end in covered):
                continue
            seen_spans.add(span)
            strays.append(StrayForm(core=m.group(0), start=m.start(), end=m.end()))
    strays.sort(key=lambda s: (s.start, s.end))
    return strays


def mode_for(entity_type: EntityType | str | None) -> MatchMode:
    """Matching mode per entity type (invariant 2: the bible decides).

    - characters, places: `exact` - proper names do not vary;
    - items, techniques: `preferred` - tolerant concepts (variants, inflections);
    - factions, titles, unknown: `inflectable` - compound common nouns
      ("Sectes de Qingyun").
    """
    if entity_type is None:
        return MatchMode.INFLECTABLE
    value = entity_type.value if isinstance(entity_type, EntityType) else str(entity_type)
    if value in (EntityType.CHARACTER.value, EntityType.PLACE.value):
        return MatchMode.EXACT
    if value in (EntityType.ITEM.value, EntityType.TECHNIQUE.value):
        return MatchMode.PREFERRED
    return MatchMode.INFLECTABLE
