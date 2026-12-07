"""Résolution déterministe de la matrice d'appel (T-V) par segment.

La matrice d'appel est **dirigée** : `AddressRule.entity_a` est le locuteur,
`entity_b` le destinataire. Deux couples symétriques (A -> B « tu », B -> A
« vous ») doivent donc rester distincts. Sans analyse de scène, appliquer les
deux règles à un même texte rend toute sortie fautive : une seule forme de
seconde personne ne peut satisfaire à la fois « tu » et « vous » (les rondes de
réparation oscillent alors sans converger, constat w004).

Ce module centralise la résolution commune à la QA (`qa.deterministic`) et à
l'audit (`audit.arc_audit`) :

1. **direction attribuée** (segment de dialogue) : le locuteur est reconnu par la
   structure du dialogue (nom avant l'ouverture des guillemets ou juste après
   leur fermeture) et **seule** la règle locuteur -> destinataire s'applique ;
   une règle inverse n'est jamais appliquée ;
2. **conflit matrice / registre explicite du source** : si la source marque
   morphologiquement le registre (chinois : `你` informel, `您` formel) et qu'il
   contredit la règle dirigée, on **s'abstient** : sans scène, le conflit n'est
   pas tranchable et trancher au hasard fabriquerait des faux positifs ou ferait
   osciller les rondes. La QA avec scène, elle, applique la matrice datée ;
3. **registre du source seul** : à défaut de direction, il tranche (c'est le
   signal déterministe le plus fort quand aucune scène n'est disponible) ;
4. **ambiguïté assumée** : si ni direction ni registre ne tranchent et que deux
   formes symétriques s'opposent, le segment n'est pas jugé (aucun faux positif
   fabriqué, aucun blocage artificiel).

Aucune règle de langue n'est codée en dur hormis la table **fermée et datée**
des marqueurs de registre des sources chinoises (paire de référence), qui reste
la seule source qui oppose informel et formel de façon morphologique.
"""

from __future__ import annotations

import re
from collections.abc import Sequence

from factory.context.alias_index import AliasIndex
from factory.languages import TYPOGRAPHY_REGISTRY, get_profile, normalize_language_code
from factory.models.bible import AddressRule

#: Registre explicite du **source** par étiquette canonique T-V. Liste fermée
#: (07/12/2026, constat w004) portée par les sources chinoises : `你` est
#: informel, `您` formel. Une source sans entrée ne fournit aucun signal.
_SOURCE_REGISTER_MARKERS: dict[str, tuple[tuple[str, re.Pattern[str]], ...]] = {
    "zh-s": (("tu", re.compile("你")), ("vous", re.compile("您"))),
    "zh-t": (("tu", re.compile("你")), ("vous", re.compile("您"))),
}

#: Paires de guillemets reconnues pour délimiter le discours rapporté.
_QUOTE_PAIRS: tuple[tuple[str, str], ...] = (
    ('"', '"'),
    ("\u201c", "\u201d"),
    ("\u2018", "\u2019"),
    ("\u300c", "\u300d"),
    ("\u300e", "\u300f"),
    ("\u00ab", "\u00bb"),
    ("\u201e", "\u201c"),
)

#: Bornes de proposition pour isoler l'étiquette de discours du reste du récit.
#: Le deux-points n'en fait pas partie : il termine l'étiquette (« 李耀说: »).
_CLAUSE_BOUNDARY = re.compile(r"[，,。！？!?；;…\n]")


def source_register(source_text: str, source_language: str) -> str | None:
    """Registre T-V explicitement marqué par le source (`tu`/`vous`), ou `None`.

    Ambigu (les deux marqueurs présents) ou source sans table : `None`, jamais
    une devinette.
    """
    code = normalize_language_code(source_language) or source_language
    markers = _SOURCE_REGISTER_MARKERS.get(code)
    if not markers:
        return None
    found = [label for label, pattern in markers if pattern.search(source_text)]
    if len(found) == 1:
        return found[0]
    return None


def _source_quotes(source_language: str) -> set[str]:
    """Guillemets déclarés par le profil source et sa typographie."""
    profile = get_profile(source_language)
    quotes = set(profile.dialog_quotes)
    typography = TYPOGRAPHY_REGISTRY.get(profile.typography)
    if typography is not None:
        quotes.update(typography.dialogue_quotes)
    return quotes


def _dialogue_span(
    text: str, source_language: str
) -> tuple[int, int] | None:
    """Première paire de guillemets du segment : `(ouverture, fin fermeture)`."""
    quotes = _source_quotes(source_language)
    best: tuple[int, int] | None = None
    for opening, closing in _QUOTE_PAIRS:
        if opening not in quotes or closing not in quotes:
            continue
        start = text.find(opening)
        if start < 0:
            continue
        end = text.find(closing, start + 1)
        if end < 0:
            continue
        if best is None or start < best[0]:
            best = (start, end + 1)
    return best


def _speaker_and_addressee(
    source_text: str,
    rules: Sequence[AddressRule],
    alias_index: AliasIndex,
    source_language: str,
) -> tuple[str, str] | None:
    """Direction `(locuteur, destinataire)` lue dans la structure du dialogue.

    Le locuteur est le **premier** nom du couple dans la proposition qui porte
    l'étiquette de discours, avant l'ouverture des guillemets
    (`李耀对肥龙说:` -> 李耀, jamais 肥龙 qui n'est que le destinataire) ; à
    défaut, le premier nom de la proposition qui suit la fermeture
    (`"..."李耀说`). Le destinataire est une autre entité du couple, présente
    dans la réplique ou dans le segment. `None` si la direction ne peut pas être
    attribuée sans deviner.
    """
    span = _dialogue_span(source_text, source_language)
    if span is None:
        return None
    pair_entities = {r.entity_a for r in rules} | {r.entity_b for r in rules}
    relevant = [
        match
        for match in alias_index.detect(source_text)
        if match.entity_id in pair_entities
    ]
    if not relevant:
        return None
    opening, closing = span
    before_start = 0
    for boundary in _CLAUSE_BOUNDARY.finditer(source_text[:opening]):
        before_start = boundary.end()
    after_end = len(source_text)
    after_boundary = _CLAUSE_BOUNDARY.search(source_text, closing)
    if after_boundary is not None:
        after_end = after_boundary.start()
    before = [
        m for m in relevant if before_start <= m.start and m.end <= opening
    ]
    after = [m for m in relevant if closing <= m.start and m.end <= after_end]
    # Sujet d'abord : le premier nom de la proposition est le locuteur. Un nom
    # plus proche des guillemets peut n'être que l'objet (« 对肥龙说 »).
    speaker = None
    if before:
        speaker = min(before, key=lambda m: m.start).entity_id
    elif after:
        speaker = min(after, key=lambda m: m.start).entity_id
    if speaker is None:
        return None
    addressee = next(
        (
            m.entity_id
            for m in relevant
            if m.entity_id != speaker and opening <= m.start and m.end <= closing
        ),
        None,
    )
    if addressee is None:
        addressee = next(
            (m.entity_id for m in relevant if m.entity_id != speaker), None
        )
    if addressee is None:
        return None
    return speaker, addressee


def resolve_segment_address(
    source_text: str,
    rules: Sequence[AddressRule],
    alias_index: AliasIndex,
    source_language: str,
    *,
    infer_direction: bool = True,
) -> tuple[str, str | None, str | None] | None:
    """Forme T-V attendue et direction pour un segment, ou `None` si ambigu.

    `rules` ne contient que les règles **applicables au segment** (les deux
    entités y sont présentes, bornes de chapitres respectées). Retourne
    `(forme, locuteur, destinataire)` ; la direction peut être `None` quand
    seule la forme est certaine (registre du source).

    `infer_direction` : la structure du dialogue n'est exploitée que pour un
    segment de type dialogue. Un récit qui cite deux noms entre guillemets
    (`"老爹"`) n'a pas de locuteur attribuable : sans ce garde-fou, une
    direction inventée pourrait fabriquer un faux positif.

    Ordre de décision : direction attribuée -> **seule** la règle de ce sens
    s'applique ; si cette règle contredit le registre explicite du source, on
    **s'abstient** (conflit non tranchable sans scène). Direction inconnue ->
    registre du source, sinon l'unique forme applicable, sinon abstention.
    Une règle inverse n'est jamais appliquée.
    """
    valid_forms = {r.form for r in rules if r.form in ("tu", "vous")}
    if not valid_forms:
        return None
    direction = (
        _speaker_and_addressee(source_text, rules, alias_index, source_language)
        if infer_direction
        else None
    )
    speaker = direction[0] if direction is not None else None
    addressee = direction[1] if direction is not None else None
    register = source_register(source_text, source_language)
    if direction is not None:
        matrix_form = next(
            (
                rule.form
                for rule in rules
                if rule.entity_a == direction[0]
                and rule.entity_b == direction[1]
                and rule.form in ("tu", "vous")
            ),
            None,
        )
        if matrix_form is None:
            # Direction connue mais aucune règle pour ce sens : ne jamais
            # appliquer la règle inverse. Le registre source est le seul
            # signal restant ; sans lui, on s'abstient.
            if register is not None:
                return register, speaker, addressee
            return None
        if register is not None and register != matrix_form:
            # Conflit explicite matrice datée <-> registre du source : on ne
            # tranche pas au hasard (pas de faux positif ni d'oscillation) ;
            # le compromis est documenté dans le rapport.
            return None
        return matrix_form, speaker, addressee
    if register is not None:
        return register, speaker, addressee
    if len(valid_forms) == 1:
        return next(iter(valid_forms)), speaker, addressee
    return None


def register_violates(
    expected: str, text: str, markers: dict[str, re.Pattern[str]]
) -> bool:
    """La traduction contredit-elle le registre attendu (`tu`/`vous`) ?"""
    tu = markers.get("tu")
    vous = markers.get("vous")
    has_tu = bool(tu and tu.search(text))
    has_vous = bool(vous and vous.search(text))
    if expected == "tu":
        return has_vous and not has_tu
    if expected == "vous":
        return has_tu and not has_vous
    return False