"""Tolerance des formes courtes de noms, partagee par la QA et l'audit.

La QA deterministe (`qa.deterministic.check_names`) et l'audit de coherence
(`audit.arc_audit.check_term_variants`) doivent appliquer **la meme** regle
lorsqu'un segment source emploie un alias strictement plus court que la forme
canonique de l'entite. Ce module heberge le matcher de formes externes et les
helpers de bord cible, sans dependance au pipeline ni au LLM.

Regle (invariant 2 : la bible decide) : la tolerance ne s'ouvre que si
**toutes** les formes source matchees sont strictement plus courtes que la
forme canonique. Un bord contigu (prefixe ou suffixe) de la forme cible est
alors admis, avec au moins deux mots pleins ; un profil cible sans stopwords
(non calibre) ou une cible a script sans espaces (CJK) desactive la tolerance.
Aucune forme inventee, aucun assemblage de jetons disjoints.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Sequence

from factory.context.alias_index import AliasMatch
from factory.languages import NameQaRules, form_uses_spaces
from factory.models.bible import Entity, TermDecision
from factory.qa import term_check

#: Jetons alphabetiques Unicode (lettres seules) d'une forme cible.
NAME_TOKEN_RE = re.compile(r"[^\W\d_]+", re.UNICODE)

#: Nombre maximal de jetons d'un run court : une "forme courte" ne s'etend pas
#: sur une longue enumeration ; borne le cout sur les formes cibles tres longues.
SHORT_RUN_MAX_TOKENS = 8


def outermost_match_forms(matches: Sequence[AliasMatch]) -> list[AliasMatch]:
    """Matchs les plus externes, en conservant la **forme** de chaque occurrence.

    Meme semantique d'inclusion que `outermost_matches` : seuls les matchs
    **strictement inclus** dans un match de portee plus grande sont supprimes ;
    les occurrences autonomes restent controlees, deux entites de portee **egale**
    sur le meme span ne se suppriment pas l'une l'autre, un chevauchement partiel
    n'est pas une inclusion et est conserve. Deduplication par couple
    (entite, forme) dans l'ordre d'apparition : une meme entite peut donc porter
    plusieurs formes dans un segment (forme canonique **et** alias court).
    """
    kept: list[AliasMatch] = []
    seen: set[tuple[str, str]] = set()
    for match in matches:
        match_len = match.end - match.start
        if any(
            other.end - other.start > match_len
            and other.start <= match.start
            and other.end >= match.end
            for other in matches
        ):
            continue
        key = (match.entity_id, match.form)
        if key not in seen:
            seen.add(key)
            kept.append(match)
    return kept


def outermost_matches(matches: Sequence[AliasMatch]) -> list[str]:
    """Entites des matchs, en ignorant les alias **inclus** dans un plus long.

    Seuls les matchs **strictement inclus** dans un match de portee plus grande
    sont supprimes. Les occurrences autonomes du meme alias restent controlees ;
    deux entites de portee **egale** sur le meme span ne se suppriment pas l'une
    l'autre ; un chevauchement partiel n'est pas une inclusion et est conserve.
    Deduplication dans l'ordre d'apparition.
    """
    kept: list[str] = []
    seen: set[str] = set()
    for match in outermost_match_forms(matches):
        if match.entity_id not in seen:
            seen.add(match.entity_id)
            kept.append(match.entity_id)
    return kept


def distinctive_tokens(form: str, rules: NameQaRules) -> list[str]:
    """Jetons distinctifs d'une forme cible (repli generique, profil-driven).

    Script a espaces : mots pleins hors ``stopwords`` et au-dela de
    ``min_distinctive_len`` ; a defaut, mots de deux lettres au moins. Script
    sans espaces (CJK) : la forme entiere est le jeton (la correspondance y est
    deja une sous-chaine normalisee). Un profil inconnu n'a ni stopwords ni
    seuil surcharge : les jetons longs restent un repli sur.
    """
    normalized = term_check.normalize(form)
    if not form_uses_spaces(form):
        return [normalized] if normalized else []
    tokens = [
        token
        for token in NAME_TOKEN_RE.findall(normalized)
        if token not in rules.stopwords
    ]
    distinctive = [token for token in tokens if len(token) >= rules.min_distinctive_len]
    if distinctive:
        return distinctive
    return [token for token in tokens if len(token) >= 2]


def short_form_key(form: str) -> str:
    """Cle compacte d'une forme source, pour comparer les longueurs.

    NFC (formes composees/decomposees equivalentes), casse repliee, diacritiques
    retires, puis seuls les caracteres alphanumeriques conserves : les variantes
    d'espacement, de trait d'union, d'apostrophe ou d'accentuation d'un meme nom
    partagent la meme cle. Un alias strictement plus court doit l'etre aussi sur
    cette cle, sinon une simple variante orthographique ouvrirait la tolerance.
    """
    text = unicodedata.normalize("NFC", form).casefold()
    decomposed = unicodedata.normalize("NFD", text)
    return "".join(
        char
        for char in decomposed
        if not unicodedata.combining(char) and char.isalnum()
    )


def is_strict_short_form(source_form: str, canonical_form: str) -> bool:
    """`source_form` est un alias **strictement plus court** que la forme canonique.

    Comparaison sur une cle compacte (`short_form_key`) : casse, espaces,
    traits d'union, apostrophes, accents et normalisation Unicode ne creent pas
    une fausse difference de longueur. Une mention de la forme canonique
    complete, ou d'un alias de longueur egale ou superieure, n'ouvre **pas** la
    tolerance de forme courte : le rappel sur les mentions explicites du nom
    complet reste inchange.
    """
    short = short_form_key(source_form)
    canonical = short_form_key(canonical_form)
    return 0 < len(short) < len(canonical)


def short_target_runs(target_form: str, rules: NameQaRules) -> list[str]:
    """Bords contigus (prefixe/suffixe) de la forme cible, au moins deux mots pleins.

    Un run est un **bord litteral** de la forme decidee : une suite contigue de
    ses jetons, prefixe ou suffixe, jamais un assemblage de jetons disjoints ni
    une forme inventee. Il doit porter au moins deux jetons hors ``stopwords`` :
    un bord fait uniquement de mots-outils ne suffit pas. Les separateurs
    internes (virgule, trait d'union, apostrophe) sont conserves par la tranche
    de la forme normalisee. La longueur d'un run est bornee par
    ``SHORT_RUN_MAX_TOKENS``, ce qui borne aussi leur nombre (une forme courte
    ne couvre pas une longue enumeration). Un profil cible sans ``stopwords``
    (non calibre) ou une forme cible a script sans espaces (CJK) ne produit
    aucun run : le comportement strict reste en vigueur, aucune regle de langue
    n'est inventee.
    """
    normalized = term_check.normalize(target_form)
    if not rules.stopwords or not form_uses_spaces(target_form):
        return []
    tokens = [
        (m.start(), m.end(), m.group(0))
        for m in NAME_TOKEN_RE.finditer(normalized)
    ]
    count = len(tokens)
    if count < 2:
        return []
    runs: list[str] = []
    seen: set[str] = set()
    last_length = min(count - 1, SHORT_RUN_MAX_TOKENS)
    for length in range(2, last_length + 1):
        for start_index in (0, count - length):
            window = tokens[start_index : start_index + length]
            if (
                sum(1 for _, _, token in window if token not in rules.stopwords)
                < 2
            ):
                continue
            run = normalized[window[0][0] : window[-1][1]]
            if run not in seen:
                seen.add(run)
                runs.append(run)
    return runs


def present_short_runs(
    decision: TermDecision,
    entity: Entity | None,
    text: str,
    target_language: str,
    mode: term_check.MatchMode,
    rules: NameQaRules,
    source_forms: Sequence[str],
) -> list[str]:
    """Runs courts presents, si le source n'emploie que des alias **plus courts**.

    La tolerance exige que **toutes** les formes source matchees soient
    strictement plus courtes que la forme canonique : une mention complete (ou
    un alias de longueur egale/superieure) garde le comportement strict, meme
    si un alias court figure aussi dans le segment. Condition **cible** : un
    bord contigu de la forme decidee (prefixe/suffixe, au moins deux mots
    pleins) est present selon le mode de l'entite. Aucune autre tolerance.
    """
    if entity is None or not source_forms:
        return []
    if not all(
        is_strict_short_form(form, entity.canonical_form) for form in source_forms
    ):
        return []
    return [
        run
        for run in short_target_runs(decision.target_form, rules)
        if term_check.term_present(run, text, mode, target_language=target_language)
    ]


def short_alias_present(
    decision: TermDecision,
    entity: Entity | None,
    text: str,
    target_language: str,
    mode: term_check.MatchMode,
    rules: NameQaRules,
    source_forms: Sequence[str],
) -> bool:
    """Un bord court de la forme cible est admis si le source a raccourci le nom."""
    return bool(
        present_short_runs(
            decision, entity, text, target_language, mode, rules, source_forms
        )
    )


def single_distinctive_edge_runs(
    decision: TermDecision,
    entity: Entity | None,
    text: str,
    target_language: str,
    mode: term_check.MatchMode,
    rules: NameQaRules,
    source_forms: Sequence[str],
) -> list[str]:
    """Jeton de bord unique admis (audit), sous garde stricte.

    Un bord d'un seul mot n'est pas une "forme courte" au sens de la QA (elle
    exige deux mots pleins). L'audit en a pourtant besoin pour le cas mesure
    l'alias court mesure avec la forme decidee `Federation de Xingyao` : le
    source a raccourci un nom de deux mots pleins (`Federation`, `Xingyao`) et
    la cible n'en rend qu'un. La garde est volontairement etroite :

    - **toutes** les formes source sont strictement plus courtes que la forme
      canonique (meme porte que `present_short_runs`) ;
    - cible a espaces et profil cible avec ``stopwords`` (sinon rien) ;
    - la forme cible porte **exactement deux** mots pleins et **au moins trois**
      jetons : une forme de deux jetons (`Jiang Meng`) ne peut donc jamais se
      reduire a un seul mot, ce qui preserve le cas d'inversion ;
    - le mot accepte est un **bord** (premier ou dernier jeton), distinctif
      (au moins ``min_distinctive_len``) et present selon le mode de l'entite.

    Aucune forme inventee ; aucune autre tolerance.
    """
    if entity is None or not source_forms:
        return []
    if not all(
        is_strict_short_form(form, entity.canonical_form) for form in source_forms
    ):
        return []
    normalized = term_check.normalize(decision.target_form)
    if not rules.stopwords or not form_uses_spaces(decision.target_form):
        return []
    tokens = NAME_TOKEN_RE.findall(normalized)
    if len(tokens) < 3:
        return []
    full_words = [token for token in tokens if token not in rules.stopwords]
    if len(full_words) != 2:
        return []
    edges = {tokens[0], tokens[-1]}
    return [
        token
        for token in full_words
        if token in edges
        and len(token) >= rules.min_distinctive_len
        and term_check.term_present(
            token, text, mode, target_language=target_language
        )
    ]
