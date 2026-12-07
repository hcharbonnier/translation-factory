"""Regressions des faux positifs du QA deterministe mesures sur w002.

Chaque test reproduit un cas reel (alias en sous-chaine, idiome numerique,
pronom reprenant un objet, terme generique nu, matrice T-V dirigee) et fixe le
comportement attendu. Hermetique : aucun LLM, aucune base, aucun pipeline.
"""

from __future__ import annotations

from factory.context.alias_index import AliasIndex
from factory.context.assembler import Window
from factory.models.bible import (
    AddressRule,
    Alias,
    Bible,
    Entity,
    EntityType,
    TermDecision,
)
from factory.models.ir import Segment, SegmentType
from factory.models.translation import SceneAnalysis, Speaker
from factory.qa import deterministic as det


def _seg(seg_id: str, text: str, seg_type: SegmentType = SegmentType.NARRATION) -> Segment:
    return Segment(
        id=seg_id,
        chapter_index=1,
        index=1,
        source_text=text,
        source_hash="h" * 64,
        char_count=len(text),
        type=seg_type,
    )


def _window(*segments: Segment) -> Window:
    return Window(work_id="w1", chapter_index=1, segments=tuple(segments))


def test_names_alias_inside_compound_word_is_not_a_mention() -> None:
    """FP w002 : `小黑` (surnom) ne matche pas dans `小黑点` (`Point noir`)."""
    bible = Bible(
        work_id="w1",
        version=1,
        entities=[
            Entity(
                id="w1.e1",
                work_id="w1",
                type=EntityType.CHARACTER,
                canonical_form="小黑",
            )
        ],
        decisions=[
            TermDecision(id="1", entity_id="w1.e1", target_form="Xiao Hei", version=1)
        ],
    )
    index = AliasIndex([("小黑", "w1.e1")])
    window = _window(_seg("s1", "小黑点落在地上。"))
    check = det.check_names(
        window,
        {"s1": "Un petit point noir tomba au sol."},
        bible,
        index,
        "fr",
        source_language="zh-s",
    )
    assert check.passed, check.details


def test_names_compound_guard_keeps_standalone_mentions() -> None:
    """Contre-exemple : une mention autonome suivie d'un verbe reste controlee."""
    bible = Bible(
        work_id="w1",
        version=1,
        entities=[
            Entity(
                id="w1.e1",
                work_id="w1",
                type=EntityType.CHARACTER,
                canonical_form="小黑",
            )
        ],
        decisions=[
            TermDecision(id="1", entity_id="w1.e1", target_form="Xiao Hei", version=1)
        ],
    )
    index = AliasIndex([("小黑", "w1.e1")])
    window = _window(_seg("s1", "小黑笑了。"))
    check = det.check_names(
        window,
        {"s1": "Le garcon sourit."},
        bible,
        index,
        "fr",
        source_language="zh-s",
    )
    assert not check.passed
    assert check.segment_ids == ["s1"]


def test_numbers_idiom_is_not_a_quantity() -> None:
    """FP w002 : `三七二十一` (idiome) n'est pas le nombre 21."""
    window = _window(_seg("s1", "不管三七二十一，他冲了进去。"))
    check = det.check_numbers(
        window,
        {"s1": "Quoi qu'il arrive, il se precipita a l'interieur."},
    )
    assert check.passed, check.details


def test_numbers_valid_structured_numeral_still_required() -> None:
    """Contre-exemple : `三百二十一` reste une quantite exacte (321)."""
    window = _window(_seg("s1", "他带了三百二十一人。"))
    assert not det.check_numbers(
        window, {"s1": "Il vint avec des gens."}
    ).passed


def test_numbers_explicit_zero_stays_valid() -> None:
    """Une sequence avec zero explicite (`一千零五`) n'est pas un idiome (1005)."""
    window = _window(_seg("s1", "他买了一千零五本书。"))
    assert not det.check_numbers(
        window, {"s1": "Il acheta des livres."}
    ).passed


def test_gender_pronoun_referring_to_object_is_not_attributed() -> None:
    """FP w002 : `Elle` reprend `l'epee`, pas Li Yao (masculin)."""
    bible = Bible(
        work_id="w1",
        version=1,
        entities=[
            Entity(
                id="w1.e1",
                work_id="w1",
                type=EntityType.CHARACTER,
                canonical_form="Li Yao",
                gender="masculine",
            )
        ],
        decisions=[
            TermDecision(id="1", entity_id="w1.e1", target_form="Li Yao", version=1)
        ],
    )
    index = AliasIndex([("Li Yao", "w1.e1")])
    window = _window(_seg("s1", "Li Yao regarda l'epee."))
    check = det.check_gender_agreement(
        window,
        {"s1": "Li Yao regarda l'epee. Elle scintillait."},
        bible,
        index,
        "fr",
    )
    assert check.passed, check.details


def test_gender_real_contradiction_still_reported() -> None:
    """Contre-exemple : un marqueur sans nom concurrent reste attribue a l'entite."""
    bible = Bible(
        work_id="w1",
        version=1,
        entities=[
            Entity(
                id="w1.e1",
                work_id="w1",
                type=EntityType.CHARACTER,
                canonical_form="Li Yao",
                gender="masculine",
            )
        ],
        decisions=[
            TermDecision(id="1", entity_id="w1.e1", target_form="Li Yao", version=1)
        ],
    )
    index = AliasIndex([("Li Yao", "w1.e1")])
    window = _window(_seg("s1", "Li Yao"))
    check = det.check_gender_agreement(
        window, {"s1": "Li Yao entra. Elle etait la."}, bible, index, "fr"
    )
    assert not check.passed


def test_names_generic_term_does_not_require_specific_variant() -> None:
    """FP w002 : `联邦` generique rendu `la Federation` (decision = nom complet)."""
    bible = Bible(
        work_id="w1",
        version=1,
        entities=[
            Entity(
                id="w1.e1",
                work_id="w1",
                type=EntityType.FACTION,
                canonical_form="星耀联邦",
            )
        ],
        decisions=[
            TermDecision(
                id="1",
                entity_id="w1.e1",
                target_form="Federation de Xingyao",
                version=1,
            )
        ],
        aliases=[
            Alias(entity_id="w1.e1", alias_form="联邦"),
            Alias(entity_id="w1.e1", alias_form="Federation"),
        ],
    )
    index = AliasIndex([("星耀联邦", "w1.e1"), ("联邦", "w1.e1")])
    window = _window(_seg("s1", "联邦的人来了。"))
    check = det.check_names(
        window,
        {"s1": "Les gens de la Federation arriverent."},
        bible,
        index,
        "fr",
        source_language="zh-s",
    )
    assert check.passed, check.details


def _bible_tu_vous(*rules: AddressRule) -> Bible:
    return Bible(
        work_id="w1",
        version=1,
        entities=[
            Entity(
                id=entity_id,
                work_id="w1",
                type=EntityType.CHARACTER,
                canonical_form=entity_id,
            )
            for entity_id in ("A", "B")
        ],
        address_rules=list(rules),
    )


def test_tu_vous_applies_the_directed_address_matrix() -> None:
    """FP w002 : A->B « tu » ne doit pas subir la regle symetrique B->A « vous »."""
    window = _window(_seg("s1", "A B", SegmentType.DIALOGUE))
    check = det.check_tu_vous(
        window,
        {"s1": "Tu pars."},
        _bible_tu_vous(
            AddressRule(entity_a="A", entity_b="B", form="tu"),
            AddressRule(entity_a="B", entity_b="A", form="vous"),
        ),
        AliasIndex([("A", "A"), ("B", "B")]),
        "fr",
        scene=SceneAnalysis(
            speakers=[Speaker(segment_id="s1", entity="A", addressed_to="B")]
        ),
    )
    assert check.passed, check.details


def test_tu_vous_directed_matrix_still_reports_the_reverse_violation() -> None:
    """Contre-exemple : B->A « vous » rendu « tu » reste une violation."""
    window = _window(_seg("s1", "A B", SegmentType.DIALOGUE))
    check = det.check_tu_vous(
        window,
        {"s1": "Tu pars."},
        _bible_tu_vous(
            AddressRule(entity_a="A", entity_b="B", form="tu"),
            AddressRule(entity_a="B", entity_b="A", form="vous"),
        ),
        AliasIndex([("A", "A"), ("B", "B")]),
        "fr",
        scene=SceneAnalysis(
            speakers=[Speaker(segment_id="s1", entity="B", addressed_to="A")]
        ),
    )
    assert not check.passed
    assert check.segment_ids == ["s1"]


def test_tu_vous_single_rule_not_applied_to_unrelated_segments() -> None:
    """FP w002 : sans scene, une regle unique ne couvre pas la narration."""
    window = _window(
        _seg("s1", "A B", SegmentType.DIALOGUE),
        _seg("s2", "城门开了。"),
    )
    check = det.check_tu_vous(
        window,
        {"s1": "Tu pars.", "s2": "Vous etes ici."},
        _bible_tu_vous(AddressRule(entity_a="A", entity_b="B", form="vous")),
        AliasIndex([("A", "A"), ("B", "B")]),
        "fr",
    )
    assert not check.passed
    assert check.segment_ids == ["s1"]
