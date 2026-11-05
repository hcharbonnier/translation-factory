"""Tests du banc d'essai stratifié (C2.4) : strates, échantillonnage, `run_bench`.

Couvre les helpers purs **et** le flux complet `run_bench` avec passerelle stub :
câblage des sondes, arithmétique d'extrapolation (les sondes ne polluent jamais
`cost_usd`/`est_*`), `warnings()` et `summary()`.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from factory.config import Settings
from factory.context.alias_index import AliasIndex
from factory.db import orm, persist
from factory.evaluation import bench
from factory.evaluation.contamination import ContaminationReport
from factory.languages import get_profile, pseudonyms_for
from factory.models.ir import Chapter, Segment, SegmentType, Work, source_hash
from tests.helpers import build_stub_gateway, default_models, make_transport

REPO_ROOT = Path(__file__).resolve().parents[2]


def _seg(chapter: int, index: int, text: str, seg_type: SegmentType = SegmentType.NARRATION) -> Segment:
    return Segment(
        id=f"w1.c{chapter:04d}.p{index:05d}",
        chapter_index=chapter,
        index=index,
        source_text=text,
        source_hash=source_hash(text),
        char_count=len(text),
        type=seg_type,
    )


def _work() -> Work:
    """4 chapitres : dialogue / poésie / lore dense / action."""
    chapters = [
        Chapter(
            index=1,
            segments=[
                _seg(1, 1, "「你来了。」", SegmentType.DIALOGUE),
                _seg(1, 2, "「是的。」", SegmentType.DIALOGUE),
            ],
        ),
        Chapter(
            index=2,
            segments=[_seg(2, 1, "明月几时有。", SegmentType.POEM)],
        ),
        Chapter(
            index=3,
            segments=[
                _seg(3, 1, "林黛玉来到洛阳城，见到青云宗的长老。"),
                _seg(3, 2, "洛阳城很热闹。"),
            ],
        ),
        Chapter(index=4, segments=[_seg(4, 1, "他走了。")]),
    ]
    return Work(id="w1", title="T", chapters=chapters)


def _index() -> AliasIndex:
    return AliasIndex(
        [("林黛玉", "e1"), ("洛阳城", "e2"), ("青云宗", "e3"), ("长老", "e3")]
    )


def test_segment_strata_classification() -> None:
    assert bench.segment_stratum(_seg(1, 1, "x", SegmentType.DIALOGUE), 0) == "dialogue"
    assert bench.segment_stratum(_seg(2, 1, "x", SegmentType.POEM), 0) == "poetry"
    assert bench.segment_stratum(_seg(2, 1, "x", SegmentType.SYSTEM), 0) == "system"
    assert bench.segment_stratum(_seg(4, 1, "x"), 0) == "action"
    assert bench.segment_stratum(_seg(4, 1, "x"), bench.LORE_MENTION_THRESHOLD) == "lore"


def test_sample_stratified_covers_rare_strata() -> None:
    """Le tirage couvre les strates rares (poésie) avant les strates communes."""
    work = _work()
    sampled, strata = bench.sample_stratified(work, _index(), 3)
    indices = {c.index for c in sampled.chapters}
    assert 2 in indices, "chapitre de poésie couvert"
    assert 1 in indices, "chapitre de dialogues couvert"
    assert len(sampled.chapters) == 3
    assert strata.get("poetry") == 1
    assert strata.get("dialogue") == 2
    assert sum(strata.values()) == 5, "strates comptées sur les segments de l'échantillon"


def test_sample_stratified_lore_vs_action() -> None:
    work = _work()
    sampled, strata = bench.sample_stratified(work, _index(), 4)
    assert {c.index for c in sampled.chapters} == {1, 2, 3, 4}
    # Ch.3 : narration dense en entités → lore ; narration nue → action.
    assert strata.get("lore") == 1
    assert strata.get("action") == 2


def test_sample_stratified_small_work_returns_all() -> None:
    work = _work()
    sampled, strata = bench.sample_stratified(work, _index(), 10)
    assert len(sampled.chapters) == 4
    assert sum(strata.values()) == 6


def test_alloc_quotas_is_integer_partition() -> None:
    quotas = bench._alloc_quotas({"dialogue": 5, "action": 3, "poetry": 1, "system": 0, "lore": 1}, 4)
    assert sum(quotas.values()) == 4
    assert quotas["dialogue"] == 2
    assert quotas["poetry"] + quotas["lore"] == 1, "reste attribué à une strate rare"
    assert quotas["system"] == 0


def test_sample_stratified_window_is_contiguous() -> None:
    """L'échantillon est une fenêtre **contiguë** (continuité narrative).

    Même quand la poésie (strate rare) est isolée en fin d'œuvre, la fenêtre ne
    se disloque pas : la continuité (résumé précédent, dernières lignes
    traduites) prime — arbitrage documenté dans `sample_stratified`.
    """
    chapters = [
        Chapter(index=1, segments=[_seg(1, 1, "「你好。」", SegmentType.DIALOGUE)]),
        Chapter(index=2, segments=[_seg(2, 1, "他走了。")]),
        Chapter(index=3, segments=[_seg(3, 1, "天很蓝。")]),
        Chapter(index=4, segments=[_seg(4, 1, "路很长。")]),
        Chapter(index=5, segments=[_seg(5, 1, "风很冷。")]),
        Chapter(index=6, segments=[_seg(6, 1, "明月几时有。", SegmentType.POEM)]),
    ]
    work = Work(id="w1", title="T", chapters=chapters)
    sampled, _strata = bench.sample_stratified(work, AliasIndex([]), 3)
    indices = [c.index for c in sampled.chapters]
    assert indices == list(range(indices[0], indices[0] + 3)), "fenêtre contiguë"
    assert len(indices) == 3
    # Déterministe : deux tirages identiques.
    again, _ = bench.sample_stratified(work, AliasIndex([]), 3)
    assert [c.index for c in again.chapters] == indices


def test_probe_segments_spreads_across_chapters() -> None:
    """Les sondes se répartissent sur les chapitres (pas les premiers segments)."""
    chapters = [
        Chapter(
            index=i,
            segments=[
                _seg(i, 1, "「林黛玉说话。」", SegmentType.DIALOGUE),
                _seg(i, 2, "林黛玉来了。"),
                _seg(i, 3, "洛阳城很大。"),
            ],
        )
        for i in (1, 2, 3)
    ]
    work = Work(id="w1", title="T", chapters=chapters)
    probes = bench._probe_segments(work, _index(), 3)
    assert [p.chapter_index for p in probes] == [1, 2, 3], "un segment par chapitre et par tour"
    # La strate la plus rare de l'échantillon (dialogue) passe en premier.
    assert all(p.type == SegmentType.DIALOGUE for p in probes)
    wider = bench._probe_segments(work, _index(), 5)
    assert len(wider) == 5
    assert [p.chapter_index for p in wider[:3]] == [1, 2, 3]
    assert wider == bench._probe_segments(work, _index(), 5), "déterministe"
    assert bench._probe_segments(work, _index(), 0) == []


def test_bench_result_warnings_empty_sample() -> None:
    result = bench.BenchResult(
        work_id="w",
        chapters_tested=0,
        total_chapters=3,
        segments_tested=0,
        accepted=0,
        flagged=0,
        repairs=0,
        llm_calls=0,
        input_tokens=0,
        output_tokens=0,
        cost_usd=0.0,
        duration_s=0.0,
        type_distribution={},
        strata={},
        est_cost_usd=0.0,
        est_duration_s=0.0,
        est_llm_calls=0,
    )
    assert result.warnings() == ["aucun chapitre échantillonné : extrapolation non fiable"]


def test_bench_result_from_dict_round_trip() -> None:
    """`from_dict(as_dict())` restitue le bilan (job `bench` relu par la CLI).

    Les tuples du rapport de contamination reviennent de `jobs.result` en listes
    (JSON) : la relecture les reconvertit ; les `warnings` sont recalculés.
    """
    result = bench.BenchResult(
        work_id="w",
        chapters_tested=2,
        total_chapters=3,
        segments_tested=4,
        accepted=3,
        flagged=1,
        repairs=1,
        llm_calls=5,
        input_tokens=100,
        output_tokens=50,
        cost_usd=0.25,
        duration_s=12.5,
        type_distribution={"dialogue": 3},
        strata={"dialogue": 3},
        est_cost_usd=0.5,
        est_duration_s=25.0,
        est_llm_calls=10,
        contamination=ContaminationReport(
            segments_probed=5,
            substitution_drop=0.4,
            reconstruction_score=0.2,
            reconstructed_names=("林黛玉",),
            is_witness=True,
            warnings=("alerte",),
        ),
        is_witness=True,
        probe_llm_calls=2,
        probe_cost_usd=0.05,
    )
    restored = bench.BenchResult.from_dict(result.as_dict())
    assert restored == result
    assert restored.summary() == result.summary()
    assert restored.contamination is not None
    assert isinstance(restored.contamination.reconstructed_names, tuple)
    assert isinstance(restored.contamination.warnings, tuple)


# ---------------------------------------------------------------------------
# `run_bench` complet avec passerelle stub (trous du test unitaire, écart 6).
# ---------------------------------------------------------------------------


def _bench_work() -> Work:
    """4 chapitres × 2 segments, une entité par chapitre (sondes possibles partout)."""
    chapters = [
        Chapter(
            index=i,
            segments=[
                _seg(i, 1, "林黛玉来了。"),
                _seg(i, 2, "天很蓝。"),
            ],
        )
        for i in (1, 2, 3, 4)
    ]
    return Work(id="w1", title="T", chapters=chapters)


async def _seed(session: AsyncSession, work: Work) -> None:
    """Œuvre + bible minimale (entités, alias, décisions) sans pré-passe LLM."""
    await persist.save_work(session, work)
    session.add(
        orm.Entity(id="e1", work_id=work.id, type="character", canonical_form="林黛玉", first_chapter=1)
    )
    session.add(
        orm.Entity(id="e2", work_id=work.id, type="place", canonical_form="洛阳城", first_chapter=1)
    )
    session.add(orm.Alias(entity_id="e1", alias_form="林黛玉"))
    session.add(orm.Alias(entity_id="e2", alias_form="洛阳城"))
    session.add(orm.TermDecision(entity_id="e1", target_form="Lin Daiyu", version=1))
    session.add(orm.TermDecision(entity_id="e2", target_form="Luoyang", version=1))
    await session.commit()


def _settings(tmp_path: Path) -> Settings:
    return Settings(prompts_dir=REPO_ROOT / "prompts", artifacts_dir=tmp_path / "artifacts")


def _handler(model: str, body: dict) -> str:
    """Stub pipeline + sondes : la branche masquée renvoie un nom reconstruit.

    Réponse **différente** selon que l'entrée de sonde est masquée ou non : le
    score de reconstruction n'est pas tautologique (une régression du masquage
    le ramènerait à 0).
    """
    system = body["messages"][0]["content"]
    user = body["messages"][1]["content"]
    if "Analyse la scène de la fenêtre source" in user:
        return json.dumps(
            {"register": "neutre", "speakers": [], "implicits": [], "references": [], "risk_segments": []},
            ensure_ascii=False,
        )
    if "Balayage delta" in system:
        return json.dumps({"entities": []}, ensure_ascii=False)
    if "Traduis la fenêtre source" in user:
        translations = [
            {"id": seg_id, "target": "Lin Daiyu vint." if "林黛玉" in source else "Il vint."}
            for seg_id, source in re.findall(r"\[(w1\.c\d+\.p\d+)(?:\|[^\]]+)?\]\s*(.+)", user)
        ]
        return json.dumps({"translations": translations}, ensure_ascii=False)
    if "Évalue la traduction candidate avec la grille MQM" in user:
        return json.dumps({"issues": [], "confidence": 0.9, "notes": "ok"}, ensure_ascii=False)
    if "Réparation ciblée" in system:
        seg_ids = re.findall(r"\[(w1\.c\d+\.p\d+)\]", user)
        return json.dumps(
            {"translations": [{"id": sid, "target": f"Lin Daiyu {sid}"} for sid in seg_ids]},
            ensure_ascii=False,
        )
    if "sans contexte d'œuvre" in system:
        if "correcteur bilingue" in system:
            conf = 0.5 if any(p in user for p in pseudonyms_for("zh-s")) else 0.9
            return json.dumps({"issues": [], "confidence": conf, "notes": "ok"}, ensure_ascii=False)
        if get_profile("zh-s").name_mask in user:
            return "Lin Daiyu vint."
        return "Il vint."
    raise AssertionError(f"prompt inattendu : {system[:80]}")


async def test_run_bench_excludes_probe_cost_from_extrapolation(
    engine, tmp_path: Path
) -> None:
    """Écart 1 : les sondes ne polluent ni `cost_usd`, ni `est_cost_usd`/`est_llm_calls`."""
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    async with session_factory() as session:
        work = _bench_work()
        await _seed(session, work)
        gateway = build_stub_gateway(
            session, make_transport(_handler, cost=2e-5), tmp_path / "art", run_id="bench-w1"
        )
        result = await bench.run_bench(
            session,
            session_factory,
            work,
            gateway,
            _settings(tmp_path),
            default_models(),
            sample_size=2,
            probe_size=1,
        )
        await session.commit()

        total_calls = (
            await session.execute(select(func.count(orm.LlmCall.id)))
        ).scalar_one()
        total_cost = float(
            (
                await session.execute(select(func.coalesce(func.sum(orm.LlmCall.cost_usd), 0.0)))
            ).scalar_one()
        )

        assert result.chapters_tested == 2
        assert result.total_chapters == 4
        assert result.probe_llm_calls == 5, "1 sonde = 3 traductions + 2 jugements"
        assert result.llm_calls + result.probe_llm_calls == total_calls
        assert result.probe_cost_usd > 0.0
        assert result.cost_usd + result.probe_cost_usd == pytest.approx(total_cost)
        scale = 2.0
        assert result.est_cost_usd == pytest.approx(result.cost_usd * scale)
        assert result.est_llm_calls == round(result.llm_calls * scale)
        assert result.est_cost_usd < total_cost * scale, (
            "l'extrapolation ne doit pas intégrer le coût des sondes"
        )
        assert result.duration_s >= 0.0
        assert result.input_tokens == result.llm_calls * 10
        assert result.output_tokens == result.llm_calls * 5


async def test_run_bench_contamination_wiring_and_summary(
    engine, tmp_path: Path
) -> None:
    """Câblage des sondes dans `run_bench` + `warnings()`/`summary()`."""
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    async with session_factory() as session:
        work = _bench_work()
        await _seed(session, work)
        gateway = build_stub_gateway(
            session, make_transport(_handler, cost=2e-5), tmp_path / "art", run_id="bench-w1"
        )
        result = await bench.run_bench(
            session,
            session_factory,
            work,
            gateway,
            _settings(tmp_path),
            default_models(),
            sample_size=2,
            probe_size=1,
            is_witness=False,
        )
        await session.commit()

        assert result.contamination is not None
        assert result.contamination.segments_probed == 1
        assert result.contamination.substitution_drop == pytest.approx(0.4)
        assert result.contamination.reconstruction_score == 1.0
        assert result.contamination.reconstructed_names == ("Lin Daiyu",)
        assert result.strata == {"action": 4}
        assert result.type_distribution == {"narration": 4}

        warnings = result.warnings()
        assert any("œuvre non déclarée témoin" in w for w in warnings)
        assert any("mémorisation" in w for w in warnings)

        summary = result.summary()
        assert "banc d'essai : 2/4 chapitres" in summary
        assert "contamination : 1 sondes" in summary
        assert "coût des sondes (hors extrapolation)" in summary
        assert "extrapolation (4 chap.)" in summary
        assert "strates : action=4" in summary


async def test_run_bench_progress_per_phase(engine, tmp_path: Path) -> None:
    """W6 fine : le banc expose sa progression (échantillon, traduction, sondes, extrapolation)."""
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    events: list[dict] = []

    async def collect(event: dict) -> None:
        events.append(event)

    async with session_factory() as session:
        work = _bench_work()
        await _seed(session, work)
        gateway = build_stub_gateway(
            session, make_transport(_handler, cost=2e-5), tmp_path / "art", run_id="bench-w1"
        )
        await bench.run_bench(
            session,
            session_factory,
            work,
            gateway,
            _settings(tmp_path),
            default_models(),
            sample_size=2,
            probe_size=1,
            progress=collect,
        )
        await session.commit()

    for phase in ("échantillon", "sondes de contamination", "extrapolation"):
        seg = [e for e in events if e["phase"] == phase]
        assert [e["current"] for e in seg] == [0, 1], phase
    # La progression de traduction de l'échantillon est relaissée telle quelle.
    trad = [e for e in events if e["phase"] == "traduction"]
    assert trad, "progression de traduction de l'échantillon absente"
    assert all(e["total"] == 2 for e in trad), "échelle = les 2 chapitres échantillonnés"
    assert any(e["phase"] == "qa" for e in events)
