"""Regressions of deterministic QA false positives measured on w002 then w003.

Each test reproduces a real case (substring alias, numeric idiom,
pronoun referring to an object, bare generic term, directed T-V matrix, space
grouping, 4S/11款 identifiers, plural of a term) and fixes the expected
behavior. The counter-examples keep the true positives. Hermetic: no
LLM, no database, no pipeline.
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
    """FP w002: `小黑` (nickname) does not match inside `小黑点` (`Point noir`)."""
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
    """Counter-example: a standalone mention followed by a verb stays checked."""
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
    """FP w002: `三七二十一` (idiom) is not the number 21."""
    window = _window(_seg("s1", "不管三七二十一，他冲了进去。"))
    check = det.check_numbers(
        window,
        {"s1": "Quoi qu'il arrive, il se precipita a l'interieur."},
    )
    assert check.passed, check.details


def test_numbers_valid_structured_numeral_still_required() -> None:
    """Counter-example: `三百二十一` stays an exact quantity (321)."""
    window = _window(_seg("s1", "他带了三百二十一人。"))
    assert not det.check_numbers(
        window, {"s1": "Il vint avec des gens."}
    ).passed


def test_numbers_explicit_zero_stays_valid() -> None:
    """A sequence with an explicit zero (`一千零五`) is not an idiom (1005)."""
    window = _window(_seg("s1", "他买了一千零五本书。"))
    assert not det.check_numbers(
        window, {"s1": "Il acheta des livres."}
    ).passed


def test_gender_pronoun_referring_to_object_is_not_attributed() -> None:
    """FP w002: `Elle` refers to `l'epee`, not Li Yao (masculine)."""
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
    """Counter-example: a marker without a competing name stays attributed to the entity."""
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
    """FP w002: generic `联邦` rendered `la Federation` (decision = full name)."""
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
    """FP w002: A->B "tu" must not suffer the symmetric rule B->A "vous"."""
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
    """Counter-example: B->A "vous" rendered "tu" stays a violation."""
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
    """FP w002: without a scene, a single rule does not cover the narration."""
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


# --- w003: formatted numbers and identifiers ---------------------------------


def test_numbers_space_grouped_source_is_one_value() -> None:
    """FP w003: `8 000` (space grouping) is a single value, on the source side."""
    window = _window(_seg("s1", "他有8 000名士兵。"))
    check = det.check_numbers(window, {"s1": "Il avait 8 000 soldats."})
    assert check.passed, check.details
    # Unicode figure space (outside the profile's declared separators): same reading.
    window_figure = _window(_seg("s2", "他有8\u2007000名士兵。"))
    check_figure = det.check_numbers(window_figure, {"s2": "Il avait 8 000 soldats."})
    assert check_figure.passed, check_figure.details


def test_numbers_space_grouped_real_error_still_flagged() -> None:
    """Counter-example: `8 000` source and `800` target stay a real error."""
    window = _window(_seg("s1", "他有8 000名士兵。"))
    check = det.check_numbers(window, {"s1": "Il avait 800 soldats."})
    assert not check.passed
    assert check.segment_ids == ["s1"]


def test_numbers_grouping_accepts_every_space_type() -> None:
    """w005: the grouping between digits accepts all whitespace.

    Non-breaking space U+00A0 (`fr` export typography), narrow no-break U+202F,
    thin U+2009, figure U+2007, tab and invisible space U+200B: the
    value stays a single one, never "8000 absent". The test also covers the export
    formatting (NBSP) without false positive.
    """
    separators = ("\u00a0", "\u202f", "\u2009", "\u2007", "\t", "\u200b")
    for index, separator in enumerate(separators):
        seg_id = f"s{index}"
        window = _window(_seg(seg_id, "他有8 000名士兵。"))
        grouped = f"Il avait 8{separator}000 soldats."
        check = det.check_numbers(window, {seg_id: grouped})
        assert check.passed, (repr(separator), check.details)


def test_numbers_grouping_multiple_groups() -> None:
    """Several groups of three digits stay a single value."""
    window = _window(_seg("s1", "共有8 000 000人。"))
    check = det.check_numbers(window, {"s1": "8\u00a0000\u202f000 personnes."})
    assert check.passed, check.details


def test_numbers_grouping_does_not_merge_enumeration() -> None:
    """`8 9 10` (same non-breaking space) stays an enumeration, never 8910."""
    window = _window(_seg("s1", "他数着8\u00a09\u00a010。"))
    check = det.check_numbers(window, {"s1": "Il compta 8, 9 et 10."})
    assert check.passed, check.details


def test_numbers_grouped_omission_still_flagged() -> None:
    """A real omission (`8 000` -> `800`) stays blocking, even in NBSP."""
    window = _window(_seg("s1", "他有8\u00a0000名士兵。"))
    check = det.check_numbers(window, {"s1": "Il avait 800 soldats."})
    assert not check.passed
    assert check.segment_ids == ["s1"]


def test_numbers_grouping_does_not_cross_line_breaks() -> None:
    """A line break is not a grouping: `8\\n000` is not 8000."""
    window = _window(_seg("s1", "Il y avait 8 000 soldats."))
    check = det.check_numbers(window, {"s1": "Il y avait 8\n000 soldats."})
    assert not check.passed
    assert check.segment_ids == ["s1"]


def test_numbers_approximate_idiom_not_exact_value() -> None:
    """FP w005: `万儿八千` (approximate) does not require the exact value 8000.

    The translation `huit ou dix mille` (ellipsis of `mille`) is legitimate; an
    exact number outside the idiom stays checked (counter-example).
    """
    window = _window(_seg("s1", "怎么着也卖个万儿八千的。"))
    check = det.check_numbers(window, {"s1": "J'en tire huit ou dix mille."})
    assert check.passed, check.details
    check_digits = det.check_numbers(window, {"s1": "8 000 ou 10 000."})
    assert check_digits.passed, check_digits.details
    # Counter-example: without the approximate marker, 8000 stays required.
    exact = _window(_seg("s2", "他有八千名士兵。"))
    check_exact = det.check_numbers(exact, {"s2": "Il avait huit soldats."})
    assert not check_exact.passed
    assert check_exact.segment_ids == ["s2"]


def test_numbers_model_year_suffix_is_not_a_quantity() -> None:
    """FP w003: `11款` (model year/model) is not the quantity 11."""
    window = _window(_seg("s1", "这是11款新车。"))
    check = det.check_numbers(window, {"s1": "C'etait un nouveau modele."})
    assert check.passed, check.details
    # Same rule for the ideographic numeral (`十一款`).
    window_ideo = _window(_seg("s2", "这是十一款新车。"))
    check_ideo = det.check_numbers(window_ideo, {"s2": "C'etait un nouveau modele."})
    assert check_ideo.passed, check_ideo.details


def test_numbers_classifier_count_still_required() -> None:
    """Counter-example: `11辆` (eleven vehicles) stays a required quantity."""
    window = _window(_seg("s1", "他买了11辆车。"))
    check = det.check_numbers(window, {"s1": "Il acheta une voiture."})
    assert not check.passed
    assert check.segment_ids == ["s1"]


def test_numbers_alphanumeric_identifier_is_not_a_quantity() -> None:
    """FP w003: `4S` (term) is not the quantity 4."""
    window = _window(_seg("s1", "他去4S店买车。"))
    check = det.check_numbers(
        window, {"s1": "Il alla a la concession acheter une voiture."}
    )
    assert check.passed, check.details


def test_numbers_plain_count_still_required() -> None:
    """Counter-example: `4辆` stays the quantity 4, even without a Latin identifier."""
    window = _window(_seg("s1", "他买了4辆车。"))
    check = det.check_numbers(window, {"s1": "Il acheta trois voitures."})
    assert not check.passed
    assert check.segment_ids == ["s1"]


def test_numbers_quantity_error_300k_vs_30k_still_flagged() -> None:
    """The real quantity error `三十万` -> `trente mille` stays flagged."""
    window = _window(_seg("s1", "他有三十万大军。"))
    check = det.check_numbers(window, {"s1": "Il avait trente mille soldats."})
    assert not check.passed
    assert check.segment_ids == ["s1"]
    # The correct value (three hundred thousand = 300 000) satisfies.
    assert det.check_numbers(
        window, {"s1": "Il avait trois cent mille soldats."}
    ).passed


# --- w003: names -------------------------------------------------------------


def test_names_plural_of_single_token_term_is_accepted() -> None:
    """FP w003: `charognards` is the plural of the decided term `Charognard`."""
    bible = Bible(
        work_id="w1",
        version=1,
        entities=[
            Entity(
                id="w1.e1",
                work_id="w1",
                type=EntityType.CHARACTER,
                canonical_form="秃鹫",
            )
        ],
        decisions=[
            TermDecision(id="1", entity_id="w1.e1", target_form="Charognard", version=1)
        ],
    )
    index = AliasIndex([("秃鹫", "w1.e1")])
    window = _window(_seg("s1", "秃鹫来了。"))
    check = det.check_names(
        window,
        {"s1": "Les charognards arriverent."},
        bible,
        index,
        "fr",
        source_language="zh-s",
    )
    assert check.passed, check.details


def test_names_plural_tolerance_keeps_missing_flagged() -> None:
    """Counter-example: the absent term (no form or plural) stays flagged."""
    bible = Bible(
        work_id="w1",
        version=1,
        entities=[
            Entity(
                id="w1.e1",
                work_id="w1",
                type=EntityType.CHARACTER,
                canonical_form="秃鹫",
            )
        ],
        decisions=[
            TermDecision(id="1", entity_id="w1.e1", target_form="Charognard", version=1)
        ],
    )
    index = AliasIndex([("秃鹫", "w1.e1")])
    window = _window(_seg("s1", "秃鹫来了。"))
    check = det.check_names(
        window,
        {"s1": "Les vautours arriverent."},
        bible,
        index,
        "fr",
        source_language="zh-s",
    )
    assert not check.passed
    assert check.segment_ids == ["s1"]


def test_names_plural_does_not_borrow_another_entity_form() -> None:
    """Inverse FP: a plural present in another entity's name does not count."""
    bible = Bible(
        work_id="w1",
        version=1,
        entities=[
            Entity(
                id="w1.place",
                work_id="w1",
                type=EntityType.PLACE,
                canonical_form="垃圾处理场",
            ),
            Entity(
                id="w1.char",
                work_id="w1",
                type=EntityType.CHARACTER,
                canonical_form="垃圾",
            ),
        ],
        decisions=[
            TermDecision(
                id="1",
                entity_id="w1.place",
                target_form="Site de traitement des dechets",
                version=1,
            ),
            TermDecision(id="2", entity_id="w1.char", target_form="Dechet", version=1),
        ],
    )
    index = AliasIndex([("垃圾处理场", "w1.place"), ("垃圾", "w1.char")])
    window = _window(_seg("s1", "垃圾处理场旁，垃圾堆积。"))
    check = det.check_names(
        window,
        {"s1": "Pres du Site de traitement des dechets, tout s'amoncelait."},
        bible,
        index,
        "fr",
        source_language="zh-s",
    )
    assert not check.passed
    assert check.segment_ids == ["s1"]


def test_names_missing_le_vieux_still_flagged() -> None:
    """Inverse FP w003: `le Vieux` actually absent stays flagged (compound form)."""
    bible = Bible(
        work_id="w1",
        version=1,
        entities=[
            Entity(
                id="w1.e1",
                work_id="w1",
                type=EntityType.TITLE,
                canonical_form="老教官",
            )
        ],
        decisions=[
            TermDecision(id="1", entity_id="w1.e1", target_form="le Vieux", version=1)
        ],
    )
    index = AliasIndex([("老教官", "w1.e1")])
    window = _window(_seg("s1", "老教官来了。"))
    check = det.check_names(
        window,
        {"s1": "L'homme arriva."},
        bible,
        index,
        "fr",
        source_language="zh-s",
    )
    assert not check.passed
    assert check.segment_ids == ["s1"]
    # The present form stays satisfied.
    assert det.check_names(
        window,
        {"s1": "Le Vieux arriva."},
        bible,
        index,
        "fr",
        source_language="zh-s",
    ).passed


def test_names_multi_token_plural_stays_strict() -> None:
    """The plural tolerance is bounded: a compound proper name stays strict."""
    bible = Bible(
        work_id="w1",
        version=1,
        entities=[
            Entity(
                id="w1.e1",
                work_id="w1",
                type=EntityType.CHARACTER,
                canonical_form="林黛玉",
            )
        ],
        decisions=[
            TermDecision(id="1", entity_id="w1.e1", target_form="Lin Daiyu", version=1)
        ],
    )
    index = AliasIndex([("林黛玉", "w1.e1")])
    window = _window(_seg("s1", "林黛玉说话。"))
    check = det.check_names(window, {"s1": "Lin Daiyus parla."}, bible, index)
    assert not check.passed


# --- w003: gender ------------------------------------------------------------


def test_gender_compound_alias_does_not_attribute() -> None:
    """FP w003: `小黑` inside `小黑点` does not attribute Xiao Hei's agreement."""
    bible = Bible(
        work_id="w1",
        version=1,
        entities=[
            Entity(
                id="w1.e1",
                work_id="w1",
                type=EntityType.CHARACTER,
                canonical_form="小黑",
                gender="masculine",
            )
        ],
        decisions=[
            TermDecision(id="1", entity_id="w1.e1", target_form="Xiao Hei", version=1)
        ],
    )
    index = AliasIndex([("小黑", "w1.e1")])
    window = _window(_seg("s1", "小黑点落在地上。"))
    check = det.check_gender_agreement(
        window,
        {"s1": "Elle tomba au sol."},
        bible,
        index,
        "fr",
        source_language="zh-s",
    )
    assert check.passed, check.details


def test_gender_standalone_alias_still_attributes() -> None:
    """Counter-example: a standalone mention keeps the gender contradiction."""
    bible = Bible(
        work_id="w1",
        version=1,
        entities=[
            Entity(
                id="w1.e1",
                work_id="w1",
                type=EntityType.CHARACTER,
                canonical_form="小黑",
                gender="masculine",
            )
        ],
        decisions=[
            TermDecision(id="1", entity_id="w1.e1", target_form="Xiao Hei", version=1)
        ],
    )
    index = AliasIndex([("小黑", "w1.e1")])
    window = _window(_seg("s1", "小黑走了进来。"))
    check = det.check_gender_agreement(
        window,
        {"s1": "Elle entra."},
        bible,
        index,
        "fr",
        source_language="zh-s",
    )
    assert not check.passed
    assert check.segment_ids == ["s1"]


def test_numbers_space_grouping_not_enumeration() -> None:
    """`8 9 10` stays an enumeration, not a grouped number."""
    window = _window(_seg("s1", "他有8 9 10名士兵。"))
    check = det.check_numbers(window, {"s1": "Il avait 8, 9 et 10 soldats."})
    assert check.passed, check.details


def test_numbers_space_grouping_at_text_edges() -> None:
    """Space grouping works at the start and end of a segment."""
    window = _window(
        _seg("s1", "8 000 soldats avancaient."),
        _seg("s2", "Il en restait 8 000."),
    )
    check = det.check_numbers(
        window,
        {"s1": "8 000 soldats avancaient.", "s2": "Il en restait 8 000."},
    )
    assert check.passed, check.details


def test_numbers_lowercase_unit_still_required() -> None:
    """`100km` (lowercase) stays a required quantity 100."""
    window = _window(_seg("s1", "他跑了100km。"))
    check = det.check_numbers(window, {"s1": "Il courut dix kilometres."})
    assert not check.passed
    assert check.segment_ids == ["s1"]


def test_numbers_uppercase_alphanumeric_identifiers_skipped() -> None:
    """`A4`, `3D`, `5G` are identifiers, not quantities."""
    window = _window(_seg("s1", "他用A4纸、3D打印机和5G网络。"))
    check = det.check_numbers(
        window, {"s1": "Il utilisa du papier, une imprimante et un reseau."}
    )
    assert check.passed, check.details


def test_names_plural_free_occurrence_after_covered_one() -> None:
    """A free plural occurrence suffices even if the first is covered."""
    bible = Bible(
        work_id="w1",
        version=1,
        entities=[
            Entity(
                id="w1.place",
                work_id="w1",
                type=EntityType.PLACE,
                canonical_form="垃圾处理场",
            ),
            Entity(
                id="w1.char",
                work_id="w1",
                type=EntityType.CHARACTER,
                canonical_form="垃圾",
            ),
        ],
        decisions=[
            TermDecision(
                id="1",
                entity_id="w1.place",
                target_form="Site de traitement des dechets",
                version=1,
            ),
            TermDecision(id="2", entity_id="w1.char", target_form="Dechet", version=1),
        ],
    )
    index = AliasIndex([("垃圾处理场", "w1.place"), ("垃圾", "w1.char")])
    window = _window(_seg("s1", "垃圾处理场旁，垃圾堆积。垃圾很多。"))
    check = det.check_names(
        window,
        {
            "s1": (
                "Pres du Site de traitement des dechets, tout s'amoncelait. "
                "Les dechets etaient partout."
            )
        },
        bible,
        index,
        "fr",
        source_language="zh-s",
    )
    assert check.passed, check.details
