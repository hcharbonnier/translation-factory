"""Controles deterministes des metadonnees d'oeuvre (E-4).

Regression du titre faux : 「修真四万年」 (40 000) ne doit jamais etre rendu
« Quatre mille ans de cultivation » (4 000). Le controle reutilise
`qa.deterministic.check_numbers` (numeraux ideographiques via `chinese_to_int`,
mots et chiffres de la cible).
"""

from __future__ import annotations

from factory.models.bible import Alias, Bible, Entity, EntityType, TermDecision
from factory.qa.metadata_checks import (
    check_metadata_numbers,
    repair_metadata_numbers,
    title_decision,
)


def _bible(
    *,
    entities: list[Entity] | None = None,
    aliases: list[Alias] | None = None,
    decisions: list[TermDecision] | None = None,
) -> Bible:
    return Bible(
        work_id="w1",
        version=1,
        entities=entities or [],
        aliases=aliases or [],
        decisions=decisions or [],
    )


def test_forty_thousand_is_accepted_and_four_thousand_rejected() -> None:
    """「四万」 = 40 000 : la forme cible doit porter 40 000, jamais 4 000."""
    accepted = check_metadata_numbers(
        "修真四万年", "Quarante mille ans de cultivation", "zh-s", "fr"
    )
    rejected = check_metadata_numbers(
        "修真四万年", "Quatre mille ans de cultivation", "zh-s", "fr"
    )
    assert accepted.passed
    assert not rejected.passed
    assert "40000" in (rejected.details or "")


def test_arabic_source_quantity_is_preserved() -> None:
    """Le controle vaut aussi pour un titre source deja en chiffres arabes."""
    assert check_metadata_numbers(
        "修真40000年", "40 000 ans de cultivation", "zh-s", "fr"
    ).passed
    assert not check_metadata_numbers(
        "修真40000年", "4 000 ans de cultivation", "zh-s", "fr"
    ).passed


def test_title_without_numbers_passes() -> None:
    """Un titre sans quantite n'est jamais rejete par ce controle."""
    assert check_metadata_numbers("剑来", "La Lame vient", "zh-s", "fr").passed


def test_repair_replaces_wrong_quantity() -> None:
    """「四万」 mal rendu « quatre mille » est repare en 40 000, sans repli."""
    repair = repair_metadata_numbers("修真四万年", "Quatre mille ans de cultivation")
    assert repair.repaired
    assert "40 000" in repair.text
    assert "Quatre mille" not in repair.text
    assert check_metadata_numbers("修真四万年", repair.text, "zh-s", "fr").passed


def test_repair_preserves_chapter_range() -> None:
    """Seule l'expression fautive change : la plage de chapitres est conservee."""
    repair = repair_metadata_numbers(
        "修真四万年（1-100）",
        "Quatre mille ans de cultivation (chapitres 1-100)",
    )
    assert repair.repaired
    assert "40 000" in repair.text
    assert "1-100" in repair.text
    assert "Quatre mille" not in repair.text


def test_repair_arabic_source_quantity() -> None:
    """Un titre source deja en chiffres arabes est repare de la meme facon."""
    repair = repair_metadata_numbers("修真40000年", "4 000 ans de cultivation")
    assert repair.repaired
    assert "40 000" in repair.text
    assert check_metadata_numbers("修真40000年", repair.text, "zh-s", "fr").passed


def test_repair_leaves_correct_title_untouched() -> None:
    """Une quantite deja correcte n'est pas reecrite."""
    repair = repair_metadata_numbers(
        "修真四万年", "Quarante mille ans de cultivation"
    )
    assert not repair.repaired
    assert repair.text == "Quarante mille ans de cultivation"


def test_repair_is_impossible_without_locatable_expression() -> None:
    """Sans expression numerique cible, aucune substitution : repli appelant."""
    repair = repair_metadata_numbers("修真四万年", "Cultivation immortelle")
    assert not repair.repaired
    assert repair.text == "Cultivation immortelle"


def test_repair_refuses_ambiguous_multiple_candidates() -> None:
    """Deux quantites fautives ne sont jamais appariees au hasard."""
    repair = repair_metadata_numbers(
        "修真四万年 三千章",
        "Quatre mille ans, trois cents chapitres",
    )
    assert not repair.repaired
    assert repair.text == "Quatre mille ans, trois cents chapitres"


def test_repair_preserves_legitimate_number_present_in_target() -> None:
    """Un nombre source deja present dans la cible n'est jamais remplace."""
    repair = repair_metadata_numbers("修真四万年4", "Quatre mille ans, 4 royaumes")
    assert repair.repaired
    assert repair.text == "40 000 ans, 4 royaumes"


def test_repair_refuses_to_drop_word_component() -> None:
    """Une valeur portee par un composant de run n'est pas sacrifiee (repli)."""
    repair = repair_metadata_numbers("修真四万年4", "Quatre mille royaumes")
    assert not repair.repaired
    assert repair.text == "Quatre mille royaumes"


def test_repair_handles_expression_at_end() -> None:
    """Une expression fautive en fin de titre est substituee sans deborder."""
    repair = repair_metadata_numbers(
        "修真四万年", "La cultivation des quatre mille"
    )
    assert repair.repaired
    assert repair.text == "La cultivation des 40 000"


def test_repair_is_idempotent() -> None:
    """Rejouer la reparation sur un titre deja repare ne le modifie plus."""
    first = repair_metadata_numbers("修真四万年", "Quatre mille ans de cultivation")
    second = repair_metadata_numbers("修真四万年", first.text)
    assert first.repaired
    assert not second.repaired
    assert second.text == first.text


def test_repair_formats_with_english_grouping() -> None:
    """Le groupement suit le profil cible (`en` : virgule)."""
    repair = repair_metadata_numbers(
        "修真四万年", "Four thousand years of cultivation", "zh-s", "en"
    )
    assert repair.repaired
    assert repair.text == "40,000 years of cultivation"
    assert check_metadata_numbers(
        "修真四万年", repair.text, "zh-s", "en"
    ).passed


def test_repair_replaces_wrong_roman_quantity() -> None:
    """Un romain fautif est localise et remplace par la valeur exacte."""
    repair = repair_metadata_numbers("修真2025年", "MMXXIV")
    assert repair.repaired
    assert repair.text == "2 025"


def test_repair_replaces_wrong_ideographic_target() -> None:
    """Un numeral ideographique cible fautif est localise et remplace."""
    repair = repair_metadata_numbers("修真四万年", "四千年", "zh-s", "zh-t")
    assert repair.repaired
    assert repair.text == "40,000年"


def test_repair_w003_title_exact() -> None:
    """Cas w003 exact : plage de chapitres en mots conservee, 40 000 produit."""
    repair = repair_metadata_numbers(
        "修真四万年（1-3）",
        "Quatre mille ans de cultivation (chapitres 1 à 3)",
    )
    assert repair.repaired
    assert repair.text == "40 000 ans de cultivation (chapitres 1 à 3)"


def test_title_decision_matches_canonical_form() -> None:
    entity = Entity(
        id="w1.e1",
        work_id="w1",
        type=EntityType.TITLE,
        canonical_form="修真四万年",
    )
    decision = TermDecision(
        id="d1",
        entity_id="w1.e1",
        target_form="Quarante mille ans de cultivation",
        auteur="namer",
    )
    assert title_decision(_bible(entities=[entity], decisions=[decision]), "修真四万年") == decision


def test_title_decision_matches_alias() -> None:
    entity = Entity(
        id="w1.e1",
        work_id="w1",
        type=EntityType.TITLE,
        canonical_form="修真四万年",
    )
    alias = Alias(entity_id="w1.e1", alias_form="四万年")
    decision = TermDecision(
        id="d1",
        entity_id="w1.e1",
        target_form="Quarante mille ans de cultivation",
    )
    bible = _bible(entities=[entity], aliases=[alias], decisions=[decision])
    assert title_decision(bible, "四万年") == decision


def test_title_decision_ignores_other_types_and_undecided_entities() -> None:
    place = Entity(
        id="w1.e1",
        work_id="w1",
        type=EntityType.PLACE,
        canonical_form="修真四万年",
    )
    undecided = Entity(
        id="w1.e2",
        work_id="w1",
        type=EntityType.TITLE,
        canonical_form="四万年",
    )
    bible = _bible(entities=[place, undecided])
    assert title_decision(bible, "修真四万年") is None
    assert title_decision(bible, "四万年") is None


def test_title_decision_absent_without_bible() -> None:
    assert title_decision(None, "修真四万年") is None
