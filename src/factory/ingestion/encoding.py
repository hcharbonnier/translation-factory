"""Deterministic decoding of raw TXT into unicode text (E1 of the TXT ingestion plan).

Rule: same bytes -> same text, whatever the machine (invariants 6/9).
Fixed ladder, independent of the locale:

1. BOM (UTF-8-sig / UTF-16 / UTF-32) - declarative, therefore first priority;
2. strict UTF-8;
3. plausible candidates: charset-normalizer (bounded chaos, **whitelist** of
   codecs - its exotica ranked first on small samples are discarded)
   + deterministic fallback ladder - multi-byte in **strict** decoding
   (gb18030, big5, shift_jis, euc_jp, euc_kr; a strict failure is a real
   signal) then single-byte (cp1251, koi8_r, cp1256, tis_620, cp1252, cp1250),
   which **always** decode and are therefore retained only via the plausibility
   gate. The best candidate is chosen by (charset-normalizer coherence
   + script family bonus, fixed preference, codec name): the bonus decides
   when coherence is null (CJK case, where charset-normalizer does not separate
   cp932 from cp949), the preference breaks single-byte ties (cp1252 before
   cp1250). No "total" candidate (latin-1) in the race: it would always win
   and mask the real encoding;
4. last resort: UTF-8 with replacement + warning; if the resulting text
   remains incoherent -> ``IngestionError`` ("undecipherable encoding"),
   never a chapter of garbage.

The plausibility gate rejects an incoherent text: abnormal rate of replacement
characters or control characters, too few letters, exotic characters in bulk,
or a massive script mix (signature of a bad codec: e.g. French
cp1252 decoded as gb18030 produces an ASCII<->hanzi mix).
"""

from __future__ import annotations

import codecs
import re
from dataclasses import dataclass, field
from typing import Any

from factory.ingestion.report import IngestionError
from factory.languages import script_counts

# Detection sample: enough for statistics, bounded for large files.
_SAMPLE_BYTES = 262_144
_SAMPLE_CHARS = 50_000

# Thresholds of the plausibility gate.
_MAX_REPLACEMENT_RATIO = 0.02
_MAX_CONTROL_RATIO = 0.01
_MIN_LETTER_RATIO = 0.25
_MAX_EXOTIC_RATIO = 0.05
_MAX_MIXED_SCRIPT_RATIO = 0.35

# Maximum accepted charset-normalizer chaos (0 = perfect decoding).
_MAX_NORMALIZER_CHAOS = 0.2

# BOM: UTF-32 BEFORE UTF-16 (the UTF-32-LE BOM starts with the UTF-16-LE BOM).
_BOM_CODECS: tuple[tuple[bytes, str], ...] = (
    (codecs.BOM_UTF32_LE, "utf-32"),
    (codecs.BOM_UTF32_BE, "utf-32"),
    (codecs.BOM_UTF8, "utf-8-sig"),
    (codecs.BOM_UTF16_LE, "utf-16"),
    (codecs.BOM_UTF16_BE, "utf-16"),
)

# Deterministic fallback ladder (fixed order).
_MULTIBYTE_LADDER: tuple[str, ...] = ("gb18030", "big5", "shift_jis", "euc_jp", "euc_kr")
_SINGLEBYTE_LADDER: tuple[str, ...] = ("cp1251", "koi8_r", "cp1256", "tis_620", "cp1252", "cp1250")

# Whitelist of plausible codecs (canonical names, `-` as separator).
# charset-normalizer also offers exotica (hp_roman8, cp775...) that may
# climb in its rankings on small samples and corrupt the text:
# off-list = out of the race.
_JA_CODECS = frozenset({"shift-jis", "cp932", "euc-jp", "iso2022-jp"})
_ZH_CODECS = frozenset({"gb18030", "gbk", "big5", "big5hkscs", "hz"})
_KO_CODECS = frozenset({"euc-kr", "cp949", "iso2022-kr"})
_CYRILLIC_CODECS = frozenset({"cp1251", "koi8-r", "koi8-u", "cp866", "iso8859-5"})
_ARABIC_CODECS = frozenset({"cp1256", "iso8859-6"})
_LATIN_CODECS = frozenset(
    {"cp1252", "iso8859-1", "iso8859-15", "cp1250", "cp1257", "iso8859-2", "iso8859-9"}
)
_MISC_CODECS = frozenset({"tis-620", "cp874"})  # Thai (script not measured)
_UTF_CODECS = frozenset({"utf-8", "utf-8-sig", "utf-16", "utf-16-le", "utf-16-be", "utf-32"})
_ALLOWED_CODECS: frozenset[str] = (
    _JA_CODECS
    | _ZH_CODECS
    | _KO_CODECS
    | _CYRILLIC_CODECS
    | _ARABIC_CODECS
    | _LATIN_CODECS
    | _MISC_CODECS
    | _UTF_CODECS
)

# Deterministic preference between candidates of the same score: multi-byte before
# single-byte (a single-byte codec always decodes, so it also "succeeds" on
# noise), then cp1252 before its European cousins (Western Latin text is
# the most frequent case).
_CODEC_PREFERENCE: dict[str, int] = {
    "gb18030": 95,
    "big5": 94,
    "shift-jis": 93,
    "cp932": 93,
    "euc-jp": 92,
    "euc-kr": 91,
    "cp949": 91,
    "utf-8-sig": 90,
    "utf-16": 90,
    "utf-32": 90,
    "cp1252": 80,
    "iso8859-1": 79,
    "iso8859-15": 79,
    "cp1251": 78,
    "koi8-r": 77,
    "koi8-u": 77,
    "cp866": 76,
    "cp1256": 75,
    "tis-620": 74,
    "cp874": 74,
    "cp1250": 70,
}
_DEFAULT_PREFERENCE = 50

# Script family coherence bonus: decisive when charset-normalizer coherence
# is non-existent (CJK case: everything is at 0.0). A decoding
# is good only if the script of the text matches the family of the codec - a
# Japanese text decoded as cp949 produces hangul without kana (zero bonus), a French
# text decoded as cp1251 produces isolated Cyrillic (zero bonus).
_FAMILY_BONUS = 0.25

# Hangul (syllables U+AC00-U+D7AF + jamo): Korean discriminator, not measured by
# ``languages.script_counts`` (which only counts latin/CJK/kana/cyrillic/arabic).
# Without this signal, a Korean EUC-KR/CP949 text is decoded as gb18030 (the double
# bytes are valid in both codecs) and becomes plausible hanzi: the
# CJK bonus + the fixed preference made gb18030 win. The Korean bonus and the
# charset-normalizer chaos penalty separate the two readings.
_HANGUL_RE = re.compile(r"[\u1100-\u11ff\u3130-\u318f\uac00-\ud7af]")
_HANGUL_MIN_RATIO = 0.30

# Punctuation/typography characters tolerated in addition to letters, digits
# and spaces (latin, cyrillic, arabic, CJK, thai scripts...).
_ALLOWED_PUNCT = frozenset(
    "\"'`.,;:!?()[]{}<>/\\@#%&*+=_~^|$-"
    "«»…—–·‘’“”‐‑〜～"
    "。，、；：！？（）【】《》〈〉「」『』、·〜…"
)


@dataclass(frozen=True)
class DecodingResult:
    """Decoded text + retained encoding (provenance) + possible warnings."""

    text: str
    encoding: str
    warnings: tuple[str, ...] = field(default_factory=tuple)


def decode_text(raw: bytes) -> DecodingResult:
    """Decode raw bytes into text according to the documented deterministic ladder.

    Raises ``IngestionError`` if no known encoding produces a plausible text
    (case of undecipherable bytes) - never a success with garbage text.
    """
    if not raw:
        return DecodingResult(text="", encoding="utf-8")

    for bom, codec in _BOM_CODECS:
        if raw.startswith(bom):
            text = raw.decode(codec, errors="replace")
            if not _plausible(text):
                raise IngestionError(
                    "encodage indéchiffrable : le BOM déclare "
                    f"{codec} mais le contenu reste incohérent"
                )
            return DecodingResult(text=text, encoding=_canonical_name(codec))

    try:
        return DecodingResult(text=raw.decode("utf-8"), encoding="utf-8")
    except UnicodeDecodeError:
        pass

    best = _best_candidate(raw)
    if best is not None:
        return best

    text = raw.decode("utf-8", errors="replace")
    if _plausible(text):
        return DecodingResult(
            text=text,
            encoding="utf-8",
            warnings=("encodage indéchiffrable : décodage utf-8 avec pertes",),
        )
    raise IngestionError(
        "encodage indéchiffrable : aucun encodage connu ne produit un texte "
        "cohérent (fichier binaire ou corrompu ?)"
    )


def _best_candidate(raw: bytes) -> DecodingResult | None:
    """Candidates (charset-normalizer + ladder) -> best deterministic score.

    Score = coherence (charset-normalizer language model) - chaos + script
    family bonus, then fixed preference, then codec name (ties:
    total determinism). The whitelist discards the exotica sometimes ranked first
    by charset-normalizer on small samples (hp_roman8, cp775...).
    Chaos counts: on a Korean text, gb18030 and cp949 both decode
    into plausible characters; the chaos (0.0 for cp949, > 0 for gb18030) and the
    hangul bonus separate them. Documented residual: a tiny sample may
    remain ambiguous between two sibling single-byte codecs (cp1250/cp1252) - the
    preference then chooses cp1252.
    """
    quality_by_text: dict[str, tuple[float, float]] = {}  # text -> (coherence, chaos)
    candidates: dict[str, tuple[float, int, str]] = {}

    def add(codec: str, text: str, coherence: float, chaos: float = 0.0) -> None:
        canon = _canonical_name(codec)
        if _family_key(canon) not in _ALLOWED_CODECS:
            return
        if not _plausible(text):
            return
        score = coherence - chaos + _family_bonus(canon, text)
        pref = _CODEC_PREFERENCE.get(_family_key(canon), _DEFAULT_PREFERENCE)
        current = candidates.get(canon)
        if current is None or (score, pref) > (current[0], current[1]):
            candidates[canon] = (score, pref, text)

    try:
        from charset_normalizer import from_bytes
    except ImportError:  # pragma: no cover - mandatory dependency
        matches: list[Any] = []
    else:
        matches = [
            m
            for m in from_bytes(raw[:_SAMPLE_BYTES])
            if m.chaos <= _MAX_NORMALIZER_CHAOS and m.encoding
        ]
    for match in matches:
        try:
            text = raw.decode(match.encoding, errors="replace")
        except LookupError:
            continue
        quality = (match.coherence, -match.chaos)
        current = quality_by_text.get(text)
        if current is None or quality > (current[0], -current[1]):
            quality_by_text[text] = (match.coherence, match.chaos)
        add(match.encoding, text, match.coherence, match.chaos)

    for codec in _MULTIBYTE_LADDER:
        try:
            text = raw.decode(codec)  # strict: failure is a signal
        except UnicodeDecodeError:
            continue
        coherence, chaos = quality_by_text.get(text, (0.0, 0.0))
        add(codec, text, coherence, chaos)
    for codec in _SINGLEBYTE_LADDER:
        text = raw.decode(codec, errors="replace")
        coherence, chaos = quality_by_text.get(text, (0.0, 0.0))
        add(codec, text, coherence, chaos)

    if not candidates:
        return None

    # Kana vote: kana appears ONLY in real Japanese (asymmetric
    # signal). If a **Japanese** candidate contains enough of it, the texts
    # without kana are mojibake (e.g. gb18030 decoding of a shift_jis text) and
    # are penalized - decisive where coherence is null on both sides (CJK
    # case). The vote is bounded to Japanese codecs, to a minimum of kana and to a
    # minimal ratio: an accidental big5/euc-jp decoding of Korean or
    # Chinese bytes may produce an isolated kana, which must not disqualify the
    # hangul or the exact hanzi.
    kana_seen = any(
        _family_key(codec) in _JA_CODECS
        and _kana_count(text) >= _KANA_MIN_COUNT
        and _kana_ratio(text) >= _KANA_RATIO
        for codec, (_, _, text) in candidates.items()
    )
    if kana_seen:
        for canon, (score, pref, text) in list(candidates.items()):
            if _kana_ratio(text) < _KANA_RATIO:
                candidates[canon] = (score - _FAMILY_BONUS, pref, text)

    codec, (_score, _pref, text) = max(
        candidates.items(),
        key=lambda item: (item[1][0], item[1][1], item[0]),
    )
    return DecodingResult(text=text, encoding=codec)


_KANA_RATIO = 0.02
_KANA_MIN_COUNT = 2


def _kana_count(text: str) -> int:
    return script_counts(text)["kana"]


def _kana_ratio(text: str) -> float:
    counts = script_counts(text)
    letters = sum(counts.values())
    return counts["kana"] / letters if letters else 0.0


def _family_key(codec: str) -> str:
    """Codec family key, normalized (``shift_jis`` -> ``shift-jis``)."""
    return codec.replace("_", "-").lower()


def _family_bonus(codec: str, text: str) -> float:
    """Bonus if the script of the text matches the family of the codec."""
    # Same sample as ``script_counts``: a hangul counted on the whole
    # text while letters are bounded to the first 50,000 characters
    # would skew the ratio (and the bonus) on large files.
    sample = text[:_SAMPLE_CHARS]
    counts = script_counts(sample)
    hangul = len(_HANGUL_RE.findall(sample))
    letters = sum(counts.values()) + hangul
    if letters == 0:
        return 0.0
    key = _family_key(codec)
    if key in _JA_CODECS:
        return _FAMILY_BONUS if counts["kana"] >= 0.02 * letters else 0.0
    if key in _ZH_CODECS:
        ok = counts["cjk"] >= 0.30 * letters and counts["kana"] < 0.02 * letters
        return _FAMILY_BONUS if ok else 0.0
    if key in _KO_CODECS:
        return _FAMILY_BONUS if hangul >= _HANGUL_MIN_RATIO * letters else 0.0
    if key in _CYRILLIC_CODECS:
        return _FAMILY_BONUS if counts["cyrillique"] >= 0.30 * letters else 0.0
    if key in _ARABIC_CODECS:
        return _FAMILY_BONUS if counts["arabe"] >= 0.30 * letters else 0.0
    if key in _LATIN_CODECS:
        return _FAMILY_BONUS if counts["latin"] >= 0.70 * letters else 0.0
    return 0.0


def _canonical_name(codec: str) -> str:
    """Canonical name of the codec for provenance (``utf-8``, ``gb18030``...)."""
    try:
        return codecs.lookup(codec).name
    except LookupError:  # pragma: no cover - codec already validated by decoding
        return codec


def _plausible(text: str) -> bool:
    """Plausibility gate: does the text look like decoded prose?"""
    sample = text[:_SAMPLE_CHARS]
    n = len(sample)
    if n == 0:
        return True
    replacement = sample.count("\ufffd")
    controls = sum(1 for ch in sample if ord(ch) < 32 and ch not in "\n\r\t")
    letters = sum(1 for ch in sample if ch.isalpha())
    exotic = sum(
        1 for ch in sample if not (ch.isalnum() or ch.isspace() or ch in _ALLOWED_PUNCT)
    )
    if replacement / n > _MAX_REPLACEMENT_RATIO:
        return False
    if controls / n > _MAX_CONTROL_RATIO:
        return False
    if letters / n < _MIN_LETTER_RATIO:
        return False
    if exotic / n > _MAX_EXOTIC_RATIO:
        return False
    return _script_mix_ok(sample)


def _script_mix_ok(sample: str) -> bool:
    """A massive latin <-> non-latin mix betrays a bad codec.

    French cp1252 decoded as gb18030 keeps its ASCII letters and turns
    the accents into hanzi: latin/CJK ratio close to 1. Real prose is
    never mixed to this extent (a few foreign glosses remain marginal).
    """
    counts = script_counts(sample)
    latin = counts["latin"]
    non_latin = counts["cjk"] + counts["kana"] + counts["cyrillique"] + counts["arabe"]
    if latin == 0 or non_latin == 0:
        return True
    return min(latin, non_latin) / max(latin, non_latin) < _MAX_MIXED_SCRIPT_RATIO
