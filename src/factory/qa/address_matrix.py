"""Résolution déterministe de la matrice d'appel (T-V) par segment.

La matrice d'appel est **dirigée** : `AddressRule.entity_a` est le locuteur,
`entity_b` le destinataire. Deux couples symétriques (A -> B « tu », B -> A
« vous ») doivent donc rester distincts. Sans analyse de scène, appliquer les
deux règles à un même texte rend toute sortie fautive : une seule forme de
seconde personne ne peut satisfaire à la fois « tu » et « vous » (les rondes de
réparation oscillent alors sans converger, constat w004).

Ce module centralise la résolution commune à la QA (`qa.deterministic`) et à
l'audit (`audit.arc_audit`) :

1. **registre explicite du source** : une source qui marque morphologiquement le
   registre (chinois : `你` informel, `您` formel) tranche directement, sans
   deviner la direction. C'est le signal déterministe le plus fort : une
   traduction qui le contredit est une vraie incohérence, une traduction qui le
   suit n'est pas un faux positif même si la matrice extraite diverge ;
2. **direction attribuée** : à défaut, le locuteur est reconnu par la structure
   du dialogue (nom avant l'ouverture des guillemets ou juste après leur
   fermeture) et **seule** la règle locuteur -> destinataire s'applique ;
3. **ambiguïté assumée** : si la direction reste indéterminable, le segment
   n'est pas jugé (aucun faux positif fabriqué, aucun blocage artificiel).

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

#: Écart maximal (caractères) entre une mention et les guillemets pour être lue
#: comme l'étiquette de discours (« 李耀笑眯眯道: »), jamais un nom de décor.
_SPEECH_TAG_MAX_GAP = 16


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

    Le locuteur est la mention d'entité la plus proche des guillemets (avant
    l'ouverture ou juste après la fermeture) ; le destinataire est une autre
    entité du couple, présente dans la réplique ou dans le segment. `None` si
    la direction ne peut pas être attribuée sans deviner.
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
    before = [m for m in relevant if m.end <= opening]
    after = [m for m in relevant if m.start >= closing]
    inside = [m for m in relevant if opening <= m.start and m.end <= closing]
    candidates: list[tuple[int, str]] = []
    if before:
        nearest = max(before, key=lambda m: m.end)
        candidates.append((opening - nearest.end, nearest.entity_id))
    if after:
        nearest = min(after, key=lambda m: m.start)
        candidates.append((nearest.start - closing, nearest.entity_id))
    if not candidates:
        return None
    gap, speaker = min(candidates)
    if gap > _SPEECH_TAG_MAX_GAP:
        return None
    addressee = next(
        (m.entity_id for m in inside if m.entity_id != speaker), None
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
) -> tuple[str, str | None, str | None] | None:
    """Forme T-V attendue et direction pour un segment, ou `None` si ambigu.

    `rules` ne contient que les règles **applicables au segment** (les deux
    entités y sont présentes, bornes de chapitres respectées). Retourne
    `(forme, locuteur, destinataire)` ; la direction peut être `None` quand
    seule la forme est certaine (registre du source).
    """
    valid_forms = {r.form for r in rules if r.form in ("tu", "vous")}
    if not valid_forms:
        return None
    direction = _speaker_and_addressee(source_text, rules, alias_index, source_language)
    speaker = direction[0] if direction is not None else None
    addressee = direction[1] if direction is not None else None
    register = source_register(source_text, source_language)
    if register is not None:
        return register, speaker, addressee
    if len(valid_forms) == 1:
        return next(iter(valid_forms)), speaker, addressee
    if direction is not None:
        for rule in rules:
            if (
                rule.entity_a == direction[0]
                and rule.entity_b == direction[1]
                and rule.form in ("tu", "vous")
            ):
                return rule.form, speaker, addressee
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