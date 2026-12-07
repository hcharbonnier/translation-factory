"""Controles deterministes des metadonnees d'oeuvre (E-4).

Le titre et la ligne d'auteur passent par une etape LLM dediee
(`factory.translation.metadata`) : leurs nombres et quantites doivent survivre a
la traduction, sans conversion d'unite erronee (「万」 = 10 000, jamais 4 000 pour
「四万」). Ce module reutilise la logique du QA deterministe (`check_numbers`,
`chinese_to_int` via les profils de langue) en construisant un segment synthetique
de type `title`, sans modifier `qa.deterministic`.

Il porte aussi la recherche de la decision de bible qui fait foi pour le titre de
l'oeuvre : une entite de type `title` dont la forme canonique (ou un alias) est le
titre de l'oeuvre. L'etape metadonnees et l'export preferent cette decision au
texte produit par le modele ou a `work_metadata`.
"""

from __future__ import annotations

from factory.context.assembler import Window
from factory.languages import compact_form_key
from factory.models.bible import Bible, EntityType, TermDecision
from factory.models.ir import Segment, SegmentType, source_hash
from factory.models.qa import DeterministicCheck
from factory.qa.deterministic import check_numbers

#: Prefixe d'identifiant du segment synthetique (aucun ID reel ne le reprend).
METADATA_SEGMENT_ID = "metadata.title"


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
    matches: list[tuple[int, int, TermDecision]] = []
    for entity in bible.entities:
        if entity.type is not EntityType.TITLE:
            continue
        decision = decision_by_entity.get(entity.id)
        if decision is None or not decision.target_form:
            continue
        forms = [entity.canonical_form, *aliases_by_entity.get(entity.id, [])]
        if any(compact_form_key(form) == key for form in forms):
            matches.append((len(entity.canonical_form), decision.id, decision))
    if not matches:
        return None
    matches.sort(key=lambda item: (-item[0], item[1]))
    return matches[0][2]
