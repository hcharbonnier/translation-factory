"""Generic QA checks without LLM (batch B-5) - deterministic, pure, graduated.

Cross-cutting checks, without language pair nor LLM call (invariant 5):

- `copy_of_source` - the translation is a copy of the source (pinned rapidfuzz,
  letter/digit normalization) -> `blocking` **since the V-13 `ok` verdict
  with data (30/10: 20 real zh<->en chapters of ``example/``,
  0 FP, 0 FN, healthy control - promotion pre-registered by doctrine section 2.2)**.
- `target_script` - the translation is in the target language script
  (`LanguageProfile.script`) -> `blocking` (goal: mostly wrong output script).
- `target_language_id` - the translation is in the target language (identification
  `lingua`, **optional behind the flag** `generic_lingua_enabled`) ->
  `warning` **when it is inactive** (flag closed by default, or `lingua`
  absent); `blocking` **when it is active**: promotion by the combined V-13
  measurement of 2026-12-08 (1 FP / 1010, 0 FN / 935, healthy control;
  `docs/decisions/2026-12-08-target-language-id-blocking.md`).
- `encoding` - mojibake (replacement U+FFFD, C1 controls, UTF-8 sequences
  read as latin-1) -> `blocking`.
- `meta_text` - author/editor markers ("Translator:", "Note du
  traducteur"...) -> `warning`.
- `balanced_delimiters` - delimiter pairing per segment -> `warning`.
- `ngram_repetition` - degenerate loops (pattern repeated in a row) -> `warning`.

Graduation (B-6, plan section 2.2): an uncalibrated check never makes text
be rewritten; `warning` checks signal (verdict `flagged`) without repair.
The promotion to `blocking` of a `warning` check requires a probe verdict
`ok` **with data** - `copy_of_source` obtained it (V-13, 30/10) and
`target_language_id` obtained it on 2026-12-08 (combined measurement, conditioned
on the activation of the check: inactive, it remains `warning`). The thresholds (`GenericThresholds`) live in
`Settings` and are **fixed before measurement** (calibration B-8) - this module remains
pure: the values are passed to it.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterator
from dataclasses import dataclass
from functools import lru_cache
from typing import Any

from rapidfuzz import fuzz

from factory.context.assembler import Window
from factory.languages import LanguageProfile, get_profile
from factory.models.bible import Bible
from factory.models.qa import CheckSeverity, DeterministicCheck

# Translated segment types (author_note is kept as-is, not translated) -
# same perimeter as `qa.deterministic` (declared here to stay without upstream
# dependency; precedent: `qa.omission`).
TRANSLATED_TYPES = {"dialogue", "narration", "poem", "system", "title"}

#: Default threshold of `copy_of_source` (rapidfuzz `fuzz.ratio`, 0-100): a
#: real translation rarely shares more than 90% of the normalized characters
#: with its source; an untranslated copy is at 100.
DEFAULT_COPY_OF_SOURCE_RATIO = 90.0

#: Minimum length (normalized characters) to judge a similarity or a
#: script: below it (names, standalone numbers), the signal is too noisy.
MIN_COMPARE_CHARS = 10

#: Minimum share of letters in the expected script to validate a segment
#: (`target_script`): strict majority.
SCRIPT_MAJORITY = 0.5

#: Minimum length (tokens) for loop detection (`ngram_repetition`).
MIN_LOOP_TOKENS = 6

#: Parasitic text markers (B-5, item 3): author/editor notes and
#: credits (finding E-5b), meta formulas of the translator ("Voici la traduction"),
#: Markdown fences, residual reasoning tags, parasitic JSON.
META_TEXT_RE = re.compile(
    r"(?mi)^\s*(?:translator|traducteur(?:ice)?|editor|éditeur|proofreader|relecteur"
    r"|tlc|pr|raw[- ]?provider)\s*[:：]"
    r"|(?:note (?:de l[’']éditeur|du traducteur|from the (?:translator|editor)))"
    r"|\bN\.? ?D\.? ?T\.?\b"
    r"|\bN\.? ?D\.? ?L\.? ?R\.?\b"
    r"|voici la traduction|here (?:is|'s) the translation"
    r"|```|<(?:think|thought|reasoning|analysis)>|</(?:think|thought|reasoning|analysis)>"
)

#: Parasitic JSON: a segment that is (almost) a JSON block or starts with
#: a JSON header instead of the narrative.
META_JSON_RE = re.compile(r"^\s*(?:\{\s*\"|```json|\[\s*\{)")

#: Mojibake: replacement character, C1 controls, "A(c)"-style (UTF-8 read
#: as latin-1), truncated typographic punctuation.
MOJIBAKE_RE = re.compile(
    "[\ufffd\u0080-\u009f]"
    "|[ÃÂ][\u0080-\u00ff\u0152-\u017f]"
    "|â€"
)

#: Paired delimiters, by **class** (the source serves as reference - see
#: `check_balanced_delimiters`): braces/brackets/parentheses on one hand,
#: quotes (CJK included) on the other; straight quotes are
#: paired by parity.
BRACKET_PAIRS: tuple[tuple[str, str], ...] = (
    ("(", ")"),
    ("[", "]"),
    ("{", "}"),
)
QUOTE_PAIRS: tuple[tuple[str, str], ...] = (
    ("«", "»"),
    ("\u201c", "\u201d"),
    ("「", "」"),
    ("『", "』"),
    ("《", "》"),
    ("【", "】"),
)
SELF_PAIRING_DELIMITERS = ('"',)

# Script families per character (classification of letters only).
_LATIN_RE = re.compile(r"[\u0041-\u005a\u0061-\u007a\u00c0-\u024f\u1e00-\u1eff\u2c60-\u2c7f\ua720-\ua7ff]")
_HAN_RE = re.compile(r"[\u2e80-\u2eff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\U00020000-\U0002ebef]")
_KANA_RE = re.compile(r"[\u3040-\u30ff\u31f0-\u31ff\uff66-\uff9f]")
_CYRILLIC_RE = re.compile(r"[\u0400-\u052f\u1c80-\u1c8f\u2de0-\u2dff\ua640-\ua69f]")
_ARABIC_RE = re.compile(r"[\u0600-\u06ff\u0750-\u077f\u08a0-\u08ff\ufb50-\ufdff\ufe70-\ufeff]")
_HEBREW_RE = re.compile(r"[\u0590-\u05ff\ufb1d-\ufb4f]")
_GREEK_RE = re.compile(r"[\u0370-\u03ff\u1f00-\u1fff]")
_DEVANAGARI_RE = re.compile(r"[\u0900-\u097f]")
_THAI_RE = re.compile(r"[\u0e00-\u0e7f]")
_HANGUL_RE = re.compile(r"[\u1100-\u11ff\u3130-\u318f\uac00-\ud7af\ud7b0-\ud7ff]")

_FAMILIES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("latin", _LATIN_RE),
    ("han", _HAN_RE),
    ("kana", _KANA_RE),
    ("cyrillic", _CYRILLIC_RE),
    ("arabic", _ARABIC_RE),
    ("hebrew", _HEBREW_RE),
    ("greek", _GREEK_RE),
    ("devanagari", _DEVANAGARI_RE),
    ("thai", _THAI_RE),
    ("hangul", _HANGUL_RE),
)

#: `LanguageProfile.script` -> accepted letter families. A script can
#: cover several (Japanese is kanji **or** kana).
SCRIPT_FAMILIES: dict[str, frozenset[str]] = {
    "latin": frozenset({"latin"}),
    "han": frozenset({"han"}),
    "japanese": frozenset({"han", "kana"}),
    "cyrillic": frozenset({"cyrillic"}),
    "arabic": frozenset({"arabic"}),
    "hebrew": frozenset({"hebrew"}),
    "greek": frozenset({"greek"}),
    "devanagari": frozenset({"devanagari"}),
    "thai": frozenset({"thai"}),
    "korean": frozenset({"hangul"}),
}

#: Primary code (BCP-47) -> `lingua.Language` enum name (B-5).
_LINGUA_LANGUAGE_NAMES: dict[str, str] = {
    "ar": "ARABIC",
    "da": "DANISH",
    "de": "GERMAN",
    "el": "GREEK",
    "en": "ENGLISH",
    "es": "SPANISH",
    "fi": "FINNISH",
    "fr": "FRENCH",
    "he": "HEBREW",
    "hi": "HINDI",
    "hu": "HUNGARIAN",
    "id": "INDONESIAN",
    "it": "ITALIAN",
    "ja": "JAPANESE",
    "ko": "KOREAN",
    "nl": "DUTCH",
    "no": "NORWEGIAN",
    "pl": "POLISH",
    "pt": "PORTUGUESE",
    "ro": "ROMANIAN",
    "ru": "RUSSIAN",
    "sv": "SWEDISH",
    "th": "THAI",
    "tr": "TURKISH",
    "uk": "UKRAINIAN",
    "vi": "VIETNAMESE",
    "zh": "CHINESE",
}


@dataclass(frozen=True)
class GenericThresholds:
    """Generic check thresholds - fixed before measurement (calibration B-8).

    Single source: the defaults below are carried as-is into
    `config.Settings` (`generic_*`); `qa.deterministic` receives them already
    built, this module remains pure (never imports `Settings`).
    """

    copy_of_source_ratio: float = DEFAULT_COPY_OF_SOURCE_RATIO
    ngram_min_repeats: int = 3
    lingua_enabled: bool = False
    lingua_min_confidence: float = 0.5


def _check(
    name: str,
    passed: bool,
    details: str | None = None,
    segment_ids: list[str] | None = None,
    severity: CheckSeverity = CheckSeverity.BLOCKING,
) -> DeterministicCheck:
    return DeterministicCheck(
        name=name,
        passed=passed,
        details=details if not passed else None,
        segment_ids=list(segment_ids or []),
        severity=severity,
    )


def _normalized(text: str) -> str:
    """Letters/digits only, lowercase, NFKC - comparable from one language to another."""
    folded = unicodedata.normalize("NFKC", text).casefold()
    return "".join(ch for ch in folded if ch.isalnum())


def _segments(
    window: Window, translations: dict[str, str]
) -> Iterator[tuple[str, str, str]]:
    return (
        (seg.id, seg.source_text, translations.get(seg.id, ""))
        for seg in window.segments
        if seg.type in TRANSLATED_TYPES
    )


def _letter_family(ch: str) -> str:
    for family, pattern in _FAMILIES:
        if pattern.match(ch):
            return family
    return "other"


def letter_script_family(ch: str) -> str:
    """Script family of a character (public API for `qa.scripts`)."""
    return _letter_family(ch)


def _keep_forms(bible: Bible | None) -> list[str]:
    """Forms kept as-is by decision (`strategie="keep"`).

    Identical by design between source and target: excluded from the
    `copy_of_source` similarity (never a non-translation signal).
    """
    if bible is None:
        return []
    return [
        decision.target_form
        for decision in bible.decisions
        if (decision.strategie or "").lower() == "keep" and decision.target_form
    ]


def _strip_keep_forms(text: str, keep: list[str]) -> str:
    for form in keep:
        text = text.replace(form, "")
    return text


def check_copy_of_source(
    window: Window,
    translations: dict[str, str],
    *,
    threshold: float = DEFAULT_COPY_OF_SOURCE_RATIO,
    bible: Bible | None = None,
) -> DeterministicCheck:
    """The translation is not a copy of the source (pinned rapidfuzz).

    Normalized similarity >= threshold on a segment of at least
    `MIN_COMPARE_CHARS` characters, **excluding** bible forms kept by
    decision (`strategie="keep"`, identical by design) and excluding
    `author_note` (not translated). `blocking` since the V-13 `ok` verdict with
    data (30/10) - promotion pre-registered by doctrine section 2.2.
    """
    keep = _keep_forms(bible)
    suspects: list[str] = []
    for seg_id, source, target in _segments(window, translations):
        src = _normalized(_strip_keep_forms(source, keep))
        tgt = _normalized(_strip_keep_forms(target, keep))
        if len(src) < MIN_COMPARE_CHARS or len(tgt) < MIN_COMPARE_CHARS:
            continue
        if fuzz.ratio(src, tgt) >= threshold:
            suspects.append(seg_id)
    if not suspects:
        return _check("copy_of_source", True)
    return _check(
        "copy_of_source",
        False,
        f"{len(suspects)} segment(s) copié(s) de la source (≥ {threshold:.0f} % de similarité)",
        suspects,
    )


def check_target_script(
    window: Window, translations: dict[str, str], target: LanguageProfile
) -> DeterministicCheck:
    """The translation is mostly written in the target language script.

    `LanguageProfile.script` declares the expected family (`None` = unknown,
    inert check); half of the segment's letters must belong to the accepted
    families (Japanese accepts kanji **or** kana).
    """
    accepted = SCRIPT_FAMILIES.get(target.script or "")
    if accepted is None:
        return _check("target_script", True)
    suspects: list[str] = []
    for seg_id, _source, target_text in _segments(window, translations):
        letters = [ch for ch in target_text if ch.isalpha()]
        if len(letters) < MIN_COMPARE_CHARS:
            continue
        in_family = sum(1 for ch in letters if _letter_family(ch) in accepted)
        if in_family < len(letters) * SCRIPT_MAJORITY:
            suspects.append(seg_id)
    if not suspects:
        return _check("target_script", True)
    return _check(
        "target_script",
        False,
        f"{len(suspects)} segment(s) hors script « {target.script} »",
        suspects,
    )


def _lingua_detector() -> tuple[Any, Any]:
    """`lingua` detector (optional) or `(None, None)` - never imported without the flag."""
    try:
        from lingua import Language, LanguageDetectorBuilder
    except ImportError:
        return None, None
    return Language, LanguageDetectorBuilder


@lru_cache(maxsize=1)
def _lingua_built() -> Any:
    """Detector built **once** (the `lingua` models are heavy).

    Reviewed locally: the detector was rebuilt only on each call
    (window, second chance candidate, re-translation) - the construction cost
    weighs more than the detection itself.
    """
    _language_cls, builder_cls = _lingua_detector()
    if builder_cls is None:
        return None
    return builder_cls.from_all_languages().build()


def check_target_language_id(
    window: Window,
    translations: dict[str, str],
    target: LanguageProfile,
    *,
    enabled: bool = False,
    min_confidence: float = 0.5,
) -> DeterministicCheck:
    """The translation is in the target language (`lingua` identification).

    Optional behind the `enabled` flag and a **confidence threshold**: without
    `lingua` nor flag, the check is **inert and explicit** (never a false
    verdict), and its severity remains `warning` (default behavior unchanged);
    below the confidence threshold, the segment is undetermined - never flagged.
    **Active** (flag open and `lingua` available), the check is
    `blocking`: a localized failure triggers the targeted deterministic repair
    like the other blocking checks (combined V-13, 2026-12-08).
    """
    inactive = DeterministicCheck(
        name="target_language_id",
        passed=True,
        details="contrôle inactif (lingua désactivé ou indisponible)",
        severity=CheckSeverity.WARNING,
    )
    if not enabled:
        return inactive
    language_cls, _builder_cls = _lingua_detector()
    if language_cls is None:
        return inactive
    expected = _LINGUA_LANGUAGE_NAMES.get(target.code.split("-")[0])
    if expected is None or not hasattr(language_cls, expected):
        return inactive
    detector = _lingua_built()
    if detector is None:
        return inactive
    active_severity = CheckSeverity.BLOCKING
    suspects: list[str] = []
    for seg_id, _source, target_text in _segments(window, translations):
        if len(_normalized(target_text)) < MIN_COMPARE_CHARS:
            continue
        values = detector.compute_language_confidence_values(target_text)
        if not values:
            continue
        top = values[0]
        if top.value < min_confidence:
            continue
        if top.language.name != expected:
            suspects.append(seg_id)
    if not suspects:
        return _check("target_language_id", True, severity=active_severity)
    return _check(
        "target_language_id",
        False,
        f"{len(suspects)} segment(s) identifié(s) hors langue « {target.code} »",
        suspects,
        severity=active_severity,
    )


def check_encoding(window: Window, translations: dict[str, str]) -> DeterministicCheck:
    """No mojibake in the translation (replacement, C1, UTF-8 read as latin-1)."""
    suspects: list[str] = []
    for seg_id, _source, target_text in _segments(window, translations):
        if MOJIBAKE_RE.search(target_text):
            suspects.append(seg_id)
    if not suspects:
        return _check("encoding", True)
    return _check(
        "encoding",
        False,
        f"{len(suspects)} segment(s) avec mojibake (caractères de remplacement ou séquences corrompues)",
        suspects,
    )


def check_meta_text(window: Window, translations: dict[str, str]) -> DeterministicCheck:
    """No parasitic text in the translation: author/editor notes, meta
    formulas of the translator ("Voici la traduction"), Markdown fences, residual
    reasoning tags, parasitic JSON."""
    suspects: list[str] = []
    for seg_id, _source, target_text in _segments(window, translations):
        if META_TEXT_RE.search(target_text) or META_JSON_RE.match(target_text):
            suspects.append(seg_id)
    if not suspects:
        return _check("meta_text", True, severity=CheckSeverity.WARNING)
    return _check(
        "meta_text",
        False,
        f"{len(suspects)} segment(s) avec marqueur d'auteur/éditeur",
        suspects,
        severity=CheckSeverity.WARNING,
    )


def _pair_counts(text: str, pairs: tuple[tuple[str, str], ...]) -> tuple[int, int]:
    return (
        sum(text.count(open_) for open_, _close in pairs),
        sum(text.count(close) for _open, close in pairs),
    )


def check_balanced_delimiters(
    window: Window, translations: dict[str, str]
) -> DeterministicCheck:
    """The source markup remains paired in the translation.

    By **class** (parentheses/brackets/braces, quotes) and per
    segment, the source serves as reference: a source segment already unpaired
    (multi-paragraph quote "`" at paragraph start, `"` at the end of the
    last", lead-in "1)") is never flagged - only a **break
    introduced by the translation** is. A delimiter never opened anywhere
    (emoticon `:)`) is not a broken pair.
    """
    suspects: list[str] = []
    for seg_id, source, target_text in _segments(window, translations):
        violated = False
        for pairs in (BRACKET_PAIRS, QUOTE_PAIRS):
            src_open, src_close = _pair_counts(source, pairs)
            tgt_open, tgt_close = _pair_counts(target_text, pairs)
            if (
                src_open == src_close
                and tgt_open != tgt_close
                and (tgt_open > 0 or src_open > 0)
            ):
                violated = True
                break
        if not violated:
            violated = (
                source.count('"') % 2 == 0 and target_text.count('"') % 2 == 1
            )
        if violated:
            suspects.append(seg_id)
    if not suspects:
        return _check("balanced_delimiters", True, severity=CheckSeverity.WARNING)
    return _check(
        "balanced_delimiters",
        False,
        f"{len(suspects)} segment(s) avec délimiteurs non appariés",
        suspects,
        severity=CheckSeverity.WARNING,
    )


def _required_repeats(size: int, min_repeats: int) -> int:
    """Repetitions required according to the pattern length (local review).

    Short patterns are legitimate in rhetoric ("No, no, no!",
    "Quick, quick!", onomatopoeia): requirement growing with size.
    """
    if size <= 1:
        return min_repeats + 2
    if size == 2:
        return min_repeats + 1
    return min_repeats


def _has_repeated_chunk(tokens: list[str], *, min_repeats: int, max_chunk: int = 8) -> bool:
    """A pattern (1 to `max_chunk` tokens) repeated in a row (threshold per size)."""
    n = len(tokens)
    for size in range(1, min(max_chunk, n // 2) + 1):
        required = _required_repeats(size, min_repeats)
        if n < size * required:
            continue
        for i in range(0, n - size * required + 1):
            chunk = tokens[i : i + size]
            if all(
                tokens[i + k * size : i + (k + 1) * size] == chunk
                for k in range(1, required)
            ):
                return True
    return False


def _whole_loop(tokens: list[str]) -> bool:
    half = len(tokens) // 2
    return len(tokens) % 2 == 0 and half >= 3 and tokens[:half] == tokens[half:]


def _tokens(text: str, profile: LanguageProfile) -> list[str]:
    if profile.space_aware:
        return re.findall(r"\w+", text.casefold())
    return [ch for ch in text.casefold() if ch.isalnum()]


def check_ngram_repetition(
    window: Window,
    translations: dict[str, str],
    target: LanguageProfile,
    *,
    min_repeats: int = 3,
    source: LanguageProfile | None = None,
) -> DeterministicCheck:
    """No generation loop: a pattern repeated in a row, **introduced by
    the translation**.

    Word tokens for spaced targets, alphanumeric characters otherwise
    (CJK); repetition threshold growing with the pattern size
    (`_required_repeats`). A repetition already present in the source
    (anaphora, onomatopoeia) is never a loop - the source serves as
    reference, as for the delimiters. A whole-text loop
    (half = half) is also detected.
    """
    source = source or target
    suspects: list[str] = []
    for seg_id, source_text, target_text in _segments(window, translations):
        tgt_tokens = _tokens(target_text, target)
        if len(tgt_tokens) < MIN_LOOP_TOKENS:
            continue
        if not (_whole_loop(tgt_tokens) or _has_repeated_chunk(tgt_tokens, min_repeats=min_repeats)):
            continue
        src_tokens = _tokens(source_text, source)
        if _whole_loop(src_tokens) or _has_repeated_chunk(src_tokens, min_repeats=min_repeats):
            continue
        suspects.append(seg_id)
    if not suspects:
        return _check("ngram_repetition", True, severity=CheckSeverity.WARNING)
    return _check(
        "ngram_repetition",
        False,
        f"{len(suspects)} segment(s) avec répétition en boucle",
        suspects,
        severity=CheckSeverity.WARNING,
    )


def run_generic_checks(
    window: Window,
    translations: dict[str, str],
    source_language: str,
    target_language: str,
    thresholds: GenericThresholds | None = None,
    *,
    bible: Bible | None = None,
) -> list[DeterministicCheck]:
    """All generic checks, in graduation order."""
    thresholds = thresholds or GenericThresholds()
    source = get_profile(source_language)
    target = get_profile(target_language)
    return [
        check_copy_of_source(
            window,
            translations,
            threshold=thresholds.copy_of_source_ratio,
            bible=bible,
        ),
        check_target_script(window, translations, target),
        check_target_language_id(
            window,
            translations,
            target,
            enabled=thresholds.lingua_enabled,
            min_confidence=thresholds.lingua_min_confidence,
        ),
        check_encoding(window, translations),
        check_meta_text(window, translations),
        check_balanced_delimiters(window, translations),
        check_ngram_repetition(
            window,
            translations,
            target,
            min_repeats=thresholds.ngram_min_repeats,
            source=source,
        ),
    ]
