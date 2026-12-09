"""Deterministic checks of work metadata (E-4).

False title regression: 「修真四万年」 (40,000) must never be rendered
"Quatre mille ans de cultivation" (4,000). The check reuses
`qa.deterministic.check_numbers` (ideographic numerals via `chinese_to_int`,
target words and digits).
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
    """「四万」 = 40,000: the target form must carry 40,000, never 4,000."""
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
    """The check also applies to a source title already in Arabic digits."""
    assert check_metadata_numbers(
        "修真40000年", "40 000 ans de cultivation", "zh-s", "fr"
    ).passed
    assert not check_metadata_numbers(
        "修真40000年", "4 000 ans de cultivation", "zh-s", "fr"
    ).passed


def test_title_without_numbers_passes() -> None:
    """A title without quantity is never rejected by this check."""
    assert check_metadata_numbers("剑来", "La Lame vient", "zh-s", "fr").passed


def test_repair_replaces_wrong_quantity() -> None:
    """「四万」 misrendered "quatre mille" is repaired to 40,000, with no fallback."""
    repair = repair_metadata_numbers("修真四万年", "Quatre mille ans de cultivation")
    assert repair.repaired
    assert "40 000" in repair.text
    assert "Quatre mille" not in repair.text
    assert check_metadata_numbers("修真四万年", repair.text, "zh-s", "fr").passed


def test_repair_preserves_chapter_range() -> None:
    """Only the faulty expression changes: the chapter range is preserved."""
    repair = repair_metadata_numbers(
        "修真四万年（1-100）",
        "Quatre mille ans de cultivation (chapitres 1-100)",
    )
    assert repair.repaired
    assert "40 000" in repair.text
    assert "1-100" in repair.text
    assert "Quatre mille" not in repair.text


def test_repair_arabic_source_quantity() -> None:
    """A source title already in Arabic digits is repaired the same way."""
    repair = repair_metadata_numbers("修真40000年", "4 000 ans de cultivation")
    assert repair.repaired
    assert "40 000" in repair.text
    assert check_metadata_numbers("修真40000年", repair.text, "zh-s", "fr").passed


def test_repair_leaves_correct_title_untouched() -> None:
    """An already correct quantity is not rewritten."""
    repair = repair_metadata_numbers(
        "修真四万年", "Quarante mille ans de cultivation"
    )
    assert not repair.repaired
    assert repair.text == "Quarante mille ans de cultivation"


def test_repair_is_impossible_without_locatable_expression() -> None:
    """Without a target numeric expression, no substitution: caller fallback."""
    repair = repair_metadata_numbers("修真四万年", "Cultivation immortelle")
    assert not repair.repaired
    assert repair.text == "Cultivation immortelle"


def test_repair_refuses_ambiguous_multiple_candidates() -> None:
    """Two faulty quantities are never paired at random."""
    repair = repair_metadata_numbers(
        "修真四万年 三千章",
        "Quatre mille ans, trois cents chapitres",
    )
    assert not repair.repaired
    assert repair.text == "Quatre mille ans, trois cents chapitres"


def test_repair_preserves_legitimate_number_present_in_target() -> None:
    """A source number already present in the target is never replaced."""
    repair = repair_metadata_numbers("修真四万年4", "Quatre mille ans, 4 royaumes")
    assert repair.repaired
    assert repair.text == "40 000 ans, 4 royaumes"


def test_repair_refuses_to_drop_word_component() -> None:
    """A value carried by a run component is not sacrificed (fallback)."""
    repair = repair_metadata_numbers("修真四万年4", "Quatre mille royaumes")
    assert not repair.repaired
    assert repair.text == "Quatre mille royaumes"


def test_repair_handles_expression_at_end() -> None:
    """A faulty expression at the end of the title is substituted without overflow."""
    repair = repair_metadata_numbers(
        "修真四万年", "La cultivation des quatre mille"
    )
    assert repair.repaired
    assert repair.text == "La cultivation des 40 000"


def test_repair_is_idempotent() -> None:
    """Replaying the repair on an already repaired title no longer modifies it."""
    first = repair_metadata_numbers("修真四万年", "Quatre mille ans de cultivation")
    second = repair_metadata_numbers("修真四万年", first.text)
    assert first.repaired
    assert not second.repaired
    assert second.text == first.text


def test_repair_formats_with_english_grouping() -> None:
    """Grouping follows the target profile (`en`: comma)."""
    repair = repair_metadata_numbers(
        "修真四万年", "Four thousand years of cultivation", "zh-s", "en"
    )
    assert repair.repaired
    assert repair.text == "40,000 years of cultivation"
    assert check_metadata_numbers(
        "修真四万年", repair.text, "zh-s", "en"
    ).passed


def test_repair_replaces_wrong_roman_quantity() -> None:
    """A faulty roman numeral is localized and replaced by the exact value."""
    repair = repair_metadata_numbers("修真2025年", "MMXXIV")
    assert repair.repaired
    assert repair.text == "2 025"


def test_repair_replaces_wrong_ideographic_target() -> None:
    """A faulty target ideographic numeral is localized and replaced."""
    repair = repair_metadata_numbers("修真四万年", "四千年", "zh-s", "zh-t")
    assert repair.repaired
    assert repair.text == "40,000年"


def test_repair_w003_title_exact() -> None:
    """Exact w003 case: chapter range in words preserved, 40,000 produced."""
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
