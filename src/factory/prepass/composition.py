"""Pre-pass, consistency of composite entities (naming plan N4, D-N7/N6).

**Pure detection, without LLM**: "Rusty Lake" and "Rusty Lake Tavern" share a
root -- the tavern is on the lake -- and their target forms must remain
compatible ("Lac Rouille" is a subset of "Taverne du Lac Rouille"). The link is
established mechanically on the existing alias table (Aho-Corasick, invariant 3
-- never vector-based), at the word boundaries of the **source** profile
(``LanguageProfile.term_rules``); the possible inconsistency is compared in
normalized space (`qa.term_check`: ``normalize`` then ``fold`` fallback),
word boundaries of the **target** profile.

The correction is never automatic (D-N7): inconsistencies are injected by ID to
the reviewer (N3) and to the council, which decide. ``qa/deterministic.py`` is
not involved: the check is **upstream, on the bible**, not on the translated
text.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass

from factory.context.alias_index import AliasIndex
from factory.languages import get_profile
from factory.qa.term_check import MatchMode, term_present

#: Version of the injected format (reviewer, council): enters the idempotency
#: key of the review -- changing the rendering replays the review
#: (invariant 6).
COMPOSITE_INPUT_VERSION = 1

#: Word character (source profile word boundaries): letters, digits,
#: underscore -- any alphabetic script included.
_WORD_CHAR = re.compile(r"\w", re.UNICODE)


@dataclass(frozen=True)
class CompositeLink:
    """Composition link: an alias of one entity **contains** the alias of another.

    `entity_long` carries the enclosing entity (`alias_long`),
    `entity_short` the one of the contained alias (`alias_short`) -- never the
    same (internal variants of an entity are not composites), never a plain
    equality (two entities with the same form is a collision, not a
    composition).
    """

    entity_long: str
    entity_short: str
    alias_long: str
    alias_short: str


@dataclass(frozen=True)
class CompositeIssue:
    """Inconsistency: the target form of the composite does not contain that of the component."""

    entity_long: str
    entity_short: str
    alias_long: str
    alias_short: str
    target_long: str
    target_short: str


def _word_bounded(haystack: str, start: int, end: int) -> bool:
    """Word-bounded match: not glued to a larger word ("Han" outside
    "Hannah", "Art" outside "share")."""
    if start > 0 and _WORD_CHAR.match(haystack[start - 1]):
        return False
    return not (end < len(haystack) and _WORD_CHAR.match(haystack[end]))


def find_composites(
    aliases: Iterable[tuple[str, str]], *, source_language: str | None = "zh-s"
) -> list[CompositeLink]:
    """Composition links of the alias table (canonical forms and aliases).

    For each long alias containing the alias **of another entity** (exact
    Aho-Corasick matching, invariant 3), a link `(entity_long, entity_short,
    alias_long, alias_short)`. Word boundaries of the **source** profile
    (`term_rules.word_boundaries`): a script without spaces (CJK) links by
    substring, a Latin script requires that the contained alias not be glued to
    a larger word ("Han" is not a component of "Hannah").

    Input and output are deterministic and stably ordered: links deduplicated,
    sorted `(entity_long, entity_short, alias_long, alias_short)`.
    A form shared by two entities (collision) encloses only one entity in the
    automaton; the collision belongs to the review (N3), not to the
    composition.
    """
    rules = get_profile(source_language).term_rules
    pairs = sorted({(form, entity_id) for form, entity_id in aliases if form})
    index = AliasIndex(pairs)
    links: set[CompositeLink] = set()
    for alias_long, entity_long in pairs:
        for match in index.detect(alias_long):
            if match.entity_id == entity_long or match.form == alias_long:
                continue
            if rules.word_boundaries and not _word_bounded(alias_long, match.start, match.end):
                continue
            links.add(
                CompositeLink(
                    entity_long=entity_long,
                    entity_short=match.entity_id,
                    alias_long=alias_long,
                    alias_short=match.form,
                )
            )
    return sorted(
        links,
        key=lambda link: (
            link.entity_long,
            link.entity_short,
            link.alias_long,
            link.alias_short,
        ),
    )


def _contains(target_short: str, target_long: str, target_language: str | None) -> bool:
    """The target form of the component appears in that of the composite.

    Normalized comparison (`qa.term_check`): `normalize` space with inflections
    of the target profile (`INFLECTABLE`, plurals allowed -- "Lacs Rouilles"
    contains "Lac Rouille"), then `fold` fallback (diacritics and separators --
    "Lac Rouille" is close to "lac rouille"). Word boundaries follow the target
    profile: "Art" is not contained in "Taverne du partage".
    """
    return term_present(
        target_short, target_long, MatchMode.INFLECTABLE, target_language=target_language
    ) or term_present(
        target_short, target_long, MatchMode.PREFERRED, target_language=target_language
    )


def check_composite_consistency(
    links: Iterable[CompositeLink],
    target_forms: Mapping[str, str],
    *,
    target_language: str | None = "fr",
) -> list[CompositeIssue]:
    """Inconsistencies of composite entities, in link order.

    `target_forms`: target forms by entity ID (the reviewed decisions). A side
    without a form (undecided) is not comparable: no finding -- the
    inconsistency is only judged on two settled forms. A consistent pair (the
    component is found in the composite, normalized comparison) is not
    reported.
    """
    issues: list[CompositeIssue] = []
    for link in links:
        target_long = target_forms.get(link.entity_long)
        target_short = target_forms.get(link.entity_short)
        if not target_long or not target_short:
            continue
        if _contains(target_short, target_long, target_language):
            continue
        issues.append(
            CompositeIssue(
                entity_long=link.entity_long,
                entity_short=link.entity_short,
                alias_long=link.alias_long,
                alias_short=link.alias_short,
                target_long=target_long,
                target_short=target_short,
            )
        )
    return issues


def issues_payload(issues: Iterable[CompositeIssue]) -> list[dict[str, str]]:
    """Normalized rendering of the inconsistencies (reviewer, council) -- by ID (D-N3)."""
    return [
        {
            "entite_longue": issue.entity_long,
            "alias_long": issue.alias_long,
            "forme_cible_longue": issue.target_long,
            "entite_courte": issue.entity_short,
            "alias_court": issue.alias_short,
            "forme_cible_courte": issue.target_short,
        }
        for issue in issues
    ]
