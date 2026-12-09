"""Chapter title rules: allowed grammar, candidates, validation (E8 v1.1).

Two distinct guarantees (never confuse them):
1. **Execution safety** - a rule is parsed by a home-made parser (never
   ``re._parser``, never eval) into an **allowed** grammar AST (whitelist),
   then compiled from the canonical rendering of the AST; execution stays bounded
   (pattern length, bounded quantifiers, matching per line).
2. **Rule correctness** - ``validate_chapter_rule`` applies the mechanical
   checks (typed rejection codes) and prepares the human preview (splits,
   uncovered candidates = potential false negatives, holes, long chapters).

Allowed grammar: literals, character classes (ranges, negation,
escapes ``\\d\\s\\w``), anchors ``^`` (branch start) / ``$`` (branch
end), groups ``(...)`` / ``(?:...)``, alternation, quantifiers ``? * +``
and ``{n,m}`` with ``m <= 20``. Rejected: backreferences, lookarounds, flags,
``\\p{...}``, unbounded quantifier on a group, quantifier on an alternation group
or on a nested quantifier. Non-Latin numerals (Roman,
Chinese/kanji, full-width, Eastern Arabic) go through explicit classes.

Thresholds: constants documented below, no config as long as an operational
need does not exist. The v2 triggers are set BEFORE measurement
(V2_MIN_GAIN_POINTS / V2_MAX_REJECTION_RATE) and are not revisable afterwards.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from factory.languages import parse_chapter_number

# ---------------------------------------------------------------------------
# Typed codes (per-language metric: distinguish model, grammar
# and threshold errors).
# ---------------------------------------------------------------------------

CODE_PATTERN_INVALID = "PATTERN_INVALID"
CODE_OUT_OF_GRAMMAR = "PATTERN_OUT_OF_GRAMMAR"
CODE_TOO_FEW_MATCHES = "TOO_FEW_MATCHES"
CODE_UNREADABLE_NUMBER = "UNREADABLE_NUMBER"
CODE_NON_CONTIGUOUS = "NON_CONTIGUOUS_NUMBERS"
CODE_BODY_LINE_MATCH = "BODY_LINE_MATCH"
CODE_CLUSTERED = "CLUSTERED_MATCHES"
CODE_TOC_SUSPECTED = "TOC_SUSPECTED"
CODE_LENGTH_OUTLIER = "LENGTH_OUTLIER"
CODE_E2_DIVERGENCE = "E2_DIVERGENCE"

# ---------------------------------------------------------------------------
# Thresholds (documented constants).
# ---------------------------------------------------------------------------

MAX_PATTERN_CHARS = 200
MAX_REPEAT_BOUND = 20  # {n,m} : maximal m
MIN_MATCHES = 2
MAX_MATCHED_LINE_CHARS = 100
MIN_LAST_MATCH_RATIO = 0.25
LENGTH_OUTLIER_FACTOR = 5.0  # chapter > 5x the median -> LENGTH_OUTLIER
MAX_EXAMPLES = 10
MAX_CANDIDATES = 40  # E8.1 payload sent to the model
MAX_NEGATIVES = 10
MAX_UNCOVERED = 10
MAX_PREVIEW_MATCHES = 20
# "List" block (TOC): juxtaposed titles, with no chapter body between them.
TOC_BLOCK_MAX_GAP_CHARS = 60

# v2 triggers (set on 19/10, before any measurement - not revisable):
# E8 gain over E2 < V2_MIN_GAIN_POINTS, or rejection rate > V2_MAX_REJECTION_RATE
# -> generation round trip (deterministic counterexamples, without reviewer).
V2_MIN_GAIN_POINTS = 15.0
V2_MAX_REJECTION_RATE = 40.0

# Table-of-contents-like line: leader dots, or line ending with a page
# number (tabs / multiple spaces).
TOC_LINE_RE = re.compile(r"\.{3,}|\t\s*\d+\s*$| {3,}\d+\s*$")
SEPARATOR_LINE_RE = re.compile(r"^[\-*=#~·•…\s]{3,}$")

# Sentence-continuation punctuation: a real title does not start there
# (a CJK sentence quoting a title is a sentence, not a title). Shared
# generic guard parser / E8 validation. The ASCII dot "." is deliberately
# excluded: TOC lines with leader dots ("Chapter 1......1") must
# remain matched to be detected by TOC_LINE_RE downstream; the CJK
# ellipsis and commas remain covered.
TITLE_FORBIDDEN_LEAD = frozenset("，。！？；：、…,!?;:）」』》】)]}")

# Separators tolerated between the number and the title (e.g. a CJK title, "Chapitre 3 - X").
# Consumed by the profile patterns; the title-head probe also ignores them
# for rules that do not consume them (--chapter-regex, E8) - otherwise the rule
# would silently lose these chapters (fatal holes).
TITLE_LEAD_SEPARATORS = " .:：、—–-"

# Plausible volume name: a title, not an end-of-volume note
# (short end markers are notes; a volume title is a name).
VOLUME_NAME_MIN_CHARS = 2

# Chapter number in a title line: Arabic (including full-width
# and Eastern Arabic) or uppercase Roman of at least two letters. The
# Chinese/kanji numbers fall under the explicit classes of the profile patterns.
# The bounds are "not an ASCII word character" rather than ``\b``: in
# Korean and Chinese, the digit is glued to non-ASCII letters,
# hence with no Unicode word boundary; ``\b`` missed these titles and
# the heuristic fell back to a single chapter. A digit glued to an ASCII
# letter ("COVID19") remains excluded.
_HEADING_NUM_RE = re.compile(
    r"(?<![A-Za-z0-9_])([0-9０-９٠-٩]+|[IVXLCDM]{2,8})(?![A-Za-z0-9_])"
)
_MAX_HEADING_CHARS = 40
_SENTENCE_END_CHARS = frozenset(".!?。！？…；;:")
_CLOSING_CHARS = frozenset("'\"”’」』）)]}>》")


def _normalize_newlines(text: str) -> str:
    """Unify CRLF/CR into LF before any line-by-line read (E8/preview)."""
    return text.replace("\r\n", "\n").replace("\r", "\n")


class RuleRejection(ValueError):
    """Rejection of a rule, with its typed code (inherits ValueError: parser compatibility)."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


# ---------------------------------------------------------------------------
# Allowed grammar: AST + home-made parser + canonical rendering.
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class _Literal:
    text: str


@dataclass(frozen=True)
class _AnyChar:
    pass


@dataclass(frozen=True)
class _Escape:
    text: str


@dataclass(frozen=True)
class _CharClass:
    items: tuple[str | tuple[str, str] | _Escape, ...]
    negated: bool


@dataclass(frozen=True)
class _Group:
    options: tuple[tuple[object, ...], ...]  # alternation of concatenations
    capturing: bool


@dataclass(frozen=True)
class _Quantified:
    atom: object
    minimum: int
    maximum: int | None  # None = unbounded (*, +, {n,}) - reserved for simple atoms


@dataclass(frozen=True)
class _Anchor:
    start: bool  # True = ^, False = $


class _GrammarError(ValueError):
    pass


_META_CHARS = frozenset("\\^$.[]()|*+?{}")
_CLASS_META = frozenset("]\\^-")
_SIMPLE_ESCAPES = frozenset("dDsSwW")
_ESCAPE_LITERALS = frozenset("\\^$.[]()|*+?{}-/")


def _parse_pattern(pattern: str) -> tuple[tuple[object, ...], ...]:
    """Parse the pattern into an AST (alternation of concatenations) or raise _GrammarError."""
    options, index = _parse_alternation(pattern, 0)
    if index != len(pattern):
        raise _GrammarError(f"caractère inattendu à la position {index} : {pattern[index]!r}")
    return options


def _parse_alternation(s: str, i: int) -> tuple[tuple[tuple[object, ...], ...], int]:
    options: list[tuple[object, ...]] = []
    while True:
        parts, i = _parse_concat(s, i)
        if not parts:
            raise _GrammarError(f"branche vide à la position {i}")
        options.append(tuple(parts))
        if i < len(s) and s[i] == "|":
            i += 1
            continue
        return tuple(options), i


def _parse_concat(s: str, i: int) -> tuple[list[object], int]:
    parts: list[object] = []
    while i < len(s) and s[i] not in "|)":
        ch = s[i]
        if ch == "^":
            if not parts:
                parts.append(_Anchor(start=True))
                i += 1
                continue
            raise _GrammarError(f"ancre ^ hors début de branche (position {i})")
        if ch == "$":
            if i + 1 >= len(s) or s[i + 1] in "|)":
                parts.append(_Anchor(start=False))
                i += 1
                continue
            raise _GrammarError(f"ancre $ hors fin de branche (position {i})")
        atom, i = _parse_atom(s, i)
        quantified, i = _parse_quantifier(s, i, atom)
        parts.append(quantified)
    return parts, i


def _parse_atom(s: str, i: int) -> tuple[object, int]:
    ch = s[i]
    if ch == "(":
        capturing = True
        j = i + 1
        if s.startswith("(?:", i):
            capturing = False
            j = i + 3
        elif j < len(s) and s[j] == "?":
            raise _GrammarError(f"groupe non autorisé à la position {i} : seuls (...) et (?:...) sont admis")
        options, j = _parse_alternation(s, j)
        if j >= len(s) or s[j] != ")":
            raise _GrammarError(f"groupe non fermé à la position {i}")
        return _Group(options=options, capturing=capturing), j + 1
    if ch == "[":
        return _parse_char_class(s, i)
    if ch == ".":
        return _AnyChar(), i + 1
    if ch == "\\":
        return _parse_escape(s, i)
    if ch in _META_CHARS:
        raise _GrammarError(f"métacaractère non autorisé à la position {i} : {ch!r}")
    return _Literal(ch), i + 1


def _parse_escape(s: str, i: int) -> tuple[object, int]:
    if i + 1 >= len(s):
        raise _GrammarError("échappement tronqué en fin de pattern")
    nxt = s[i + 1]
    if nxt in _SIMPLE_ESCAPES:
        return _Escape("\\" + nxt), i + 2
    if nxt in _ESCAPE_LITERALS:
        return _Escape("\\" + nxt), i + 2
    raise _GrammarError(f"échappement non autorisé : \\{nxt}")


def _parse_char_class(s: str, i: int) -> tuple[_CharClass, int]:
    j = i + 1
    negated = False
    if j < len(s) and s[j] == "^":
        negated = True
        j += 1
    items: list[str | tuple[str, str] | _Escape] = []
    first = True
    pending_range: str | None = None
    while j < len(s) and (s[j] != "]" or first):
        first = False
        ch = s[j]
        if ch == "\\":
            esc, j = _parse_escape(s, j)
            if pending_range is not None or not isinstance(esc, _Escape):
                raise _GrammarError("borne de plage invalide dans une classe")
            items.append(esc)
            continue
        if ch == "]":
            items.append(ch)
            j += 1
            continue
        if ch == "-" and pending_range is None and items and j + 1 < len(s) and s[j + 1] != "]":
            last = items[-1]
            if isinstance(last, str) and len(last) == 1:
                pending_range = last
                items.pop()
                j += 1
                continue
            raise _GrammarError("borne de plage invalide dans une classe")
        if pending_range is not None:
            if ch < pending_range:
                raise _GrammarError("plage de classe inversée")
            items.append((pending_range, ch))
            pending_range = None
            j += 1
            continue
        items.append(ch)
        j += 1
    if j >= len(s) or s[j] != "]":
        raise _GrammarError(f"classe non fermée à la position {i}")
    if pending_range is not None:
        items.append("-")
    if not items:
        raise _GrammarError("classe vide")
    return _CharClass(items=tuple(items), negated=negated), j + 1


def _parse_quantifier(s: str, i: int, atom: object) -> tuple[object, int]:
    if i >= len(s) or s[i] not in "?*+{":
        return atom, i
    ch = s[i]
    if ch == "?":
        minimum, maximum, j = 0, 1, i + 1
    elif ch == "*":
        minimum, maximum, j = 0, None, i + 1
    elif ch == "+":
        minimum, maximum, j = 1, None, i + 1
    else:
        m = re.match(r"\{(\d+)(?:,(\d*))?\}", s[i:])
        if m is None:
            raise _GrammarError(f"quantificateur mal formé à la position {i}")
        minimum = int(m.group(1))
        rest, j = m.group(0), i + m.end()
        if m.group(2) is None:
            maximum = minimum
        elif m.group(2):
            maximum = int(m.group(2))
        else:
            maximum = None
        if maximum is not None and (maximum > MAX_REPEAT_BOUND or maximum < minimum):
            raise _GrammarError(f"quantificateur hors bornes : {rest}")
        if minimum > MAX_REPEAT_BOUND:
            raise _GrammarError(f"quantificateur hors bornes : {rest}")
    if isinstance(atom, _Group):
        if maximum is None:
            raise _GrammarError("quantificateur illimité sur un groupe interdit")
        if len(atom.options) > 1 or _contains_quantifier(atom):
            raise _GrammarError(
                "quantificateur sur un groupe à alternation ou à quantificateur imbriqué interdit"
            )
    return _Quantified(atom=atom, minimum=minimum, maximum=maximum), j


def _contains_quantifier(node: object) -> bool:
    if isinstance(node, _Quantified):
        return True
    if isinstance(node, _Group):
        return any(
            _contains_quantifier(part) for option in node.options for part in option
        )
    return False


def _render(options: tuple[tuple[object, ...], ...]) -> str:
    return "|".join(_render_concat(option) for option in options)


def _render_concat(parts: tuple[object, ...]) -> str:
    return "".join(_render_node(part) for part in parts)


def _render_node(node: object) -> str:
    if isinstance(node, _Literal):
        return "".join(f"\\{ch}" if ch in _META_CHARS else ch for ch in node.text)
    if isinstance(node, _AnyChar):
        return "."
    if isinstance(node, _Escape):
        return node.text
    if isinstance(node, _Anchor):
        return "^" if node.start else "$"
    if isinstance(node, _CharClass):
        body = "".join(_render_class_item(item) for item in node.items)
        return "[" + ("^" if node.negated else "") + body + "]"
    if isinstance(node, _Group):
        inner = _render(node.options)
        return f"({inner})" if node.capturing else f"(?:{inner})"
    if isinstance(node, _Quantified):
        return _render_node(node.atom) + _render_quant(node)
    raise AssertionError(f"nœud inconnu : {type(node).__name__}")


def _render_class_item(item: str | tuple[str, str] | _Escape) -> str:
    if isinstance(item, _Escape):
        return item.text
    if isinstance(item, tuple):
        return f"{_esc_class(item[0])}-{_esc_class(item[1])}"
    return _esc_class(item)


def _esc_class(ch: str) -> str:
    return f"\\{ch}" if ch in _CLASS_META else ch


def _render_quant(node: _Quantified) -> str:
    if node.minimum == 0 and node.maximum == 1:
        return "?"
    if node.minimum == 0 and node.maximum is None:
        return "*"
    if node.minimum == 1 and node.maximum is None:
        return "+"
    if node.maximum is None:
        return f"{{{node.minimum},}}"
    if node.minimum == node.maximum:
        return f"{{{node.minimum}}}"
    return f"{{{node.minimum},{node.maximum}}}"


def canonical_chapter_pattern(pattern: str) -> str:
    """Validate the pattern against the allowed grammar and return its canonical form."""
    if not pattern or len(pattern) > MAX_PATTERN_CHARS:
        raise RuleRejection(
            CODE_PATTERN_INVALID,
            f"règle de titres invalide : longueur attendue entre 1 et {MAX_PATTERN_CHARS} caractères",
        )
    try:
        ast = _parse_pattern(pattern)
        canonical = _render(ast)
        compiled = re.compile(canonical)
    except (_GrammarError, re.error) as exc:
        raise RuleRejection(CODE_OUT_OF_GRAMMAR, f"règle de titres hors grammaire autorisée : {exc}") from exc
    if compiled.groups < 1:
        raise RuleRejection(
            CODE_PATTERN_INVALID,
            "règle de titres invalide : au moins un groupe (numéro) est requis",
        )
    return canonical


def compile_chapter_regex(pattern: str) -> re.Pattern[str]:
    """Compile a title rule (user or LLM) via the allowed grammar.

    The pattern is first parsed by the home-made parser (whitelist) then compiled
    **from the canonical rendering of the AST** - never the received text directly.
    Raises ``RuleRejection`` (subclass of ``ValueError``) with a typed code.
    """
    return re.compile(canonical_chapter_pattern(pattern))


# ---------------------------------------------------------------------------
# Title candidates (E8.1): shared by the parser heuristic, the structured payload
# and the preview (potential false negatives).
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Candidate:
    """Line candidate for a chapter title (heuristic, not a certainty)."""

    line_no: int  # 1-based
    text: str
    number: int | None
    shape: str


def heading_number(line: str) -> int | None:
    match = _HEADING_NUM_RE.search(line)
    if match is None:
        return None
    return parse_chapter_number(match.group(1))


def title_start_ok(probe: str) -> bool:
    """True if ``probe`` can start a chapter title.

    Generic guard (parser + E8 validation): a line whose "title" starts
    with sentence-continuation punctuation is a sentence quoting a title,
    not a title. Opening marks remain legitimate.
    A run of separators (e.g. "Chapitre 3 : X") is consumed
    before the probe: these titles are legitimate, even when the rule does not separate.
    """
    stripped = probe.lstrip(TITLE_LEAD_SEPARATORS)
    return not stripped or stripped[0] not in TITLE_FORBIDDEN_LEAD


def is_volume_name(title: str) -> bool:
    """True if ``title`` is a plausible volume title (not a note)."""
    stripped = title.strip()
    if len(stripped) < VOLUME_NAME_MIN_CHARS:
        return False
    if not title_start_ok(stripped):
        return False
    return stripped[-1] not in TITLE_FORBIDDEN_LEAD | _SENTENCE_END_CHARS


def is_heading_line(line: str, prev_blank: bool, next_nonblank: bool) -> bool:
    stripped = line.strip()
    if not stripped or len(stripped) > _MAX_HEADING_CHARS:
        return False
    if stripped[-1] in _SENTENCE_END_CHARS or stripped[-1] in _CLOSING_CHARS:
        return False
    if SEPARATOR_LINE_RE.match(stripped) or TOC_LINE_RE.search(stripped):
        return False  # separators and TOC lines are never titles
    return prev_blank and next_nonblank


def line_shape(line: str) -> str:
    """Normalized shape of a line (E8.1 clustering): digits->9, letters->a/A..."""
    out: list[str] = []
    for ch in line:
        if ch.isdigit():
            out.append("9")
        elif ch.isascii() and ch.isalpha():
            out.append("a" if ch.islower() else "A")
        elif ch.isspace():
            out.append(" ")
        elif "\u3040" <= ch <= "\u30ff":
            out.append("K")
        elif "\u3400" <= ch <= "\u9fff" or "\uf900" <= ch <= "\ufaff":
            out.append("H")
        elif ch.isalpha():
            out.append("a" if ch.islower() else "A")
        else:
            out.append(ch)
    return "".join(out)


def extract_candidates(text: str) -> list[Candidate]:
    """Candidate title lines (E8.1): short, isolated, without ending punctuation."""
    lines = text.split("\n")
    out: list[Candidate] = []
    for i, line in enumerate(lines):
        stripped = line.strip()
        prev_blank = i == 0 or not lines[i - 1].strip()
        next_nonblank = i + 1 < len(lines) and bool(lines[i + 1].strip())
        if not is_heading_line(line, prev_blank, next_nonblank):
            continue
        out.append(
            Candidate(
                line_no=i + 1,
                text=stripped,
                number=heading_number(stripped),
                shape=line_shape(stripped),
            )
        )
    return out


# ---------------------------------------------------------------------------
# Mechanical validation of a rule (E8.3) + preview.
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class RuleMatch:
    line_no: int  # 1-based
    index: int  # declared number
    text: str
    position: float  # relative position of the line in the text (0..1)
    chapter_chars: int  # characters up to the next title (or end)


@dataclass(frozen=True)
class ChapterRuleValidation:
    pattern: str  # canonical form (the one that will be compiled and stored)
    ok: bool
    code: str | None
    reason: str | None
    match_count: int
    examples: tuple[str, ...]
    matches: tuple[RuleMatch, ...] = ()
    warnings: tuple[str, ...] = ()
    uncovered: tuple[str, ...] = ()
    holes: tuple[int, ...] = ()
    long_chapters: tuple[int, ...] = ()


def validate_chapter_rule(pattern: str, text: str) -> ChapterRuleValidation:
    """Validate a rule deterministically on the full text (E8.3).

    Typed rejections: PATTERN_INVALID, PATTERN_OUT_OF_GRAMMAR, TOO_FEW_MATCHES,
    UNREADABLE_NUMBER, NON_CONTIGUOUS_NUMBERS, BODY_LINE_MATCH,
    CLUSTERED_MATCHES, TOC_SUSPECTED. Warnings: LENGTH_OUTLIER.
    The preview (matches = splits, uncovered = uncovered candidates, holes,
    long_chapters) is produced even in case of rejection, for human review.
    """
    try:
        canonical = canonical_chapter_pattern(pattern)
        compiled = re.compile(canonical)
    except RuleRejection as exc:
        return ChapterRuleValidation(
            pattern=pattern,
            ok=False,
            code=exc.code,
            reason=str(exc),
            match_count=0,
            examples=(),
        )

    text = _normalize_newlines(text)
    lines = text.split("\n")
    total = max(len(text), 1)
    offset = 0
    raw_numbers: list[int] = []
    matched_lines: set[int] = set()
    match_rows: list[tuple[int, int, str, float, int]] = []  # line_no, number, text, pos, start
    for i, line in enumerate(lines):
        match = compiled.match(line)
        line_start = offset
        offset += len(line) + 1
        if match is None:
            continue
        groups = match.groups()
        title_probe = ((groups[1] if len(groups) > 1 else "") or "").strip() or line[
            match.end() :
        ].strip()
        if not title_start_ok(title_probe):
            continue  # sentence quoting a title, not a title (generic guard)
        stripped = line.strip()
        if len(stripped) > MAX_MATCHED_LINE_CHARS:
            return ChapterRuleValidation(
                pattern=canonical,
                ok=False,
                code=CODE_BODY_LINE_MATCH,
                reason=(
                    f"match dans le corps du texte (ligne de {len(stripped)} caractères) : "
                    f"{stripped[:60]!r}"
                ),
                match_count=len(match_rows),
                examples=tuple(r[2] for r in match_rows[:MAX_EXAMPLES]),
                matches=_rule_matches(match_rows, lines, total),
            )
        raw_number = match.group(1)
        number = parse_chapter_number(raw_number) if raw_number else None
        if number is None:
            return ChapterRuleValidation(
                pattern=canonical,
                ok=False,
                code=CODE_UNREADABLE_NUMBER,
                reason=f"numéro de chapitre illisible : {raw_number!r}",
                match_count=len(match_rows),
                examples=tuple(r[2] for r in match_rows[:MAX_EXAMPLES]),
                matches=_rule_matches(match_rows, lines, total),
            )
        raw_numbers.append(number)
        matched_lines.add(i + 1)
        match_rows.append((i + 1, number, stripped, line_start / total, line_start))

    count = len(match_rows)
    if count < MIN_MATCHES:
        return ChapterRuleValidation(
            pattern=canonical,
            ok=False,
            code=CODE_TOO_FEW_MATCHES,
            reason=f"moins de {MIN_MATCHES} titres matchés ({count})",
            match_count=count,
            examples=tuple(r[2] for r in match_rows[:MAX_EXAMPLES]),
            matches=_rule_matches(match_rows, lines, total),
        )

    toc = _toc_reason(raw_numbers, match_rows)
    if toc is not None:
        return ChapterRuleValidation(
            pattern=canonical,
            ok=False,
            code=CODE_TOC_SUSPECTED,
            reason=toc,
            match_count=count,
            examples=tuple(r[2] for r in match_rows[:MAX_EXAMPLES]),
            matches=_rule_matches(match_rows, lines, total),
        )

    merged: list[int] = []
    for number in raw_numbers:
        if merged and merged[-1] == number:
            continue  # adjacent fragments of the same number, merged by the parser
        merged.append(number)
    for prev, cur in zip(merged, merged[1:], strict=False):
        if cur != prev + 1:
            return ChapterRuleValidation(
                pattern=canonical,
                ok=False,
                code=CODE_NON_CONTIGUOUS,
                reason=f"numéros non contigus ({prev} → {cur}) : un trou serait fatal à l'ingestion",
                match_count=count,
                examples=tuple(r[2] for r in match_rows[:MAX_EXAMPLES]),
                matches=_rule_matches(match_rows, lines, total),
                holes=tuple(sorted(set(range(min(merged), max(merged) + 1)) - set(merged))),
            )

    last_pos = match_rows[-1][3]
    if last_pos < MIN_LAST_MATCH_RATIO:
        return ChapterRuleValidation(
            pattern=canonical,
            ok=False,
            code=CODE_CLUSTERED,
            reason=(
                f"découpage concentré en début de fichier "
                f"(dernier titre à {last_pos:.0%} du texte)"
            ),
            match_count=count,
            examples=tuple(r[2] for r in match_rows[:MAX_EXAMPLES]),
            matches=_rule_matches(match_rows, lines, total),
        )

    matches = _rule_matches(match_rows, lines, total)
    warnings: list[str] = []
    long_chapters: tuple[int, ...] = ()
    lengths = [m.chapter_chars for m in matches if m.chapter_chars > 0]
    if lengths:
        median = sorted(lengths)[len(lengths) // 2]
        if median > 0:
            outliers = tuple(
                m.index for m in matches if m.chapter_chars > LENGTH_OUTLIER_FACTOR * median
            )
            if outliers:
                warnings.append(CODE_LENGTH_OUTLIER)
                long_chapters = outliers

    uncovered = tuple(
        c.text for c in extract_candidates(text) if c.line_no not in matched_lines
    )[:MAX_UNCOVERED]

    return ChapterRuleValidation(
        pattern=canonical,
        ok=True,
        code=None,
        reason=None,
        match_count=count,
        examples=tuple(m.text for m in matches[:MAX_EXAMPLES]),
        matches=matches[:MAX_PREVIEW_MATCHES],
        warnings=tuple(warnings),
        uncovered=uncovered,
        long_chapters=long_chapters,
    )


def _rule_matches(
    rows: list[tuple[int, int, str, float, int]], lines: list[str], total: int
) -> tuple[RuleMatch, ...]:
    out: list[RuleMatch] = []
    for k, (line_no, number, text, pos, start) in enumerate(rows):
        end = rows[k + 1][4] if k + 1 < len(rows) else len("\n".join(lines))
        out.append(
            RuleMatch(
                line_no=line_no,
                index=number,
                text=text,
                position=pos,
                chapter_chars=max(end - start, 0),
            )
        )
    return tuple(out)


def _toc_reason(
    numbers: list[int], rows: list[tuple[int, int, str, float, int]]
) -> str | None:
    """Detect a table of contents: lines with leader dots or a block of juxtaposed
    titles whose number sequence repeats.

    A rule that matches a TOC would produce non-adjacent duplicates, fatal at
    ingestion: the rule is rejected (deduplication belongs to the
    ruleset application, v2). The repeated sequence is a TOC signal only if
    the first block is a **list** (juxtaposed titles, with no chapter body
    between them): a per-volume renumbering (1, 2, ... then 1, 2, ...) separates
    its titles by the chapter body instead and is left to the contiguity
    check (NON_CONTIGUOUS_NUMBERS) - otherwise the typed code would skew the
    rejection metric per language.
    """
    for row in rows:
        if TOC_LINE_RE.search(row[2]):
            return f"ligne type table des matières matchée : {row[2][:60]!r}"
    n = len(numbers)
    for k in range(n // 2, 1, -1):
        for start in range(0, n - 2 * k + 1):
            if (
                numbers[start : start + k] == numbers[start + k : start + 2 * k]
                and _is_list_block(rows, start, k)
            ):
                return (
                    f"séquence de numéros répétée ({numbers[start:start + k]}) : "
                    "table des matières probable"
                )
    return None


def _is_list_block(rows: list[tuple[int, int, str, float, int]], start: int, k: int) -> bool:
    """True if the k matches at ``start`` are juxtaposed (list/TOC-type block)."""
    for j in range(start, start + k - 1):
        line_end = rows[j][4] + len(rows[j][2]) + 1
        if rows[j + 1][4] - line_end > TOC_BLOCK_MAX_GAP_CHARS:
            return False
    return True
