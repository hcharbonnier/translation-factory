"""Controles deterministes des metadonnees d'oeuvre (E-4).

Le titre et la ligne d'auteur passent par une etape LLM dediee
(`factory.translation.metadata`) : leurs nombres et quantites doivent survivre a
la traduction, sans conversion d'unite erronee (「万」 = 10 000, jamais 4 000 pour
「四万」). Ce module reutilise la logique du QA deterministe (`check_numbers`,
`chinese_to_int` via les profils de langue) en construisant un segment synthetique
de type `title`, sans modifier `qa.deterministic`.

Il porte aussi la **reparation deterministe** d'une quantite fausse : l'expression
numerique cible erronee est localisee avec le meme parseur (chiffres, mots
composes, numeraux ideographiques, romains du profil) puis remplacee par la
valeur source formatee, sans toucher au reste du titre. Quand la reparation est
impossible ou ambigue, l'appelant se replie sur la decision de bible puis sur le
titre source : jamais de nombre faux.

Il porte aussi la recherche de la decision de bible qui fait foi pour le titre de
l'oeuvre : une entite de type `title` dont la forme canonique (ou un alias) est le
titre de l'oeuvre. L'etape metadonnees et l'export preferent cette decision au
texte produit par le modele ou a `work_metadata`.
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
    """Fenetre synthetique minimale : un segment `title` porte le texte source."""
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
    """Verifie que les nombres/quantites source figurent dans la cible.

    Reutilise `qa.deterministic.check_numbers` (frontieres, graphemes du profil
    source, numeraux ideographiques via `chinese_to_int`, mots/romains de la
    cible, unites convertibles). Un titre source sans nombre passe toujours :
    le controle ne juge que la conservation des quantites, jamais la qualite
    editoriale de la traduction.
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
    """Resultat d'une reparation deterministe de quantite.

    ``repaired`` est faux quand la cible etait deja coherente, quand aucune
    expression numerique erronee n'est localisable, ou quand la substitution
    n'a pas suffi a satisfaire le controle : l'appelant se replie alors sur la
    decision de bible ou sur le titre source (jamais de nombre faux).
    """

    text: str
    repaired: bool = False
    details: str = ""


@dataclass(frozen=True)
class _NumberExpression:
    """Expression numerique localisee dans un texte cible (valeur et bornes)."""

    value: Decimal
    start: int
    end: int


def _digit_expressions(
    text: str,
    separators: tuple[str, ...],
    decimal_sep: str,
) -> list[_NumberExpression]:
    """Expressions en chiffres du profil cible, avec leurs bornes."""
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
    """Expressions en mots-nombres composees, avec leurs bornes.

    Reutilise le motif et la composition du controle generique
    (`_word_number_pattern`, `_composed_values`) ; seul le groupement en runs
    est reproduit pour conserver les bornes necessaires a la substitution.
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
    """Numeraux ideographiques du profil cible (meme grammaire que le controle)."""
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
    """Nombres romains canoniques de la cible latine, avec leurs bornes."""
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
    """Toutes les expressions numeriques localisables de la cible.

    L'ordre est celui du texte ; une expression imbriquee dans une plus longue
    est retiree pour ne jamais substituer un fragment de nombre.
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
    """Formate une valeur en chiffres arabes avec le groupement de la cible."""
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
    """Repare une quantite cible erronee en substituant l'expression fautive.

    Quand le controle des nombres echoue, les valeurs source manquantes et les
    expressions cible etrangeres a ces valeurs sont appariees : s'il y a
    exactement une valeur manquante et une expression fautive, celle-ci est
    remplacee par la valeur source formatee (chiffres arabes, groupement de la
    cible), le reste du titre etant conserve (mots, plage de chapitres). Le
    resultat n'est retenu que s'il satisfait de nouveau le controle.

    Sinon la cible est rendue inchangee, sans drapeau de reparation : aucune
    expression localisable, plusieurs candidats ambigus ou substitution
    insuffisante. L'appelant decide alors du repli (bible, puis source).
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
    # Valeurs cible exactement comme `check_numbers` : les composants d'un run
    # de mots comptent (une valeur source presente dans la cible ne doit jamais
    # etre vue comme manquante par la reparation).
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
    """Decision de bible du titre de l'oeuvre, si elle existe.

    Match deterministe : une entite de type `title` dont la forme canonique ou un
    alias designe exactement le titre de l'oeuvre (cle compacte du profil de
    variantes, casse et espaces non significatifs selon le script). La decision
    retenue est celle de l'entite dont la forme canonique est la plus longue
    (la plus specifique), puis l'ID de decision le plus petit : deux titres
    imbriques ne se departagent jamais par l'ordre de lecture de la base.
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
