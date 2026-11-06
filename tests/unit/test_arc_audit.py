"""Unit tests : audit de cohérence (M4) — contrôles purs, sans LLM ni base."""

from __future__ import annotations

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


def _seg(sid: str, text: str, seg_type: SegmentType = SegmentType.NARRATION) -> Segment:
    return Segment(
        id=sid,
        chapter_index=1,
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
    """Le terme de bible absent de la traduction est signalé."""
    segments = [_seg("s1", "林黛玉说了一句话。")]
    translations = {"s1": "Elle dit quelque chose."}
    findings = check_term_variants(segments, translations, _bible(), _alias_index())
    assert len(findings) == 1
    assert findings[0].kind == "term_variant"
    assert findings[0].entity_id == "e1"
    assert findings[0].segment_id == "s1"


def test_term_variant_no_finding_when_term_present() -> None:
    """Pas de signalement si le terme de bible est présent."""
    segments = [_seg("s1", "林黛玉说了一句话。")]
    translations = {"s1": "Lin Daiyu dit quelque chose."}
    findings = check_term_variants(segments, translations, _bible(), _alias_index())
    assert findings == []


def test_entity_without_decision_not_flagged() -> None:
    """Une entité sans décision dans le source n'est pas une variante de terme."""
    segments = [_seg("s1", "他来到洛阳城。")]
    translations = {"s1": "Il vient à la ville."}
    findings = check_term_variants(segments, translations, _bible(), _alias_index())
    assert findings == []


def test_new_entity_detected() -> None:
    """Une entité présente mais sans décision est signalée."""
    bible = _bible()
    bible.decisions = []  # aucune décision
    segments = [_seg("s1", "林黛玉说了一句话。")]
    findings = check_new_entities(segments, bible, _alias_index())
    assert len(findings) == 1
    assert findings[0].kind == "new_entity"
    assert findings[0].entity_id == "e1"


def test_new_entity_no_finding_when_decided() -> None:
    """Pas de signalement si l'entité a une décision."""
    segments = [_seg("s1", "林黛玉说了一句话。")]
    findings = check_new_entities(segments, _bible(), _alias_index())
    assert findings == []


def test_tu_vous_inconsistency_detected() -> None:
    """Un mélange tu/vous incohérent est signalé."""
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
    """Pas de signalement si le tu/vous est cohérent avec la règle."""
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
    """Les propriétés de AuditResult filtrent correctement."""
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
    """G-4 : seuls les `blocking` avec segment rouvrent une traduction."""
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
