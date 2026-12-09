"""Language-agnostic QA adapter (read-only of `factory.languages`).

`factory/languages.py` remains the single source of profiles: this module only
**composes** its data for the deterministic checks, when the single pair
(source, target) requires a decision that the isolated profile does not carry.
No rule is hardcoded per language pair; everything comes from `get_profile` and
`TYPOGRAPHY_REGISTRY`, read read-only.

Three cross-cutting decisions live here (B-9, multilingual audit):

- **targeted script residual**: a character of the source script is a residual
  only if it does not also belong to the script accepted by the target. `zh->ja`
  therefore does not flag legitimate kanji, `ja->zh` flags only kana, and a
  target of unknown script (`other` profile) makes the check inert - never a
  false positive on an uncovered pair;
- **source quotes**: the source profile set is widened to the quotes
  declared by its `TypographyProfile` (`es`/`ru` guillemets, `en` curly quotes,
  `de` low quotes); the `zh` branch keeps its historical set so as not to change
  `zh->fr`;
- **numbers**: Roman numerals accepted as soon as the target is of Latin script (the
  check no longer depends on the presence of a "number in words" table) and
  Arabic thousands separator U+066C recognized as universal grouping.

`DeterministicCheck` remains pure and deterministic: these helpers only read
immutable profiles.
"""

from __future__ import annotations

import re
from collections.abc import Iterable

from factory.languages import (
    TYPOGRAPHY_REGISTRY,
    LanguageProfile,
    get_profile,
    normalize_language_code,
)
from factory.qa.generic import SCRIPT_FAMILIES, letter_script_family

#: Unambiguous grouping separators (no decimal ambiguity), valid for any profile:
#: U+066C (ARABIC THOUSANDS SEPARATOR). The other separators (thin space,
#: comma, dot) remain driven by the language profile.
UNIVERSAL_NUMBER_SEPARATORS: tuple[str, ...] = ("\u066c",)

#: Quote set historically recognized for a Chinese source (B-9):
#: curly quotes and CJK brackets, **without** the straight quote (behavior
#: `zh->fr` unchanged).
_ZH_SOURCE_QUOTES: tuple[str, ...] = (
    "\u201c",
    "\u201d",
    "\u300c",
    "\u300d",
    "\u300e",
    "\u300f",
)


def _dedup(values: Iterable[str]) -> tuple[str, ...]:
    """Appearance order preserved, duplicates removed (determinism)."""
    return tuple(dict.fromkeys(value for value in values if value))


def is_chinese_language(language: str) -> bool:
    """True for a normalized Chinese code (`zh-s`, `zh-t`, `zh-Hans`, `ZH-S`).

    The test uses the **normalized** code: raw `startswith` let through
    a case or a subtag and changed the quote set.
    """
    normalized = normalize_language_code(language)
    return normalized is not None and normalized.startswith("zh")


def source_dialogue_quotes(source_language: str) -> tuple[str, ...]:
    """Quotes to recognize in the **source** of a dialogue segment.

    The source profile carries its set (`dialog_quotes`); its `TypographyProfile`
    declares a wider one for the language typography. We unite the
    two so as not to miss a Spanish or English dialogue.
    The Chinese branch remains the historical set (non-regression `zh->fr`).
    """
    if is_chinese_language(source_language):
        return _ZH_SOURCE_QUOTES
    profile = get_profile(source_language)
    typography = TYPOGRAPHY_REGISTRY.get(profile.typography)
    quotes = list(profile.dialog_quotes)
    if typography is not None:
        quotes.extend(typography.dialogue_quotes)
    return _dedup(quotes)


def residual_matches(
    pattern: re.Pattern[str],
    text: str,
    target_language: str,
) -> list[str]:
    """Characters of the source script actually residual in the target.

    A match of the source residual pattern is discarded when its script is also
    accepted by the target (`SCRIPT_FAMILIES` of the target profile): the kanji of
    `zh->ja` is legitimate, only the kana of `ja->zh` remains a residual. Target of
    unknown script (`other`): inert check, no character can be
    declared residual without knowing the expected script.
    """
    accepted = SCRIPT_FAMILIES.get(get_profile(target_language).script or "")
    if accepted is None:
        return []
    residual: list[str] = []
    for match in pattern.finditer(text):
        char = match.group(0)
        if letter_script_family(char) not in accepted:
            residual.append(char)
    return residual


def augment_number_separators(profile: LanguageProfile) -> tuple[str, ...]:
    """Grouping separators of the profile, completed with the universals (U+066C)."""
    return _dedup((*profile.number_separators, *UNIVERSAL_NUMBER_SEPARATORS))


def roman_numerals_for_target(target_language: str) -> bool:
    """True if the target is of Latin script (canonical Roman numerals accepted).

    CJK targets or of unknown script do not receive this tolerance: an
    isolated "XII" is not a numbering convention there.
    """
    return get_profile(target_language).script == "latin"
