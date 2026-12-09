"""Deterministic QA (invariant 5, stage 1): objective checks, without LLM.

Each check returns a `DeterministicCheck` (name, passed, details, suspected
segments). The checks are pure and unit-testable. They cover:
alignment, inline markup, source script residual (filtered by the script of
the target: `zh->ja` does not flag legitimate kanji), length ratio
(three-level policy: measured bounds of the pair, otherwise generic
defaults per source script family with explicit `default` state,
otherwise online estimation beyond `RATIO_ONLINE_MIN_SAMPLES` measured
segments - B-9),
numbers (boundaries, separators per profile + universal Arabic grouping,
ideographic numerals declared by the profile, words - B-9),
bible names, omissions, loops, dialogue punctuation (quotes of the
source profile widened to its typography, output expected according to the
target typography - B-9), T-V address (per target profile).

`segment_ids` carries the stable IDs of the faulty segments (invariant 1): the
targeted repair of `translation/pipeline.py` re-translates them, `details` remains
readable.
"""

from __future__ import annotations

import re
import statistics
import unicodedata
from collections import Counter
from collections.abc import Callable, Iterator, Mapping, Sequence
from decimal import Decimal, InvalidOperation
from functools import lru_cache
from typing import Literal

from factory.bible import short_forms as _short_forms
from factory.bible.short_forms import distinctive_tokens as _distinctive_tokens
from factory.bible.short_forms import outermost_match_forms as _outermost_match_forms
from factory.bible.short_forms import outermost_matches as _outermost_matches
from factory.bible.short_forms import present_short_runs as _present_short_runs
from factory.bible.short_forms import short_alias_present as _short_alias_present
from factory.context.alias_index import AliasIndex, AliasMatch
from factory.context.assembler import (
    Window,
    _address_rules_a_date,
    _alias_visible,
    _aliases_by_entity,
    _decision_by_entity,
    _entity_visible,
    _genders_a_date,
)
from factory.languages import (
    TYPOGRAPHY_REGISTRY,
    GenderRules,
    LanguageProfile,
    NameQaRules,
    NumberQaRules,
    ProfileStatus,
    TermRules,
    chinese_to_int,
    get_profile,
    normalize_language_code,
    ratio_bounds_registry,
    roman_to_int,
)
from factory.models.bible import (
    GENDER_LABELS,
    AddressRule,
    Bible,
    Entity,
    TermDecision,
)
from factory.models.ir import Segment, SegmentType
from factory.models.qa import (
    CheckEvidence,
    CheckSeverity,
    DeterministicCheck,
    RatioCalibration,
)
from factory.models.translation import SceneAnalysis
from factory.qa import term_check
from factory.qa.address_matrix import register_violates, resolve_segment_address
from factory.qa.generic import GenericThresholds, run_generic_checks
from factory.qa.omission import check_omission
from factory.qa.scripts import (
    augment_number_separators,
    is_chinese_language,
    residual_matches,
    roman_numerals_for_target,
    source_dialogue_quotes,
)

# Translated segment types (author_note is kept as-is, not translated).
TRANSLATED_TYPES = {"dialogue", "narration", "poem", "system", "title"}

# Compatibility of the historical private names of this module (unit tests):
# the helpers now live in `factory.bible.short_forms`, shared with
# the audit. The aliases keep the internal surface of `deterministic`.
_NAME_TOKEN_RE = _short_forms.NAME_TOKEN_RE
_SHORT_RUN_MAX_TOKENS = _short_forms.SHORT_RUN_MAX_TOKENS
_is_strict_short_form = _short_forms.is_strict_short_form
_short_form_key = _short_forms.short_form_key
_short_target_runs = _short_forms.short_target_runs

# Length ratio bounds per pair (source, target) and per type. The registry
# is **built from the target profiles** (`QaProfile.ratio.bounds_by_source`,
# `languages.ratio_bounds_registry`): the reference pair `zh->fr` is calibrated
# in the `fr` profile, no pair bound is hardcoded here. Uncalibrated pairs
# use the source script family bounds (`ratio_bounds`).
RATIO_BOUNDS: dict[tuple[str, str], dict[str, tuple[float, float]]] = (
    ratio_bounds_registry()
)
#: Historical generic fallback (`ratio-bounds` probe), independent of any pair.
_DEFAULT_RATIO: tuple[float, float] = (0.5, 3.0)

# Digits with **boundaries** (B-9): `\d` covers ASCII and full width
# (Nd category); the boundaries exclude the substring ("12" now satisfies
# "123" - defect A8 disappears).
NUMBER_RE = re.compile(r"(?<!\d)\d+(?!\d)")
# Decimal numbers (dot or comma), with boundaries: decimal normalization
# compares values ("3,5" == "3.5") without confusing with a grouping
# (removed before, per profile).
DECIMAL_NUMBER_RE = re.compile(r"(?<!\d)(\d+(?:[.,]\d+)?)(?!\d)")
INLINE_TAG_RE = re.compile(r"</?(?:i|b)>|<br/>")

#: **Grouping** separators between digits (w003, w005): "8 000" is a
#: single value whatever the profile, including a Chinese source whose
#: profile only declares the comma. All Unicode **horizontal** whitespace
#: (space, non-breaking U+00A0, narrow no-break U+202F, figure U+2007,
#: ideographic U+3000, tab U+0009, ogham U+1680...) and the invisible
#: separators (U+200B ZWSP, ZWNJ/ZWJ, U+2060 word joiner, U+FEFF BOM) are
#: covered - the export typography can insert one or the other without creating a
#: false positive. **Line breaks** (``\n``, ``\r``, U+2028/U+2029) are
#: deliberately excluded: they are never a thousands grouping, and
#: merging them would turn a real omission into a false negative. The next
#: group must be exactly three digits so as not to merge a
#: space-separated enumeration ("8 9 10").
_GROUP_SEPARATOR_CLASS = (
    r" \t\u00a0\u1680\u2000-\u200a\u202f\u205f\u3000"
    r"\u200b\u200c\u200d\u2060\ufeff"
)
_SPACE_GROUP_RE = re.compile(
    rf"(?<=\d)[{_GROUP_SEPARATOR_CLASS}](?=\d{{3}}(?!\d))"
)

#: Uppercase Latin letters: a number glued to one of them is an
#: **identifier** ("4S", "3D", "5G", "A4"), not a quantity (w003).
#: Lowercase letters are left readable so as not to lose a quantity carrying
#: a glued unit ("100km").
_ASCII_UPPER = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZ")

# **Ideographic** numerals (han/kana scripts) are fully described
# by the `QaProfile.numbers` profiles (digits, units, frozen lexemes): the
# generic check knows no language character, it reads the profile.

# Roman numerals in target (Latin): strict canonical (`roman_to_int`),
# multi-character uppercase only ("XII"; "I" alone = English pronoun,
# useless noise - documented limit knowledge, the Roman "chapter I"
# remains unrecognized on the target side).
ROMAN_RE = re.compile(r"(?<![A-Za-z])([IVXLCDM]{2,})(?![A-Za-z])")


def _check(
    name: str,
    passed: bool,
    details: str | None = None,
    segment_ids: list[str] | None = None,
    severity: CheckSeverity = CheckSeverity.BLOCKING,
    calibration: RatioCalibration | None = None,
    evidence: list[CheckEvidence] | None = None,
) -> DeterministicCheck:
    return DeterministicCheck(
        name=name,
        passed=passed,
        details=details if not passed else None,
        segment_ids=segment_ids or [],
        severity=severity,
        calibration=calibration,
        evidence=evidence or [],
    )


#: Bounded details (B-6, exhaustive collection): `segment_ids` carries **all** the
#: faulty segments, `details` only arbitrates readability (never
#: the repair, which reads `segment_ids`).
_DETAILS_LIMIT = 5

#: Three-level ratio policy (B-9, review 03/12):
#:
#: 1. **calibrated pair** (`RATIO_BOUNDS` present): bounds measured per segment
#:    type, historical behavior unchanged (non-regression zh->fr), state
#:    ``pair``;
#: 2. **uncalibrated pair below the threshold**: generic defaults of the **source
#:    script family** (`LanguageProfile.ratio_bounds`), ``default`` state
#:    explicitly uncalibrated, `warning` only - no pair requires its
#:    own corpus to run;
#: 3. **online estimation**: from `RATIO_ONLINE_MIN_SAMPLES` **measured**
#:    segments in the window (source length floor applied), the window
#:    median refines the bounds (``online`` state, provenance carried
#:    by the check). The threshold is a **refinement** condition, never a
#:    block: below it, the family defaults are kept.
#:
#: The online bounds (`median*0.4 .. median*3.0`, pre-registered 03/12;
#: real dilation observed ~4.5x zh->en and ~6.8x zh->fr) are widened to the
#: family bounds (`min`/`max`) to remain **at least as permissive**.
RATIO_ONLINE_MIN_SAMPLES = 30
RATIO_ONLINE_LOW_FACTOR = 0.4
RATIO_ONLINE_HIGH_FACTOR = 3.0

#: Static floor of the ratio when an alphabetic source is translated into a
#: CJK target (target characters / source characters ~0.25-0.45).
ALPHABETIC_TO_CJK_RATIO_FLOOR = 0.15


def _fragments(parts: list[str]) -> str:
    """Failure fragments joined, bounded to `_DETAILS_LIMIT` + counted remainder."""
    if len(parts) <= _DETAILS_LIMIT:
        return " ; ".join(parts)
    rest = len(parts) - _DETAILS_LIMIT
    return " ; ".join(parts[:_DETAILS_LIMIT]) + f" (+{rest} autre(s))"


def check_alignment(window: Window, translations: dict[str, str]) -> DeterministicCheck:
    """Each segment of the window is translated, same set of IDs, none extra.

    Exhaustive collection (B-6): all missing in `segment_ids`, truncated lists
    in `details`.
    """
    expected = window.segment_ids
    got = list(translations.keys())
    missing = [sid for sid in expected if sid not in translations]
    extra = [sid for sid in got if sid not in set(expected)]
    if missing or extra:
        parts = [f"{sid} : absent" for sid in missing] + [
            f"{sid} : superflu" for sid in extra
        ]
        return _check("alignment", False, _fragments(parts), missing)
    return _check("alignment", True)


def check_inline_tags(window: Window, translations: dict[str, str]) -> DeterministicCheck:
    """The balance of inline markup is preserved (same tokens, same logical positions).

    Exhaustive collection (B-6): all unbalanced segments.
    """
    parts: list[str] = []
    suspects: list[str] = []
    for seg in window.segments:
        if seg.type not in TRANSLATED_TYPES:
            continue
        fr = translations.get(seg.id, "")
        src_tags = Counter(INLINE_TAG_RE.findall(seg.source_text))
        fr_tags = Counter(INLINE_TAG_RE.findall(fr))
        if src_tags != fr_tags:
            suspects.append(seg.id)
            parts.append(f"{seg.id} : source={dict(src_tags)} cible={dict(fr_tags)}")
    if suspects:
        return _check("inline_tags", False, _fragments(parts), suspects)
    return _check("inline_tags", True)


def check_cjk_residual(
    window: Window,
    translations: dict[str, str],
    source_language: str = "zh-s",
    target_language: str = "fr",
) -> DeterministicCheck:
    """No source script character residual in the translation (outside author_note).

    The pattern comes from the **source** profile (`LanguageProfile.residual_re`); each
    match is then filtered by the accepted script of the **target** (`qa.scripts`)
    so as not to flag a legitimate character shared by both scripts
    (`zh->ja`: kanji; `ja->zh`: only kana remain residual). Target of
    unknown script: inert check. Exhaustive collection (B-6): all
    segments with residual.
    """
    profile = get_profile(source_language)
    residual_re = profile.residual_re
    if residual_re is None:
        return _check("cjk_residual", True)
    label = "CJK" if is_chinese_language(source_language) else source_language.upper().replace("-", "_")
    parts: list[str] = []
    suspects: list[str] = []
    for seg in window.segments:
        if seg.type not in TRANSLATED_TYPES:
            continue
        fr = translations.get(seg.id, "")
        matches = residual_matches(residual_re, fr, target_language)
        if matches:
            sample = "".join(matches[:10])
            suspects.append(seg.id)
            parts.append(f"{seg.id} : {len(matches)} {label} résiduels ({sample})")
    if suspects:
        return _check("cjk_residual", False, _fragments(parts), suspects)
    return _check("cjk_residual", True)


def _looks_like_enumeration(text: str, separators: Sequence[str], minimum: int) -> bool:
    """Compact enumeration (list): not prose, no ratio signal.

    The separators come from the target profile (`QaRatioRules`); the generic
    check knows no language punctuation. Three separators or more
    in a short segment suffice to neutralize it (a shopping list does not have
    the dilation of a sentence).
    """
    if not separators or minimum <= 0:
        return False
    return sum(text.count(sep) for sep in separators) >= minimum


def check_ratio(
    window: Window,
    translations: dict[str, str],
    source_language: str = "zh-s",
    target_language: str = "fr",
    *,
    ratio_bounds: Mapping[tuple[str, str], Mapping[str, tuple[float, float]]] | None = None,
) -> DeterministicCheck:
    """The length ratio stays within the effective bounds of the pair.

    B-9, three-level policy (review 03/12):

    - **calibrated pair** (registry built from the target profiles, or
      injected via `ratio_bounds`): bounds measured **per type** of segment,
      historical behavior (non-regression of the reference pair), ``pair`` state.
      Uncalibrated types of the profile (`poem`, `author_note`) are
      **neutralized**: never compared to an invented bound (a mistyped poem
      or a compact list no longer triggers a false positive);
    - **uncalibrated pair, below `RATIO_ONLINE_MIN_SAMPLES` measured segments**:
      **generic** bounds of the source script family
      (`LanguageProfile.ratio_bounds`), ``default`` state explicitly not
      calibrated - advisory signal, never a functional block: no pair
      requires its own corpus to run (`ja->fr` remains `default`);
    - **from the threshold**: **online** bounds derived from the window
      median (`median*0.4 .. median*3.0`), widened to the family bounds
      (`min`/`max`) to remain at least as permissive, ``online`` state with
      provenance.

    `ratio_bounds` allows injecting a calibration registry (tests,
    experiments) without mutating `RATIO_BOUNDS`: the bounds remain configurable and
    deterministic.

    Source length floor (`ratio_min_source_chars`): below the floor,
    a segment is too short to carry a ratio signal (2 hanzi -> 8
    Latin letters explodes without being faulty) - it is neither measured nor flagged,
    and therefore does not count in the online threshold.

    Severity always `warning`: a failure never triggers a rewrite nor
    fails a job.

    Exhaustive collection (B-6): all segments out of bounds.
    """
    registry = RATIO_BOUNDS if ratio_bounds is None else ratio_bounds
    calibrated = registry.get((source_language, target_language))
    if calibrated is None:
        normalized_source = normalize_language_code(source_language)
        normalized_target = normalize_language_code(target_language)
        if normalized_source is not None and normalized_target is not None:
            normalized_key = (normalized_source, normalized_target)
            if normalized_key != (source_language, target_language):
                calibrated = registry.get(normalized_key)
    source_profile = get_profile(source_language)
    target_profile = get_profile(target_language)
    ratio_rules = target_profile.qa.ratio
    floor = source_profile.ratio_min_source_chars
    family_lo, family_hi = source_profile.ratio_bounds
    #: Source script family: provenance carried by the check.
    source_family = source_profile.script or "other"
    # Family bounds are indexed on the source script; a CJK target from
    # an alphabetic source is much shorter in characters
    # (en->zh ~0.25-0.45): widened floor, the window median does the fine tuning.
    if (
        target_profile.script in ("han", "japanese")
        and source_profile.script not in ("han", "japanese")
    ):
        family_lo = min(family_lo, ALPHABETIC_TO_CJK_RATIO_FLOOR)
    measured: list[tuple[Segment, float]] = []
    for seg in window.segments:
        if seg.type not in TRANSLATED_TYPES:
            continue
        if seg.char_count < floor:
            continue
        if seg.type in ratio_rules.uncalibrated_types:
            continue
        if calibrated is not None and seg.type not in calibrated:
            continue
        if _looks_like_enumeration(
            seg.source_text,
            ratio_rules.enumeration_separators,
            ratio_rules.enumeration_min_separators,
        ):
            continue
        fr = translations.get(seg.id, "")
        measured.append((seg, len(fr) / seg.char_count))
    median = statistics.median(ratio for _seg, ratio in measured) if measured else None
    state: Literal["pair", "online", "default"]
    bounds_meta: list[float] | dict[str, list[float]]
    low: float | None = None
    high: float | None = None
    if calibrated is not None:
        state = "pair"
        bounds_meta = {
            seg_type: [lo, hi] for seg_type, (lo, hi) in calibrated.items()
        }
    elif len(measured) >= RATIO_ONLINE_MIN_SAMPLES:
        state = "online"
        assert median is not None
        low = min(family_lo, median * RATIO_ONLINE_LOW_FACTOR)
        high = max(family_hi, median * RATIO_ONLINE_HIGH_FACTOR)
        bounds_meta = [low, high]
    else:
        state = "default"
        low, high = family_lo, family_hi
        bounds_meta = [family_lo, family_hi]
    if not measured:
        return _check(
            "ratio", True, severity=CheckSeverity.WARNING,
            calibration=RatioCalibration(
                state=state,
                samples=0,
                median=None,
                bounds=bounds_meta,
                source_family=source_family,
            ),
        )
    parts: list[str] = []
    suspects: list[str] = []
    checked = 0
    for seg, ratio in measured:
        if calibrated is not None:
            bounds = calibrated.get(seg.type)
            if bounds is None:
                # Type absent from the calibrated profile: neutralized (never the bound
                # of another type - this is the "poem typed narration" defect).
                continue
            checked += 1
            lo, hi = bounds
            bounds_hint = f" hors bornes [{lo}, {hi}]"
            out = ratio < lo or ratio > hi
        elif state == "online":
            assert low is not None and high is not None
            checked += 1
            out = ratio < low or ratio > high
            bounds_hint = (
                f" hors bornes (en ligne [{low:.2f}, {high:.2f}], "
                f"médiane de fenêtre {median:.2f}, n={len(measured)})"
            )
        else:
            assert low is not None and high is not None
            checked += 1
            out = ratio < low or ratio > high
            bounds_hint = (
                f" hors bornes (famille {source_family} [{low}, {high}], "
                "non calibré)"
            )
        if out:
            suspects.append(seg.id)
            parts.append(f"{seg.id} : ratio {ratio:.2f}{bounds_hint}")
    calibration = RatioCalibration(
        state=state,
        samples=checked,
        median=round(median, 4) if median is not None else None,
        bounds=bounds_meta,
        source_family=source_family,
    )
    if suspects:
        return _check(
            "ratio", False, _fragments(parts), suspects,
            severity=CheckSeverity.WARNING,
            calibration=calibration,
        )
    return _check(
        "ratio", True, severity=CheckSeverity.WARNING, calibration=calibration
    )


def _separator_pat(separators: tuple[str, ...]) -> re.Pattern[str] | None:
    """Pattern "separator between two digits" (grouping, B-9) - never decimal."""
    if not separators:
        return None
    joined = "|".join(re.escape(sep) for sep in separators)
    return re.compile(rf"(?<=\d)(?:{joined})(?=\d)")


def _decimal_sep(profile: LanguageProfile) -> str:
    """Decimal separator declared by the profile typography (default ``.``)."""
    typography = TYPOGRAPHY_REGISTRY.get(profile.typography)
    return typography.number_decimal_sep if typography is not None else "."


def _normalize_numeric_token(token: str) -> str:
    """Unicode digits (full width, Arabic-Indic...) -> ASCII digits."""
    out: list[str] = []
    for char in token:
        if char.isdigit():
            try:
                out.append(str(unicodedata.digit(char)))
            except (TypeError, ValueError):
                out.append(char)
        else:
            out.append(char)
    return "".join(out)


def _to_decimal(token: str, decimal_sep: str) -> Decimal | None:
    normalized = _normalize_numeric_token(token)
    if decimal_sep != ".":
        normalized = normalized.replace(decimal_sep, ".")
    normalized = normalized.replace(",", ".")
    if normalized.count(".") > 1:
        return None
    try:
        return Decimal(normalized)
    except (InvalidOperation, ValueError):
        return None


def _near_marker(text: str, start: int, end: int, markers: tuple[str, ...]) -> bool:
    """Does an approximation marker adjoin the number (short window)?"""
    if not markers:
        return False
    head = text[max(0, start - 4) : start]
    tail = text[end : end + 4]
    return any(marker in head or marker in tail for marker in markers)


def _digit_values(
    text: str,
    separators: tuple[str, ...],
    decimal_sep: str = ".",
    skippable: tuple[str, ...] = (),
    *,
    identifier_suffixes: tuple[str, ...] = (),
    skip_alnum_identifiers: bool = False,
) -> set[Decimal]:
    """Arabic/full-width numeric values, normalized and with boundaries.

    The **grouping** separators of the profile (excluding the decimal separator) are
    removed before reading; the universal grouping spaces ("8 000") are
    too; decimals (dot/comma) are normalized to `Decimal`
    ("3,5" == "3.5"). Unicode digits are converted to ASCII.

    `identifier_suffixes` (**source** profile data) removes a number
    immediately followed by an identifier suffix ("11款"); a number glued to
    an **uppercase** Latin letter is an identifier ("4S") and is read only
    if `skip_alnum_identifiers` is requested - never on the target side, where reading
    an identifier does not create a false positive.
    """
    group_seps = tuple(
        sep
        for sep in separators
        if sep != decimal_sep and not sep.isspace()
    )
    pattern = _separator_pat(group_seps)
    cleaned = pattern.sub("", text) if pattern is not None else text
    # The grouping spaces go through the **strict** rule above (three
    # digits), never through the blind removal of the profile: "8 9 10" remains an
    # enumeration, "8 000" a single number.
    cleaned = _SPACE_GROUP_RE.sub("", cleaned)
    values: set[Decimal] = set()
    for match in DECIMAL_NUMBER_RE.finditer(cleaned):
        if _near_marker(cleaned, match.start(), match.end(), skippable):
            continue
        if identifier_suffixes and any(
            cleaned.startswith(suffix, match.end())
            for suffix in identifier_suffixes
        ):
            continue
        if skip_alnum_identifiers and (
            (match.start() > 0 and cleaned[match.start() - 1] in _ASCII_UPPER)
            or (match.end() < len(cleaned) and cleaned[match.end()] in _ASCII_UPPER)
        ):
            continue
        value = _to_decimal(match.group(1), decimal_sep)
        if value is not None:
            values.add(value)
    return values


@lru_cache(maxsize=8)
def _ideographic_pattern_cached(
    digits: frozenset[str], units: frozenset[str]
) -> re.Pattern[str] | None:
    characters = digits | units
    if not characters:
        return None
    return re.compile("[" + re.escape("".join(sorted(characters))) + "]+")


def _ideographic_pattern(rules: NumberQaRules) -> re.Pattern[str] | None:
    """Pattern of the ideographic numerals declared by the profile (empty = none)."""
    return _ideographic_pattern_cached(
        rules.ideographic_digits, rules.ideographic_units
    )


def _valid_ideographic_grammar(token: str, rules: NumberQaRules) -> bool:
    """Well-formed ideographic numeral: two non-zero digits never adjacent.

    In the grammar of structured numerals, two non-zero digits do not
    follow each other ("三七" is not a number); `chinese_to_int` would
    nevertheless add them ("三七二十一" -> 21). These sequences are
    idioms ("不管三七二十一") or juxtapositions, never quantities.
    The explicit zero (零/〇) remains allowed between two digits.
    """
    zeros = frozenset(
        char
        for char in rules.ideographic_digits
        if chinese_to_int(char) == 0
    )
    previous = ""
    for char in token:
        if (
            previous in rules.ideographic_digits
            and previous not in zeros
            and char in rules.ideographic_digits
            and char not in zeros
        ):
            return False
        previous = char
    return True


def _ideographic_values(
    text: str,
    rules: NumberQaRules,
    skippable: tuple[str, ...] = (),
    *,
    skip_identifier_suffixes: bool = False,
) -> set[Decimal]:
    """Structured ideographic numerals via `chinese_to_int` (profile data).

    The digits, units and frozen lexemes come from `QaProfile.numbers`; a
    profile without an ideographic grammar reads nothing. Only numbers carrying
    a unit are read (a bare digit is grammatical in prose). On the
    **source** (`skip_identifier_suffixes`), a numeral glued to an identifier
    suffix ("十一款") is a year/model, not a quantity.
    """
    pattern = _ideographic_pattern(rules)
    if pattern is None:
        return set()
    out: set[Decimal] = set()
    for match in pattern.finditer(text):
        token = match.group()
        if token in rules.ideographic_stoplist:
            continue
        following = text[match.end() : match.end() + 1]
        if token + following in rules.ideographic_stoplist:
            continue
        if skip_identifier_suffixes and any(
            text.startswith(suffix, match.end())
            for suffix in rules.identifier_suffixes
        ):
            continue
        if _near_marker(text, match.start(), match.end(), skippable):
            continue
        if not any(unit in token for unit in rules.ideographic_units):
            continue
        # A bare unit (百姓, 万物, 千里, 十字路口) is lexicalized, not a
        # quantity: a structured numeral carries at least one ideographic
        # digit (三百, 十五, 一万). Bare `百万` remains an assumed FN.
        if not any(digit in token for digit in rules.ideographic_digits):
            continue
        if not _valid_ideographic_grammar(token, rules):
            continue
        value = chinese_to_int(token)
        if value is not None and value > 0:
            out.add(Decimal(value))
    return out


def _unit_alternatives(text: str, rules: NumberQaRules) -> dict[Decimal, set[Decimal]]:
    """Equivalent values of a number carried by a unit of the source profile.

    For each unit (`里` -> 0.5 km), a number preceding it accepts its **raw or
    converted** value: "三千里" satisfies "1,500 km" **or** "3,000 li".
    The dictionary returns `raw value -> {converted values}`; the units and
    the ideographic grammar come from the profile (`NumberQaRules`), the generic
    check knows none of them.
    """
    alternatives: dict[Decimal, set[Decimal]] = {}

    def add(raw: Decimal, converted: Decimal) -> None:
        alternatives.setdefault(raw, set()).add(converted)

    pattern = _ideographic_pattern(rules)
    for unit, factor in rules.unit_factors.items():
        factor_dec = Decimal(str(factor))
        for match in re.finditer(
            rf"(?<!\d)(\d+(?:[.,]\d+)?)\s*{re.escape(unit)}", text
        ):
            value = _to_decimal(match.group(1), ".")
            if value is not None:
                add(value, value * factor_dec)
        if pattern is None:
            continue
        for match in pattern.finditer(text):
            if text[match.end() : match.end() + len(unit)] != unit:
                continue
            token = match.group()
            if token in rules.ideographic_stoplist:
                continue
            if not any(u in token for u in rules.ideographic_units):
                continue
            if not any(digit in token for digit in rules.ideographic_digits):
                continue
            if not _valid_ideographic_grammar(token, rules):
                continue
            ideographic_value = chinese_to_int(token)
            if ideographic_value is not None and ideographic_value > 0:
                add(
                    Decimal(ideographic_value),
                    Decimal(ideographic_value) * factor_dec,
                )
    return alternatives


@lru_cache(maxsize=8)
def _word_number_pattern(keys: tuple[str, ...]) -> re.Pattern[str]:
    return re.compile(
        r"(?<!\w)(" + "|".join(re.escape(word) for word in keys) + r")(?!\w)",
        re.IGNORECASE,
    )


def _word_number_runs(text: str, words: dict[str, int]) -> list[list[int]]:
    """Values of adjacent word-numbers (one per occurrence, text order)."""
    if not words:
        return []
    pattern = _word_number_pattern(tuple(sorted(words, key=len, reverse=True)))
    runs: list[list[int]] = []
    current: list[int] = []
    last_end = -1
    for match in pattern.finditer(text):
        gap = text[last_end : match.start()] if last_end >= 0 else None
        separate = gap is not None and gap.strip(" -") not in ("", "et")
        if separate or not current:
            if current:
                runs.append(current)
            current = []
        current.append(words[match.group().lower()])
        last_end = match.end()
    if current:
        runs.append(current)
    return runs


def _composed_values(runs: list[list[int]]) -> set[Decimal]:
    """Compose the word-number strings (multipliers and additives).

    Generic algorithm on the **profile table**: a word of value >= 1000
    multiplies the accumulated value ("two hundred thousand" = 200,000), a value 100-999
    multiplies the prefix ("three hundred" = 300, "one thousand nine hundred" = 1,900),
    values < 100 add up. Without a table, no number in words is
    produced (fallback: skip, never a false positive).
    """
    out: set[Decimal] = set()
    for values in runs:
        out.update(Decimal(value) for value in values)
        if len(values) < 2:
            continue
        total = 0
        current = 0
        for value in values:
            if value >= 1000:
                current = (current or 1) * value
                total += current
                current = 0
            elif value >= 100:
                current = (current or 1) * value
            else:
                current += value
        out.add(Decimal(total + current))
    return out


def _roman_values(text: str) -> set[Decimal]:
    out: set[Decimal] = set()
    for match in ROMAN_RE.finditer(text):
        value = roman_to_int(match.group(1))
        if value is not None:
            out.add(Decimal(value))
    return out


def check_numbers(
    window: Window,
    translations: dict[str, str],
    source_language: str = "zh-s",
    target_language: str = "fr",
) -> DeterministicCheck:
    """All source numbers appear in the translation (B-9).

    Extraction with **boundaries** on both sides (no more substring: "12"
    no longer satisfies "123"), compared in normalized **numeric values**
    (Unicode digits, profile groupings, universal grouping spaces
    "8 000", decimals). A source whose
    profile declares an **ideographic** numeral grammar carries its
    structured numerals (units 十/百/千/万, via `chinese_to_int`; bare grammatical
    digits excluded); a profile without this grammar reads none. The
    target also satisfies by **words**
    (profile table + generic composition of adjacent strings: "three
    hundred", "two hundred thousand"), by **canonical Roman numerals** ("chapter XII")
    as soon as the target is of Latin script, and by its own numerals if it
    is CJK.

    Safe fallback (QA contract, no language rule in this module):

    - **approximation/idiom/era** markers of the source profile (十几,
      约三百, 九十年代, 二十世纪): the numeral is not an exact quantity -
      ignored; **ordinals** (第三十年) remain read and the target satisfies them
      by its ordinal word table ("the thirtieth year") or by digits;
    - **identifiers** (w003): a number glued to an identifier suffix of the
      source profile ("11款", year/model) or to an uppercase Latin letter
      ("4S", "3D") is not a quantity - ignored on the source side;
    - **ideographic grammar**: a token that juxtaposes two non-zero digits
      ("三七二十一") is an idiom or a juxtaposition, never a
      quantity - `chinese_to_int` would nevertheless add them (21);
    - convertible **units** of the source profile (三千里 -> 3,000 or 1,500): the raw
      **or** converted value satisfies;
    - target without profile (`other`): **inert** check (no number lexicon,
      no false positive);
    - **`warning`** default: a profile activates blocking only through
      `QaProfile.numbers.blocking`.

    Exhaustive collection (B-6): all segments with a missing number.
    """
    source_profile = get_profile(source_language)
    target_profile = get_profile(target_language)
    # Target without profile: "other" (identity) offers no number lexicon
    # nor words; requiring digits would produce false positives on an
    # untooled language. The check is inert, never blocking.
    if target_profile.status is ProfileStatus.IDENTITY:
        return _check("numbers", True, severity=CheckSeverity.WARNING)
    number_rules = target_profile.qa.numbers
    source_number_rules = source_profile.qa.numbers
    severity = (
        CheckSeverity.BLOCKING if number_rules.blocking else CheckSeverity.WARNING
    )
    source_separators = augment_number_separators(source_profile)
    target_separators = augment_number_separators(target_profile)
    source_decimal = _decimal_sep(source_profile)
    target_decimal = _decimal_sep(target_profile)
    word_table = number_rules.words or target_profile.number_words
    parts: list[str] = []
    suspects: list[str] = []
    for seg in window.segments:
        if seg.type not in TRANSLATED_TYPES:
            continue
        fr = translations.get(seg.id, "")
        source_values = _digit_values(
            seg.source_text,
            source_separators,
            source_decimal,
            source_number_rules.skippable_markers,
            identifier_suffixes=tuple(source_number_rules.identifier_suffixes),
            skip_alnum_identifiers=True,
        )
        source_values |= _ideographic_values(
            seg.source_text,
            source_number_rules,
            source_number_rules.skippable_markers,
            skip_identifier_suffixes=True,
        )
        alternatives = (
            _unit_alternatives(seg.source_text, source_number_rules)
            if source_number_rules.unit_factors
            else {}
        )
        target_values = _digit_values(fr, target_separators, target_decimal)
        if word_table:
            target_values |= _composed_values(_word_number_runs(fr, word_table))
        if roman_numerals_for_target(target_language):
            target_values |= _roman_values(fr)
        target_values |= _ideographic_values(fr, number_rules)
        missing = sorted(
            value
            for value in source_values
            if value not in target_values
            and not (alternatives.get(value, set()) & target_values)
        )
        if missing:
            suspects.append(seg.id)
            shown = [str(value) for value in missing[:_DETAILS_LIMIT]]
            parts.append(f"{seg.id} : nombre(s) {shown} absent(s)")
    if suspects:
        return _check(
            "numbers", False, _fragments(parts), suspects, severity=severity
        )
    return _check("numbers", True, severity=severity)


def _outermost_entities(alias_index: AliasIndex, text: str) -> list[str]:
    """Entities present in `text`, ignoring aliases **included** in a longer one.

    A short alias can be nested in the longer name of another entity
    ("垃圾" in "联邦第二十三号特种垃圾处理场"): the inner occurrence
    is not a standalone mention and must not be checked separately, otherwise
    the decided form of the short term (often a common noun translated in the singular)
    would fail the check on a legitimate translation of the long name.
    """
    return _outermost_matches(alias_index.detect(text))


def _drop_compound_embedded_matches(
    matches: Sequence[AliasMatch],
    text: str,
    suffixes: frozenset[str],
) -> list[AliasMatch]:
    """Remove occurrences followed by a nominal suffix of the source script.

    A script without spaces has no word boundary: `小黑` matches in
    `小黑点` although the nickname is not a standalone mention there. The suffixes
    come from the **source** profile (`alias_compound_suffixes`, closed script
    data); a profile without a list leaves the historical behavior unchanged.
    """
    if not suffixes:
        return list(matches)
    kept: list[AliasMatch] = []
    for match in matches:
        following = text[match.end : match.end + 1]
        if following and following in suffixes:
            continue
        kept.append(match)
    return kept


#: Single-character plural endings accepted on a target form of a
#: single token (the French feminine "e" remains excluded: it is not a plural).
_PLURAL_SUFFIX_SINGLE = frozenset({"s", "x"})


def _form_spans(
    form: str,
    text: str,
    target_language: str,
    transform: Callable[[str], str] = term_check.normalize,
) -> list[tuple[int, int]]:
    """Occurrences of a target form in the `transform` normalization space."""
    rules = get_profile(target_language).term_rules
    tokens = transform(form).split()
    if not tokens:
        return []
    body = r"\s+".join(re.escape(token) for token in tokens)
    pattern = re.compile(rf"(?<!\w){body}(?!\w)" if rules.word_boundaries else body)
    return [
        (match.start(), match.end())
        for match in pattern.finditer(transform(text))
    ]


def _plural_suffixes(rules: TermRules) -> tuple[str, ...]:
    """Plural endings of the target profile (`s`/`x`, `es`...), without the "e"."""
    return tuple(
        suffix
        for suffix in rules.inflections
        if len(suffix) > 1 or suffix in _PLURAL_SUFFIX_SINGLE
    )


def _plural_pattern(token: str, rules: TermRules) -> re.Pattern[str] | None:
    suffixes = _plural_suffixes(rules)
    if not suffixes:
        return None
    escaped = sorted((re.escape(suffix) for suffix in suffixes), key=len, reverse=True)
    return re.compile(
        rf"(?<!\w){re.escape(token)}(?:{'|'.join(escaped)})?(?!\w)"
    )


def _single_token_plural_present(
    target_form: str,
    text: str,
    target_language: str,
    other_forms: Sequence[str] = (),
) -> bool:
    """Is the **plural** of a single-token target form present?

    Narrow fallback of the `names` check (w003): a common term decided in the
    singular ("Charognard") rendered in the plural ("charognards") is a
    morphological inflection, not a name variant. The tolerance is bounded:

    - a **single** alphabetic token ("Charognard" yes, "le Vieux" no) -
      a compound proper name remains strict, so a really absent `le Vieux`
      remains flagged;
    - only the **plural** endings of the target profile (`s`/`x`, `es`...),
      never the gender inflection;
    - an occurrence **covered by the decided form of another entity**
      ("déchets" in the site name) is not a trace of the term; all
      occurrences are examined, a free occurrence suffices;
    - coverage is tested in **and** `preferred` normalization
      (accents/hyphens), to follow the other forms whatever their
      policy;
    - targets with a script without spaces (CJK) or profile without inflection: inert.

    It does not replace the strict attempts (full form, synonyms, distinctive
    tokens), which remain tried first.
    """
    rules = get_profile(target_language).term_rules
    if not rules.word_boundaries or not rules.inflections:
        return False
    if len(term_check.normalize(target_form).split()) != 1:
        return False
    for transform in (term_check.normalize, term_check.fold):
        tokens = transform(target_form).split()
        if len(tokens) != 1 or not tokens[0].isalpha():
            continue
        pattern = _plural_pattern(tokens[0], rules)
        if pattern is None:
            continue
        text_t = transform(text)
        covered = [
            span
            for form in other_forms
            for span in _form_spans(form, text_t, target_language, transform)
        ]
        for match in pattern.finditer(text_t):
            if not any(
                match.start() < end and match.end() > start
                for start, end in covered
            ):
                return True
    return False


def _name_present(
    decision: TermDecision,
    entity: Entity | None,
    text: str,
    target_language: str,
    rules: NameQaRules,
    source_forms: Sequence[str] = (),
    other_forms: Sequence[str] = (),
) -> bool:
    """The decided form, a declared synonym or a distinctive token is present.

    The full form respects the entity mode (strict proper names,
    tolerant concepts); the token fallback accepts **short forms**
    ("Daiyu" for "Lin Daiyu") and, when the entity mode allows it
    (`INFLECTABLE`/`PREFERRED`), the inflections declared by the profile
    (`TermRules.inflections`). Synonyms are admitted only if they are
    declared by the profile - never guessed. A **plural** of a single-token target
    form is admitted even in `EXACT` mode ("Charognard" ->
    "charognards", w003): it is an inflection, not a name variant; a compound
    proper name keeps the strict mode.

    **Short alias tolerance** (measured FP, `w001.c0001`): if **all** the
    matched source forms are aliases **strictly shorter** than the
    canonical form of the entity, a contiguous edge of the target form carrying at
    least two full words is admitted ("Li Yao" for "Li Yao le Vautour").
    A mention of the full canonical name or of an alias of equal or greater
    length keeps the strict behavior, even if a short alias appears
    also in the segment; the edge must be literal (no invented form)
    and never composed of only function words. The full form, the synonyms and
    the distinctive tokens remain tried **first**. A target profile without
    ``stopwords`` (uncalibrated) or a target with a script without spaces (CJK) does not
    produce any run: the tolerance is then disabled.
    """
    mode = term_check.mode_for(entity.type if entity is not None else None)
    if term_check.term_present(
        decision.target_form, text, mode, target_language=target_language
    ):
        return True
    for synonym in rules.synonyms.get(decision.target_form, ()):
        if term_check.term_present(
            synonym,
            text,
            term_check.MatchMode.INFLECTABLE,
            target_language=target_language,
        ):
            return True
    # The distinctive token keeps the **entity mode**: a strict proper name
    # (`EXACT`) is not satisfied by a plural nor by a common word of another
    # entity; an inflective entity (`INFLECTABLE`) accepts the profile inflections.
    token_mode = (
        term_check.MatchMode.EXACT
        if mode is term_check.MatchMode.EXACT
        else term_check.MatchMode.INFLECTABLE
    )
    for token in _distinctive_tokens(decision.target_form, rules):
        if term_check.term_present(
            token,
            text,
            token_mode,
            target_language=target_language,
        ):
            return True
    # Plural of a common term decided in the singular ("charognards"): morphological
    # inflection bounded to a single-token target form (w003). A compound proper
    # name ("le Vieux") remains strict.
    if mode is term_check.MatchMode.EXACT and _single_token_plural_present(
        decision.target_form, text, target_language, other_forms
    ):
        return True
    return _short_alias_present(
        decision, entity, text, target_language, mode, rules, source_forms
    )


def _present_generic_tokens(
    decision: TermDecision,
    entity: Entity | None,
    text: str,
    target_language: str,
    mode: term_check.MatchMode,
    rules: NameQaRules,
    source_forms: Sequence[str],
) -> list[str]:
    """Generic tokens of the decided form present, if the source generalized.

    A bare generic term ("联邦" for "星耀联邦") must not require the complete
    **specific** variant: when **all** the matched source forms
    are strictly shorter than the canonical form, a distinctive token of the
    decided form present in the target is an admitted trace.
    These tokens cover the alias variants they contain during the check
    of parasitic insertions ("la Fédération" for "Fédération de Xingyao"),
    instead of flagging them wrongly. A mention of the full canonical form
    or of an alias of equal/greater length keeps the strict behavior.
    """
    if entity is None or not source_forms:
        return []
    if not all(
        _is_strict_short_form(form, entity.canonical_form) for form in source_forms
    ):
        return []
    return [
        token
        for token in _distinctive_tokens(decision.target_form, rules)
        if term_check.term_present(
            token, text, mode, target_language=target_language
        )
    ]


def check_names(
    window: Window,
    translations: dict[str, str],
    bible: Bible,
    alias_index: AliasIndex,
    target_language: str = "fr",
    *,
    source_language: str | None = None,
) -> DeterministicCheck:
    """The bible terms present in the source appear in the translation.

    **Dated view** (invariant 3): only the decisions and aliases visible at the
    chapter of the window count (`_decision_by_entity`, `_aliases_by_entity`,
    `_alias_visible`) - a future alias does not trigger a check, an entity
    not revealed neither. The matcher applies the **longest/outermost**
    rule (`_outermost_match_forms`): an alias nested in a longer name is
    not a standalone mention.

    Matching by `qa.term_check` (word boundaries + inflections according to the
    target language profile, never blind substring): "Secte" does not match
    "respect"; "Lin Daiyu" matches "de Lin Daiyu". **Generic** fallback
    on the distinctive tokens of the target form (short forms, declared
    plurals) and synonyms declared by the profile (`QaProfile.names`) - no
    language rule in this module. The **plural** of a single-token target form is
    admitted even for a proper name (`Charognard` -> `charognards`,
    w003): morphological inflection, not a variant; compound forms remain
    strict (`le Vieux` absent remains flagged). Parasitic insertions (good
    term added + **known alias** variant not removed) are flagged at the
    same pass - an unknown bare word (common noun) is never a parasite.
    Exhaustive collection (B-6): all faulty segments, first failure per
    segment in `details`.
    Each localized failure carries a **short proof** (`evidence`): decided target
    form (`expected`) and, for a parasite, token actually found (`found`);
    never the whole segment.

    **CJK limit**: a script without spaces has no word boundary. The
    matcher first removes the aliases **nested in a longer bible alias**,
    then, when the source profile declares its nominal suffixes
    (`alias_compound_suffixes`), the occurrences followed by such a suffix
    (`小黑` in `小黑点` forms another word, not a standalone mention). A
    suffix unknown to the profile leaves the historical limit: a short alias can
    still match inside a word absent from the bible.

    **Short alias tolerance** (measured FP on `w001.c0001`): the matcher keeps
    now the **form** of each outer occurrence (`_outermost_match_forms`)
    and not only the entity. When **all** the matched source forms are
    aliases **strictly shorter** than the canonical form of the entity
    ("李耀" for "秃鹫李耀"), a contiguous edge of the target form carrying at
    least two full words is admitted ("Li Yao" for "Li Yao le Vautour"):
    literal prefix or suffix, never an invented form, never a run of
    only function words, and only according to the entity mode and the
    boundaries/inflections of the target profile. A mention of the **complete**
    canonical form or of an alias not strictly shorter keeps the
    strict behavior (full form or distinctive token >= threshold), even if a short
    alias also appears in the segment. The admitted run covers the alias
    variants it contains during the check of parasitic insertions (a
    Latin source "Li" rendered "Li Yao" is not a parasite). The tolerance
    is disabled for a target profile without ``stopwords`` (uncalibrated) and for
    a target with a script without spaces (CJK), where the strict behavior remains in
    force. It remains `warning`: it reduces a false positive without hardening the
    check.

    `warning` **since the `probe_names` probe (J2-bis, 30/10)**: FPs measured at
    **57%** on the published translations of wpilot (13% wwitness), recall 99/89%
    on altered forms - beyond the 5% of doctrine section 2.2, a failure of this
    check does not deserve automatic rewriting: it signals, the human
    arbitrates. Promotion to `blocking` requires an `ok` probe verdict.
    """
    chapter_index = window.chapter_index
    decision_by_entity = _decision_by_entity(bible, chapter_index)
    entity_by_id = {e.id: e for e in bible.entities}
    decided_forms = tuple(d.target_form for d in decision_by_entity.values())
    alias_forms_by_entity = _aliases_by_entity(bible, chapter_index)
    name_rules = get_profile(target_language).qa.names
    #: Nominal suffixes of the source script (profile data): an occurrence
    #: of alias followed by a suffix forms another word, not a standalone mention.
    source_suffixes = (
        get_profile(source_language).alias_compound_suffixes
        if source_language is not None
        else frozenset()
    )
    # Dated visibility: canonical form + alias, entity revealed at the chapter.
    entity_visible = {
        entity_id: _entity_visible(entity, chapter_index)
        for entity_id, entity in entity_by_id.items()
    }
    visible_forms: dict[tuple[str, str], bool] = {
        (entity.id, entity.canonical_form): entity_visible[entity.id]
        for entity in bible.entities
    }
    for alias in bible.aliases:
        visible_forms[(alias.entity_id, alias.alias_form)] = (
            entity_visible.get(alias.entity_id, True)
            and _alias_visible(alias, chapter_index)
        )
    parts: list[str] = []
    suspects: list[str] = []
    evidence: list[CheckEvidence] = []
    seen_evidence: set[tuple[str, str, str, str | None]] = set()

    def add_evidence(item: CheckEvidence) -> None:
        key = (item.segment_id, item.kind, item.expected or "", item.found)
        if key not in seen_evidence:
            seen_evidence.add(key)
            evidence.append(item)

    for seg in window.segments:
        if seg.type not in TRANSLATED_TYPES:
            continue
        fr = translations.get(seg.id, "")
        seg_failure: str | None = None
        matches = [
            match
            for match in _drop_compound_embedded_matches(
                alias_index.detect(seg.source_text),
                seg.source_text,
                source_suffixes,
            )
            if entity_visible.get(match.entity_id, True)
            and visible_forms.get((match.entity_id, match.form), True)
        ]
        forms_by_entity: dict[str, list[str]] = {}
        for match in _outermost_match_forms(matches):
            forms_by_entity.setdefault(match.entity_id, []).append(match.form)
        for entity_id, source_forms in forms_by_entity.items():
            decision = decision_by_entity.get(entity_id)
            if decision is None:
                continue
            entity = entity_by_id.get(entity_id)
            mode = term_check.mode_for(entity.type if entity is not None else None)
            others = tuple(f for f in decided_forms if f != decision.target_form)
            if not _name_present(
                decision,
                entity,
                fr,
                target_language,
                name_rules,
                source_forms,
                others,
            ):
                seg_failure = seg_failure or (
                    f"{seg.id} : terme de bible « {decision.target_form} » absent"
                )
                add_evidence(
                    CheckEvidence(
                        segment_id=seg.id,
                        kind="missing",
                        expected=decision.target_form,
                    )
                )
                continue
            # A legitimate short run also covers the alias variants it
            # contains: otherwise, a Latin source (alias "Li" in the target
            # "Li Yao") would be flagged as a parasitic insertion although the
            # name is rendered by its short form.
            covered_short = _present_short_runs(
                decision, entity, fr, target_language, mode, name_rules, source_forms
            )
            # An admitted bare generic must not be flagged as a parasitic
            # insertion: the distinctive tokens already present cover the
            # generic alias variant they contain.
            covered_generic = _present_generic_tokens(
                decision, entity, fr, target_language, mode, name_rules, source_forms
            )
            strays = term_check.find_stray_forms(
                decision.target_form,
                fr,
                (*others, *covered_short, *covered_generic),
                target_language=target_language,
                mode=mode,
                alias_forms=tuple(alias_forms_by_entity.get(entity_id, ())),
            )
            if strays:
                sample = ", ".join(s.core for s in strays[:3])
                seg_failure = seg_failure or (
                    f"{seg.id} : insertion parasite « {sample} » à côté de « {decision.target_form} »"
                )
                for stray in strays:
                    add_evidence(
                        CheckEvidence(
                            segment_id=seg.id,
                            kind="stray",
                            expected=decision.target_form,
                            found=stray.core,
                        )
                    )
        if seg_failure is not None:
            suspects.append(seg.id)
            parts.append(seg_failure)
    if suspects:
        return _check(
            "names", False, _fragments(parts), suspects,
            severity=CheckSeverity.WARNING,
            evidence=evidence,
        )
    return _check("names", True, severity=CheckSeverity.WARNING)


def check_loops(window: Window, translations: dict[str, str]) -> DeterministicCheck:
    """No loop: two distinct segments do not share the same translation.

    Exhaustive collection (B-6): all repeated segments.
    """
    seen: dict[str, str] = {}
    parts: list[str] = []
    suspects: list[str] = []
    for seg in window.segments:
        if seg.type not in TRANSLATED_TYPES:
            continue
        fr = translations.get(seg.id, "").strip()
        if not fr:
            continue
        if fr in seen and seen[fr] != seg.source_text:
            suspects.append(seg.id)
            parts.append(f"{seg.id} : traduction identique à {seen[fr]}")
        else:
            seen.setdefault(fr, seg.source_text)
    if suspects:
        return _check(
            "loops", False, _fragments(parts), suspects,
            severity=CheckSeverity.WARNING,
        )
    return _check("loops", True, severity=CheckSeverity.WARNING)


def _target_dialogue_quotes(target_language: str) -> tuple[str, ...]:
    """Quotes accepted in target: `TypographyProfile` of the **target language**
    (B-9/E-1). Target without a registered typography profile: empty - the check
    is inert ("any target" is not a convention)."""
    profile = get_profile(target_language)
    typography = TYPOGRAPHY_REGISTRY.get(profile.typography)
    if typography is None:
        return ()
    return typography.dialogue_quotes


def check_dialogue_punctuation(
    window: Window,
    translations: dict[str, str],
    source_language: str = "zh-s",
    target_language: str = "fr",
) -> DeterministicCheck:
    """Source dialogues containing typographic quotes keep some in the output.

    **Source** quotes: source profile set widened to its
    `TypographyProfile` (`qa.scripts.source_dialogue_quotes` - `es`/`ru` guillemets,
    `en` curly quotes, `de` low quotes; historical `zh` branch). Expected quotes on the
    **target** side: those of the target `TypographyProfile` (B-9/E-1: `fr`, `en`,
    `es`, `de`, `it`, `ru`, `pt`, `ja`, `zh`, `ko`; historical coverage
    `"`/`«` + `"` for `fr`/`none`). Target without a registered typography
    profile: inert check. Exhaustive collection (B-6): all dialogues
    without quotes in the output.
    """
    src_quote_chars = source_dialogue_quotes(source_language)
    dst_quote_chars = _target_dialogue_quotes(target_language)
    if not dst_quote_chars:
        # No conventions declared for this target: the check is
        # **inert** (passed), never an invented quote set (B-9: the
        # other languages await their E-1 profiles).
        return _check("dialogue_punctuation", True)
    parts: list[str] = []
    suspects: list[str] = []
    for seg in window.segments:
        if seg.type != "dialogue":
            continue
        fr = translations.get(seg.id, "")
        has_src_quotes = any(q in seg.source_text for q in src_quote_chars)
        has_dst_quotes = any(q in fr for q in dst_quote_chars)
        if has_src_quotes and not has_dst_quotes:
            suspects.append(seg.id)
            parts.append(f"{seg.id} : dialogue sans guillemets en sortie")
    if suspects:
        return _check("dialogue_punctuation", False, _fragments(parts), suspects)
    return _check("dialogue_punctuation", True)


def _scene_pairs(scene: SceneAnalysis, bible: Bible) -> dict[str, set[tuple[str, str]]]:
    """**Directed** pairs (speaker, addressee) per segment, resolved via the alias table.

    The address matrix is editorial and **directed** (`AddressRule.entity_a` =
    speaker, `entity_b` = addressee): two symmetric pairs (A->B "tu",
    B->A "vous") must remain distinct. Resolution by alias, never by LLM
    at runtime; the ID order is that of the rule, never sorted.
    """
    forms: dict[str, set[str]] = {}
    for entity in bible.entities:
        forms.setdefault(entity.canonical_form, set()).add(entity.id)
    for alias in bible.aliases:
        forms.setdefault(alias.alias_form, set()).add(alias.entity_id)
    pairs: dict[str, set[tuple[str, str]]] = {}
    for speaker in scene.speakers:
        if speaker.addressed_to is None:
            continue
        for entity_a in forms.get(speaker.entity, set()):
            for entity_b in forms.get(speaker.addressed_to, set()):
                if entity_a != entity_b:
                    pairs.setdefault(speaker.segment_id, set()).add(
                        (entity_a, entity_b)
                    )
    return pairs


def _tu_vous_violates(rule: AddressRule, text: str, markers: dict[str, re.Pattern[str]]) -> bool:
    tu = markers.get("tu")
    vous = markers.get("vous")
    has_tu = bool(tu and tu.search(text))
    has_vous = bool(vous and vous.search(text))
    if rule.form == "tu":
        return has_vous and not has_tu
    if rule.form == "vous":
        return has_tu and not has_vous
    return False


def check_tu_vous(
    window: Window,
    translations: dict[str, str],
    bible: Bible,
    alias_index: AliasIndex,
    target_language: str = "fr",
    *,
    scene: SceneAnalysis | None = None,
    source_language: str = "zh-s",
) -> DeterministicCheck:
    """T-V check per segment, **directed** dated rules and scene attribution.

    The address matrix is **editorial** data (pre-pass then human
    decisions): the check **reads** it via `_address_rules_a_date` (last
    version at date, without modifying it) and applies it **in the direction**
    speaker -> addressee. Two symmetric pairs therefore do not contaminate each other.

    Without a scene, the fallback goes through `qa.address_matrix.resolve_segment_address`:
    the explicit source register (`你`/`您`) decides first, otherwise the
    direction is assigned by the dialogue structure and **only** the rule
    speaker -> addressee applies; if it remains ambiguous, the segment is not
    judged. Applying both directions at once made any output faulty and
    made the repair rounds oscillate (finding w004).
    All faulty segments are collected.
    """
    profile = get_profile(target_language)
    if profile.politeness is None:
        return _check("tu_vous", True, severity=CheckSeverity.WARNING)
    markers = profile.politeness.markers
    present = alias_index.entities_in(window.text)
    rules = _address_rules_a_date(bible, present, window.chapter_index)
    if not rules:
        return _check("tu_vous", True, severity=CheckSeverity.WARNING)

    entities = {entity.id: entity for entity in bible.entities}

    def _label(entity_a_id: str, entity_b_id: str) -> str:
        entity_a = entities.get(entity_a_id)
        entity_b = entities.get(entity_b_id)
        return (
            f"{entity_a.canonical_form if entity_a else entity_a_id}"
            f"↔{entity_b.canonical_form if entity_b else entity_b_id}"
        )

    failures: list[tuple[str, str, str]] = []
    if scene is not None and scene.speakers:
        pairs = _scene_pairs(scene, bible)
        for segment in window.segments:
            if segment.id not in translations:
                continue
            segment_pairs = pairs.get(segment.id, set())
            for rule in rules:
                if (rule.entity_a, rule.entity_b) not in segment_pairs:
                    continue
                if not _tu_vous_violates(rule, translations[segment.id], markers):
                    continue
                failures.append(
                    (segment.id, _label(rule.entity_a, rule.entity_b), rule.form)
                )
    else:
        source_suffixes = get_profile(source_language).alias_compound_suffixes
        for segment in window.segments:
            if segment.id not in translations:
                continue
            segment_entities = {
                match.entity_id
                for match in _drop_compound_embedded_matches(
                    alias_index.detect(segment.source_text),
                    segment.source_text,
                    source_suffixes,
                )
            }
            applicable = [
                rule
                for rule in rules
                if {rule.entity_a, rule.entity_b}.issubset(segment_entities)
            ]
            if not applicable:
                continue
            resolved = resolve_segment_address(
                segment.source_text,
                applicable,
                alias_index,
                source_language,
                infer_direction=segment.type == SegmentType.DIALOGUE,
            )
            if resolved is None:
                continue
            expected, speaker, addressee = resolved
            if not register_violates(expected, translations[segment.id], markers):
                continue
            if speaker is not None and addressee is not None:
                label = _label(speaker, addressee)
            else:
                label = _label(applicable[0].entity_a, applicable[0].entity_b)
            failures.append((segment.id, label, expected))
    if not failures:
        return _check("tu_vous", True, severity=CheckSeverity.WARNING)
    segment_ids = list(dict.fromkeys(segment_id for segment_id, _label, _form in failures))
    details = _fragments(
        [
            f"{segment_id} : {label} : registre « {form} » attendu"
            for segment_id, label, form in failures
        ]
    )
    return _check("tu_vous", False, details, segment_ids, severity=CheckSeverity.WARNING)


#: Opposite genders for the agreement check (C-4): only the masculine/feminine
#: pair carries an observable contrast in target.
_OPPOSITE_GENDER = {"masculine": "feminine", "feminine": "masculine"}


def _segment_gendered_entities(
    alias_index: AliasIndex,
    bible: Bible,
    segment: Segment,
    chapter_index: int,
    genders: dict[str, str | None],
    source_suffixes: frozenset[str] = frozenset(),
) -> list[tuple[str, str]]:
    """**Gendered** entities (masculine/feminine at date) attributed to the source segment.

    Attribution by alias detection in the source text (never
    guessed); a neutral, plural or undecided gender carries no
    agreement expectation and leaves the check. Dated visibility is that
    of the assembly (`_entity_visible` and `_alias_visible`): a future alias
    does not make an agreement be attributed to the current chapter. The regimes are
    resolved once per window (`genders`). The alias occurrences followed by
    a **nominal suffix** of the source script (`小黑` in `小黑点`) are
    discarded as in `check_names`: the compound is not a mention of the
    entity and must not attribute an agreement to it (w003).
    """
    entities = {entity.id: entity for entity in bible.entities}
    invisible_aliases = {
        (alias.entity_id, alias.alias_form)
        for alias in bible.aliases
        if not _alias_visible(alias, chapter_index)
    }
    visible_matches = [
        match
        for match in _drop_compound_embedded_matches(
            alias_index.detect(segment.source_text),
            segment.source_text,
            source_suffixes,
        )
        if (match.entity_id, match.form) not in invisible_aliases
        and (entity := entities.get(match.entity_id)) is not None
        and _entity_visible(entity, chapter_index)
    ]
    found: dict[str, str] = {}
    for entity_id in _outermost_matches(visible_matches):
        entity = entities.get(entity_id)
        if entity is None:
            continue
        gender = genders.get(entity_id)
        if gender is not None and gender in _OPPOSITE_GENDER:
            found[entity_id] = gender
    return sorted(found.items())


def _marker_matches(
    text: str, pattern: re.Pattern[str], exclusions: tuple[re.Pattern[str], ...]
) -> Iterator[re.Match[str]]:
    """Occurrences of a marker outside declared impersonal turns."""
    exclusion_spans = [
        (match.start(), match.end())
        for exclusion in exclusions
        for match in exclusion.finditer(text)
    ]
    for match in pattern.finditer(text):
        if any(
            start <= match.start() and end >= match.end()
            for start, end in exclusion_spans
        ):
            continue
        yield match


#: Search window for the antecedent of a subject pronoun (characters): covers
#: the previous sentence to distinguish the entity from another name (object, setting).
_PRONOUN_ANTECEDENT_WINDOW = 240


def _nearest_entity_form_span(
    window: str, entity_forms: Sequence[str]
) -> tuple[int, int] | None:
    """Nearest occurrence (most advanced end) of an entity form."""
    best: tuple[int, int] | None = None
    for form in entity_forms:
        if not form:
            continue
        for match in re.finditer(
            rf"(?<!\w){re.escape(form)}(?!\w)", window, re.IGNORECASE
        ):
            if best is None or match.end() > best[1]:
                best = (match.start(), match.end())
    return best


def _preceded_by_non_subject(
    window: str, entity_start: int, rules: GenderRules
) -> bool:
    """Is the mention introduced by a non-subject preposition/possessive?

    "par Li Yao" / "de Li Yao": Li Yao is a complement, not the subject whose
    agreement a pronoun ("elle") takes up. Without an introducer, the mention can
    be the subject (historical behavior kept).
    """
    if not rules.non_subject_introducers:
        return False
    prefix = window[:entity_start].rstrip()
    match = re.search(r"([^\W\d_][\w'’\-]*)$", prefix, re.UNICODE)
    if match is None:
        return False
    token = match.group(1).casefold()
    return token in {intro.casefold() for intro in rules.non_subject_introducers}


def _pronoun_antecedent_is_entity(
    text: str,
    pronoun_start: int,
    rules: GenderRules,
    entity_forms: Sequence[str],
) -> bool:
    """Does the subject pronoun attach to the entity of the segment?

    A pronoun of the opposite gender concludes only if its nearest antecedent
    is not **another** noun phrase ("Li Yao regarda l'épée. Elle
    scintillait": "elle" takes up the sword, not Li Yao), nor the same entity
    cited as a **complement** ("après modification par Li Yao, elle ...":
    "par Li Yao" is not the subject, the pronoun does not take it up). The
    search covers the previous sentence; without a competing name nor non-subject
    introducer, the conservative attribution to the entity of the segment remains in
    force. No language pattern here: the noun phrase and the introducers
    come from the `GenderRules` profile.
    """
    start = max(0, pronoun_start - _PRONOUN_ANTECEDENT_WINDOW)
    window = text[start:pronoun_start]
    entity_span = _nearest_entity_form_span(window, entity_forms)
    entity_end = entity_span[1] if entity_span is not None else -1
    noun_end = -1
    noun_is_entity = False
    if rules.noun_phrase is not None:
        for noun_match in rules.noun_phrase.finditer(window):
            if noun_match.end() >= noun_end:
                noun_end = noun_match.end()
                phrase = noun_match.group(0).casefold()
                noun_is_entity = any(
                    form and form.casefold() in phrase for form in entity_forms
                )
    if entity_span is not None and _preceded_by_non_subject(
        window, entity_span[0], rules
    ):
        return False
    if noun_end < 0 or noun_is_entity:
        return True
    return entity_end >= noun_end


def _opposite_marker_attributed(
    text: str,
    match: re.Match[str],
    opposite: str,
    rules: GenderRules,
    entity_forms: tuple[str, ...],
) -> bool:
    """Does an opposite-gender marker attach to the entity of the segment?

    Attribution by **nearest subject** (profile QA contract): declared subject
    pronoun, otherwise noun phrase (determiner + noun). A noun phrase
    that is not the entity designates **another referent**: the marker is excluded
    (agreement with another noun). For a **pronoun** of the opposite gender, its
    antecedent is verified further back (`_pronoun_antecedent_is_entity`):
    a competing name closer than the entity excludes the marker (pronoun
    taking up an object), otherwise the conservative attribution to the entity remains.
    No language pattern here: pronouns and noun phrase come from the profile
    `GenderRules`.
    """
    marker_text = match.group(0).strip().casefold()
    if any(
        marker_text == pronoun.casefold()
        for pronoun in rules.subject_pronouns.get(opposite, ())
    ):
        # The marker **is** the subject pronoun: its antecedent can be a competing
        # name of the previous sentence (pronoun taking up an object).
        return _pronoun_antecedent_is_entity(
            text, match.start(), rules, entity_forms
        )
    prefix = text[: match.start()]
    cutoff = max((prefix.rfind(char) for char in ".!?;"), default=-1)
    window = prefix[cutoff + 1 :]
    best_pronoun: tuple[int, str] | None = None
    for gender, pronouns in rules.subject_pronouns.items():
        for pronoun in pronouns:
            for pronoun_match in re.finditer(
                rf"(?<!\w){re.escape(pronoun)}(?!\w)", window, re.IGNORECASE
            ):
                if best_pronoun is None or pronoun_match.start() > best_pronoun[0]:
                    best_pronoun = (pronoun_match.start(), gender)
    best_noun: tuple[int, str] | None = None
    if rules.noun_phrase is not None:
        for noun_match in rules.noun_phrase.finditer(window):
            if best_noun is None or noun_match.start() > best_noun[0]:
                best_noun = (noun_match.start(), noun_match.group(0))
    if best_pronoun is not None and (
        best_noun is None or best_pronoun[0] >= best_noun[0]
    ):
        if best_pronoun[1] != opposite:
            return False
        return _pronoun_antecedent_is_entity(
            text, cutoff + 1 + best_pronoun[0], rules, entity_forms
        )
    if best_noun is not None:
        phrase = best_noun[1].casefold()
        return any(form and form.casefold() in phrase for form in entity_forms)
    return True


def check_gender_agreement(
    window: Window,
    translations: dict[str, str],
    bible: Bible,
    alias_index: AliasIndex,
    target_language: str = "fr",
    *,
    source_language: str | None = None,
) -> DeterministicCheck:
    """Gender agreement check per segment (C-4/V-15) - `warning`, never repairing.

    Deliberately narrow heuristic: a segment attributed to a **single**
    entity of decided gender must carry **no** marker of the opposite gender
    **attributed to the entity** without **any** marker of the expected gender
    (subject pronouns, participles - `GenderRules.markers`). Only the frank contradiction
    signals: mixed case, neutral/plural entity, several gendered entities or
    undecided gender remain inert.

    **Attribution** (profile QA contract): a marker of the opposite gender that
    attaches to another noun phrase ("La salle était éclairée" for a masculine
    entity) is excluded; the declared impersonal turns
    ("il était une fois", "il y a") do not count. The subject pronouns and
    the noun phrase pattern live in the target profile - the generic check
    encodes no language rule.

    Inert if the target has no grammatical gender or if the profile has no
    markers (unknown target: no check, never an approximate marker).
    The aliases **nested in a compound** of the source script (`小黑` in
    `小黑点`, source profile suffixes) do not attribute an agreement (w003), as
    in `check_names`. Starts `warning`: promotion to `blocking` requires
    the V-15/H13 measurement (plan section 2.2).
    """
    rules = get_profile(target_language).gender_rules
    if rules is None or not rules.markers:
        return _check("gender_agreement", True, severity=CheckSeverity.WARNING)
    source_suffixes = (
        get_profile(source_language).alias_compound_suffixes
        if source_language is not None
        else frozenset()
    )
    entities = {entity.id: entity for entity in bible.entities}
    genders = _genders_a_date(bible, window.chapter_index)
    decisions = _decision_by_entity(bible, window.chapter_index)
    failures: list[tuple[str, str, str]] = []
    for segment in window.segments:
        text = translations.get(segment.id)
        if text is None:
            continue
        gendered = _segment_gendered_entities(
            alias_index, bible, segment, window.chapter_index, genders,
            source_suffixes,
        )
        if len(gendered) != 1:
            continue
        entity_id, gender = gendered[0]
        opposite = _OPPOSITE_GENDER[gender]
        expected_re = rules.markers.get(gender)
        opposite_re = rules.markers.get(opposite)
        if expected_re is None or opposite_re is None:
            continue
        expected_matches = list(_marker_matches(text, expected_re, rules.exclusions))
        if expected_matches:
            continue
        decision = decisions.get(entity_id)
        entity_forms = (decision.target_form,) if decision is not None else ()
        if decision is None:
            entity = entities.get(entity_id)
            entity_forms = (entity.canonical_form,) if entity is not None else ()
        attributed = [
            match
            for match in _marker_matches(text, opposite_re, rules.exclusions)
            if _opposite_marker_attributed(
                text, match, opposite, rules, entity_forms
            )
        ]
        if not attributed:
            continue
        entity = entities.get(entity_id)
        label = entity.canonical_form if entity is not None else entity_id
        failures.append((segment.id, label, gender))
    if not failures:
        return _check("gender_agreement", True, severity=CheckSeverity.WARNING)
    segment_ids = list(dict.fromkeys(segment_id for segment_id, _label, _gender in failures))
    details = _fragments(
        [
            f"{segment_id} : {label} ({GENDER_LABELS[gender]}) : accords"
            f" « {GENDER_LABELS[_OPPOSITE_GENDER[gender]]} » sans aucun accord"
            f" « {GENDER_LABELS[gender]} »"
            for segment_id, label, gender in failures
        ]
    )
    return _check(
        "gender_agreement", False, details, segment_ids, severity=CheckSeverity.WARNING
    )


def run_deterministic_checks(
    window: Window,
    translations: dict[str, str],
    bible: Bible,
    alias_index: AliasIndex,
    source_language: str = "zh-s",
    target_language: str = "fr",
    *,
    scene: SceneAnalysis | None = None,
    generic: GenericThresholds | None = None,
    ratio_bounds: Mapping[tuple[str, str], Mapping[str, tuple[float, float]]] | None = None,
) -> list[DeterministicCheck]:
    """All deterministic checks, in order (specific then generic B-5).

    `ratio_bounds` is passed to `check_ratio` (injected calibration registry,
    never mutated); by default the module registry (`RATIO_BOUNDS`) applies.
    """
    return [
        check_alignment(window, translations),
        check_inline_tags(window, translations),
        check_cjk_residual(window, translations, source_language, target_language),
        check_ratio(
            window, translations, source_language, target_language,
            ratio_bounds=ratio_bounds,
        ),
        check_numbers(window, translations, source_language, target_language),
        check_names(
            window, translations, bible, alias_index, target_language,
            source_language=source_language,
        ),
        check_omission(window, translations, source_language),
        check_loops(window, translations),
        check_dialogue_punctuation(window, translations, source_language, target_language),
        check_tu_vous(
            window,
            translations,
            bible,
            alias_index,
            target_language,
            scene=scene,
            source_language=source_language,
        ),
        check_gender_agreement(
            window, translations, bible, alias_index, target_language,
            source_language=source_language,
        ),
        *run_generic_checks(
            window, translations, source_language, target_language, generic, bible=bible
        ),
    ]
