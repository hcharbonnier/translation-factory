"""Entités composées (plan nommage N4, D-N7) : détection pure, sans LLM.

Liens par contenance sur la table d'alias (Aho-Corasick, frontières de mots du
profil source via `term_rules`), incohérences par comparaison normalisée
(`qa.term_check` : `normalize` puis repli `fold`). Jamais de réécriture
automatique : les incohérences ne sont que signalées.
"""

from __future__ import annotations

from factory.prepass import composition
from factory.prepass.composition import CompositeIssue, CompositeLink


def _rusty_links() -> list[CompositeLink]:
    """« Rusty Lake » (composante) ⊂ « Rusty Lake Tavern » (composé) — profil en."""
    return composition.find_composites(
        [("Rusty Lake", "w1.lake"), ("Rusty Lake Tavern", "w1.tavern")],
        source_language="en",
    )


def test_link_between_composed_entities() -> None:
    """Un lien de composition : entités distinctes, alias contenus."""
    links = composition.find_composites(
        [
            ("Rusty Lake", "w1.lake"),
            ("Rusty Lake Tavern", "w1.tavern"),
            ("Harbor", "w1.harbor"),
        ],
        source_language="en",
    )
    assert links == [
        CompositeLink(
            entity_long="w1.tavern",
            entity_short="w1.lake",
            alias_long="Rusty Lake Tavern",
            alias_short="Rusty Lake",
        )
    ]


def test_word_boundaries_on_latin_source() -> None:
    """« Han » n'est pas une composante de « Hannah » (script latin, `term_rules`)."""
    assert (
        composition.find_composites(
            [("Hannah", "w1.hannah"), ("Han", "w1.han")], source_language="en"
        )
        == []
    )


def test_boundaries_follow_the_source_profile() -> None:
    """Sources sans espaces (CJK) : contenance. Mêmes formes, profil latin : refus.

    Le comportement vient de `term_rules.word_boundaries`, jamais d'une table
    par paire de langues.
    """
    cjk_pairs = [("重剑派", "w1.sect"), ("重剑", "w1.sword")]
    assert composition.find_composites(cjk_pairs, source_language="zh-s") == [
        CompositeLink(
            entity_long="w1.sect",
            entity_short="w1.sword",
            alias_long="重剑派",
            alias_short="重剑",
        )
    ]
    assert composition.find_composites(cjk_pairs, source_language="en") == [], (
        "profil à frontières de mots : le hanzi qui suit est un caractère de mot"
    )


def test_no_link_within_one_entity_or_on_equal_forms() -> None:
    """Les variantes internes ne composent pas ; deux entités égales non plus."""
    assert (
        composition.find_composites(
            [("Lin Daiyu", "w1.daiyu"), ("Daiyu", "w1.daiyu")], source_language="en"
        )
        == []
    )
    assert (
        composition.find_composites(
            [("X", "w1.a"), ("X", "w1.b")], source_language="en"
        )
        == []
    )


def test_deterministic_deduplicated_stable_order() -> None:
    """Doublons et ordre d'entrée n'influencent pas la sortie (tri stable)."""
    once = composition.find_composites(
        [
            ("Rusty", "w1.rusty"),
            ("Rusty Lake", "w1.lake"),
            ("Rusty Lake Tavern", "w1.tavern"),
        ],
        source_language="en",
    )
    twice = composition.find_composites(
        [
            ("Rusty Lake Tavern", "w1.tavern"),
            ("Rusty Lake", "w1.lake"),
            ("Rusty Lake", "w1.lake"),  # canonique aussi alias : doublon
            ("Rusty", "w1.rusty"),
        ],
        source_language="en",
    )
    assert once == twice
    assert once == [
        CompositeLink(
            entity_long="w1.lake",
            entity_short="w1.rusty",
            alias_long="Rusty Lake",
            alias_short="Rusty",
        ),
        CompositeLink(
            entity_long="w1.tavern",
            entity_short="w1.lake",
            alias_long="Rusty Lake Tavern",
            alias_short="Rusty Lake",
        ),
        CompositeLink(
            entity_long="w1.tavern",
            entity_short="w1.rusty",
            alias_long="Rusty Lake Tavern",
            alias_short="Rusty",
        ),
    ]
    assert composition.find_composites([], source_language="en") == []


def _check(
    target_lake: str, target_tavern: str, target_language: str | None = "fr"
) -> list[CompositeIssue]:
    return composition.check_composite_consistency(
        _rusty_links(),
        {"w1.lake": target_lake, "w1.tavern": target_tavern},
        target_language=target_language,
    )


def test_consistent_composition_not_flagged() -> None:
    """« Lac Rouillé » ⊂ « Taverne du Lac Rouillé » : rien à signaler."""
    assert _check("Lac Rouillé", "Taverne du Lac Rouillé") == []


def test_inconsistent_composition_flagged() -> None:
    """La taverne oublie le lac : incohérence, avec IDs et formes."""
    assert _check("Lac Rouillé", "Taverne de Rusty Lake") == [
        CompositeIssue(
            entity_long="w1.tavern",
            entity_short="w1.lake",
            alias_long="Rusty Lake Tavern",
            alias_short="Rusty Lake",
            target_long="Taverne de Rusty Lake",
            target_short="Lac Rouillé",
        )
    ]


def test_fold_repli_covers_diacritics_and_separators() -> None:
    """Comparaison repliée : « Taverne du Lac Rouille » ≈ « Lac Rouillé »."""
    assert _check("Lac Rouillé", "Taverne du Lac Rouille") == [], (
        "le repli fold égalise diacritiques et séparateurs"
    )


def test_inflection_plural_tolerated() -> None:
    """« Taverne des Lacs Rouillés » contient « Lac Rouillé » (flexion plurielle)."""
    assert _check("Lac Rouillé", "Taverne des Lacs Rouillés") == []


def test_word_boundary_prevents_false_containment() -> None:
    """« Art » dans « partage » n'est pas une contenance (frontières cible)."""
    links = [
        CompositeLink(
            entity_long="w1.house",
            entity_short="w1.art",
            alias_long="Art House",
            alias_short="Art",
        )
    ]
    issues = composition.check_composite_consistency(
        links, {"w1.art": "Art", "w1.house": "Taverne du partage"}, target_language="fr"
    )
    assert len(issues) == 1, "« art » happé au milieu de « partage » : refusé"


def test_undecided_side_is_not_comparable() -> None:
    """Un côté sans forme cible (non décidé) : aucun signalement."""
    assert composition.check_composite_consistency(
        _rusty_links(), {"w1.lake": "Lac Rouillé"}, target_language="fr"
    ) == []


def test_cjk_target_containment_without_boundaries() -> None:
    """Cible sans espaces : la composante est une sous-chaîne normalisée."""
    links = [
        CompositeLink(
            entity_long="w1.sect",
            entity_short="w1.sword",
            alias_long="重剑派",
            alias_short="重剑",
        )
    ]
    assert (
        composition.check_composite_consistency(
            links, {"w1.sword": "重剑", "w1.sect": "重剑派"}, target_language="zh-s"
        )
        == []
    )
    assert (
        len(
            composition.check_composite_consistency(
                links, {"w1.sword": "重剑", "w1.sect": "剑宗"}, target_language="zh-s"
            )
        )
        == 1
    )


def test_issues_payload_renders_by_id() -> None:
    """Rendu normalisé pour le relecteur et le conseil : IDs et formes."""
    issue = CompositeIssue(
        entity_long="w1.tavern",
        entity_short="w1.lake",
        alias_long="Rusty Lake Tavern",
        alias_short="Rusty Lake",
        target_long="Taverne de Rusty Lake",
        target_short="Lac Rouillé",
    )
    assert composition.issues_payload([issue]) == [
        {
            "entite_longue": "w1.tavern",
            "alias_long": "Rusty Lake Tavern",
            "forme_cible_longue": "Taverne de Rusty Lake",
            "entite_courte": "w1.lake",
            "alias_court": "Rusty Lake",
            "forme_cible_courte": "Lac Rouillé",
        }
    ]
    assert composition.COMPOSITE_INPUT_VERSION == 1
