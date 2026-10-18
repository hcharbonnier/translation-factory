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

Signale aussi les **insertions parasites** (NeTTIT 2026 : le bon terme ajouté sans
que le mauvais n'ait été retiré) : le noyau distinctif de la forme décidée
réapparaît hors de toute occurrence de cette forme.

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
    """Un noyau de la forme décidé retrouvé hors de toute occurrence de la forme."""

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


def _suffix_pattern(rules: TermRules) -> str:
    if not rules.inflections:
        return ""
    escaped = sorted((re.escape(s) for s in rules.inflections), key=len, reverse=True)
    return f"(?:{'|'.join(escaped)})?"


def _token_pattern(token: str, mode: MatchMode, rules: TermRules) -> str:
    escaped = re.escape(token)
    if mode is MatchMode.EXACT or len(token) < rules.min_core_len:
        return escaped
    return escaped + _suffix_pattern(rules)


def _phrase_pattern(
    target_form: str, mode: MatchMode, rules: TermRules
) -> re.Pattern[str]:
    prepare = fold if mode is MatchMode.PREFERRED else normalize
    tokens = prepare(target_form).split()
    if not tokens:
        return re.compile(r"(?!)")  # jamais de correspondance
    body = r"\s+".join(_token_pattern(t, mode, rules) for t in tokens)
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
) -> list[StrayForm]:
    """Insertions parasites : noyau de la forme décidée hors de toute occurrence.

    « Le bon terme ajouté, le mauvais non retiré » : `Secte de Qingyun` est
    présente, mais `Qingyun` réapparaît seul — c'est une variante résiduelle.
    Une occurrence couverte par la forme décidée ou par une autre forme décidée
    (`other_forms`, ex. « Mont Qingyun ») n'est pas un parasite.
    """
    rules = _rules_for(target_language)
    normalized = normalize(target_form)
    tokens = [t for t in normalized.split() if len(t) >= rules.min_core_len]
    if not tokens:
        return []
    core = max(tokens, key=len)

    haystack = normalize(text)
    covered: list[tuple[int, int]] = []
    for form in (target_form, *other_forms):
        for m in _phrase_pattern(form, MatchMode.INFLECTABLE, rules).finditer(haystack):
            covered.append((m.start(), m.end()))

    core_body = re.escape(core) + _suffix_pattern(rules)
    core_re = rf"(?<!\w){core_body}(?!\w)" if rules.word_boundaries else core_body
    strays: list[StrayForm] = []
    for m in re.finditer(core_re, haystack):
        if any(m.start() < end and m.end() > start for start, end in covered):
            continue
        strays.append(StrayForm(core=m.group(0), start=m.start(), end=m.end()))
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
