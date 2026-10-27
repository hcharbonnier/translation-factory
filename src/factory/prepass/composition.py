"""Pré-passe, cohérence des entités composées (plan nommage N4, D-N7/N6).

Détection **pure, sans LLM** : « Rusty Lake » et « Rusty Lake Tavern » partagent
une racine — la taverne est sur le lac — et leurs formes cibles doivent rester
compatibles (« Lac Rouillé » ⊂ « Taverne du Lac Rouillé »). Le lien est établi
mécaniquement sur la table d'alias existante (Aho-Corasick, invariant 3 —
jamais de vectoriel), aux frontières de mots du profil **source**
(``LanguageProfile.term_rules``) ; l'incohérence éventuelle est comparée en
espace normalisé (`qa.term_check` : ``normalize`` puis repli ``fold``),
frontières de mots du profil **cible**.

La correction n'est jamais automatique (D-N7) : les incohérences sont injectées
par ID au relecteur (N3) et au conseil, qui tranchent. ``qa/deterministic.py``
n'est pas concerné : le contrôle est **amont, sur la bible**, pas sur le texte
traduit.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass

from factory.context.alias_index import AliasIndex
from factory.languages import get_profile
from factory.qa.term_check import MatchMode, term_present

#: Version du format injecté (relecteur, conseil) : entre dans la clé
#: d'idempotence de la relecture — changer le rendu rejoue la revue
#: (invariant 6).
COMPOSITE_INPUT_VERSION = 1

#: Caractère de mot (frontières de mots du profil source) : lettres, chiffres,
#: soulignement — tout script alphabétique inclus.
_WORD_CHAR = re.compile(r"\w", re.UNICODE)


@dataclass(frozen=True)
class CompositeLink:
    """Lien de composition : un alias d'une entité **contient** l'alias d'une autre.

    `entity_long` porte l'entité de l'alias englobant (`alias_long`),
    `entity_short` celle de l'alias contenu (`alias_short`) — jamais la même
    (les variantes internes d'une entité ne sont pas des composées), jamais un
    simple égal (deux entités de même forme, c'est une collision, pas une
    composition).
    """

    entity_long: str
    entity_short: str
    alias_long: str
    alias_short: str


@dataclass(frozen=True)
class CompositeIssue:
    """Incohérence : la forme cible du composé ne contient pas celle de la composante."""

    entity_long: str
    entity_short: str
    alias_long: str
    alias_short: str
    target_long: str
    target_short: str


def _word_bounded(haystack: str, start: int, end: int) -> bool:
    """Match à frontières de mots : pas collé à un mot plus large (« Han » hors
    de « Hannah », « Art » hors de « partager »)."""
    if start > 0 and _WORD_CHAR.match(haystack[start - 1]):
        return False
    return not (end < len(haystack) and _WORD_CHAR.match(haystack[end]))


def find_composites(
    aliases: Iterable[tuple[str, str]], *, source_language: str | None = "zh-s"
) -> list[CompositeLink]:
    """Liens de composition de la table d'alias (formes canoniques et alias).

    Pour chaque alias long contenant l'alias **d'une autre entité** (matching
    exact Aho-Corasick, invariant 3), un lien `(entity_long, entity_short,
    alias_long, alias_short)`. Frontières de mots du profil **source**
    (`term_rules.word_boundaries`) : un script sans espaces (CJK) relie par
    sous-chaîne, un script latin exige que l'alias contenu ne soit pas collé à
    un mot plus large (« Han » n'est pas une composante de « Hannah »).

    L'entrée et la sortie sont déterministes et d'ordre stable : liens
    dédupliqués, triés `(entity_long, entity_short, alias_long, alias_short)`.
    Une forme partagée par deux entités (collision) n'englobe qu'une seule
    entité dans l'automaton ; la collision relève de la relecture (N3), pas
    de la composition.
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
    """La forme cible de la composante apparaît dans celle du composé.

    Comparaison normalisée (`qa.term_check`) : espace `normalize` avec flexions
    du profil cible (`INFLECTABLE`, pluriels admis — « Lacs Rouillés » contient
    « Lac Rouillé »), puis repli `fold` (diacritiques et séparateurs — « Lac
    Rouillé » ≈ « lac rouille »). Les frontières de mots suivent le profil
    cible : « Art » n'est pas contenu dans « Taverne du partage ».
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
    """Incohérences des entités composées, dans l'ordre des liens.

    `target_forms` : formes cibles par ID d'entité (les décisions relues). Un
    côté sans forme (non décidé) n'est pas comparable : aucun signalement —
    l'incohérence ne se juge que sur deux formes tranchées. Une paire cohérente
    (la composante se retrouve dans le composé, comparaison normalisée) n'est
    pas signalée.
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
    """Rendu normalisé des incohérences (relecteur, conseil) — par ID (D-N3)."""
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
