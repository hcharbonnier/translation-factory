"""Tests Stage 1 : hypothèses minimales, arbitrage, sélection d'échantillon."""

from __future__ import annotations

import json

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from factory.db.orm import Chapter as ChapterRow
from factory.db.orm import QaResult, Translation
from factory.db.orm import Segment as SegmentRow
from factory.db.orm import Work as WorkRow
from factory.evaluation import repair_eval as stage1
from factory.evaluation.annotation import split_for
from factory.models.bible import Bible, SegmentRisk
from factory.models.ir import Chapter, Segment, Work
from factory.models.qa import QaIssue


def _issue(category: str, severity: str, segment_id: str = "w1.c0001.p00001") -> QaIssue:
    return QaIssue(
        segment_id=segment_id,
        category=category,
        severity=severity,
        description="x",
    )


def test_hypothesis_verdicts_are_mechanical() -> None:
    verdicts = stage1.hypothesis_verdicts(
        [_issue("accuracy", "major"), _issue("locale_convention", "minor")]
    )
    assert verdicts.h1_sens is False
    assert verdicts.h2_terminologie is True
    assert verdicts.h3_fluidite is True
    assert verdicts.h4_ponctuation is True, "barre `major` : un minor ne rompt pas un test"
    assert verdicts.all_passed is False
    assert stage1.hypothesis_verdicts(
        [_issue("fluency", "minor")]
    ).all_passed, "minor signalé mais non rejectant (E.17.4 bis révisé le 29/10)"
    assert not stage1.hypothesis_verdicts([_issue("fluency", "critical")]).all_passed


def test_strict_bar_keeps_minor_as_comparative_measure() -> None:
    strict = stage1.hypothesis_verdicts_strict([_issue("fluency", "minor")])
    assert strict.h3_fluidite is False
    assert stage1.hypothesis_verdicts([_issue("fluency", "minor")]).all_passed


def test_hypothesis_verdicts_ignore_cosmetic_and_untested_axes() -> None:
    assert stage1.hypothesis_verdicts(
        [_issue("accuracy", "cosmetic")]
    ).all_passed, "cosmetic est négligeable (judge.md) : ne rompt pas une hypothèse"
    assert stage1.hypothesis_verdicts(
        [_issue("style", "critical"), _issue("audience", "major")]
    ).all_passed, "style/audience ne portent aucun test minimal (consignés seulement)"


def test_e6_verdict_follows_judge_md_bar() -> None:
    assert stage1.e6_verdict([]) == "accepted"
    assert stage1.e6_verdict([_issue("accuracy", "cosmetic")]) == "accepted"
    assert stage1.e6_verdict([_issue("fluency", "minor")]) == "flagged"
    assert stage1.e6_verdict(
        [_issue("fluency", "minor"), _issue("terminology", "major")]
    ) == "repair"
    assert stage1.e6_verdict([_issue("accuracy", "critical")]) == "repair"


def _score(candidate: str, rejected: bool, severity: int) -> stage1.CandidateScore:
    return stage1.CandidateScore(
        candidate=candidate,  # type: ignore[arg-type]
        text="t",
        rejected=rejected,
        severity_score=severity,
    )


def test_compute_arbitration_paired_and_recommendation() -> None:
    sample = [
        stage1.SegmentEval(
            segment_id=f"w1.c0001.p{i:05d}",
            chapter_index=1,
            split="dev",
            segment_type="dialogue",
            pool="hard",
            source="s",
            candidates={
                "current": _score("current", True, 5),
                "repair": _score("repair", rejected, severity),
                "retranslation": _score("retranslation", r_rejected, r_severity),
            },
        )
        for i, (rejected, severity, r_rejected, r_severity) in enumerate(
            [(False, 1, True, 4), (False, 2, False, 3), (True, 6, True, 6)], start=1
        )
    ]
    arbitration = stage1.compute_arbitration(sample)
    paired = arbitration["paired_repair_vs_retranslation"]
    assert paired["repair_wins"] == 2
    assert paired["retranslation_wins"] == 0
    assert paired["ties"] == 1
    assert arbitration["recommendation"].startswith("réparation ciblée")
    assert arbitration["per_route"]["repair"]["rejected"] == 1
    assert arbitration["per_route"]["repair"]["rejection_rate"] == pytest.approx(
        1 / 3, abs=1e-3
    )


def _work(chapter_indices: list[int]) -> Work:
    return Work(
        id="w1",
        title="Œuvre",
        source_language="zh-s",
        target_language="fr",
        chapters=[
            Chapter(
                index=chapter_index,
                title=f"c{chapter_index}",
                char_count=10,
                segments=[
                    Segment(
                        id=f"w1.c{chapter_index:04d}.p00001",
                        chapter_index=chapter_index,
                        index=1,
                        source_text=f"source {chapter_index}",
                        source_hash="h" * 64,
                        char_count=8,
                        type="dialogue",
                    )
                ],
            )
            for chapter_index in chapter_indices
        ],
    )


async def _seed_orm_rows(session: AsyncSession, chapter_indices: list[int]) -> None:
    """Lignes ORM minimales (FK `translations.segment_id` → `segments.id`)."""
    session.add(WorkRow(id="w1", title="Œuvre", source_language="zh-s", target_language="fr"))
    for chapter_index in chapter_indices:
        session.add(ChapterRow(id=f"w1.c{chapter_index:04d}", work_id="w1", index=chapter_index))
    await session.flush()
    for chapter_index in chapter_indices:
        session.add(
            SegmentRow(
                id=f"w1.c{chapter_index:04d}.p00001",
                chapter_id=f"w1.c{chapter_index:04d}",
                index=1,
                source_text=f"source {chapter_index}",
                source_hash="h" * 64,
                char_count=8,
                type="dialogue",
            )
        )
    await session.flush()


async def _seed_translation(session: AsyncSession, seg_id: str, judge: dict | None) -> None:
    session.add(
        Translation(
            segment_id=seg_id,
            attempt=1,
            texte=f"cible {seg_id}",
            context_hash="c" * 64,
            idempotency_key=f"k-{seg_id}",
            status="accepted",
        )
    )
    await session.flush()
    if judge is not None:
        row = (
            await session.execute(
                select(Translation).where(Translation.segment_id == seg_id)
            )
        ).scalars().first()
        assert row is not None
        # Encodage double volontaire (format applicatif historique) : le lecteur
        # doit le tolérer (`_decode_payload`).
        session.add(
            QaResult(
                translation_id=row.id,
                kind="judge",
                checks=json.dumps(json.dumps(judge)),
                score=0.5,
                verdict="flagged",
                judge_model="m/judge",
            )
        )
    await session.flush()


async def test_select_sample_refuses_single_fold_sample(session: AsyncSession) -> None:
    await session.commit()
    work = _work([1])
    bible = Bible(
        work_id="w1",
        version=1,
        risks=[
            SegmentRisk(
                segment_id="w1.c0001.p00001", note="chengyu", chapter_index=1
            )
        ],
    )
    await _seed_orm_rows(session, [1])
    await _seed_translation(
        session,
        "w1.c0001.p00001",
        {
            "issues": [
                {
                    "segment_id": "w1.c0001.p00001",
                    "category": "accuracy",
                    "severity": "major",
                    "description": "sens",
                }
            ],
            "confidence": 0.5,
        },
    )
    await session.commit()
    with pytest.raises(ValueError, match="déséquilibré"):
        await stage1.select_sample(session, work, bible, size=50)


async def test_select_sample_round_robin_pools_excludes_trivial(
    session: AsyncSession,
) -> None:
    await session.commit()
    assert [split_for(f"w1.c{i:04d}") for i in (1, 2, 3, 5, 6, 7)] == [
        "dev",
        "dev",
        "dev",
        "test",
        "test",
        "test",
    ], "hypothèse de pli du jeu de test — la règle sha256 est figée (pré-enregistrée)"
    work = _work([1, 2, 3, 5, 6, 7, 8])
    culture_ids = [f"w1.c{i:04d}.p00001" for i in (1, 2, 3)]
    hard_ids = [f"w1.c{i:04d}.p00001" for i in (5, 6, 7)]
    trivial_id = "w1.c0008.p00001"
    await _seed_orm_rows(session, [1, 2, 3, 5, 6, 7, 8])
    bible = Bible(
        work_id="w1",
        version=1,
        risks=[
            SegmentRisk(
                segment_id=seg_id,
                note="culture",
                chapter_index=int(seg_id.split(".")[1][1:]),
            )
            for seg_id in culture_ids
        ],
    )
    for seg_id in culture_ids:
        await _seed_translation(session, seg_id, None)
    for seg_id in hard_ids:
        await _seed_translation(
            session,
            seg_id,
            {
                "issues": [
                    {
                        "segment_id": seg_id,
                        "category": "fluency",
                        "severity": "minor",
                        "description": "d",
                    }
                ],
                "confidence": 0.8,
            },
        )
    await _seed_translation(session, trivial_id, {"issues": [], "confidence": 0.95})
    await session.commit()
    sample = await stage1.select_sample(session, work, bible, size=6)
    assert [s.segment_id for s in sample] == [
        culture_ids[0],
        hard_ids[0],
        culture_ids[1],
        hard_ids[1],
        culture_ids[2],
        hard_ids[2],
    ], "aller-retour culture/hard, ordre déterministe par pool"
    assert trivial_id not in [s.segment_id for s in sample], "triviaux exclus"
    assert [s.pool for s in sample] == ["culture", "hard"] * 3
    assert [s.split for s in sample] == ["dev", "test"] * 3
    again = await stage1.select_sample(session, work, bible, size=6)
    assert [s.segment_id for s in again] == [s.segment_id for s in sample], "déterministe"
