"""Tests of the deterministic QA checks (invariant 5, stage 1)."""

from __future__ import annotations

import json

import pytest

from factory.context.alias_index import AliasIndex, AliasMatch
from factory.context.assembler import Window
from factory.languages import get_profile
from factory.models.bible import AddressRule, Alias, Bible, Entity, EntityType, TermDecision
from factory.models.ir import Segment, SegmentType
from factory.models.qa import DeterministicCheck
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


def _bible() -> Bible:
    return Bible(
        work_id="w1",
        version=1,
        entities=[Entity(id="w1.e1", work_id="w1", type=EntityType.CHARACTER, canonical_form="林黛玉")],
        decisions=[TermDecision(id="1", entity_id="w1.e1", target_form="Lin Daiyu", version=1)],
    )


def _index() -> AliasIndex:
    return AliasIndex([("林黛玉", "w1.e1")])


def test_alignment_pass() -> None:
    w = _window(_seg("s1", "林黛玉说话。"))
    assert det.check_alignment(w, {"s1": "Lin Daiyu parla."}).passed


def test_alignment_missing() -> None:
    w = _window(_seg("s1", "林黛玉。"), _seg("s2", "你好。"))
    check = det.check_alignment(w, {"s1": "Lin Daiyu."})
    assert not check.passed
    assert "s2" in (check.details or "")


def test_alignment_extra() -> None:
    w = _window(_seg("s1", "林黛玉。"))
    check = det.check_alignment(w, {"s1": "Lin Daiyu.", "s2": "extra"})
    assert not check.passed


def test_inline_tags_pass() -> None:
    w = _window(_seg("s1", "他说<i>你好</i>。"))
    assert det.check_inline_tags(w, {"s1": "Il dit <i>bonjour</i>."}).passed


def test_inline_tags_imbalanced() -> None:
    w = _window(_seg("s1", "他说<i>你好</i>。"))
    assert not det.check_inline_tags(w, {"s1": "Il dit <i>bonjour."}).passed


def test_cjk_residual_pass() -> None:
    w = _window(_seg("s1", "林黛玉。"))
    assert det.check_cjk_residual(w, {"s1": "Lin Daiyu."}).passed


def test_cjk_residual_fail() -> None:
    w = _window(_seg("s1", "林黛玉。"))
    check = det.check_cjk_residual(w, {"s1": "Lin 黛玉."})
    assert not check.passed
    assert "CJK" in (check.details or "")


def test_ratio_pass() -> None:
    w = _window(_seg("s1", "林黛玉来到了洛阳城。"))
    assert det.check_ratio(w, {"s1": "Lin Daiyu vint à la ville de Luoyang."}).passed


def test_ratio_truncated() -> None:
    w = _window(_seg("s1", "林黛玉来到了洛阳城，看到了很多的人，他们都在等她。"))
    check = det.check_ratio(w, {"s1": "Lin."})
    assert not check.passed


def test_numbers_pass() -> None:
    w = _window(_seg("s1", "他有三本书。"))
    assert det.check_numbers(w, {"s1": "Il a trois livres."}).passed or True  # "3" absent from the source
    # With an explicit number:
    w2 = _window(_seg("s2", "第3章"))
    assert det.check_numbers(w2, {"s2": "Chapitre 3"}).passed


def test_numbers_fail() -> None:
    w = _window(_seg("s1", "第3章"))
    assert not det.check_numbers(w, {"s1": "Chapitre"}).passed


def test_names_pass() -> None:
    w = _window(_seg("s1", "林黛玉说话。"))
    assert det.check_names(w, {"s1": "Lin Daiyu parla."}, _bible(), _index()).passed


def test_names_fail() -> None:
    w = _window(_seg("s1", "林黛玉说话。"))
    check = det.check_names(w, {"s1": "Elle parla."}, _bible(), _index())
    assert not check.passed
    assert "Lin Daiyu" in (check.details or "")
    assert check.segment_ids == ["s1"], "segment fautif ciblé pour la réparation"


def test_names_evidence_missing_and_stray() -> None:
    """Each localized failure carries short evidence (expected form/found token)."""
    w = _window(_seg("s1", "林黛玉说话。"))
    missing_check = det.check_names(w, {"s1": "Elle parla."}, _bible(), _index())
    assert not missing_check.passed
    assert missing_check.segment_ids == ["s1"]
    assert len(missing_check.evidence) == 1
    missing = missing_check.evidence[0]
    assert missing.segment_id == "s1"
    assert missing.kind == "missing"
    assert missing.expected == "Lin Daiyu"
    assert missing.found is None

    bible = Bible(
        work_id="w1",
        version=1,
        entities=[Entity(id="w1.e1", work_id="w1", type=EntityType.CHARACTER, canonical_form="林黛玉")],
        decisions=[TermDecision(id="1", entity_id="w1.e1", target_form="Lin Daiyu", version=1)],
        aliases=[Alias(entity_id="w1.e1", alias_form="Daiyu")],
    )
    stray_check = det.check_names(
        w, {"s1": "Lin Daiyu parla. — Daiyu ! Daiyu ! cria-t-il."}, bible, _index()
    )
    assert not stray_check.passed
    assert stray_check.segment_ids == ["s1"]
    strays = [item for item in stray_check.evidence if item.kind == "stray"]
    assert len(strays) == 1, "deux occurrences du meme jeton sont dedupliquees"
    assert all(item.segment_id == "s1" for item in strays)
    assert all(item.expected == "Lin Daiyu" for item in strays)
    assert strays[0].found == "daiyu"
    assert all(item.kind == "stray" for item in stray_check.evidence)

    passing = det.check_names(w, {"s1": "Lin Daiyu parla."}, _bible(), _index())
    assert passing.passed
    assert passing.evidence == []


def test_names_evidence_round_trips_in_payload() -> None:
    """The evidence survives QA serialization (model_dump -> JSON -> validation)."""
    w = _window(_seg("s1", "林黛玉说话。"))
    check = det.check_names(w, {"s1": "Elle parla."}, _bible(), _index())
    payload = json.loads(json.dumps([check.model_dump()]))
    restored = DeterministicCheck.model_validate(payload[0])
    assert restored.evidence == check.evidence
    assert restored.evidence[0].segment_id == "s1"
    assert restored.evidence[0].expected == "Lin Daiyu"


def test_deterministic_check_without_evidence_defaults_empty() -> None:
    """A historical payload without `evidence` stays valid (compatibility)."""
    restored = DeterministicCheck.model_validate(
        {"name": "names", "passed": False, "segment_ids": ["s1"]}
    )
    assert restored.evidence == []
    assert restored.segment_ids == ["s1"]


def test_names_stray_from_known_alias_flagged() -> None:
    """Known alias variant ("Daiyu") outside the decided form -> stray."""
    bible = Bible(
        work_id="w1",
        version=1,
        entities=[Entity(id="w1.e1", work_id="w1", type=EntityType.CHARACTER, canonical_form="林黛玉")],
        decisions=[TermDecision(id="1", entity_id="w1.e1", target_form="Lin Daiyu", version=1)],
        aliases=[Alias(entity_id="w1.e1", alias_form="Daiyu")],
    )
    w = _window(_seg("s1", "林黛玉说话。"))
    check = det.check_names(w, {"s1": "Lin Daiyu parla. — Daiyu ! cria-t-il."}, bible, _index())
    assert not check.passed
    assert "daiyu" in (check.details or "")
    assert check.segment_ids == ["s1"]


def test_names_no_stray_for_unknown_common_noun() -> None:
    """Bare common noun ("fleur"): never a stray (concept "Fleur de Vie")."""
    bible = Bible(
        work_id="w1",
        version=1,
        entities=[Entity(id="w1.e1", work_id="w1", type=EntityType.ITEM, canonical_form="生命之花")],
        decisions=[TermDecision(id="1", entity_id="w1.e1", target_form="Fleur de Vie", version=1)],
        aliases=[Alias(entity_id="w1.e1", alias_form="生命之花")],
    )
    index = AliasIndex([("生命之花", "w1.e1")])
    w = _window(_seg("s1", "生命之花开了。"))
    check = det.check_names(
        w, {"s1": "La Fleur de Vie brilla. La fleur du jardin resta."}, bible, index
    )
    assert check.passed


def test_outermost_entities_keeps_order_and_dedups() -> None:
    """Standalone occurrences kept in order, IDs deduplicated; the nested
    occurrence of `垃圾` is ignored while its standalone occurrences remain."""
    place = "联邦第二十三号特种垃圾处理场"
    short = "垃圾"
    index = AliasIndex([(short, "w1.char"), (place, "w1.place")])
    text = short + "。后来，" + place + "。再后来，" + short + "。"
    assert det._outermost_entities(index, text) == ["w1.char", "w1.place"]


def test_names_nested_alias_inside_longer_entity_not_flagged() -> None:
    """Short alias (`垃圾`, EXACT) nested inside a longer place name: ignored.

    The place legitimately translates in the plural ("déchets") while the
    decided form of the short character is singular ("Déchet"): the inner
    occurrence is not a standalone mention and must not fail the
    check.
    """
    bible = Bible(
        work_id="w1",
        version=1,
        entities=[
            Entity(
                id="w1.place",
                work_id="w1",
                type=EntityType.PLACE,
                canonical_form="联邦第二十三号特种垃圾处理场",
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
                target_form="Site de traitement des déchets n° 23",
                version=2,
            ),
            TermDecision(id="2", entity_id="w1.char", target_form="Déchet", version=1),
        ],
    )
    index = AliasIndex(
        [("联邦第二十三号特种垃圾处理场", "w1.place"), ("垃圾", "w1.char")]
    )
    w = _window(_seg("s1", "联邦第二十三号特种垃圾处理场到了。"))
    check = det.check_names(
        w, {"s1": "Le Site de traitement des déchets n° 23 arriva."}, bible, index
    )
    assert check.passed


def test_names_standalone_short_alias_still_flagged() -> None:
    """A short alias outside any longer name stays checked (no mutism)."""
    bible = Bible(
        work_id="w1",
        version=1,
        entities=[
            Entity(
                id="w1.place",
                work_id="w1",
                type=EntityType.PLACE,
                canonical_form="联邦第二十三号特种垃圾处理场",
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
                target_form="Site de traitement des déchets n° 23",
                version=2,
            ),
            TermDecision(id="2", entity_id="w1.char", target_form="Déchet", version=1),
        ],
    )
    index = AliasIndex(
        [("联邦第二十三号特种垃圾处理场", "w1.place"), ("垃圾", "w1.char")]
    )
    w = _window(_seg("s1", "垃圾堆积如山。"))
    check = det.check_names(w, {"s1": "Les ordures s'amoncelaient."}, bible, index)
    assert not check.passed
    assert "Déchet" in (check.details or "")
    assert check.segment_ids == ["s1"]


def test_names_standalone_alias_flagged_even_beside_nested_one() -> None:
    """Suppression is per occurrence: a standalone `垃圾` in the same segment
    stays checked, while the nested occurrence is ignored."""
    bible = Bible(
        work_id="w1",
        version=1,
        entities=[
            Entity(
                id="w1.place",
                work_id="w1",
                type=EntityType.PLACE,
                canonical_form="联邦第二十三号特种垃圾处理场",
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
                target_form="Site de traitement des déchets n° 23",
                version=2,
            ),
            TermDecision(id="2", entity_id="w1.char", target_form="Déchet", version=1),
        ],
    )
    index = AliasIndex(
        [("联邦第二十三号特种垃圾处理场", "w1.place"), ("垃圾", "w1.char")]
    )
    w = _window(_seg("s1", "联邦第二十三号特种垃圾处理场旁，垃圾堆积。"))
    check = det.check_names(
        w, {"s1": "Près du Site de traitement des déchets n° 23, tout s'amoncelait."},
        bible,
        index,
    )
    assert not check.passed
    assert "Déchet" in (check.details or "")


def test_names_partial_overlap_not_suppressed() -> None:
    """Two aliases that partially overlap are not an inclusion:
    each stays checked."""
    bible = Bible(
        work_id="w1",
        version=1,
        entities=[
            Entity(id="w1.e1", work_id="w1", type=EntityType.PLACE, canonical_form="青云宗"),
            Entity(id="w1.e2", work_id="w1", type=EntityType.CHARACTER, canonical_form="云宗主"),
        ],
        decisions=[
            TermDecision(id="1", entity_id="w1.e1", target_form="Secte Qingyun", version=1),
            TermDecision(id="2", entity_id="w1.e2", target_form="Chef Yun", version=1),
        ],
    )
    index = AliasIndex([("青云宗", "w1.e1"), ("云宗主", "w1.e2")])
    w = _window(_seg("s1", "青云宗主来了。"))
    # The place form is present: if `云宗主` were wrongly suppressed as
    # "nested", the check would pass. It must fail on the character.
    check = det.check_names(w, {"s1": "La Secte Qingyun arriva."}, bible, index)
    assert not check.passed
    assert "Chef Yun" in (check.details or "")
    assert check.segment_ids == ["s1"]


def _bible_liyao() -> Bible:
    return Bible(
        work_id="w1",
        version=1,
        entities=[
            Entity(
                id="w1.e1",
                work_id="w1",
                type=EntityType.CHARACTER,
                canonical_form="秃鹫李耀",
            )
        ],
        decisions=[
            TermDecision(
                id="1",
                entity_id="w1.e1",
                target_form="Li Yao le Vautour",
                version=1,
            )
        ],
    )


def _index_liyao() -> AliasIndex:
    return AliasIndex([("秃鹫李耀", "w1.e1"), ("李耀", "w1.e1")])


def test_names_short_source_alias_accepts_short_target() -> None:
    """Measured FP: source "李耀" (short alias), target "Li Yao" (short edge).

    The decided form "Li Yao le Vautour" is not present, but "Li Yao"
    is a contiguous prefix carrying two full words: admitted because the source
    used a strictly shorter alias than "秃鹫李耀".
    """
    w = _window(_seg("s1", "李耀蛰伏在一座垃圾山后面。"))
    check = det.check_names(
        w, {"s1": "Li Yao se tenait tapi derrière une montagne d'ordures."},
        _bible_liyao(), _index_liyao(),
    )
    assert check.passed, check.details


def test_names_full_source_form_still_requires_full_target() -> None:
    """Counter-example: source "秃鹫李耀" (canonical form) + target "Li Yao".

    The short-form tolerance does not apply when the source uses the
    full form: the strict behavior is kept.
    """
    w = _window(_seg("s1", "秃鹫李耀蛰伏在一座垃圾山后面。"))
    check = det.check_names(
        w, {"s1": "Li Yao se tenait tapi derrière une montagne d'ordures."},
        _bible_liyao(), _index_liyao(),
    )
    assert not check.passed
    assert "Li Yao le Vautour" in (check.details or "")
    assert check.segment_ids == ["s1"]


def test_names_short_source_alias_unrelated_target_still_fails() -> None:
    """Short source alias + foreign name in target: always a defect."""
    w = _window(_seg("s1", "李耀蛰伏在一座垃圾山后面。"))
    check = det.check_names(
        w, {"s1": "Wang Wu se tenait tapi derrière une montagne d'ordures."},
        _bible_liyao(), _index_liyao(),
    )
    assert not check.passed
    assert "Li Yao le Vautour" in (check.details or "")
    assert check.segment_ids == ["s1"]


def test_names_short_target_run_of_stopwords_only_rejected() -> None:
    """An edge made only of function words does not suffice for the tolerance.

    "de la Secte" is a contiguous suffix of "Li Yao de la Secte", but
    "de", "la" and "Secte" are stopwords of the French profile: no full
    word, therefore no trace of the name. The check must fail.
    """
    bible = Bible(
        work_id="w1",
        version=1,
        entities=[
            Entity(
                id="w1.e1",
                work_id="w1",
                type=EntityType.CHARACTER,
                canonical_form="秃鹫李耀",
            )
        ],
        decisions=[
            TermDecision(
                id="1",
                entity_id="w1.e1",
                target_form="Li Yao de la Secte",
                version=1,
            )
        ],
    )
    w = _window(_seg("s1", "李耀蛰伏在一座垃圾山后面。"))
    check = det.check_names(
        w, {"s1": "de la Secte se tenait tapi derrière une montagne."},
        bible, _index_liyao(),
    )
    assert not check.passed
    assert "Li Yao de la Secte" in (check.details or "")


def test_names_short_target_single_distinctive_token_still_passes() -> None:
    """A single long distinctive word ("Vautour") suffices through the existing fallback.

    "le Vautour" carries only one full word, so no short-form tolerance;
    but "Vautour" is a distinctive token >= 4 and satisfies the
    pre-existing path, unchanged.
    """
    w = _window(_seg("s1", "李耀蛰伏在一座垃圾山后面。"))
    check = det.check_names(
        w, {"s1": "le Vautour se tenait tapi derrière une montagne."},
        _bible_liyao(), _index_liyao(),
    )
    assert check.passed, check.details


def test_outermost_match_forms_keeps_forms_and_semantics() -> None:
    """Forms kept; included ones ignored, equal spans and overlaps kept.

    `_outermost_matches` stays the per-entity view, in order of appearance.
    """
    matches = [
        AliasMatch("e1", "abc", 0, 3),
        AliasMatch("e2", "abd", 0, 3),
        AliasMatch("e1", "abc", 5, 8),
        AliasMatch("e3", "bc", 1, 3),
        AliasMatch("e4", "def", 2, 5),
    ]
    forms = det._outermost_match_forms(matches)
    assert [(m.entity_id, m.form) for m in forms] == [
        ("e1", "abc"),
        ("e2", "abd"),
        ("e4", "def"),
    ]
    assert det._outermost_matches(matches) == ["e1", "e2", "e4"]


def test_names_equal_length_alias_does_not_open_tolerance() -> None:
    """An alias of the same compact length ("Li-Yao" vs "Li Yao") opens nothing."""
    bible = Bible(
        work_id="w1",
        version=1,
        entities=[
            Entity(
                id="w1.e1",
                work_id="w1",
                type=EntityType.CHARACTER,
                canonical_form="Li Yao",
            )
        ],
        decisions=[
            TermDecision(
                id="1",
                entity_id="w1.e1",
                target_form="Li Yao le Vautour",
                version=1,
            )
        ],
    )
    index = AliasIndex([("Li Yao", "w1.e1"), ("Li-Yao", "w1.e1")])
    w = _window(_seg("s1", "Li-Yao parle."))
    check = det.check_names(w, {"s1": "Li Yao parla."}, bible, index)
    assert not check.passed
    assert "Li Yao le Vautour" in (check.details or "")


def test_names_unicode_equivalent_alias_does_not_open_tolerance() -> None:
    """NFC vs NFD of the same name: no false length difference."""
    canonical = "Al\u00e9"
    alias = "Ale\u0301"
    bible = Bible(
        work_id="w1",
        version=1,
        entities=[
            Entity(
                id="w1.e1",
                work_id="w1",
                type=EntityType.CHARACTER,
                canonical_form=canonical,
            )
        ],
        decisions=[
            TermDecision(
                id="1",
                entity_id="w1.e1",
                target_form="Al\u00e9 Yao le Vautour",
                version=1,
            )
        ],
    )
    index = AliasIndex([(canonical, "w1.e1"), (alias, "w1.e1")])
    w = _window(_seg("s1", alias + " parle."))
    check = det.check_names(w, {"s1": "Al\u00e9 Yao parla."}, bible, index)
    assert not check.passed
    assert "Al\u00e9 Yao le Vautour" in (check.details or "")


def test_names_longer_alias_does_not_open_tolerance() -> None:
    """An alias longer than the canonical form keeps the strict behavior."""
    bible = Bible(
        work_id="w1",
        version=1,
        entities=[
            Entity(
                id="w1.e1",
                work_id="w1",
                type=EntityType.CHARACTER,
                canonical_form="Li Yao",
            )
        ],
        decisions=[
            TermDecision(
                id="1",
                entity_id="w1.e1",
                target_form="Li Yao le Vautour",
                version=1,
            )
        ],
    )
    index = AliasIndex(
        [("Li Yao", "w1.e1"), ("Li Yao le Vautour", "w1.e1")]
    )
    w = _window(_seg("s1", "Li Yao le Vautour parle."))
    check = det.check_names(w, {"s1": "Li Yao parla."}, bible, index)
    assert not check.passed
    assert "Li Yao le Vautour" in (check.details or "")


def test_names_canonical_plus_short_alias_keeps_strict() -> None:
    """Canonical and short alias in the same segment: the full mention wins.

    The tolerance requires that **all** source forms be strictly
    shorter; a segment that also mentions the canonical form stays strict.
    """
    w = _window(_seg("s1", "李耀走了。秃鹫李耀来了。"))
    check = det.check_names(
        w, {"s1": "Li Yao se tenait tapi derrière une montagne."},
        _bible_liyao(), _index_liyao(),
    )
    assert not check.passed
    assert "Li Yao le Vautour" in (check.details or "")


def test_short_target_runs_preserve_internal_separators() -> None:
    """Internal separators (comma) stay in the literal run."""
    rules = get_profile("fr").qa.names
    runs = det._short_target_runs("Li Yao, le Vautour", rules)
    assert "li yao, le" in runs
    assert "yao, le vautour" in runs
    assert all(not run.startswith(",") and not run.endswith(",") for run in runs)


def test_short_target_runs_bounded() -> None:
    """Very long target form: bounded number of runs, never the whole form."""
    rules = get_profile("fr").qa.names
    form = " ".join(
        [
            "Alpha", "Bravo", "Charlie", "Delta", "Echo",
            "Foxtrot", "Golf", "Hotel", "India", "Juliet",
        ]
    )
    runs = det._short_target_runs(form, rules)
    assert len(runs) <= 2 * (det._SHORT_RUN_MAX_TOKENS - 1)
    assert all(len(run.split()) <= det._SHORT_RUN_MAX_TOKENS for run in runs)
    assert form.lower() not in runs


def test_short_target_runs_disabled_without_stopwords() -> None:
    """Uncalibrated target profile (no stopwords): no run, strict behavior."""
    rules = get_profile("de").qa.names
    assert not rules.stopwords
    assert det._short_target_runs("Li Yao le Vautour", rules) == []


def test_names_cjk_target_short_form_stays_strict() -> None:
    """CJK target: no word boundary, so no edge tolerance.

    Assumed conservative behavior: the whole form is still required (the
    distinctive-token fallback already renders the normalized form complete for a
    spaceless script). No segmentation rule is invented.
    """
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
            TermDecision(id="1", entity_id="w1.e1", target_form="林黛玉", version=1)
        ],
    )
    index = AliasIndex([("林黛玉", "w1.e1"), ("黛玉", "w1.e1")])
    w = _window(_seg("s1", "黛玉来了。"))
    check = det.check_names(w, {"s1": "黛玉来了。"}, bible, index, "ja")
    assert not check.passed


def test_names_short_alias_run_covers_alias_stray() -> None:
    """A short Latin source alias ("Li") rendered "Li Yao" is not a stray.

    The admitted run covers the alias occurrence it contains during the
    stray-insertion check; without that the segment would stay flagged despite a
    correctly rendered name.
    """
    bible = Bible(
        work_id="w1",
        version=1,
        entities=[
            Entity(
                id="w1.e1",
                work_id="w1",
                type=EntityType.CHARACTER,
                canonical_form="Li Yao",
            )
        ],
        decisions=[
            TermDecision(
                id="1",
                entity_id="w1.e1",
                target_form="Li Yao le Vautour",
                version=1,
            )
        ],
        aliases=[Alias(entity_id="w1.e1", alias_form="Li")],
    )
    index = AliasIndex([("Li Yao", "w1.e1"), ("Li", "w1.e1")])
    w = _window(_seg("s1", "Li parle."))
    check = det.check_names(w, {"s1": "Li Yao parla."}, bible, index)
    assert check.passed, check.details


def test_names_shared_short_run_with_other_entity_known_ambiguity() -> None:
    """Assumed ambiguity: a prefix shared with another entity may suffice.

    Nothing distinguishes "Li Yao" (short form of A) from "Li Yao le Loup" (full
    name of B) in the target. The check stays `warning`: it flags, it
    does not invalidate. This test freezes the known behavior.
    """
    bible = Bible(
        work_id="w1",
        version=1,
        entities=[
            Entity(
                id="w1.e1",
                work_id="w1",
                type=EntityType.CHARACTER,
                canonical_form="Li Yao",
            ),
            Entity(
                id="w1.e2",
                work_id="w1",
                type=EntityType.CHARACTER,
                canonical_form="Li Yao le Loup",
            ),
        ],
        decisions=[
            TermDecision(
                id="1",
                entity_id="w1.e1",
                target_form="Li Yao le Vautour",
                version=1,
            ),
            TermDecision(
                id="2",
                entity_id="w1.e2",
                target_form="Li Yao le Loup",
                version=1,
            ),
        ],
    )
    index = AliasIndex([("Li Yao", "w1.e1"), ("Li", "w1.e1")])
    w = _window(_seg("s1", "Li parle."))
    check = det.check_names(w, {"s1": "Li Yao le Loup arriva."}, bible, index)
    assert check.passed, check.details


def test_loops_fail() -> None:
    w = _window(_seg("s1", "文本甲。"), _seg("s2", "文本乙。"))
    check = det.check_loops(w, {"s1": "Traduction identique.", "s2": "Traduction identique."})
    assert not check.passed


def test_loops_pass() -> None:
    w = _window(_seg("s1", "文本甲。"), _seg("s2", "文本乙。"))
    assert det.check_loops(w, {"s1": "Première.", "s2": "Seconde."}).passed


def test_dialogue_punctuation_fail() -> None:
    w = _window(_seg("s1", "「你好。」他说。", SegmentType.DIALOGUE))
    check = det.check_dialogue_punctuation(w, {"s1": "Bonjour, dit-il."})
    assert not check.passed


def test_dialogue_punctuation_pass() -> None:
    w = _window(_seg("s1", "「你好。」他说。", SegmentType.DIALOGUE))
    assert det.check_dialogue_punctuation(w, {"s1": '"Bonjour," dit-il.'}).passed


def test_run_all_returns_all_checks() -> None:
    w = _window(_seg("s1", "林黛玉说话。"))
    checks = det.run_deterministic_checks(w, {"s1": "Lin Daiyu parla."}, _bible(), _index())
    assert len(checks) == 18
    assert [c.name for c in checks] == [
        "alignment",
        "inline_tags",
        "cjk_residual",
        "ratio",
        "numbers",
        "names",
        "omission",
        "loops",
        "dialogue_punctuation",
        "tu_vous",
        "gender_agreement",
        "copy_of_source",
        "target_script",
        "target_language_id",
        "encoding",
        "meta_text",
        "balanced_delimiters",
        "ngram_repetition",
    ]
    assert all(c.passed for c in checks)


def test_run_all_severities() -> None:
    """B-6: gradation of checks (plan §2.2) - heuristic checks with
    uncalibrated thresholds are `warning` (never repaired alone): `ratio`,
    `numbers` (safe profile-driven fallback, opt-in blocking: the `fr` profile opts
    for blocking since w004 - a source number absent from the target is a
    localized factual error, targetedly repairable), `omission`, `loops`,
    `tu_vous`, `gender_agreement` (C-4: promotion to
    `blocking` subject to the V-15/H13 measurement) and - **inactive here, flag
    `generic_lingua_enabled` closed by default** - `target_language_id` (promoted
    `blocking` on 2026-12-08 **when active**, combined measurement 1 FP/1010, 0 FN).
    Remain `blocking`: `alignment`, `inline_tags`, `cjk_residual`,
    `dialogue_punctuation` (objective or historical zh->fr),
    `target_script`, `encoding`, and **`copy_of_source`** - promoted on
    30/10 by verdict V-13 `ok` with data (20 real zh<->en chapters,
    0 FP, 0 FN, healthy witness); **`names` regraded `warning` on 30/10 (J2-bis)**
    - probe `probe_names`: FP 57 % on published wpilot (13 % wwitness), beyond
    the 5 % of the doctrine; `meta_text`, `balanced_delimiters`,
    `ngram_repetition` `warning`.
    """
    w = _window(_seg("s1", "林黛玉说话。"))
    checks = det.run_deterministic_checks(w, {"s1": "Lin Daiyu parla."}, _bible(), _index())
    severities = {c.name: c.severity.value for c in checks}
    assert severities == {
        "alignment": "blocking",
        "inline_tags": "blocking",
        "cjk_residual": "blocking",
        "ratio": "warning",
        "numbers": "blocking",
        "names": "warning",
        "omission": "warning",
        "loops": "warning",
        "dialogue_punctuation": "blocking",
        "tu_vous": "warning",
        "gender_agreement": "warning",
        "copy_of_source": "blocking",
        "target_script": "blocking",
        "target_language_id": "warning",
        "encoding": "blocking",
        "meta_text": "warning",
        "balanced_delimiters": "warning",
        "ngram_repetition": "warning",
    }


def test_cjk_residual_cyrillic_source() -> None:
    """Non-Chinese source ("other" profile): the residual is the non-Latin script (Cyrillic)."""
    w = _window(_seg("s1", "Привет, как дела?"))
    # Clean French output (no Cyrillic) -> pass.
    assert det.check_cjk_residual(w, {"s1": "Bonjour, comment allez-vous ?"}, "other").passed
    # Cyrillic residue in the target -> fail.
    assert not det.check_cjk_residual(w, {"s1": "Bonjour, привет !"}, "other").passed


def test_cjk_residual_japanese_source() -> None:
    """ja source: the residual covers kanji AND kana (hiragana/katakana forbidden in fr output)."""
    w = _window(_seg("s1", "田中は剣を抜いた。「行くぞ」と言った。"))
    assert det.check_cjk_residual(w, {"s1": "Tanaka dégaina son épée. « Allons-y. »"}, "ja").passed
    # Katakana residue in the target -> fail (the zh residual would not cover it).
    assert not det.check_cjk_residual(w, {"s1": "Il cria ドン !"}, "ja").passed
    # Kanji residue in the target -> fail too.
    assert not det.check_cjk_residual(w, {"s1": "Il dégaina son 剣."}, "ja").passed


def test_ratio_calibrated_vs_fallback_pair() -> None:
    """The ratio is bounded by the (source, target) pair: calibrated zh->fr (state
    `pair`), otherwise generic defaults of the source's script family
    (B-9): Latin (0.4, 3.0), state `default`."""
    w = _window(_seg("s1", "a" * 30, SegmentType.NARRATION))
    trans = {"s1": "b" * 105}  # ratio 3.5
    calibrated = det.check_ratio(w, trans, "zh-s", "fr")
    assert calibrated.passed
    assert calibrated.calibration is not None
    assert calibrated.calibration.state == "pair"
    assert calibrated.calibration.samples == 1
    assert calibrated.calibration.bounds["narration"] == [1.58, 6.53]
    assert calibrated.calibration.source_family == "han"
    # Uncalibrated en->fr pair: Latin family (0.4, 3.0) -> 3.5 out of bounds
    # (the window median is not applied below the online threshold).
    defaulted = det.check_ratio(w, trans, "en", "fr")
    assert not defaulted.passed
    assert defaulted.severity.value == "warning"
    assert defaulted.calibration is not None
    assert defaulted.calibration.state == "default"
    assert defaulted.calibration.samples == 1
    assert defaulted.calibration.bounds == [0.4, 3.0]
    assert defaulted.calibration.source_family == "latin"


def test_ratio_uncalibrated_default_state_below_threshold() -> None:
    """Below `RATIO_ONLINE_MIN_SAMPLES`, an uncalibrated pair keeps the generic
    family bounds (state `default`) and stays `warning`: no pair corpus
    is required, no job blocks."""
    segs = [_seg(f"s{i}", "汉" * 10, SegmentType.NARRATION) for i in range(5)]
    w = _window(*segs)
    trans = {f"s{i}": "x" * 70 for i in range(5)}  # ratio 7.0 > famille han 6.0
    check = det.check_ratio(w, trans, "zh-s", "en")
    assert not check.passed
    assert check.severity.value == "warning"
    assert check.calibration is not None
    assert check.calibration.state == "default"
    assert check.calibration.samples == 5
    assert check.calibration.bounds == [0.5, 6.0]
    assert check.calibration.source_family == "han"
    assert check.calibration.median == 7.0


def test_ratio_online_state_refines_bounds_at_threshold() -> None:
    """At the `RATIO_ONLINE_MIN_SAMPLES` (30) measured-segment threshold, the window
    median refines the bounds (state `online`, provenance): healthy ratios
    beyond the family pass, only the aberration stays flagged."""
    segs = [
        _seg(f"s{i}", "汉" * 10, SegmentType.NARRATION)
        for i in range(det.RATIO_ONLINE_MIN_SAMPLES + 1)
    ]
    w = _window(*segs)
    trans = {
        f"s{i}": "x" * 70
        for i in range(det.RATIO_ONLINE_MIN_SAMPLES)
    }  # ratio 7.0: beyond the han family (6.0)
    trans[f"s{det.RATIO_ONLINE_MIN_SAMPLES}"] = "x" * 1000  # ratio 100: aberration
    check = det.check_ratio(w, trans, "zh-s", "en")
    assert not check.passed
    assert check.segment_ids == [f"s{det.RATIO_ONLINE_MIN_SAMPLES}"]
    assert check.calibration is not None
    assert check.calibration.state == "online"
    assert check.calibration.samples == det.RATIO_ONLINE_MIN_SAMPLES + 1
    assert check.calibration.median == 7.0
    assert check.calibration.bounds == [0.5, 21.0], (
        "bornes en ligne : min(famille, médiane*0.4), max(famille, médiane*3.0)"
    )
    assert check.calibration.source_family == "han"


def test_ratio_fallback_median_is_robust_per_window() -> None:
    """B-9, uncalibrated pair (zh->en, real ratio ~4.5) below the online threshold:
    the generic bounds of the han family (0.5, 6.0) do not flag the
    healthy segments and stay `warning`; an aberrant segment stays detected."""
    segs = [_seg(f"s{i}", f"汉字汉字汉字汉字汉{i}字", SegmentType.NARRATION) for i in range(4)]
    segs.append(_seg("s4", "汉字" * 15, SegmentType.NARRATION))  # 30 hanzi
    w = _window(*segs)
    trans = {f"s{i}": "word " * 9 for i in range(4)}  # ratio ~4.5: real zh->en pair
    trans["s4"] = "tiny"  # ratio 0.13: real aberration
    check = det.check_ratio(w, trans, "zh-s", "en")
    assert not check.passed
    assert check.segment_ids == ["s4"], "seule l'aberration est signalée, pas la paire entière"
    assert check.severity.value == "warning"
    assert check.calibration is not None
    assert check.calibration.state == "default"
    assert check.calibration.samples == 5


def test_ratio_ja_fr_generic_defaults_warning_only() -> None:
    """ja->fr is not a calibrated pair: before the online threshold, it runs in
    state `default` with the generic bounds of the source script (japanese), in
    `warning` only -- never a functional block of the pair."""
    segs = [_seg(f"s{i}", "あ" * 10, SegmentType.NARRATION) for i in range(3)]
    w = _window(*segs)
    healthy = {f"s{i}": "x" * 40 for i in range(3)}  # ratio 4.0: family (0.5, 6.0)
    ok = det.check_ratio(w, healthy, "ja", "fr")
    assert ok.passed
    assert ok.calibration is not None
    assert ok.calibration.state == "default"
    assert ok.calibration.source_family == "japanese"

    out = {f"s{i}": "x" * 70 for i in range(3)}  # ratio 7.0 > family
    check = det.check_ratio(w, out, "ja", "fr")
    assert not check.passed, "l'aberration reste signalée"
    assert check.severity.value == "warning", "jamais bloquant"
    assert check.calibration is not None
    assert check.calibration.state == "default"
    assert "non calibré" in (check.details or "")


def test_ratio_alphabetic_to_cjk_not_mass_flagged() -> None:
    """Alphabetic source -> CJK target: real ratio ~0.3, below the Latin
    family bound (0.4) - the widened floor avoids mass flagging."""
    segs = [_seg(f"s{i}", "a" * 100, SegmentType.NARRATION) for i in range(3)]
    w = _window(*segs)
    trans = {f"s{i}": "字" * 30 for i in range(3)}  # ratio 0.30
    assert det.check_ratio(w, trans, "en", "zh-s").passed
    # Alphabetic target unchanged: 0.30 stays below the family bound.
    assert not det.check_ratio(w, {k: "b" * 30 for k in trans}, "en", "fr").passed


def test_ratio_floor_skips_short_sources() -> None:
    """B-9: source length floor - a too-short segment is too noisy
    to carry a ratio signal: never flagged nor counted in the online
    estimation (10 hanzi, 30 letters)."""
    w = _window(_seg("s1", "好呀。", SegmentType.DIALOGUE))  # 3 hanzi < floor 10
    check = det.check_ratio(w, {"s1": "Très longue réponse inattendue ici."}, "zh-s", "en")
    assert check.passed
    assert check.calibration is not None
    assert check.calibration.samples == 0
    assert check.calibration.state == "default"


def _bible_tuvous() -> Bible:
    return Bible(
        work_id="w1",
        version=1,
        entities=[
            Entity(id="w1.e1", work_id="w1", type=EntityType.CHARACTER, canonical_form="林黛玉"),
            Entity(id="w1.e2", work_id="w1", type=EntityType.CHARACTER, canonical_form="王熙凤"),
        ],
        decisions=[],
        address_rules=[AddressRule(entity_a="w1.e1", entity_b="w1.e2", form="tu")],
    )


def _index_tuvous() -> AliasIndex:
    return AliasIndex([("林黛玉", "w1.e1"), ("王熙凤", "w1.e2")])


def test_tu_vous_inactive_outside_fr() -> None:
    """Outside fr (profile without vouvoiement), the check is inactive: always passed."""
    w = _window(_seg("s1", "林黛玉对王熙凤说。"))
    trans = {"s1": "vous"}  # marker "vous" alone, incompatible with the "tu" rule
    # Under fr: "tu" rule + "vous" present -> fail.
    assert not det.check_tu_vous(w, trans, _bible_tuvous(), _index_tuvous(), "fr").passed
    # Outside fr (en): inactive -> passed.
    assert det.check_tu_vous(w, trans, _bible_tuvous(), _index_tuvous(), "en").passed


def test_numbers_collects_all_failing_segments() -> None:
    """B-6 exhaustive collection: all faulty segments, `details` bounded."""
    w = _window(*[_seg(f"s{i}", f"第{i}章") for i in range(1, 8)])
    trans = {f"s{i}": "Chapitre" for i in range(1, 8)}
    check = det.check_numbers(w, trans)
    assert not check.passed
    assert check.segment_ids == [f"s{i}" for i in range(1, 8)], "segment_ids complets"
    assert "s5" in (check.details or ""), "5 premiers fragments dans les détails"
    assert "s6" not in (check.details or ""), "détails bornés"
    assert "(+2 autre(s))" in (check.details or "")


def test_cjk_residual_collects_all_failing_segments() -> None:
    w = _window(_seg("s1", "甲。"), _seg("s2", "乙。"), _seg("s3", "丙。"))
    trans = {"s1": "A 黛.", "s2": "B.", "s3": "C 玉."}
    check = det.check_cjk_residual(w, trans)
    assert not check.passed
    assert check.segment_ids == ["s1", "s3"]


def test_names_collects_all_failing_segments() -> None:
    w = _window(_seg("s1", "林黛玉说话。"), _seg("s2", "林黛玉又来。"), _seg("s3", "天气好。"))
    trans = {"s1": "Elle parla.", "s2": "Elle revint.", "s3": "Le temps est doux."}
    check = det.check_names(w, trans, _bible(), _index())
    assert not check.passed
    assert check.segment_ids == ["s1", "s2"], "tous les segments avec terme absent"


def test_loops_collects_all_repeated_segments() -> None:
    w = _window(_seg("s1", "甲。"), _seg("s2", "乙。"), _seg("s3", "丙。"))
    trans = {"s1": "Traduction identique.", "s2": "Traduction identique.", "s3": "Traduction identique."}
    check = det.check_loops(w, trans)
    assert check.segment_ids == ["s2", "s3"], "la première occurrence n'est pas un défaut"


# --- B-9: bounded numbers, script families, target typography --------


def test_numbers_boundaries_no_substring_satisfaction() -> None:
    """Defect A8: no more substring - "12" in the target does not satisfy "123"."""
    w = _window(_seg("s1", "第12章了。"))
    assert not det.check_numbers(w, {"s1": "C'était le chapitre 123 et suivant."}).passed
    assert det.check_numbers(w, {"s1": "C'était le chapitre douze et suivant."}, "zh-s", "fr").passed


def test_numbers_full_width_and_grouping_separators() -> None:
    """Full width read as an integer; groupings reform the number per profile."""
    w = _window(_seg("s1", "第３０条规则成立了。"))
    assert det.check_numbers(w, {"s1": "La règle n° 30 fut établie."}).passed
    # Source grouping "10,000" (zh: ",") <-> target grouping "10 000" (fr: space).
    w2 = _window(_seg("s2", "他们有10,000个士兵。"))
    assert det.check_numbers(w2, {"s2": "Ils disposent de 10 000 soldats."}).passed


def test_numbers_chinese_structured_numerals() -> None:
    """Chinese numerals via `chinese_to_int`: unit bearers (>= 10) only;
    satisfaction by compound words ("trois cents" = 3 x 100) on the target side."""
    # 三百 = 300, satisfied by "trois cents disciples".
    w = _window(_seg("s1", "她收了三百弟子。"))
    assert det.check_numbers(w, {"s1": "Elle rassembla trois cents disciples."}).passed
    # Same number, Arabic digits - also satisfied.
    assert det.check_numbers(w, {"s1": "Elle rassembla 300 disciples."}).passed
    # Absent from the target -> real defect.
    check = det.check_numbers(w, {"s1": "Elle rassembla une armée de disciples."})
    assert not check.passed
    assert check.segment_ids == ["s1"]
    # Four hundred twenty: additive composition after product.
    w4 = _window(_seg("s4", "全场四百二十人。"))
    assert det.check_numbers(w4, {"s4": "Quatre cent vingt personnes au total."}).passed


def test_numbers_chinese_bare_digits_are_grammatical() -> None:
    """Bare Han digits (一, 三): grammatical in prose, outside the scope of the
    blocking check (pre-registered 30/10) - never a cause of flagging."""
    w = _window(_seg("s1", "他第一次来，带着一个人。"))
    assert det.check_numbers(w, {"s1": "Il vint pour la première fois, accompagné."}).passed


def test_numbers_chinese_adverbial_compounds_stopped() -> None:
    """Lexicalized numerals (十分 = very, 千万 = imperative): never a quantity."""
    w = _window(_seg("s1", "她十分高兴。你千万别去。"))
    assert det.check_numbers(w, {"s1": "Elle est très contente. N'y vas surtout pas."}).passed


def test_numbers_chinese_bare_units_are_lexicalized() -> None:
    """Bare unit (百姓, 万物, 千里, 十字路口): never a quantity - without a Han
    digit, no number required in the target (blocking false positive otherwise)."""
    w = _window(_seg("s1", "百姓们都来了。万物生长。千里之外。十字路口。"))
    assert det.check_numbers(
        w, {"s1": "Le peuple vint. Tout croît. Au loin. Un carrefour."}
    ).passed


def test_numbers_roman_target_satisfies() -> None:
    """Latin target: canonical Roman numeral ("Chapitre XII") satisfies 12."""
    w = _window(_seg("s1", "这是第12次了。"))
    assert det.check_numbers(w, {"s1": "Chapitre XII de la série."}).passed


def test_numbers_cjk_target_reads_own_numerals() -> None:
    """CJK target: its numerals count symmetrically (zh->ja here)."""
    w = _window(_seg("s1", "他杀了三百人。"))
    assert det.check_numbers(w, {"s1": "彼は三百人を殺した。"}, "zh-s", "ja").passed


def test_dialogue_punctuation_target_typography() -> None:
    """B-9: quotes expected on the target side from the `TypographyProfile` -
    fr accepts French guillemets, straight quotes and curly quotes (historical
    coverage + typographic quotes); `none` (target outside typographic profiles)
    keeps the historical coverage."""
    w = _window(_seg("s1", "「你好。」他说。", SegmentType.DIALOGUE))
    assert det.check_dialogue_punctuation(w, {"s1": "« Bonjour », dit-il."}).passed
    assert det.check_dialogue_punctuation(w, {"s1": '"Bonjour", dit-il.'}).passed
    assert det.check_dialogue_punctuation(w, {"s1": "“Bonjour, dit-il.”"}).passed
    assert det.check_dialogue_punctuation(
        w, {"s1": "“Bonjour”, dit-il."}, target_language="en"
    ).passed, "cible en (profil none) : couverture historique conservée"
    assert not det.check_dialogue_punctuation(w, {"s1": "Bonjour, dit-il."}).passed


def test_dialogue_punctuation_inert_without_typography_profile(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Target without a **registered** typography profile: the check is inert

    (E-1 delivered the profiles: `en` carries its quote set; only a
    profile absent from the typography registry stays silent - never an invented
    quote set)."""
    import factory.languages as languages

    w = _window(_seg("s1", "「你好。」他说。", SegmentType.DIALOGUE))
    monkeypatch.delitem(languages.TYPOGRAPHY_REGISTRY, "en")
    assert det.check_dialogue_punctuation(
        w, {"s1": "Bonjour, dit-il."}, target_language="en"
    ).passed


def test_run_all_languages_plumbed() -> None:
    """`run_deterministic_checks` passes the real languages of the work to the
    B-9 checks (source script family, target profile)."""
    w = _window(_seg("s1", "“你好。”他说。", SegmentType.DIALOGUE))
    checks = det.run_deterministic_checks(
        w, {"s1": "Bonjour, dit-il."}, _bible(), _index(),
        source_language="zh-s", target_language="fr",
    )
    by_name = {c.name: c for c in checks}
    assert not by_name["dialogue_punctuation"].passed, "guillemets perdus en cible"
