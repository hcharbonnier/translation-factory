"""Vérification mécanique des termes de bible (rapport d'audit SOTA, C1.5).

Remplace la recherche par sous-chaîne (faux positifs : « Art » dans « partager »,
« Secte » dans « respect ») par une correspondance **à frontières de mots**, avec
trois modes de souplesse calqués sur les règles de glossaire :

- ``exact``       — la forme décidée, verbatim (hors casse/espaces/apostrophes) ;
- ``inflectable`` — ``exact`` + flexions simples, suffixes fournis par le profil
  de **langue cible** (`LanguageProfile.term_rules`) ;
- ``preferred``   — ``inflectable`` + repli des diacritiques et des séparateurs
  (``Méthode`` ≈ ``Methode``, ``Arc-en-ciel`` ≈ ``Arc en ciel``).

Toutes les règles viennent du profil de langue cible : les cibles CJK n'ont ni
frontières de mots ni flexion (sous-chaîne normalisée), le français tolère les
pluriels, l'anglais les pluriels simples. Aucune règle n'est codée en dur par
paire de langues — l'outil traduit de toute langue vers toute langue.

Les tokens courts portent les flexions **plurielles** quand les frontières de
mots le permettent (« Art » ≈ « Arts », « Jeu » ≈ « Jeux ») ; les mots-outils de
deux caractères restent stricts (« de » ≠ « des »).

Signale aussi les **insertions parasites** (NeTTIT 2026 : le bon terme ajouté sans
que le mauvais n'ait été retiré) : une **variante d'alias connue** de l'entité
(table d'alias) qui n'est pas la forme décidée réapparaît hors de toute
occurrence de cette forme — ex. « Daiyu » quand la forme décidée est
« Lin Daiyu ». Un mot nu inconnu (nom commun : « fleur » à côté de
« Fleur de Vie ») n'est **jamais** un parasite.

Le mode par entité (`mode_for`) respecte l'invariant 2 : pour les noms propres
(personnages, lieux) la moindre variation est un défaut de cohérence (`exact`) ;
les concepts (items, techniques) tolèrent variantes et flexions (`preferred`).
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from enum import StrEnum

from factory.languages import TermRules, get_profile
from factory.models.bible import EntityType

# Séparateurs équivalents en mode `preferred` (traits d'union typographiques).
_SEPARATORS = "\u2010-\u2015\u2212-"

# Longueur minimale d'un token court pour porter une flexion : en deçà
# (« de », « le »…), aucune flexion — un suffixe créerait un mot-outil voisin.
_MIN_SHORT_TOKEN_LEN = 3
# Marqueurs de pluriel admis sur les tokens courts (« Arts », « Jeux ») ; une
# désinence d'un seul caractère non plurielle (« e » féminin français) en est
# exclue pour ne pas fabriquer de formes fantômes (« Arte »).
_PLURAL_SINGLE = frozenset({"s", "x"})


class MatchMode(StrEnum):
    EXACT = "exact"
    INFLECTABLE = "inflectable"
    PREFERRED = "preferred"


@dataclass(frozen=True)
class TermMatch:
    """Une occurrence de la forme décidée dans le texte normalisé."""

    form: str
    start: int
    end: int


@dataclass(frozen=True)
class StrayForm:
    """Une variante d'alias connue retrouvée hors de toute occurrence décidée."""

    core: str
    start: int
    end: int


def normalize(text: str) -> str:
    """Normalisation de comparaison : apostrophes, casse, espaces.

    Comme l'ancien `_normalize` du QA (non-régression), plus la réduction des
    apostrophes typographiques (`’` → `'`).
    """
    text = text.replace("\u2019", "'").replace("\u02bc", "'")
    return re.sub(r"\s+", " ", text).strip().casefold()


def fold(text: str) -> str:
    """Repli `preferred` : normalisation + suppression des diacritiques et
    égalisation des séparateurs (traits d'union → espaces)."""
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
    """Réécriture de radical au pluriel d'un composant (« cristal » -> « cristaux »)."""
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
        # Token court exploitable : flexions plurielles tolérées (« Art »/« Arts »,
        # « Jeu »/« Jeux »), jamais pour les mots-outils de 2 caractères.
        return escaped + _suffix_pattern(rules, plural_only=True)
    return escaped


def _article_variants(token: str, rules: TermRules) -> list[str]:
    """Surfaces contractées admises pour le premier jeton d'une forme cible.

    Une forme décidée avec article définie (« le Vieux ») est reconnue dans sa
    contraction grammaticale (« du Vieux », « au Vieux ») : le contrat de QA
    vérifie le terme, pas la préposition du français. La forme nue du jeton est
    portée par `_token_pattern`, jamais dupliquée ici.
    """
    variants = [
        surface for head, surface in rules.article_contractions if head == token
    ]
    # Alternation la plus longue d'abord (« de la » avant « la »).
    variants.sort(key=len, reverse=True)
    return variants


def _phrase_pattern(
    target_form: str, mode: MatchMode, rules: TermRules
) -> re.Pattern[str]:
    prepare = fold if mode is MatchMode.PREFERRED else normalize
    tokens = prepare(target_form).split()
    if not tokens:
        return re.compile(r"(?!)")  # jamais de correspondance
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
    """Retourne la première occurrence de `target_form` dans `text`, ou `None`.

    Correspondance à frontières de mots (profil cible) : « Art » ne matche pas
    « partager », « Secte » ne matche pas « respect » ; « Lin Daiyu » matche
    « de Lin Daiyu ». Cible CJK : sous-chaîne normalisée, sans frontières.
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
    """`True` si la forme décidée apparaît dans `text` selon `mode`."""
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
    """Insertions parasites : variantes d'alias connues hors de la forme décidée.

    « Le bon terme ajouté, le mauvais non retiré » : `Secte de Qingyun` est
    présente, mais la variante connue `Qingyun` réapparaît seule — c'est un
    parasite **si `Qingyun` fait partie des alias connus de l'entité**
    (`alias_forms`, table d'alias). Un mot nu inconnu (nom commun) n'est jamais
    signalé : sans connaissance d'alias, aucun parasite n'est inventé. Une
    occurrence couverte par la forme décidée ou par une autre forme décidée
    (`other_forms`, ex. « Mont Qingyun ») n'est pas un parasite, et une alias
    strictement égale à la forme décidée non plus.

    La normalisation et les flexions suivent le `mode` de l'entité, comme
    `term_present` : en mode `preferred`, les variantes sans accent ni trait
    d'union sont repliées et donc couvertes par la forme décidée.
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
    """Mode de correspondance par type d'entité (invariant 2 : la bible décide).

    - personnages, lieux : `exact` — les noms propres ne varient pas ;
    - items, techniques : `preferred` — concepts tolérants (variantes, flexions) ;
    - factions, titres, inconnu : `inflectable` — noms communs composés
      (« Sectes de Qingyun »).
    """
    if entity_type is None:
        return MatchMode.INFLECTABLE
    value = entity_type.value if isinstance(entity_type, EntityType) else str(entity_type)
    if value in (EntityType.CHARACTER.value, EntityType.PLACE.value):
        return MatchMode.EXACT
    if value in (EntityType.ITEM.value, EntityType.TECHNIQUE.value):
        return MatchMode.PREFERRED
    return MatchMode.INFLECTABLE
