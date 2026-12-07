"""Contrat QA multilingue : profils, replis sûrs, non-régression des faux positifs.

Chaque contrôle est exercé sur son contrat **profile-driven** : dates de bible,
morphologie/lexique de noms, nombres (composition, unités, approximations),
attribution de genre, bornes de ratio par paire/type. Aucune règle de langue
n'est attendue dans le code générique : les cas inconnus passent par le repli
sûr (aucun faux positif inventé).
"""

from __future__ import annotations

import dataclasses

from factory import languages
from factory.context.alias_index import AliasIndex
from factory.context.assembler import Window
from factory.models.bible import (
    Alias,
    Bible,
    Entity,
    EntityType,
    PersonMarker,
    TermDecision,
)
from factory.models.ir import Segment, SegmentType
from factory.qa import deterministic as det


def _seg(
    seg_id: str,
    text: str,
    seg_type: SegmentType = SegmentType.NARRATION,
    chapter: int = 1,
) -> Segment:
    return Segment(
        id=seg_id,
        chapter_index=chapter,
        index=1,
        source_text=text,
        source_hash="h" * 64,
        char_count=len(text),
        type=seg_type,
    )


def _window(chapter: int, *segments: Segment) -> Window:
    return Window(work_id="w1", chapter_index=chapter, segments=tuple(segments))


def _entity(
    entity_id: str = "e1",
    canonical: str = "Lin Daiyu",
    *,
    first_chapter: int | None = 1,
    gender: str | None = None,
) -> Entity:
    return Entity(
        id=entity_id,
        work_id="w1",
        type=EntityType.CHARACTER,
        canonical_form=canonical,
        first_chapter=first_chapter,
        revealed_at_chapter=first_chapter,
        gender=gender,
    )


def _decision(
    entity_id: str = "e1",
    target: str = "Lin Daiyu",
    *,
    valid_from: int | None = None,
    version: int = 1,
) -> TermDecision:
    return TermDecision(
        id=f"{entity_id}-{version}",
        entity_id=entity_id,
        target_form=target,
        valid_from_chapter=valid_from,
        version=version,
    )


# --- Noms : vue datée, formes courtes, pluriels, synonymes -------------------


def test_names_alias_outside_chapter_is_ignored() -> None:
    """Un alias futur n'est pas une mention : aucune exigence avant sa date."""
    bible = Bible(
        work_id="w1",
        version=1,
        entities=[_entity(canonical="A")],
        decisions=[_decision(target="Ariane")],
        aliases=[Alias(entity_id="e1", alias_form="Ariane", from_chapter=5)],
    )
    index = AliasIndex([("Ariane", "e1")])
    # Chapitre 1 : alias invisible → entité non détectée → inerte.
    early = det.check_names(
        _window(1, _seg("s1", "Ariane")), {"s1": "Rien."}, bible, index
    )
    assert early.passed
    # Chapitre 5 : alias visible → forme décidée absente → warning.
    late = det.check_names(
        _window(5, _seg("s1", "Ariane", chapter=5)), {"s1": "Rien."}, bible, index
    )
    assert not late.passed
    assert late.segment_ids == ["s1"]
    assert late.severity.value == "warning"


def test_names_uses_dated_decision() -> None:
    """La décision antérieure s'applique avant `valid_from` de la nouvelle."""
    bible = Bible(
        work_id="w1",
        version=1,
        entities=[_entity(canonical="A")],
        decisions=[
            _decision(target="Ancien", version=1),
            _decision(target="Nouveau", valid_from=5, version=2),
        ],
        aliases=[Alias(entity_id="e1", alias_form="A")],
    )
    index = AliasIndex([("A", "e1")])
    early = det.check_names(
        _window(1, _seg("s1", "A")), {"s1": "Ancien parla."}, bible, index
    )
    assert early.passed
    late = det.check_names(
        _window(5, _seg("s1", "A", chapter=5)), {"s1": "Nouveau parla."}, bible, index
    )
    assert late.passed


def test_names_short_form_accepted() -> None:
    """Le jeton distinctif suffit : « Daiyu » satisfait « Lin Daiyu »."""
    bible = Bible(
        work_id="w1",
        version=1,
        entities=[_entity()],
        decisions=[_decision()],
        aliases=[Alias(entity_id="e1", alias_form="Lin Daiyu")],
    )
    index = AliasIndex([("Lin Daiyu", "e1")])
    check = det.check_names(
        _window(1, _seg("s1", "Lin Daiyu")), {"s1": "Daiyu parla."}, bible, index
    )
    assert check.passed


def test_names_plural_accepted_when_profile_declares_inflection() -> None:
    """Le pluriel déclaré par le profil cible est accepté sur la forme décidée."""
    bible = Bible(
        work_id="w1",
        version=1,
        entities=[_entity(canonical="青云宗")],
        decisions=[_decision(target="Secte Qingyun")],
        aliases=[Alias(entity_id="e1", alias_form="青云宗")],
    )
    index = AliasIndex([("青云宗", "e1")])
    check = det.check_names(
        _window(1, _seg("s1", "青云宗")),
        {"s1": "Les Sectes Qingyun arrivèrent."},
        bible,
        index,
    )
    assert check.passed


def test_names_synonym_accepted_only_when_profile_declares_it(monkeypatch) -> None:
    """Un synonyme n'est admis que par le contrat QA du profil cible."""
    profile = languages.REGISTRY["fr"]
    names = dataclasses.replace(
        profile.qa.names, synonyms={"Déchet": ("Ordure",)}
    )
    monkeypatch.setitem(
        languages.REGISTRY,
        "fr",
        dataclasses.replace(profile, qa=dataclasses.replace(profile.qa, names=names)),
    )
    bible = Bible(
        work_id="w1",
        version=1,
        entities=[_entity(canonical="垃圾")],
        decisions=[_decision(target="Déchet")],
        aliases=[Alias(entity_id="e1", alias_form="垃圾")],
    )
    index = AliasIndex([("垃圾", "e1")])
    check = det.check_names(
        _window(1, _seg("s1", "垃圾")), {"s1": "L'Ordure s'amoncela."}, bible, index
    )
    assert check.passed


def test_names_unknown_target_uses_generic_tokens() -> None:
    """Cible inconnue : repli générique (jeton distinctif), aucun faux positif."""
    bible = Bible(
        work_id="w1",
        version=1,
        entities=[_entity()],
        decisions=[_decision()],
        aliases=[Alias(entity_id="e1", alias_form="Lin Daiyu")],
    )
    index = AliasIndex([("Lin Daiyu", "e1")])
    check = det.check_names(
        _window(1, _seg("s1", "Lin Daiyu")),
        {"s1": "Daiyu parla."},
        bible,
        index,
        "xx",
    )
    assert check.passed


# --- Nombres : composition, décimaux, unités, approximations, sévérité -------


def test_numbers_three_factor_composition() -> None:
    """« deux cent mille » (2×100×1000) satisfait 200 000."""
    check = det.check_numbers(
        _window(1, _seg("s1", "200000 soldats.")),
        {"s1": "Deux cent mille soldats."},
        "en",
        "fr",
    )
    assert check.passed


def test_numbers_decimal_normalization() -> None:
    """« 3.5 » ≡ « 3,5 » : comparaison en valeurs décimales normalisées."""
    check = det.check_numbers(
        _window(1, _seg("s1", "3.5 mètres.")),
        {"s1": "3,5 mètres."},
        "en",
        "fr",
    )
    assert check.passed


def test_numbers_approximation_is_skipped() -> None:
    """Un numéral approximatif (约三百) ne porte pas une quantité exacte."""
    check = det.check_numbers(
        _window(1, _seg("s1", "约三百人来了。")),
        {"s1": "Quelques personnes arrivèrent."},
        "zh-s",
        "fr",
    )
    assert check.passed


def test_numbers_ordinal_year_is_accepted() -> None:
    """Un ordinal (第三十年 → « la trentième année ») satisfait la valeur."""
    check = det.check_numbers(
        _window(1, _seg("s1", "他第三十年回来了。")),
        {"s1": "Il revint la trentième année."},
        "zh-s",
        "fr",
    )
    assert check.passed


def test_numbers_unit_conversion_accepts_raw_or_converted() -> None:
    """三千里 satisfait « 1 500 km » (converti) ou « 3 000 li » (brut)."""
    converted = det.check_numbers(
        _window(1, _seg("s1", "他走了三千里。")),
        {"s1": "Il parcourut mille cinq cents kilomètres."},
        "zh-s",
        "fr",
    )
    assert converted.passed
    raw = det.check_numbers(
        _window(1, _seg("s1", "他走了三千里。")),
        {"s1": "Il parcourut trois mille li."},
        "zh-s",
        "fr",
    )
    assert raw.passed


def test_numbers_default_warning_and_profile_can_opt_in(monkeypatch) -> None:
    """Défaut `warning` ; un profil peut explicitement opter pour le blocage.

    Depuis w004, le profil `fr` a opté pour le blocage (erreur factuelle
    localisée) ; les autres profils gardent le défaut `warning`.
    """
    window = _window(1, _seg("s1", "12 soldats."))
    default = det.check_numbers(window, {"s1": "Des soldats."}, "en", "en")
    assert not default.passed
    assert default.severity.value == "warning"

    profile = languages.REGISTRY["en"]
    numbers = dataclasses.replace(profile.qa.numbers, blocking=True)
    monkeypatch.setitem(
        languages.REGISTRY,
        "en",
        dataclasses.replace(
            profile, qa=dataclasses.replace(profile.qa, numbers=numbers)
        ),
    )
    blocking = det.check_numbers(window, {"s1": "Des soldats."}, "en", "en")
    assert not blocking.passed
    assert blocking.severity.value == "blocking"


def test_numbers_unknown_language_is_inert() -> None:
    """Langue inconnue (profil identité) : aucun lexique, aucun faux positif."""
    check = det.check_numbers(
        _window(1, _seg("s1", "12 soldats.")),
        {"s1": "douze soldats"},
        "xx",
        "yy",
    )
    assert check.passed
    assert check.severity.value == "warning"


# --- Genre : attribution au sujet, exclusions impersonnelles, cible inconnue -


def _female_bible(*, gender: str = "feminine", canonical: str = "Lin Daiyu") -> Bible:
    return Bible(
        work_id="w1",
        version=1,
        entities=[_entity(canonical=canonical, gender=gender)],
        person_markers=[
            PersonMarker(
                id=1,
                entity_id="e1",
                kind="gender",
                form="她",
                chapter=1,
                gender=gender,
                evidence="她",
            )
        ],
    )


def test_gender_marker_agreeing_with_another_noun_is_excluded() -> None:
    """« La salle était éclairée » n'est pas un accord de l'entité masculine."""
    bible = _female_bible(gender="masculine")
    index = AliasIndex([("Lin Daiyu", "e1")])
    check = det.check_gender_agreement(
        _window(1, _seg("s1", "Lin Daiyu")),
        {"s1": "Lin Daiyu entra. La salle était éclairée."},
        bible,
        index,
        "fr",
    )
    assert check.passed


def test_gender_elided_noun_agreement_is_excluded() -> None:
    """« L'épée était éclairée » s'accorde avec un autre nom (élision)."""
    bible = _female_bible(gender="masculine")
    index = AliasIndex([("Lin Daiyu", "e1")])
    check = det.check_gender_agreement(
        _window(1, _seg("s1", "Lin Daiyu")),
        {"s1": "Lin Daiyu entra. L'épée était éclairée."},
        bible,
        index,
        "fr",
    )
    assert check.passed


def test_gender_impersonal_idiom_is_excluded() -> None:
    """« Il était une fois » n'attribue pas le masculin à l'entité féminine."""
    bible = _female_bible()
    index = AliasIndex([("Lin Daiyu", "e1")])
    check = det.check_gender_agreement(
        _window(1, _seg("s1", "Lin Daiyu")),
        {"s1": "Il était une fois une reine."},
        bible,
        index,
        "fr",
    )
    assert check.passed


def test_gender_real_contradiction_still_flagged() -> None:
    """La contradiction franche reste signalée (`warning`)."""
    bible = _female_bible()
    index = AliasIndex([("Lin Daiyu", "e1")])
    check = det.check_gender_agreement(
        _window(1, _seg("s1", "Lin Daiyu")),
        {"s1": "Il est venu."},
        bible,
        index,
        "fr",
    )
    assert not check.passed
    assert check.severity.value == "warning"


def test_gender_alias_outside_chapter_is_ignored() -> None:
    """Un alias futur n'attribue pas un accord de genre avant sa date."""
    bible = Bible(
        work_id="w1",
        version=1,
        entities=[_entity(gender="feminine")],
        person_markers=[
            PersonMarker(
                id=1,
                entity_id="e1",
                kind="gender",
                form="她",
                chapter=1,
                gender="feminine",
                evidence="她",
            )
        ],
        aliases=[Alias(entity_id="e1", alias_form="Ariane", from_chapter=5)],
    )
    index = AliasIndex([("Ariane", "e1")])
    early = det.check_gender_agreement(
        _window(1, _seg("s1", "Ariane")), {"s1": "Il est venu."}, bible, index, "fr"
    )
    assert early.passed
    late = det.check_gender_agreement(
        _window(5, _seg("s1", "Ariane", chapter=5)),
        {"s1": "Il est venu."},
        bible,
        index,
        "fr",
    )
    assert not late.passed


def test_gender_unknown_target_is_inert() -> None:
    """Cible inconnue : aucun marqueur déclaré, aucun contrôle inventé."""
    bible = _female_bible()
    index = AliasIndex([("Lin Daiyu", "e1")])
    check = det.check_gender_agreement(
        _window(1, _seg("s1", "Lin Daiyu")),
        {"s1": "He came."},
        bible,
        index,
        "xx",
    )
    assert check.passed


# --- Ratio : bornes de profil, types non calibrés, listes --------------------


def test_ratio_bounds_live_in_profile() -> None:
    """Les bornes du couple de référence viennent du profil, pas du code."""
    profile = languages.REGISTRY["fr"]
    assert profile.qa.ratio.bounds_by_source["zh-s"]["narration"] == (1.58, 6.53)
    assert det.RATIO_BOUNDS[("zh-s", "fr")]["narration"] == (1.58, 6.53)


def test_ratio_uncalibrated_type_is_disabled() -> None:
    """Un poème non calibré n'est jamais comparé à une borne inventée."""
    window = _window(
        1, _seg("s1", "汉" * 40, SegmentType.POEM)
    )
    check = det.check_ratio(window, {"s1": "x"}, "zh-s", "fr")
    assert check.passed
    assert check.calibration is not None
    assert check.calibration.samples == 0


def test_ratio_uncalibrated_type_is_disabled_even_for_unknown_pair() -> None:
    """Même sans paire calibrée, un poème n'est pas comparé à une borne."""
    window = _window(1, _seg("s1", "a" * 100, SegmentType.POEM))
    check = det.check_ratio(window, {"s1": "x"}, "xx", "yy")
    assert check.passed
    assert check.calibration is not None
    assert check.calibration.samples == 0


def test_ratio_compact_enumeration_is_not_prose() -> None:
    """Une énumération compacte ne porte pas de signal de ratio."""
    window = _window(
        1, _seg("s1", "米，面，油，盐，酱，醋，茶。")
    )
    check = det.check_ratio(window, {"s1": "Riz."}, "zh-s", "fr")
    assert check.passed
    assert check.calibration is not None
    assert check.calibration.samples == 0


def test_ratio_unknown_pair_stays_warning_family_default() -> None:
    """Paire inconnue : repli famille, `warning`, aucune exception."""
    window = _window(1, _seg("s1", "a" * 100))
    check = det.check_ratio(window, {"s1": "b" * 200}, "xx", "yy")
    assert check.severity.value == "warning"
    assert check.calibration is not None
    assert check.calibration.state == "default"
