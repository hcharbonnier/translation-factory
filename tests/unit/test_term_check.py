"""Tests de `qa.term_check` : correspondance à frontières de mots, flexions par
profil de langue cible, modes `exact | inflectable | preferred`, insertions
parasites fondées sur la table d'alias (C1.5). Toutes les règles viennent du
profil cible — toute paire."""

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
    """Pas de sous-chaîne (cible fr) : « Secte » ne matche pas « respect »."""
    assert not term_present("Secte", "respect de la tradition", MatchMode.EXACT)
    assert not term_present("Art", "il a partagé le butin", MatchMode.EXACT)
    assert term_present("Secte", "la Secte de Qingyun", MatchMode.EXACT)


def test_word_boundary_en_target() -> None:
    """Cible en : mêmes frontières de mots, aucune règle française."""
    assert not term_present("Art", "they parted the loot", MatchMode.EXACT, target_language="en")
    assert term_present("Art of War", "the Art of War", MatchMode.EXACT, target_language="en")


def test_elided_context_still_matches() -> None:
    """« Lin Daiyu » matche « de Lin Daiyu » (frontières de mots, pas de sous-chaîne)."""
    assert term_present("Lin Daiyu", "de Lin Daiyu parla.", MatchMode.EXACT)
    assert term_present("Lin Daiyu", "Lin Daiyu", MatchMode.EXACT)


def test_case_and_space_insensitive() -> None:
    assert term_present("Lin Daiyu", "  LIN   DAIYU  ", MatchMode.EXACT)
    assert term_present("Lin Daiyu", "lin daiyu", MatchMode.EXACT)


def test_inflectable_plural_fr() -> None:
    """Mode `inflectable` cible fr : pluriel toléré (suffixes du profil fr)."""
    assert not term_present("Secte", "les Sectes de Qingyun", MatchMode.EXACT)
    assert term_present("Secte", "les Sectes de Qingyun", MatchMode.INFLECTABLE)
    assert term_present("Secte de Qingyun", "les Sectes de Qingyun", MatchMode.INFLECTABLE)


def test_inflectable_plural_en() -> None:
    """Cible en : pluriel simple toléré, pas de flexion française."""
    assert term_present("Sect", "the Sects of Qingyun", MatchMode.INFLECTABLE, target_language="en")
    assert not term_present("Sect", "les Sectes", MatchMode.EXACT, target_language="en")


def test_inflectable_not_on_short_words() -> None:
    """Les mots-outils de 2 caractères ne prennent pas de flexion : « de » ≠ « des »."""
    assert not term_present("Secte de", "Sectes des Qingyun", MatchMode.INFLECTABLE)
    assert term_present("Secte de", "Sectes de Qingyun", MatchMode.INFLECTABLE)


@pytest.mark.parametrize("target_language", ["fr", "en"])
def test_short_tokens_take_plural_inflections(target_language: str) -> None:
    """« Art » matche « Arts », « Jeu » matche « Jeux » (flexions plurielles).

    Les tokens courts (≥ 3 car.) portent les pluriels du profil cible quand les
    frontières de mots le permettent ; les mots-outils de 2 car. restent stricts
    (cf. `test_inflectable_not_on_short_words`).
    """
    assert term_present("Art", "les Arts brillent", MatchMode.INFLECTABLE, target_language=target_language)
    assert term_present("Art", "les arts", MatchMode.INFLECTABLE, target_language=target_language)
    assert not term_present("Art", "les Arts", MatchMode.EXACT, target_language=target_language)
    if target_language == "fr":
        assert term_present("Jeu", "les Jeux sont lancés", MatchMode.INFLECTABLE, target_language="fr")
        assert term_present("Jeu", "le Jeu royal", MatchMode.INFLECTABLE, target_language="fr")
        # La désinence de genre (« e ») ne s'applique pas aux tokens courts.
        assert not term_present("Art", "Arte", MatchMode.INFLECTABLE, target_language="fr")


def test_cjk_target_substring_without_boundaries() -> None:
    """Cible CJK : pas de frontières de mots ni de flexion — sous-chaîne normalisée."""
    assert term_present("青云宗", "青云宗弟子", MatchMode.EXACT, target_language="zh-s")
    assert term_present("青云宗", "入青云宗者", MatchMode.EXACT, target_language="zh-s")
    assert not term_present("青云宗", "青云山", MatchMode.EXACT, target_language="zh-s")


def test_preferred_folds_accents_and_separators() -> None:
    """Mode `preferred` : diacritiques et traits d'union repliés."""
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
    """Noms propres → `exact`, concepts → `preferred`, composés → `inflectable`."""
    assert mode_for(EntityType.CHARACTER) is MatchMode.EXACT
    assert mode_for(EntityType.PLACE) is MatchMode.EXACT
    assert mode_for(EntityType.TECHNIQUE) is MatchMode.PREFERRED
    assert mode_for(EntityType.ITEM) is MatchMode.PREFERRED
    assert mode_for(EntityType.FACTION) is MatchMode.INFLECTABLE
    assert mode_for(None) is MatchMode.INFLECTABLE
    assert mode_for("character") is MatchMode.EXACT


def test_stray_form_detected() -> None:
    """Insertion parasite : une variante d'alias connue réapparaît hors de la forme décidée."""
    strays = find_stray_forms(
        "Secte de Qingyun", "La Secte de Qingyun. Qingyun tomba.", alias_forms=("Qingyun",)
    )
    assert [s.core for s in strays] == ["qingyun"]


def test_no_stray_when_covered() -> None:
    """Pas de parasite quand chaque occurrence est couverte par la forme décidée."""
    assert find_stray_forms(
        "Secte de Qingyun", "La Secte de Qingyun parla.", alias_forms=("Qingyun",)
    ) == []
    assert find_stray_forms("Lin Daiyu", "Lin Daiyu vit Lin Daiyu.", alias_forms=("Daiyu",)) == []


def test_stray_covered_by_other_decided_form() -> None:
    """Une autre forme décidée (« Mont Qingyun ») couvre l'alias commun."""
    text = "La Secte de Qingyun domina le Mont Qingyun."
    assert find_stray_forms(
        "Secte de Qingyun", text, ("Mont Qingyun",), alias_forms=("Qingyun",)
    ) == []
    assert find_stray_forms("Secte de Qingyun", text, alias_forms=("Qingyun",)) != []


def test_single_word_form_is_own_core() -> None:
    """Forme à un mot : toute occurrence est couverte, aucun parasite possible."""
    assert find_stray_forms("Qingyun", "Qingyun parla à Qingyun.") == []
    assert find_stray_forms("Qingyun", "Qingyun parla à Qingyun.", alias_forms=("Qingyun",)) == []


def test_no_stray_for_unknown_bare_words() -> None:
    """Un nom commun nu n'est jamais un parasite (« fleur » dans « Fleur de Vie »)."""
    for lang in ("fr", "en"):
        assert find_stray_forms(
            "Fleur de Vie", "La Fleur de Vie brille. La fleur du jardin est ouverte.",
            target_language=lang,
        ) == [], lang
        # Même avec une table d'alias qui ne contient pas « fleur » : aucun signalement.
        assert find_stray_forms(
            "Fleur de Vie", "La fleur du jardin cache la Fleur de Vie.",
            target_language=lang, alias_forms=("Fleur de Vie",),
        ) == [], lang


@pytest.mark.parametrize("target_language", ["fr", "en"])
def test_alias_variant_outside_decided_form_flagged(target_language: str) -> None:
    """Variante d'alias connue hors de la forme décidée → parasite signalé."""
    strays = find_stray_forms(
        "Lin Daiyu",
        "Lin Daiyu parla. — Daiyu ! cria-t-il.",
        target_language=target_language,
        alias_forms=("Daiyu",),
    )
    assert [s.core for s in strays] == ["daiyu"]


def test_vocative_short_form_without_alias_knowledge_not_flagged() -> None:
    """Vocative « — Daiyu ! » sans alias connu : pas de faux positif.

    Sans connaissance d'alias, la forme courte est un mot nu inconnu : elle
    n'est jamais signalée (contrairement à l'ancien noyau arbitraire).
    """
    assert find_stray_forms("Lin Daiyu", "« Approche, — Daiyu ! » dit Lin Daiyu.") == []


@pytest.mark.parametrize("target_language", ["fr", "en"])
def test_stray_follows_mode_normalization(target_language: str) -> None:
    """La détection suit le mode de l'entité : repli `preferred` comme `term_present`.

    En mode `preferred`, « Methode » (sans accent) est couverte par la forme
    décidée « Méthode » : pas de parasite. En mode `inflectable`, la variante
    non décidée reste signalée.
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
