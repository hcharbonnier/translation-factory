"""Tests for `qa.term_check`: word-boundary matching, inflections per
target language profile, `exact | inflectable | preferred` modes, stray
insertions based on the alias table (C1.5). All rules come from the
target profile - any pair."""

from __future__ import annotations

import pytest

from factory.models.bible import EntityType
from factory.qa.term_check import (
    MatchMode,
    find_stray_forms,
    find_term,
    mode_for,
    term_present,
)


def test_word_boundary_no_substring() -> None:
    """No substring (fr target): "Secte" does not match "respect"."""
    assert not term_present("Secte", "respect de la tradition", MatchMode.EXACT)
    assert not term_present("Art", "il a partagé le butin", MatchMode.EXACT)
    assert term_present("Secte", "la Secte de Qingyun", MatchMode.EXACT)


def test_word_boundary_en_target() -> None:
    """en target: same word boundaries, no French rule."""
    assert not term_present("Art", "they parted the loot", MatchMode.EXACT, target_language="en")
    assert term_present("Art of War", "the Art of War", MatchMode.EXACT, target_language="en")


def test_elided_context_still_matches() -> None:
    """ "Lin Daiyu" matches "de Lin Daiyu" (word boundaries, not substring)."""
    assert term_present("Lin Daiyu", "de Lin Daiyu parla.", MatchMode.EXACT)
    assert term_present("Lin Daiyu", "Lin Daiyu", MatchMode.EXACT)


def test_case_and_space_insensitive() -> None:
    assert term_present("Lin Daiyu", "  LIN   DAIYU  ", MatchMode.EXACT)
    assert term_present("Lin Daiyu", "lin daiyu", MatchMode.EXACT)


def test_inflectable_plural_fr() -> None:
    """`inflectable` mode, fr target: plural tolerated (suffixes of the fr profile)."""
    assert not term_present("Secte", "les Sectes de Qingyun", MatchMode.EXACT)
    assert term_present("Secte", "les Sectes de Qingyun", MatchMode.INFLECTABLE)
    assert term_present("Secte de Qingyun", "les Sectes de Qingyun", MatchMode.INFLECTABLE)


def test_inflectable_plural_en() -> None:
    """en target: simple plural tolerated, no French inflection."""
    assert term_present("Sect", "the Sects of Qingyun", MatchMode.INFLECTABLE, target_language="en")
    assert not term_present("Sect", "les Sectes", MatchMode.EXACT, target_language="en")


def test_inflectable_not_on_short_words() -> None:
    """Two-character function words take no inflection: "de" != "des"."""
    assert not term_present("Secte de", "Sectes des Qingyun", MatchMode.INFLECTABLE)
    assert term_present("Secte de", "Sectes de Qingyun", MatchMode.INFLECTABLE)


@pytest.mark.parametrize("target_language", ["fr", "en"])
def test_short_tokens_take_plural_inflections(target_language: str) -> None:
    """ "Art" matches "Arts", "Jeu" matches "Jeux" (plural inflections).

    Short tokens (>= 3 chars) carry the target profile plurals when the
    word boundaries allow it; 2-char function words stay strict
    (cf. `test_inflectable_not_on_short_words`).
    """
    assert term_present("Art", "les Arts brillent", MatchMode.INFLECTABLE, target_language=target_language)
    assert term_present("Art", "les arts", MatchMode.INFLECTABLE, target_language=target_language)
    assert not term_present("Art", "les Arts", MatchMode.EXACT, target_language=target_language)
    if target_language == "fr":
        assert term_present("Jeu", "les Jeux sont lancés", MatchMode.INFLECTABLE, target_language="fr")
        assert term_present("Jeu", "le Jeu royal", MatchMode.INFLECTABLE, target_language="fr")
        # The gender ending ("e") does not apply to short tokens.
        assert not term_present("Art", "Arte", MatchMode.INFLECTABLE, target_language="fr")


def test_cjk_target_substring_without_boundaries() -> None:
    """CJK target: no word boundaries and no inflection - normalized substring."""
    assert term_present("青云宗", "青云宗弟子", MatchMode.EXACT, target_language="zh-s")
    assert term_present("青云宗", "入青云宗者", MatchMode.EXACT, target_language="zh-s")
    assert not term_present("青云宗", "青云山", MatchMode.EXACT, target_language="zh-s")


def test_preferred_folds_accents_and_separators() -> None:
    """`preferred` mode: diacritics and hyphens folded."""
    assert not term_present("Méthode", "la Methode ancienne", MatchMode.INFLECTABLE)
    assert term_present("Méthode", "la Methode ancienne", MatchMode.PREFERRED)
    assert term_present("Arc-en-ciel", "un arc en ciel", MatchMode.PREFERRED)
    assert term_present("Arc-en-ciel", "un Arc-en-ciel", MatchMode.EXACT)


def test_find_term_returns_span() -> None:
    m = find_term("Lin Daiyu", "Il regarda Lin Daiyu partir.")
    assert m is not None
    assert m.form == "lin daiyu"
    assert "Il regarda Lin Daiyu partir.".casefold()[m.start : m.end] == "lin daiyu"


def test_mode_for_by_entity_type() -> None:
    """Proper nouns -> `exact`, concepts -> `preferred`, compounds -> `inflectable`."""
    assert mode_for(EntityType.CHARACTER) is MatchMode.EXACT
    assert mode_for(EntityType.PLACE) is MatchMode.EXACT
    assert mode_for(EntityType.TECHNIQUE) is MatchMode.PREFERRED
    assert mode_for(EntityType.ITEM) is MatchMode.PREFERRED
    assert mode_for(EntityType.FACTION) is MatchMode.INFLECTABLE
    assert mode_for(None) is MatchMode.INFLECTABLE
    assert mode_for("character") is MatchMode.EXACT


def test_stray_form_detected() -> None:
    """Stray insertion: a known alias variant reappears outside the decided form."""
    strays = find_stray_forms(
        "Secte de Qingyun", "La Secte de Qingyun. Qingyun tomba.", alias_forms=("Qingyun",)
    )
    assert [s.core for s in strays] == ["qingyun"]


def test_no_stray_when_covered() -> None:
    """No stray when each occurrence is covered by the decided form."""
    assert find_stray_forms(
        "Secte de Qingyun", "La Secte de Qingyun parla.", alias_forms=("Qingyun",)
    ) == []
    assert find_stray_forms("Lin Daiyu", "Lin Daiyu vit Lin Daiyu.", alias_forms=("Daiyu",)) == []


def test_stray_covered_by_other_decided_form() -> None:
    """Another decided form ("Mont Qingyun") covers the common alias."""
    text = "La Secte de Qingyun domina le Mont Qingyun."
    assert find_stray_forms(
        "Secte de Qingyun", text, ("Mont Qingyun",), alias_forms=("Qingyun",)
    ) == []
    assert find_stray_forms("Secte de Qingyun", text, alias_forms=("Qingyun",)) != []


def test_single_word_form_is_own_core() -> None:
    """Single-word form: every occurrence is covered, no stray possible."""
    assert find_stray_forms("Qingyun", "Qingyun parla à Qingyun.") == []
    assert find_stray_forms("Qingyun", "Qingyun parla à Qingyun.", alias_forms=("Qingyun",)) == []


def test_no_stray_for_unknown_bare_words() -> None:
    """A bare common noun is never a stray ("fleur" in "Fleur de Vie")."""
    for lang in ("fr", "en"):
        assert find_stray_forms(
            "Fleur de Vie", "La Fleur de Vie brille. La fleur du jardin est ouverte.",
            target_language=lang,
        ) == [], lang
        # Even with an alias table that does not contain "fleur": no report.
        assert find_stray_forms(
            "Fleur de Vie", "La fleur du jardin cache la Fleur de Vie.",
            target_language=lang, alias_forms=("Fleur de Vie",),
        ) == [], lang


@pytest.mark.parametrize("target_language", ["fr", "en"])
def test_alias_variant_outside_decided_form_flagged(target_language: str) -> None:
    """Known alias variant outside the decided form -> stray flagged."""
    strays = find_stray_forms(
        "Lin Daiyu",
        "Lin Daiyu parla. — Daiyu ! cria-t-il.",
        target_language=target_language,
        alias_forms=("Daiyu",),
    )
    assert [s.core for s in strays] == ["daiyu"]


def test_vocative_short_form_without_alias_knowledge_not_flagged() -> None:
    """Vocative "- Daiyu !" without a known alias: no false positive.

    Without alias knowledge, the short form is an unknown bare word: it is
    never flagged (unlike the former arbitrary core).
    """
    assert find_stray_forms("Lin Daiyu", "« Approche, — Daiyu ! » dit Lin Daiyu.") == []


@pytest.mark.parametrize("target_language", ["fr", "en"])
def test_stray_follows_mode_normalization(target_language: str) -> None:
    """Detection follows the entity mode: `preferred` folding like `term_present`.

    In `preferred` mode, "Methode" (without accent) is covered by the
    decided accented form: no stray. In `inflectable` mode, the undecided
    variant stays flagged.
    """
    text = "La Methode brilla. La Méthode revint."
    assert find_stray_forms(
        "Méthode", text, mode=MatchMode.PREFERRED, alias_forms=("Methode",),
        target_language=target_language,
    ) == [], target_language
    strays = find_stray_forms(
        "Méthode", text, mode=MatchMode.INFLECTABLE, alias_forms=("Methode",),
        target_language=target_language,
    )
    assert [s.core for s in strays] == ["methode"], target_language


def test_normalize_folds_typographic_apostrophe() -> None:
    assert term_present("l'Ordre", "l\u2019Ordre brillait", MatchMode.EXACT)
