"""Banc contrastif à verdict connu pour `check_gender_agreement` (V-15/H13, C-4).

Cas construits (pronoms de sujet nuls, participes au verbe être) : la mesure
précision/rappel du contrôle doit rester à 100 % sur l'**enveloppe de
conception** — la contradiction franche (marqueurs du genre opposé présents,
aucun marqueur du genre attendu). Les cas hors enveloppe (demi-erreur
« il est venue ») sont des **faux négatifs connus**, testés à part et documentés
— jamais mesurés comme un échec du banc.

Démarre `warning` : la promotion en `blocking` (§2.2) suppose ce banc vert.
"""

from __future__ import annotations

from factory.context.alias_index import AliasIndex
from factory.context.assembler import Window
from factory.models.bible import Bible, Entity, EntityType, PersonMarker
from factory.models.ir import Segment, SegmentType
from factory.qa.deterministic import check_gender_agreement


def _window(chapter: int, *source_texts: str) -> Window:
    return Window(
        work_id="w1",
        chapter_index=chapter,
        segments=tuple(
            Segment(
                id=f"s{index}",
                chapter_index=chapter,
                index=index,
                source_text=source,
                source_hash="h" * 64,
                char_count=len(source),
                type=SegmentType.NARRATION,
            )
            for index, source in enumerate(source_texts, start=1)
        ),
    )


def _bible(*entities: Entity, markers: tuple[PersonMarker, ...] = ()) -> Bible:
    return Bible(
        work_id="w1",
        version=1,
        entities=list(entities),
        person_markers=list(markers),
    )


_HERO = Entity(
    id="e1",
    work_id="w1",
    type=EntityType.CHARACTER,
    canonical_form="Lin Daiyu",
    first_chapter=1,
    revealed_at_chapter=1,
)
_HERO_MARKERS = (
    PersonMarker(
        id=1,
        entity_id="e1",
        kind="gender",
        form="她",
        chapter=1,
        gender="feminine",
        evidence="她拭去眼泪",
    ),
)
_INDEX = AliasIndex([("Lin Daiyu", "e1")])
_INDEX_TWO = AliasIndex([("Lin Daiyu", "e1"), ("Jia Baoyu", "e2")])


# (libellé, bible, alias_index, traductions, verdict attendu)
BENCH: list[tuple[str, Bible, AliasIndex, dict[str, str], bool]] = [
    (
        "pronom sujet nul au masculin (entité féminine)",
        _bible(_HERO, markers=_HERO_MARKERS),
        _INDEX,
        {"s1": "Il est venu au palais."},
        False,
    ),
    (
        "accord féminin complet",
        _bible(_HERO, markers=_HERO_MARKERS),
        _INDEX,
        {"s1": "Elle est venue au palais."},
        True,
    ),
    (
        "pluriel masculin (entité féminine)",
        _bible(_HERO, markers=_HERO_MARKERS),
        _INDEX,
        {"s1": "Ils sont venus au palais."},
        False,
    ),
    (
        "pluriel féminin",
        _bible(_HERO, markers=_HERO_MARKERS),
        _INDEX,
        {"s1": "Elles sont venues au palais."},
        True,
    ),
    (
        "participe masculin sans pronom (entité féminine)",
        _bible(_HERO, markers=_HERO_MARKERS),
        _INDEX,
        {"s1": "Est tombé."},
        False,
    ),
    (
        "participe féminin sans pronom",
        _bible(_HERO, markers=_HERO_MARKERS),
        _INDEX,
        {"s1": "Est venue."},
        True,
    ),
    (
        "mélange de marqueurs : pas de contradiction franche",
        _bible(_HERO, markers=_HERO_MARKERS),
        _INDEX,
        {"s1": "Il est venu, puis elle a ri."},
        True,
    ),
    (
        "aucun marqueur : rien à vérifier",
        _bible(_HERO, markers=_HERO_MARKERS),
        _INDEX,
        {"s1": "Le palais était silencieux."},
        True,
    ),
    (
        "genre non décidé (marqueur unknown) : inerte",
        _bible(
            _HERO,
            markers=(
                PersonMarker(
                    id=1,
                    entity_id="e1",
                    kind="gender",
                    form="ta",
                    chapter=1,
                    gender="unknown",
                ),
            ),
        ),
        _INDEX,
        {"s1": "Il est venu au palais."},
        True,
    ),
    (
        "entité non genrée (pas de marqueur) : inerte",
        _bible(_HERO),
        _INDEX,
        {"s1": "Il est venu au palais."},
        True,
    ),
    (
        "deux entités genrées : attribution impossible, inerte",
        _bible(
            _HERO,
            Entity(
                id="e2",
                work_id="w1",
                type=EntityType.CHARACTER,
                canonical_form="Jia Baoyu",
                first_chapter=1,
                revealed_at_chapter=1,
                gender="masculine",
            ),
            markers=_HERO_MARKERS,
        ),
        _INDEX_TWO,
        {"s1": "Il est venu."},
        True,
    ),
]


def test_gender_agreement_bench_precision_and_recall() -> None:
    """V-15 : précision = rappel = 100 % sur l'enveloppe du banc contrastif."""
    true_positive = false_positive = false_negative = 0
    for label, bible, index, translations, expected_passed in BENCH:
        check = check_gender_agreement(
            _window(1, "Lin Daiyu Jia Baoyu"), translations, bible, index, "fr"
        )
        violation = not check.passed
        expected_violation = not expected_passed
        if violation and expected_violation:
            true_positive += 1
        elif violation:
            false_positive += 1
            raise AssertionError(f"faux positif : {label} — {check.details}")
        elif expected_violation:
            false_negative += 1
            raise AssertionError(f"faux négatif : {label}")
    precision = true_positive / (true_positive + false_positive)
    recall = true_positive / (true_positive + false_negative)
    assert precision == 1.0
    assert recall == 1.0


def test_violation_is_reported_on_its_segment() -> None:
    check = check_gender_agreement(
        _window(1, "Lin Daiyu", "Lin Daiyu"),
        {"s1": "Il est venu.", "s2": "Elle est venue."},
        _bible(_HERO, markers=_HERO_MARKERS),
        _INDEX,
        "fr",
    )
    assert not check.passed
    assert check.segment_ids == ["s1"]
    assert "féminin" in (check.details or "")


def test_out_of_envelope_half_error_is_a_known_false_negative() -> None:
    """Hors enveloppe : « il est venue » porte les deux marqueurs — non signalé.

    Demi-erreur documentée (FN connu du contrôle, mesurée par le banc) : le
    contrôle ne signale que la contradiction franche, jamais un mélange.
    """
    check = check_gender_agreement(
        _window(1, "Lin Daiyu"),
        {"s1": "Il est venue."},
        _bible(_HERO, markers=_HERO_MARKERS),
        _INDEX,
        "fr",
    )
    assert check.passed


def test_check_is_inert_without_target_gender_markers() -> None:
    """Cible sans marqueurs (en) : inerte — jamais un marqueur approximatif."""
    check = check_gender_agreement(
        _window(1, "Lin Daiyu"),
        {"s1": "He came to the palace."},
        _bible(_HERO, markers=_HERO_MARKERS),
        _INDEX,
        "en",
    )
    assert check.passed
    assert check.severity.value == "warning"
