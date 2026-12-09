"""Unit tests: consistency audit (M4) - pure checks, without LLM or DB."""

from __future__ import annotations

import pytest

from factory.audit.arc_audit import (
    AuditResult,
    check_new_entities,
    check_term_variants,
    check_tu_vous,
)
from factory.context.alias_index import AliasIndex
from factory.models.bible import (
    AddressRule,
    Alias,
    Bible,
    Entity,
    EntityType,
    TermDecision,
)
from factory.models.ir import Segment, SegmentType


def _seg(
    sid: str,
    text: str,
    seg_type: SegmentType = SegmentType.NARRATION,
    *,
    chapter_index: int = 1,
) -> Segment:
    return Segment(
        id=sid,
        chapter_index=chapter_index,
        index=0,
        source_text=text,
        source_hash="h",
        char_count=len(text),
        type=seg_type,
    )


def _bible() -> Bible:
    return Bible(
        work_id="w1",
        version=1,
        entities=[
            Entity(id="e1", work_id="w1", type=EntityType.CHARACTER, canonical_form="林黛玉"),
            Entity(id="e2", work_id="w1", type=EntityType.PLACE, canonical_form="洛阳城"),
        ],
        aliases=[
            Alias(entity_id="e1", alias_form="林黛玉", frequency=10),
            Alias(entity_id="e2", alias_form="洛阳城", frequency=5),
        ],
        decisions=[
            TermDecision(id="d1", entity_id="e1", target_form="Lin Daiyu", version=1),
        ],
    )


def _alias_index() -> AliasIndex:
    return AliasIndex([("林黛玉", "e1"), ("洛阳城", "e2")])


def test_term_variant_detected() -> None:
    """The bible term absent from the translation is flagged."""
    segments = [_seg("s1", "林黛玉说了一句话。")]
    translations = {"s1": "Elle dit quelque chose."}
    findings = check_term_variants(segments, translations, _bible(), _alias_index())
    assert len(findings) == 1
    assert findings[0].kind == "term_variant"
    assert findings[0].entity_id == "e1"
    assert findings[0].segment_id == "s1"
    # Exact decision carried for the repair (w005 finding): source form
    # and target form, never inferred from the translation.
    assert findings[0].source_form == "林黛玉"
    assert findings[0].target_form == "Lin Daiyu"



def test_term_variant_no_finding_when_term_present() -> None:
    """No finding if the bible term is present."""
    segments = [_seg("s1", "林黛玉说了一句话。")]
    translations = {"s1": "Lin Daiyu dit quelque chose."}
    findings = check_term_variants(segments, translations, _bible(), _alias_index())
    assert findings == []


def test_entity_without_decision_not_flagged() -> None:
    """An entity without a decision in the source is not a term variant."""
    segments = [_seg("s1", "他来到洛阳城。")]
    translations = {"s1": "Il vient à la ville."}
    findings = check_term_variants(segments, translations, _bible(), _alias_index())
    assert findings == []


def test_new_entity_detected() -> None:
    """An entity present but without a decision is flagged."""
    bible = _bible()
    bible.decisions = []  # no decision
    segments = [_seg("s1", "林黛玉说了一句话。")]
    findings = check_new_entities(segments, bible, _alias_index())
    assert len(findings) == 1
    assert findings[0].kind == "new_entity"
    assert findings[0].entity_id == "e1"


def test_new_entity_no_finding_when_decided() -> None:
    """No finding if the entity has a decision."""
    segments = [_seg("s1", "林黛玉说了一句话。")]
    findings = check_new_entities(segments, _bible(), _alias_index())
    assert findings == []


def test_tu_vous_inconsistency_detected() -> None:
    """An inconsistent tu/vous mix is flagged."""
    bible = Bible(
        work_id="w1",
        version=1,
        entities=[
            Entity(id="e1", work_id="w1", type=EntityType.CHARACTER, canonical_form="甲"),
            Entity(id="e2", work_id="w1", type=EntityType.CHARACTER, canonical_form="乙"),
        ],
        aliases=[
            Alias(entity_id="e1", alias_form="甲", frequency=5),
            Alias(entity_id="e2", alias_form="乙", frequency=5),
        ],
        address_rules=[
            AddressRule(entity_a="e1", entity_b="e2", form="tu", version=1),
        ],
    )
    index = AliasIndex([("甲", "e1"), ("乙", "e2")])
    segments = [_seg("s1", "甲对乙说：你走吧。")]
    translations = {"s1": "甲 dit à 乙 : vous partez."}
    findings = check_tu_vous(segments, translations, bible, index)
    assert len(findings) == 1
    assert findings[0].kind == "tu_vous"


def test_tu_vous_consistent() -> None:
    """No finding if the tu/vous is consistent with the rule."""
    bible = Bible(
        work_id="w1",
        version=1,
        entities=[
            Entity(id="e1", work_id="w1", type=EntityType.CHARACTER, canonical_form="甲"),
            Entity(id="e2", work_id="w1", type=EntityType.CHARACTER, canonical_form="乙"),
        ],
        aliases=[
            Alias(entity_id="e1", alias_form="甲", frequency=5),
            Alias(entity_id="e2", alias_form="乙", frequency=5),
        ],
        address_rules=[
            AddressRule(entity_a="e1", entity_b="e2", form="tu", version=1),
        ],
    )
    index = AliasIndex([("甲", "e1"), ("乙", "e2")])
    segments = [_seg("s1", "甲对乙说：你走吧。")]
    translations = {"s1": "甲 dit à 乙 : tu pars."}
    findings = check_tu_vous(segments, translations, bible, index)
    assert findings == []


def test_audit_result_properties() -> None:
    """AuditResult properties filter correctly."""
    from factory.audit.arc_audit import AuditFinding

    result = AuditResult(
        work_id="w1",
        findings=[
            AuditFinding(kind="term_variant", entity_id="e1", details="x"),
            AuditFinding(kind="new_entity", entity_id="e2", details="y"),
            AuditFinding(kind="tu_vous", entity_id="e3", details="z"),
        ],
    )
    assert len(result.term_variants) == 1
    assert len(result.new_entities) == 1
    assert len(result.tu_vous_issues) == 1
    assert len(result.findings) == 3


def test_finding_severity_and_blocking_targets() -> None:
    """G-4: only `blocking` findings with a segment reopen a translation."""
    from factory.audit.arc_audit import AuditFinding

    result = AuditResult(
        work_id="w1",
        findings=[
            AuditFinding(kind="term_variant", entity_id="e1", segment_id="s1", details="x"),
            AuditFinding(kind="term_variant", entity_id="e1", segment_id="s1", details="x"),
            AuditFinding(kind="tu_vous", entity_id="e2", details="agrégat sans segment"),
            AuditFinding(kind="new_entity", entity_id="e3", details="sans décision"),
        ],
    )
    assert [f.severity for f in result.findings] == [
        "blocking",
        "blocking",
        "blocking",
        "warning",
    ]
    assert result.blocking_targets() == ["s1"]
    assert len(result.blocking_findings()) == 3

def test_term_variant_uses_decisions_at_date() -> None:
    """G-3: a decision valid at chapter 2 does not judge chapter 1."""
    from factory.context.assembler import _decision_by_entity

    bible = _bible()
    bible.decisions = [
        TermDecision(
            id="d1",
            entity_id="e1",
            target_form="Lin Daiyu",
            version=1,
            valid_from_chapter=2,
        )
    ]
    early = check_term_variants(
        [_seg("s1", "林黛玉说了一句话。", chapter_index=1)],
        {"s1": "Elle dit quelque chose."},
        bible,
        _alias_index(),
        decisions=_decision_by_entity(bible, 1),
        visible_entities={"e1"},
    )
    assert early == []
    late = check_term_variants(
        [_seg("s2", "林黛玉说了一句话。", chapter_index=2)],
        {"s2": "Elle dit quelque chose."},
        bible,
        _alias_index(),
        decisions=_decision_by_entity(bible, 2),
        visible_entities={"e1"},
    )
    assert len(late) == 1 and late[0].segment_id == "s2"


def test_term_variant_ignores_unrevealed_entity() -> None:
    """G-3: an alias not yet revealed does not enter the audit."""
    segments = [_seg("s1", "林黛玉说了一句话。", chapter_index=1)]
    hidden = check_term_variants(
        segments,
        {"s1": "Elle dit quelque chose."},
        _bible(),
        _alias_index(),
        visible_entities=set(),
    )
    assert hidden == []
    shown = check_term_variants(
        segments,
        {"s1": "Elle dit quelque chose."},
        _bible(),
        _alias_index(),
        visible_entities={"e1"},
    )
    assert len(shown) == 1


def test_tu_vous_rule_at_date_and_segment_localized() -> None:
    """G-3: rule in force at the chapter, finding on the single faulty segment."""
    bible = Bible(
        work_id="w1",
        version=1,
        entities=[
            Entity(id="e1", work_id="w1", type=EntityType.CHARACTER, canonical_form="甲"),
            Entity(id="e2", work_id="w1", type=EntityType.CHARACTER, canonical_form="乙"),
        ],
        aliases=[
            Alias(entity_id="e1", alias_form="甲", frequency=5),
            Alias(entity_id="e2", alias_form="乙", frequency=5),
        ],
        address_rules=[
            AddressRule(
                entity_a="e1", entity_b="e2", form="tu", version=1, from_chapter=2
            ),
        ],
    )
    index = AliasIndex([("甲", "e1"), ("乙", "e2")])
    before = check_tu_vous(
        [_seg("s0", "甲对乙说：你走吧。", SegmentType.DIALOGUE, chapter_index=1)],
        {"s0": "甲 dit à 乙 : vous partez."},
        bible,
        index,
        chapter_index=1,
        present={"e1", "e2"},
    )
    assert before == []
    findings = check_tu_vous(
        [
            _seg("s1", "甲对乙说：你走吧。", SegmentType.DIALOGUE, chapter_index=2),
            _seg("s2", "甲对乙说：你走吧。", SegmentType.DIALOGUE, chapter_index=2),
        ],
        {"s1": "甲 dit à 乙 : vous partez.", "s2": "甲 dit à 乙 : tu pars."},
        bible,
        index,
        chapter_index=2,
        present={"e1", "e2"},
    )
    assert [f.segment_id for f in findings] == ["s1"]
    assert findings[0].kind == "tu_vous"


def test_new_entity_at_date_is_localized() -> None:
    """G-3: unrevealed entity invisible; finding carried by the segment."""
    bible = _bible()
    bible.decisions = []
    index = _alias_index()
    hidden = check_new_entities(
        [_seg("s1", "林黛玉说了一句话。", chapter_index=1)],
        bible,
        index,
        visible_entities=set(),
    )
    assert hidden == []
    shown = check_new_entities(
        [_seg("s2", "林黛玉说了一句话。", chapter_index=3)],
        bible,
        index,
        decided=set(),
        visible_entities={"e1"},
    )
    assert len(shown) == 1
    assert shown[0].segment_id == "s2"

def test_unknown_audit_kind_is_warning_and_never_targets() -> None:
    """G-4: a future audit type reopens nothing by default."""
    from factory.audit.arc_audit import AuditFinding

    result = AuditResult(
        work_id="w1",
        findings=[
            AuditFinding(kind="future_signal", entity_id="e1", segment_id="s1", details="x")
        ],
    )
    assert result.findings[0].severity == "warning"
    assert result.blocking_targets() == []


def _short_form_bible(
    canonical_form: str,
    alias_forms: tuple[str, ...],
    target_form: str,
    *,
    entity_type: EntityType = EntityType.CHARACTER,
) -> tuple[Bible, AliasIndex]:
    """Minimal bible for short-form cases (term audit)."""
    bible = Bible(
        work_id="w1",
        version=1,
        entities=[
            Entity(
                id="e1",
                work_id="w1",
                type=entity_type,
                canonical_form=canonical_form,
            )
        ],
        aliases=[
            Alias(entity_id="e1", alias_form=form, frequency=1)
            for form in alias_forms
        ],
        decisions=[
            TermDecision(
                id="d1",
                entity_id="e1",
                target_form=target_form,
                version=1,
            )
        ],
    )
    index = AliasIndex([(form, "e1") for form in alias_forms])
    return bible, index


@pytest.mark.parametrize(
    ("canonical", "alias", "target", "translation"),
    [
        (
            "\u79c3\u9e6b\u674e\u8000",
            "\u674e\u8000",
            "Li Yao le Vautour",
            "Li Yao se tenait tapi derriere une montagne.",
        ),
        (
            "\u5996\u5200\u5f6d\u6d77",
            "\u5f6d\u6d77",
            "Peng Hai, la Lame d\u00e9moniaque",
            "Peng Hai trancha net.",
        ),
    ],
)
def test_term_variant_accepts_short_target_for_short_source_alias(
    canonical: str, alias: str, target: str, translation: str
) -> None:
    """Measured FP: a short source alias admits a short edge of the target form."""
    bible, index = _short_form_bible(canonical, (canonical, alias), target)
    findings = check_term_variants(
        [_seg("s1", f"{alias} parle.")],
        {"s1": translation},
        bible,
        index,
    )
    assert findings == []


def test_term_variant_canonical_source_keeps_full_target_requirement() -> None:
    """The complete canonical form of the source does not open the tolerance."""
    bible, index = _short_form_bible(
        "\u79c3\u9e6b\u674e\u8000",
        ("\u79c3\u9e6b\u674e\u8000", "\u674e\u8000"),
        "Li Yao le Vautour",
    )
    findings = check_term_variants(
        [_seg("s1", "\u79c3\u9e6b\u674e\u8000 parle.")],
        {"s1": "Li Yao parla."},
        bible,
        index,
    )
    assert len(findings) == 1
    assert findings[0].kind == "term_variant"
    assert "Li Yao le Vautour" in findings[0].details


def test_term_variant_canonical_source_single_word_target_stays_blocking() -> None:
    """A single-word edge stays refused when the source says the full name."""
    bible, index = _short_form_bible(
        "\u661f\u8000\u8054\u90a6",
        ("\u661f\u8000\u8054\u90a6", "\u8054\u90a6"),
        "F\u00e9d\u00e9ration de Xingyao",
        entity_type=EntityType.FACTION,
    )
    findings = check_term_variants(
        [_seg("s1", "\u661f\u8000\u8054\u90a6 parle.")],
        {"s1": "La F\u00e9d\u00e9ration recrutait."},
        bible,
        index,
    )
    assert len(findings) == 1


def test_term_variant_generic_target_for_short_source_alias_is_accepted() -> None:
    """FP w002: generic `联邦` rendered `la Federation` (long decision) is admitted.

    Aligns the audit with the deterministic name check: a strictly shorter/generic
    source alias does not require the complete specific variant.
    """
    bible, index = _short_form_bible(
        "\u661f\u8000\u8054\u90a6",
        ("\u661f\u8000\u8054\u90a6", "\u8054\u90a6"),
        "F\u00e9d\u00e9ration de Xingyao",
        entity_type=EntityType.FACTION,
    )
    findings = check_term_variants(
        [_seg("s1", "\u8054\u90a6 parle.")],
        {"s1": "La F\u00e9d\u00e9ration recrutait."},
        bible,
        index,
    )
    assert findings == []


def test_term_variant_generic_head_for_short_source_alias_is_accepted() -> None:
    """The generic head (`晶脑` -> `cerveau`) is admitted when the source genericizes.

    Same tolerance as the deterministic check; the complete specific form
    is required only if the source uses the canonical form.
    """
    bible, index = _short_form_bible(
        "\u7247\u5f0f\u6676\u8111",
        ("\u7247\u5f0f\u6676\u8111", "\u6676\u8111"),
        "cerveau de cristal",
        entity_type=EntityType.ITEM,
    )
    findings = check_term_variants(
        [_seg("s1", "\u6676\u8111 brilla.")],
        {"s1": "Le cerveau brilla."},
        bible,
        index,
    )
    assert findings == []


def test_term_variant_generic_source_without_generic_token_stays_blocking() -> None:
    """Generic source but target without any distinctive token: term absent."""
    bible, index = _short_form_bible(
        "\u661f\u8000\u8054\u90a6",
        ("\u661f\u8000\u8054\u90a6", "\u8054\u90a6"),
        "F\u00e9d\u00e9ration de Xingyao",
        entity_type=EntityType.FACTION,
    )
    findings = check_term_variants(
        [_seg("s1", "\u8054\u90a6 parle.")],
        {"s1": "La Ligue recrutait."},
        bible,
        index,
    )
    assert len(findings) == 1
    assert findings[0].kind == "term_variant"


def test_term_variant_specific_different_source_stays_blocking() -> None:
    """Different specific source form (equal length): tolerance closed."""
    bible, index = _short_form_bible(
        "\u661f\u8000\u8054\u90a6",
        ("\u661f\u8000\u8054\u90a6", "\u661f\u8000\u8054\u76df"),
        "F\u00e9d\u00e9ration de Xingyao",
        entity_type=EntityType.FACTION,
    )
    findings = check_term_variants(
        [_seg("s1", "\u661f\u8000\u8054\u76df parle.")],
        {"s1": "La Ligue de Xingyao."},
        bible,
        index,
    )
    assert len(findings) == 1


def test_term_variant_two_word_name_never_reduces_to_one_token() -> None:
    """`Jiang Meng` cannot be satisfied by `Jiang` alone."""
    bible, index = _short_form_bible(
        "\u5b5f\u6c5f",
        ("\u5b5f\u6c5f",),
        "Jiang Meng",
    )
    findings = check_term_variants(
        [_seg("s1", "\u5b5f\u6c5f parle.")],
        {"s1": "Jiang parla."},
        bible,
        index,
    )
    assert len(findings) == 1


def test_term_variant_canonical_source_with_other_entity_prefix_stays_blocking() -> None:
    """Canonical source: a target with the generic prefix of another entity stays blocking."""
    bible, index = _short_form_bible(
        "\u661f\u8000\u8054\u90a6",
        ("\u661f\u8000\u8054\u90a6", "\u8054\u90a6"),
        "F\u00e9d\u00e9ration de Xingyao",
        entity_type=EntityType.FACTION,
    )
    findings = check_term_variants(
        [_seg("s1", "\u661f\u8000\u8054\u90a6 parle.")],
        {"s1": "La F\u00e9d\u00e9ration de Lune recrutait."},
        bible,
        index,
    )
    assert len(findings) == 1


def test_term_variant_punctuated_target_accepts_contiguous_run() -> None:
    """The internal comma of the target form stays in the contiguous edge."""
    bible, index = _short_form_bible(
        "\u79c3\u9e6b\u674e\u8000",
        ("\u79c3\u9e6b\u674e\u8000", "\u674e\u8000"),
        "Li Yao, le Vautour",
    )
    findings = check_term_variants(
        [_seg("s1", "\u674e\u8000 parle.")],
        {"s1": "Li Yao parla."},
        bible,
        index,
    )
    assert findings == []


def test_term_variant_spaceless_target_stays_strict() -> None:
    """A CJK target has no word edge: the short prefix stays flagged."""
    bible, index = _short_form_bible(
        "\u661f\u8000\u8054\u90a6",
        ("\u661f\u8000\u8054\u90a6", "\u8054\u90a6"),
        "\u661f\u8000\u8054\u90a6",
        entity_type=EntityType.FACTION,
    )
    findings = check_term_variants(
        [_seg("s1", "\u8054\u90a6 parle.")],
        {"s1": "\u661f\u8000 parle."},
        bible,
        index,
        "ja",
    )
    assert len(findings) == 1


def test_term_variant_profile_without_stopwords_stays_strict() -> None:
    """Target profile without stopwords: no short-edge tolerance."""
    bible, index = _short_form_bible(
        "\u79c3\u9e6b\u674e\u8000",
        ("\u79c3\u9e6b\u674e\u8000", "\u674e\u8000"),
        "Li Yao le Vautour",
    )
    findings = check_term_variants(
        [_seg("s1", "\u674e\u8000 parle.")],
        {"s1": "Li Yao parla."},
        bible,
        index,
        "de",
    )
    assert len(findings) == 1


def test_term_variant_multi_entity_segment_flags_only_missing_one() -> None:
    """Two entities in a segment: only the one whose target is missing is flagged."""
    bible = Bible(
        work_id="w1",
        version=1,
        entities=[
            Entity(
                id="e1",
                work_id="w1",
                type=EntityType.CHARACTER,
                canonical_form="\u79c3\u9e6b\u674e\u8000",
            ),
            Entity(
                id="e2",
                work_id="w1",
                type=EntityType.CHARACTER,
                canonical_form="\u5b5f\u6c5f",
            ),
        ],
        aliases=[
            Alias(entity_id="e1", alias_form="\u674e\u8000", frequency=5),
            Alias(entity_id="e2", alias_form="\u5b5f\u6c5f", frequency=5),
        ],
        decisions=[
            TermDecision(
                id="d1",
                entity_id="e1",
                target_form="Li Yao le Vautour",
                version=1,
            ),
            TermDecision(
                id="d2",
                entity_id="e2",
                target_form="Jiang Meng",
                version=1,
            ),
        ],
    )
    index = AliasIndex([("\u674e\u8000", "e1"), ("\u5b5f\u6c5f", "e2")])
    findings = check_term_variants(
        [_seg("s1", "\u674e\u8000 et \u5b5f\u6c5f parlent.")],
        {"s1": "Li Yao et Meng Jiang parlent."},
        bible,
        index,
    )
    assert [f.entity_id for f in findings] == ["e2"]



def test_term_variant_inverted_name_remains_blocking() -> None:
    """An inverted name (Meng Jiang for Jiang Meng) stays a blocking discrepancy."""
    bible, index = _short_form_bible(
        "\u5b5f\u6c5f",
        ("\u5b5f\u6c5f",),
        "Jiang Meng",
    )
    findings = check_term_variants(
        [_seg("s1", "\u5b5f\u6c5f parle.")],
        {"s1": "Meng Jiang parla."},
        bible,
        index,
    )
    assert len(findings) == 1
    assert findings[0].kind == "term_variant"


def test_term_variant_omitted_term_remains_blocking() -> None:
    """A complete omission (cerveau de cristal absent) stays blocking."""
    bible, index = _short_form_bible(
        "\u7247\u5f0f\u6676\u8111",
        ("\u7247\u5f0f\u6676\u8111", "\u6676\u8111"),
        "cerveau de cristal",
        entity_type=EntityType.ITEM,
    )
    findings = check_term_variants(
        [_seg("s1", "\u6676\u8111 brilla.")],
        {"s1": "Il regarda l'objet."},
        bible,
        index,
    )
    assert len(findings) == 1


def test_term_variant_equal_or_longer_alias_does_not_open_tolerance() -> None:
    """An alias of equal or greater length keeps the strict behavior."""
    bible, index = _short_form_bible(
        "Li Yao",
        ("Li Yao", "Li Yao le Vautour"),
        "Li Yao le Vautour",
    )
    findings = check_term_variants(
        [_seg("s1", "Li Yao le Vautour parle.")],
        {"s1": "Li Yao parla."},
        bible,
        index,
    )
    assert len(findings) == 1


def test_term_variant_short_source_alias_unrelated_target_still_fails() -> None:
    """Short source alias + foreign name in target: always a defect."""
    bible, index = _short_form_bible(
        "\u79c3\u9e6b\u674e\u8000",
        ("\u79c3\u9e6b\u674e\u8000", "\u674e\u8000"),
        "Li Yao le Vautour",
    )
    findings = check_term_variants(
        [_seg("s1", "\u674e\u8000 parle.")],
        {"s1": "Wang Wu parla."},
        bible,
        index,
    )
    assert len(findings) == 1


def test_term_variant_short_run_covers_latin_alias_stray() -> None:
    """A legitimate short run covers the Latin alias it contains (no stray)."""
    bible, index = _short_form_bible(
        "Li Yao",
        ("Li Yao", "Li"),
        "Li Yao le Vautour",
    )
    findings = check_term_variants(
        [_seg("s1", "Li parle.")],
        {"s1": "Li Yao parla."},
        bible,
        index,
    )
    assert findings == []
