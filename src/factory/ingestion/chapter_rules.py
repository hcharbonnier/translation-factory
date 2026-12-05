"""Règles de titres de chapitre : grammaire autorisée, candidats, validation (E8 v1.1).

Deux garanties distinctes (ne jamais les confondre) :
1. **Sûreté d'exécution** — une règle est parseée par un parser maison (jamais
   ``re._parser``, jamais d'eval) en un AST de grammaire **autorisée** (whitelist),
   puis compilée depuis le rendu canonique de l'AST ; l'exécution reste bornée
   (longueur de pattern, quantificateurs bornés, matching par ligne).
2. **Correction de la règle** — ``validate_chapter_rule`` applique les contrôles
   mécaniques (codes de rejet typés) et prépare l'aperçu humain (coupures,
   candidats non couverts = faux négatifs potentiels, trous, chapitres longs).

Grammaire autorisée : littéraux, classes de caractères (plages, négation,
échappements ``\\d\\s\\w``), ancres ``^`` (début de branche) / ``$`` (fin de
branche), groupes ``(...)`` / ``(?:...)``, alternation, quantificateurs ``? * +``
et ``{n,m}`` avec ``m <= 20``. Refusé : backreferences, lookarounds, flags,
``\\p{...}``, quantificateur illimité sur un groupe, quantificateur sur un groupe
à alternation ou à quantificateur imbriqué. Les numéraux non latins (romains,
chinois/kanji, pleine largeur, arabes orientaux) passent par des classes
explicites.

Seuils : constantes documentées ci-dessous, pas de config tant qu'un besoin
opérationnel n'existe pas. Les déclencheurs de la v2 sont fixés AVANT mesure
(V2_MIN_GAIN_POINTS / V2_MAX_REJECTION_RATE) et ne sont pas révisables après.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from factory.languages import parse_chapter_number

# ---------------------------------------------------------------------------
# Codes typés (métrique par langue : distinguer erreurs de modèle, de grammaire
# et de seuils).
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
# Seuils (constants documentées).
# ---------------------------------------------------------------------------

MAX_PATTERN_CHARS = 200
MAX_REPEAT_BOUND = 20  # {n,m} : m maximal
MIN_MATCHES = 2
MAX_MATCHED_LINE_CHARS = 100
MIN_LAST_MATCH_RATIO = 0.25
LENGTH_OUTLIER_FACTOR = 5.0  # chapitre > 5x la médiane → LENGTH_OUTLIER
MAX_EXAMPLES = 10
MAX_CANDIDATES = 40  # payload E8.1 envoyé au modèle
MAX_NEGATIVES = 10
MAX_UNCOVERED = 10
MAX_PREVIEW_MATCHES = 20
# Bloc « liste » (TOC) : titres juxtaposés, sans corps de chapitre entre eux.
TOC_BLOCK_MAX_GAP_CHARS = 60

# Déclencheurs de la v2 (fixés le 19/10, avant toute mesure — non révisables) :
# gain d'E8 sur E2 < V2_MIN_GAIN_POINTS, ou taux de rejet > V2_MAX_REJECTION_RATE
# → aller-retour de génération (contre-exemples déterministes, sans reviewer).
V2_MIN_GAIN_POINTS = 15.0
V2_MAX_REJECTION_RATE = 40.0

# Ligne type table des matières : points de suite, ou fin de ligne par un numéro
# de page (tabulations / espaces multiples).
TOC_LINE_RE = re.compile(r"\.{3,}|\t\s*\d+\s*$| {3,}\d+\s*$")
SEPARATOR_LINE_RE = re.compile(r"^[\-*=#~·•…\s]{3,}$")

# Ponctuation de continuation de phrase : un vrai titre ne commence pas là
# (« 第三章，"异梦"。 » est une phrase qui cite un titre, pas un titre). Garde
# générique partagée parser / validation E8. Le point ASCII « . » est volontairement
# exclu : les lignes de TOC à points de suite (« Chapitre 1......1 ») doivent
# rester matchées pour être détectées par TOC_LINE_RE en aval ; les points de
# suspension CJK « … » et les virgules restent couverts.
TITLE_FORBIDDEN_LEAD = frozenset("，。！？；：、…,!?;:）」』》】)]}")

# Séparateurs tolérés entre le numéro et le titre (« 第3章：归来 », « Chapitre 3 - X »).
# Consommés par les patterns de profil ; la sonde de tête de titre les ignore aussi
# pour les règles qui ne les consomment pas (--chapter-regex, E8) — sinon la règle
# perdrait silencieusement ces chapitres (trous fataux).
TITLE_LEAD_SEPARATORS = " .:：、—–-"

# Nom de volume plausible : un intitulé, pas une note de fin de volume
# (« 终 », « 预告： », « …迷宫！ » sont des notes ; « 天元篇 » est un nom).
VOLUME_NAME_MIN_CHARS = 2

# Numéro de chapitre dans une ligne de titre : arabe (y compris pleine largeur
# et arabes orientaux) ou romain majuscule d'au moins deux lettres. Les numéros
# chinois/kanji relèvent des classes explicites des patterns de profil.
# Les bornes sont « pas un caractère de mot ASCII » plutôt que ``\b`` : en
# coréen (« 제1장 ») et en chinois (« 第1章 »), le chiffre est collé à des lettres
# non-ASCII, donc sans frontière de mot Unicode ; ``\b`` manquait ces titres et
# l'heuristique retombait sur le chapitre unique. Un chiffre collé à une lettre
# ASCII (« COVID19 ») reste exclu.
_HEADING_NUM_RE = re.compile(
    r"(?<![A-Za-z0-9_])([0-9０-９٠-٩]+|[IVXLCDM]{2,8})(?![A-Za-z0-9_])"
)
_MAX_HEADING_CHARS = 40
_SENTENCE_END_CHARS = frozenset(".!?。！？…；;:")
_CLOSING_CHARS = frozenset("'\"”’」』）)]}>》")


def _normalize_newlines(text: str) -> str:
    """Unifie CRLF/CR en LF avant toute lecture ligne à ligne (E8/aperçu)."""
    return text.replace("\r\n", "\n").replace("\r", "\n")


class RuleRejection(ValueError):
    """Rejet d'une règle, avec son code typé (hérite ValueError : compat parser)."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


# ---------------------------------------------------------------------------
# Grammaire autorisée : AST + parser maison + rendu canonique.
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
    options: tuple[tuple[object, ...], ...]  # alternation de concaténations
    capturing: bool


@dataclass(frozen=True)
class _Quantified:
    atom: object
    minimum: int
    maximum: int | None  # None = illimité (*, +, {n,}) — réservé aux atomes simples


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
    """Parse le pattern en AST (alternation de concaténations) ou lève _GrammarError."""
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
    """Valide le pattern contre la grammaire autorisée et renvoie sa forme canonique."""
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
    """Compile une règle de titres (utilisateur ou LLM) via la grammaire autorisée.

    Le pattern est d'abord parseé par le parser maison (whitelist) puis compilé
    **depuis le rendu canonique de l'AST** — jamais le texte reçu directement.
    Lève ``RuleRejection`` (sous-classe de ``ValueError``) avec un code typé.
    """
    return re.compile(canonical_chapter_pattern(pattern))


# ---------------------------------------------------------------------------
# Candidats de titres (E8.1) : partagés par l'heuristique du parser, le payload
# structuré et l'aperçu (faux négatifs potentiels).
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Candidate:
    """Ligne candidate au titre de chapitre (heuristique, pas une certitude)."""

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
    """Vrai si ``probe`` peut commencer un titre de chapitre.

    Garde générique (parser + validation E8) : une ligne dont le « titre » commence
    par une ponctuation de continuation de phrase est une phrase qui cite un titre
    (« 第三章，"异梦"。 »), pas un titre. Les ouvrantes (« 「《… ») restent légitimes.
    Une run de séparateurs (« 第三章：归来 », « Chapitre 3 : le rêve ») est consommée
    avant la sonde : ces titres sont légitimes, même quand la règle ne sépare pas.
    """
    stripped = probe.lstrip(TITLE_LEAD_SEPARATORS)
    return not stripped or stripped[0] not in TITLE_FORBIDDEN_LEAD


def is_volume_name(title: str) -> bool:
    """Vrai si ``title`` est un intitulé de volume plausible (pas une note)."""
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
        return False  # séparateurs et lignes de TOC ne sont jamais des titres
    return prev_blank and next_nonblank


def line_shape(line: str) -> str:
    """Forme normalisée d'une ligne (clustering E8.1) : chiffres→9, lettres→a/A…"""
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
    """Lignes candidates au titre (E8.1) : courtes, isolées, sans ponctuation de fin."""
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
# Validation mécanique d'une règle (E8.3) + aperçu.
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class RuleMatch:
    line_no: int  # 1-based
    index: int  # numéro déclaré
    text: str
    position: float  # position relative de la ligne dans le texte (0..1)
    chapter_chars: int  # caractères jusqu'au titre suivant (ou fin)


@dataclass(frozen=True)
class ChapterRuleValidation:
    pattern: str  # forme canonique (celle qui sera compilée et stockée)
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
    """Valide une règle de façon déterministe sur le texte complet (E8.3).

    Rejets typés : PATTERN_INVALID, PATTERN_OUT_OF_GRAMMAR, TOO_FEW_MATCHES,
    UNREADABLE_NUMBER, NON_CONTIGUOUS_NUMBERS, BODY_LINE_MATCH,
    CLUSTERED_MATCHES, TOC_SUSPECTED. Avertissements : LENGTH_OUTLIER.
    L'aperçu (matches = coupures, uncovered = candidats non couverts, holes,
    long_chapters) est produit même en cas de rejet, pour la relecture humaine.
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
            continue  # phrase citant un titre, pas un titre (garde générique)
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
            continue  # fragments adjacents de même numéro, fusionnés par le parser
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
    """Détecte une table des matières : lignes à points de suite ou bloc de titres
    juxtaposés dont la séquence de numéros se répète.

    Une règle qui matche un TOC produirait des doublons non adjacents, fataux à
    l'ingestion : la règle est rejetée (le dédoublonnage appartient à
    l'application de ruleset, v2). La séquence répétée n'est un signal TOC que si
    le premier bloc est une **liste** (titres juxtaposés, sans corps de chapitre
    entre eux) : une renumérotation par volume (1, 2, … puis 1, 2, …) sépare au
    contraire ses titres par le corps des chapitres et est laissée au contrôle de
    contiguïté (NON_CONTIGUOUS_NUMBERS) — sinon le code typé fausserait la
    métrique de rejet par langue.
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
    """Vrai si les k matches à ``start`` sont juxtaposés (bloc de type liste/TOC)."""
    for j in range(start, start + k - 1):
        line_end = rows[j][4] + len(rows[j][2]) + 1
        if rows[j + 1][4] - line_end > TOC_BLOCK_MAX_GAP_CHARS:
            return False
    return True
