"""Tests de l'index d'alias Aho-Corasick (invariant 3 : matching exact)."""

from __future__ import annotations

from factory.context.alias_index import AliasIndex


def test_detect_finds_all_aliases() -> None:
    index = AliasIndex([("林黛玉", "e1"), ("洛阳城", "e2")])
    text = "林黛玉来到洛阳城。"
    matches = index.detect(text)
    assert {m.entity_id for m in matches} == {"e1", "e2"}
    assert {m.form for m in matches} == {"林黛玉", "洛阳城"}


def test_detect_positions() -> None:
    index = AliasIndex([("青云", "e1")])
    text = "x青云y"
    matches = index.detect(text)
    assert len(matches) == 1
    assert matches[0].start == 1
    assert matches[0].end == 3
    assert text[matches[0].start : matches[0].end] == "青云"


def test_entities_in() -> None:
    index = AliasIndex([("林黛玉", "e1"), ("洛阳城", "e2"), ("青云宗", "e3")])
    assert index.entities_in("林黛玉和青云宗") == {"e1", "e3"}
    assert index.entities_in("rien ici") == set()


def test_counts_by_entity() -> None:
    index = AliasIndex([("他", "e1")])
    counts = index.counts_by_entity("他看他")
    assert counts == {"e1": 2}


def test_empty_index() -> None:
    index = AliasIndex([])
    assert len(index) == 0
    assert index.detect("林黛玉") == []
    assert index.entities_in("林黛玉") == set()


def test_multiple_occurrences_same_alias() -> None:
    index = AliasIndex([("林黛玉", "e1")])
    matches = index.detect("林黛玉再见林黛玉")
    assert len(matches) == 2
    assert all(m.entity_id == "e1" for m in matches)


def test_no_false_positive_substring_of_longer() -> None:
    # "林" seul ne doit pas matcher si seul "林黛玉" est dans l'index.
    index = AliasIndex([("林黛玉", "e1")])
    assert index.entities_in("林") == set()
    assert index.entities_in("林黛玉") == {"e1"}


# --- D-2 : frontières de mots par script ------------------------------------


def test_word_boundaries_han_never_hannah() -> None:
    """D-2 : « Han » ne matche pas dans « Hannah » (frontières de mot)."""
    index = AliasIndex([("Han", "e1")])
    assert index.entities_in("Han parla.") == {"e1"}
    assert index.entities_in("Hannah parla.") == set()
    assert index.entities_in("Han Solo parla.") == {"e1"}
    assert index.entities_in("Mahan parla.") == set()


def test_word_boundaries_ma_ry_never_mary() -> None:
    """D-2 : « Ma Ry » ne matche pas dans « Mary » (espaces internes gardés)."""
    index = AliasIndex([("Ma Ry", "e1"), ("Mary", "e2")])
    assert index.entities_in("Ma Ry parla.") == {"e1"}
    assert index.entities_in("Mary parla.") == {"e2"}


def test_spaceless_script_stays_substring() -> None:
    """D-2 : les formes CJK restent des sous-chaînes (pas de frontières)."""
    index = AliasIndex([("黛玉", "e1")])
    assert index.entities_in("贾母道林黛玉来了") == {"e1"}


def test_source_language_profile_governs_boundaries() -> None:
    """La règle du profil source (`TermRules.word_boundaries`) s'applique à l'index."""
    # Profil sans frontières de mots : la sous-chaîne reste reine, même en latin.
    loose = AliasIndex([("Han", "e1")], source_language="zh-s")
    assert loose.entities_in("Hannah parla.") == {"e1"}
    strict = AliasIndex([("Han", "e1")], source_language="en")
    assert strict.entities_in("Hannah parla.") == set()
