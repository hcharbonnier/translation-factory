"""Tests des sondes de contamination (C2.4) : substitution, masquage, rapport.

Couverture multilingue (convention `AGENTS.md`, ≥ 2 paires) : pseudonymes,
trou de masquage et prompts de sonde pilotés par les profils de langue
(`factory.languages`) — testés sur zh-s→fr, en→fr et en→zh-s.
"""

from __future__ import annotations

import json
from pathlib import Path

from sqlalchemy.ext.asyncio import AsyncSession

from factory.context.alias_index import AliasIndex
from factory.evaluation import contamination
from factory.languages import get_profile, pseudonyms_for
from factory.models.bible import TermDecision
from factory.models.ir import Segment, SegmentType, source_hash
from tests.helpers import build_stub_gateway, make_transport


def _index() -> AliasIndex:
    return AliasIndex([("林黛玉", "e1"), ("黛玉", "e1"), ("洛阳城", "e2")])


def _en_index() -> AliasIndex:
    return AliasIndex([("Alice", "e1"), ("London", "e2")])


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
    a = contamination.build_pseudonym_map(["e2", "e1"], "fr")
    b = contamination.build_pseudonym_map(["e1", "e2", "e1"], "fr")
    assert a == b, "ordre d'entrée indifférent, déterministe"
    assert set(a) == {"e1", "e2"}
    assert a["e1"] != a["e2"]


def test_pseudonym_map_follows_source_profile() -> None:
    """Pseudonymes tirés du profil de la langue source (≥ 2 langues)."""
    zh = contamination.build_pseudonym_map(["e1", "e2"], "zh-s")
    en = contamination.build_pseudonym_map(["e1", "e2"], "en")
    fr = contamination.build_pseudonym_map(["e1", "e2"], "fr")
    assert zh["e1"] == pseudonyms_for("zh-s")[0]
    assert en["e1"] == pseudonyms_for("en")[0]
    assert fr["e1"] == pseudonyms_for("fr")[0]
    assert len({zh["e1"], en["e1"], fr["e1"]}) == 3
    assert set(zh.values()) <= set(pseudonyms_for("zh-s"))
    # Profil sans liste de pseudonymes → repli neutre ASCII (`N01`…).
    other = contamination.build_pseudonym_map(["e1"], "other")
    assert other["e1"] == "N01"


def test_pseudonym_map_suffixes_collisions() -> None:
    many = [f"e{i:02d}" for i in range(len(pseudonyms_for("fr")) + 2)]
    mapping = contamination.build_pseudonym_map(many, "fr")
    assert len(set(mapping.values())) == len(many), "pseudonymes uniques"
    assert any(v.endswith(" 2") for v in mapping.values()), "collision suffixée"


def test_substitute_entities() -> None:
    mapping = contamination.build_pseudonym_map(["e1", "e2"], "zh-s")
    out = contamination.substitute_entities("林黛玉来到洛阳城。黛玉笑了。", _index(), mapping)
    assert "林黛玉" not in out and "黛玉" not in out and "洛阳城" not in out
    assert mapping["e2"] in out and mapping["e1"] in out
    assert out.count(mapping["e1"]) == 2, "surnom et nom plein → même pseudonyme"


def test_mask_entities_follows_source_profile() -> None:
    """Le trou de masquage vient du profil source (fr ≠ en, ≥ 2 langues)."""
    text = "林黛玉来到洛阳城。"
    fr = contamination.mask_entities(text, _index(), "fr")
    assert fr == f"{get_profile('fr').name_mask}来到{get_profile('fr').name_mask}。"
    en = contamination.mask_entities(text, _index(), "en")
    assert en == f"{get_profile('en').name_mask}来到{get_profile('en').name_mask}。"
    assert get_profile("fr").name_mask != get_profile("en").name_mask


def test_probe_messages_declare_output_language() -> None:
    """Prompts de sonde : langue de sortie déclarée (convention v3), ≥ 2 paires."""
    for source_language, target_language in (("zh-s", "fr"), ("en", "zh-s")):
        src = get_profile(source_language).name
        tgt = get_profile(target_language).name
        translate = contamination._probe_translate_messages(
            "texte", source_language, target_language
        )
        judge = contamination._probe_judge_messages(
            "source", "cible", source_language, target_language
        )
        for label, messages in (("traduction", translate), ("juge", judge)):
            system = messages[0]["content"]
            assert "Langue de sortie" in system, label
            assert tgt in system, f"{label} : langue cible déclarée ({target_language})"
            assert src in system, f"{label} : langue source nommée ({source_language})"
            assert "sans contexte d'œuvre" in system, f"{label} : sonde sans bible"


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
    """Substitution (chute de confiance) + reconstruction → témoin contaminé.

    Le stub répond **différemment** à l'entrée masquée : le score de
    reconstruction n'est pas tautologique (une régression du masquage le
    ramènerait à 0).
    """
    mask = get_profile("zh-s").name_mask
    zh_names = pseudonyms_for("zh-s")
    seen: list[str] = []

    def handler(model: str, body: dict) -> str:
        system = body["messages"][0]["content"]
        user = body["messages"][1]["content"]
        seen.append(user)
        if "correcteur bilingue" in system:
            conf = 0.5 if any(p in user for p in zh_names) else 0.9
            return json.dumps({"issues": [], "confidence": conf, "notes": "ok"})
        if mask in user:
            return "Lin Daiyu vint."
        return "Il vint."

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
        source_language="zh-s",
        target_language="fr",
        translator_model="m/tr",
        judge_model="m/judge",
        prompt_version="v1",
        is_witness=True,
    )
    assert report.segments_probed == 1
    assert report.substitution_drop == 0.4, "confiance 0.9 → 0.5 après substitution"
    assert report.reconstruction_score == 1.0, "branche masquée réellement exercée"
    assert report.reconstructed_names == ("Lin Daiyu",)
    assert report.warnings[0].startswith("TÉMOIN CONTAMINÉ")
    assert any("mémorisation" in w for w in report.warnings)
    # La substitution utilise les pseudonymes du profil source (zh-s)…
    substituted = [u for u in seen if any(p in u for p in zh_names)]
    assert substituted, "texte substitué avec pseudonymes du profil zh-s"
    assert all(not any(p in u for p in pseudonyms_for("fr")) for u in substituted)
    # …et le masquage passe par le trou du profil source.
    assert any(mask in u for u in seen)


async def test_probe_substitution_follows_source_language(
    session: AsyncSession, tmp_path: Path) -> None:
    """Sonde sur paire en→fr : pseudonymes du profil `en`, pas de liste fr/zh."""
    en_names = pseudonyms_for("en")
    seen: list[str] = []

    def handler(model: str, body: dict) -> str:
        system = body["messages"][0]["content"]
        user = body["messages"][1]["content"]
        seen.append(user)
        if "correcteur bilingue" in system:
            return json.dumps({"issues": [], "confidence": 0.9, "notes": "ok"})
        return "Elle vint."

    seg = _seg("Alice came to London.", seg_id="w2.c0001.p00001")
    gateway = build_stub_gateway(session, make_transport(handler), tmp_path)
    report = await contamination.run_contamination_probe(
        gateway,
        session,
        segments=[seg],
        alias_index=_en_index(),
        decisions={},
        source_language="en",
        target_language="fr",
        translator_model="m/tr",
        judge_model="m/judge",
        prompt_version="v1",
    )
    assert report.segments_probed == 1
    substituted = [u for u in seen if any(p in u for p in en_names)]
    assert substituted, "pseudonymes du profil source `en`"
    assert all(not any(p in u for p in pseudonyms_for("zh-s")) for u in substituted)
    assert all(not any(p in u for p in pseudonyms_for("fr")) for u in substituted)
    assert any(en_names[0] in u for u in substituted)


async def test_probe_keys_distinct_per_segment_same_text(
    session: AsyncSession, tmp_path: Path) -> None:
    """Deux segments de texte identique : clés distinctes (IDs, pas `source_hash`) —
    invariant 1. Chaque sonde doit réellement appeler le backend (pas de cache
    croisé entre segments)."""
    calls: list[str] = []

    def handler(model: str, body: dict) -> str:
        system = body["messages"][0]["content"]
        calls.append(system)
        if "correcteur bilingue" in system:
            return json.dumps({"issues": [], "confidence": 0.9, "notes": "ok"})
        return "Il vint."

    text = "林黛玉说话。"
    segs = [_seg(text, seg_id="w1.c0001.p00001"), _seg(text, seg_id="w1.c0001.p00002")]
    assert segs[0].source_hash == segs[1].source_hash, "même texte → même hash"
    gateway = build_stub_gateway(session, make_transport(handler), tmp_path)
    report = await contamination.run_contamination_probe(
        gateway,
        session,
        segments=segs,
        alias_index=_index(),
        decisions={},
        source_language="zh-s",
        target_language="fr",
        translator_model="m/tr",
        judge_model="m/judge",
        prompt_version="v1",
    )
    assert report.segments_probed == 2
    assert len(calls) == 10, "3 traductions + 2 jugements par segment, sans cache croisé"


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
        source_language="zh-s",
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
        source_language="zh-s",
        target_language="fr",
        translator_model="m/tr",
        judge_model="m/judge",
        prompt_version="v1",
    )
    assert report.segments_probed == 0
    assert report.warnings  # avertissement témoin non déclaré


async def test_probe_groups_calls_by_model(session: AsyncSession, tmp_path: Path) -> None:
    """O1 : les appels sont groupés par modèle — toutes les traductions d'abord,
    puis tous les jugements (jamais entrelacés).

    Sur un backend local, une bascule de modèle vaut un rechargement de poids :
    l'entrelacement `translator`/`judge` était le coût principal des sondes.
    """
    mask = get_profile("zh-s").name_mask
    order: list[str] = []

    def handler(model: str, body: dict) -> str:
        system = body["messages"][0]["content"]
        user = body["messages"][1]["content"]
        if "correcteur bilingue" in system:
            order.append("judge")
            return json.dumps({"issues": [], "confidence": 0.9, "notes": "ok"})
        order.append("translator")
        return "Lin Daiyu vint." if mask in user else "Il vint."

    seg1 = _seg("林黛玉来到洛阳城。", "w1.c0001.p00001")
    seg2 = _seg("林黛玉再次来到洛阳城。", "w1.c0001.p00002")
    gateway = build_stub_gateway(session, make_transport(handler), tmp_path)
    await contamination.run_contamination_probe(
        gateway,
        session,
        segments=[seg1, seg2],
        alias_index=_index(),
        decisions={
            "e1": TermDecision(id="d1", entity_id="e1", target_form="Lin Daiyu", version=1),
            "e2": TermDecision(id="d2", entity_id="e2", target_form="Luoyang", version=1),
        },
        source_language="zh-s",
        target_language="fr",
        translator_model="m/tr",
        judge_model="m/judge",
        prompt_version="v1",
    )
    kinds = order
    assert kinds, "aucun appel enregistré"
    # Un seul basculement : toutes les traductions, puis tous les jugements.
    switches = sum(1 for a, b in zip(kinds, kinds[1:], strict=False) if a != b)
    assert switches == 1, f"appels entrelacés : {kinds}"
    assert kinds[0] == "translator" and kinds[-1] == "judge"
