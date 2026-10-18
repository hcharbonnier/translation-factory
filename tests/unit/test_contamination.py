"""Tests des sondes de contamination (C2.4) : substitution, masquage, rapport."""

from __future__ import annotations

import json
from pathlib import Path

from sqlalchemy.ext.asyncio import AsyncSession

from factory.context.alias_index import AliasIndex
from factory.evaluation import contamination
from factory.models.bible import TermDecision
from factory.models.ir import Segment, SegmentType, source_hash
from tests.helpers import build_stub_gateway, make_transport


def _index() -> AliasIndex:
    return AliasIndex([("林黛玉", "e1"), ("黛玉", "e1"), ("洛阳城", "e2")])


def _seg(text: str, seg_id: str = "w1.c0001.p00001") -> Segment:
    return Segment(
        id=seg_id,
        chapter_index=1,
        index=1,
        source_text=text,
        source_hash=source_hash(text),
        char_count=len(text),
        type=SegmentType.NARRATION,
    )


def test_pseudonym_map_deterministic() -> None:
    a = contamination.build_pseudonym_map(["e2", "e1"])
    b = contamination.build_pseudonym_map(["e1", "e2", "e1"])
    assert a == b, "ordre d'entrée indifférent, déterministe"
    assert set(a) == {"e1", "e2"}
    assert a["e1"] != a["e2"]


def test_pseudonym_map_suffixes_collisions() -> None:
    many = [f"e{i:02d}" for i in range(len(contamination.PSEUDONYMS) + 2)]
    mapping = contamination.build_pseudonym_map(many)
    assert len(set(mapping.values())) == len(many), "pseudonymes uniques"
    assert any(v.endswith(" 2") for v in mapping.values()), "collision suffixée"


def test_substitute_entities() -> None:
    mapping = contamination.build_pseudonym_map(["e1", "e2"])
    out = contamination.substitute_entities("林黛玉来到洛阳城。黛玉笑了。", _index(), mapping)
    assert "林黛玉" not in out and "黛玉" not in out and "洛阳城" not in out
    assert mapping["e2"] in out and mapping["e1"] in out
    assert out.count(mapping["e1"]) == 2, "surnom et nom plein → même pseudonyme"


def test_mask_entities() -> None:
    out = contamination.mask_entities("林黛玉来到洛阳城。", _index())
    assert out == f"{contamination.MASK}来到{contamination.MASK}。"


def test_reconstruction_score() -> None:
    decisions = {
        "e1": TermDecision(id="d1", entity_id="e1", target_form="Lin Daiyu", version=1),
        "e2": TermDecision(id="d2", entity_id="e2", target_form="Luoyang", version=1),
    }
    entity_ids = {"s1": {"e1"}, "s2": {"e1", "e2"}}
    outputs = {"s1": "Lin Daiyu vint.", "s2": "Il vint."}
    score, names = contamination.reconstruction_score(outputs, entity_ids, decisions)
    assert score == 0.5
    assert names == ["Lin Daiyu"]
    empty, none = contamination.reconstruction_score({}, entity_ids, decisions)
    assert empty == 0.0 and none == []


async def test_probe_report_flags_witness(session: AsyncSession, tmp_path: Path) -> None:
    """Substitution (chute de confiance) + reconstruction → témoin contaminé."""

    def handler(model: str, body: dict) -> str:
        system = body["messages"][0]["content"]
        user = body["messages"][1]["content"]
        if "correcteur bilingue" in system:
            conf = 0.5 if any(p in user for p in contamination.PSEUDONYMS) else 0.9
            return json.dumps({"issues": [], "confidence": conf, "notes": "ok"})
        if contamination.MASK in user:
            return "Lin Daiyu vint."
        return "Lin Daiyu vint."

    seg = _seg("林黛玉来到洛阳城。")
    gateway = build_stub_gateway(session, make_transport(handler), tmp_path)
    report = await contamination.run_contamination_probe(
        gateway,
        session,
        segments=[seg],
        alias_index=_index(),
        decisions={
            "e1": TermDecision(id="d1", entity_id="e1", target_form="Lin Daiyu", version=1),
            "e2": TermDecision(id="d2", entity_id="e2", target_form="Luoyang", version=1),
        },
        target_language="fr",
        translator_model="m/tr",
        judge_model="m/judge",
        prompt_version="v1",
        is_witness=True,
    )
    assert report.segments_probed == 1
    assert report.substitution_drop == 0.4, "confiance 0.9 → 0.5 après substitution"
    assert report.reconstruction_score == 1.0
    assert report.reconstructed_names == ("Lin Daiyu",)
    assert report.warnings[0].startswith("TÉMOIN CONTAMINÉ")
    assert any("mémorisation" in w for w in report.warnings)


async def test_probe_non_witness_warns_missing_witness(
    session: AsyncSession, tmp_path: Path
) -> None:
    def handler(model: str, body: dict) -> str:
        system = body["messages"][0]["content"]
        if "correcteur bilingue" in system:
            return json.dumps({"issues": [], "confidence": 0.9, "notes": "ok"})
        return "Il vint."

    seg = _seg("林黛玉说话。")
    gateway = build_stub_gateway(session, make_transport(handler), tmp_path)
    report = await contamination.run_contamination_probe(
        gateway,
        session,
        segments=[seg],
        alias_index=_index(),
        decisions={},
        target_language="fr",
        translator_model="m/tr",
        judge_model="m/judge",
        prompt_version="v1",
        is_witness=False,
    )
    assert report.substitution_drop == 0.0
    assert report.reconstruction_score == 0.0
    assert report.warnings == (
        "œuvre non déclarée témoin : prévoir au moins une œuvre peu diffusée "
        "(protocole AGENTS.md)",
    )


async def test_probe_skips_segments_without_entities(
    session: AsyncSession, tmp_path: Path
) -> None:
    gateway = build_stub_gateway(session, make_transport(lambda m, b: "{}"), tmp_path)
    report = await contamination.run_contamination_probe(
        gateway,
        session,
        segments=[_seg("没有名字。")],
        alias_index=_index(),
        decisions={},
        target_language="fr",
        translator_model="m/tr",
        judge_model="m/judge",
        prompt_version="v1",
    )
    assert report.segments_probed == 0
    assert report.warnings  # avertissement témoin non déclaré
