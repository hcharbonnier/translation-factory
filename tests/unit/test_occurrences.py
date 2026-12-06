"""Aides pures des occurrences : bornes de formes, dates d'alias, extraits."""

from __future__ import annotations

from factory.bible.occurrences import (
    OCCURRENCE_SCAN_FORMS,
    _alias_forms,
    _centered_excerpt,
    _valid_at,
)
from factory.models.bible import Alias, Bible, Entity, EntityType


def _bible(aliases: list[Alias], canonical_form: str = "CANON") -> Bible:
    entity = Entity(
        id="e1",
        work_id="w1",
        type=EntityType.CHARACTER,
        canonical_form=canonical_form,
    )
    return Bible(work_id="w1", version=1, entities=[entity], aliases=aliases)


def test_alias_forms_caps_by_frequency_and_keeps_canonical() -> None:
    """Au-delà de la borne, la forme canonique reste présente (repère d'entité)."""
    aliases = [
        Alias(entity_id="e1", alias_form=f"form{i:02d}", frequency=i, version=1)
        for i in range(40)
    ]
    forms, _dates = _alias_forms(_bible(aliases), "e1", "CANON")
    assert len(forms) == OCCURRENCE_SCAN_FORMS
    assert "CANON" in forms
    # Les plus fréquentes restent, la moins fréquente de la fenêtre cède la place
    # à la forme canonique.
    assert "form39" in forms
    assert "form08" not in forms
    assert "form00" not in forms


def test_alias_forms_deduplicates_canonical() -> None:
    aliases = [
        Alias(entity_id="e1", alias_form="CANON", frequency=2, version=1),
        Alias(entity_id="e1", alias_form="alias", frequency=1, version=1),
    ]
    forms, dates = _alias_forms(_bible(aliases), "e1", "CANON")
    assert forms.count("CANON") == 1
    assert dates["CANON"] == (None, None)


def test_alias_dates_are_inclusive_and_absent_means_always_valid() -> None:
    dates = {"x": (2, 4)}
    assert not _valid_at(dates, "x", 1)
    assert _valid_at(dates, "x", 2)
    assert _valid_at(dates, "x", 4)
    assert not _valid_at(dates, "x", 5)
    assert _valid_at({}, "y", 1)


def test_centered_excerpt_keeps_anchor_and_bounds_context() -> None:
    text = "a" * 50 + "FORME" + "b" * 50
    excerpt, start, end = _centered_excerpt(text, 50, 55, 10)
    assert excerpt[start:end] == "FORME"
    assert len(excerpt) <= 10
    # Une borne plus courte que la forme laisse l'extrait égal à la forme :
    # l'ancre prime.
    excerpt, start, end = _centered_excerpt(text, 50, 55, 1)
    assert excerpt == "FORME"
    assert excerpt[start:end] == "FORME"


def test_centered_excerpt_at_segment_start() -> None:
    excerpt, start, end = _centered_excerpt("FORME et suite", 0, 5, 8)
    assert excerpt[start:end] == "FORME"
    assert len(excerpt) <= 8
