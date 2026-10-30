"""Tests V-16 : feuille d'annotation aveugle + fusion au format `calibrate`."""

from __future__ import annotations

import json

import pytest
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from factory.db.orm import Chapter, QaResult, Segment, Translation
from factory.db.orm import Work as WorkRow
from factory.evaluation import annotation as ann
from factory.evaluation.calibration import load_annotations


async def _seed(session: AsyncSession) -> None:
    session.add(
        WorkRow(id="w1", title="Œuvre", source_language="zh-s", target_language="fr")
    )
    for chapter_index in (1, 2, 3, 4):
        session.add(
            Chapter(id=f"w1.c{chapter_index:04d}", work_id="w1", index=chapter_index)
        )
    await session.flush()
    types = ["dialogue", "narration", "poem", "system", "author_note"]
    for chapter_index in (1, 2, 3, 4):
        for seg_index in range(1, 6):
            seg_id = f"w1.c{chapter_index:04d}.p{seg_index:05d}"
            session.add(
                Segment(
                    id=seg_id,
                    chapter_id=f"w1.c{chapter_index:04d}",
                    index=seg_index,
                    source_text=f"source {seg_index}",
                    source_hash="h" * 64,
                    char_count=8,
                    type=types[seg_index - 1],
                )
            )
            if seg_index == 5:
                continue  # author_note : hors feuille
            session.add(
                Translation(
                    segment_id=seg_id,
                    attempt=1,
                    texte=f"cible {seg_index}",
                    context_hash="c" * 64,
                    idempotency_key=f"k-{seg_id}",
                    model="m/translator",
                    status="accepted",
                )
            )
    # Segment sans ligne publiée : jamais annotable.
    session.add(
        Segment(
            id="w1.c0001.p00099",
            chapter_id="w1.c0001",
            index=99,
            source_text="source muette",
            source_hash="h" * 64,
            char_count=8,
            type="narration",
        )
    )
    await session.flush()


async def _seed_window_qa(
    session: AsyncSession,
    anchor_segment_id: str,
    issue_segment_ids: list[str],
    *,
    legacy: bool = False,
    failing_suspects: list[str] | None = None,
) -> None:
    """Paire QA **de fenêtre** ancrée sur `anchor_segment_id` (convention `_persist_qa`).

    Le payload du juge porte les issues de toute la fenêtre (par `segment_id`) ;
    `failing_suspects` nomme les segments suspects d'un contrôle en échec
    (`blocking`), les autres contrôles restant sans suspect.
    """
    row = (
        await session.execute(
            select(Translation).where(Translation.segment_id == anchor_segment_id)
        )
    ).scalars().first()
    assert row is not None
    judge_payload = {
        "passes": [],
        "issues": [
            {
                "segment_id": sid,
                "category": "accuracy",
                "severity": "major",
                "description": "sens inversé",
            }
            for sid in issue_segment_ids
        ],
        "confidence": 0.42,
        "notes": "note du juge",
    }
    checks_payload = [
        {
            "name": "alignment",
            "passed": True,
            "details": None,
            "segment_ids": [],
            "severity": "blocking",
        },
        {
            "name": "copy_of_source",
            "passed": False,
            "details": None,
            "segment_ids": list(failing_suspects or []),
            "severity": "blocking",
        },
    ]
    # Stockage double-encodé (format applicatif historique) si `legacy`.
    encode = (lambda v: json.dumps(json.dumps(v))) if legacy else (lambda v: json.dumps(v))
    session.add(
        QaResult(
            translation_id=row.id,
            kind="judge",
            checks=encode(judge_payload),
            score=0.5,
            verdict="flagged",
            judge_model="m/judge",
        )
    )
    session.add(
        QaResult(
            translation_id=row.id,
            kind="deterministic",
            checks=encode(checks_payload),
            verdict="accepted",
        )
    )
    await session.flush()


def test_split_for_is_deterministic_chapter_level() -> None:
    assert ann.split_for("w1.c0001") == ann.split_for("w1.c0001")
    splits = {ann.split_for(f"w1.c{i:04d}") for i in range(20)}
    assert splits == {"dev", "test"}, "les deux plis existent sur 20 chapitres"


def test_loads_sheet_is_strict_and_roundtrips(tmp_path) -> None:
    row = ann.SheetRow(
        segment_id="w1.c0001.p00001",
        split="dev",
        segment_type="dialogue",
        source="source",
        target="cible",
    )
    path = ann.write_sheet([row], tmp_path / "sheet.jsonl")
    loaded = ann.load_sheet(path)
    assert loaded == [row]
    with pytest.raises(ann.AnnotationError, match="inconnue"):
        ann.loads_sheet(
            json.dumps(
                {"segment_id": "s1", "split": "dev", "issues": [], "confidence": 0.1}
            )
        )
    with pytest.raises(ann.AnnotationError, match="split"):
        ann.loads_sheet(json.dumps({"segment_id": "s1", "split": "maybe"}))
    with pytest.raises(ann.AnnotationError, match="segment_id"):
        ann.loads_sheet(json.dumps({"split": "dev"}))
    with pytest.raises(ann.AnnotationError, match="human"):
        ann.loads_sheet(
            json.dumps({"segment_id": "s1", "split": "dev", "human": ["accepted"]})
        )
    with pytest.raises(ann.AnnotationError, match="notes"):
        ann.loads_sheet(
            json.dumps({"segment_id": "s1", "split": "dev", "notes": {"x": 1}})
        )


async def test_export_sheet_is_blind_stratified_and_split_fixed(session: AsyncSession) -> None:
    await _seed(session)
    first = await ann.export_sheet(session, "w1", sample_size=8)
    second = await ann.export_sheet(session, "w1", sample_size=8)
    assert [r.segment_id for r in first] == [r.segment_id for r in second], (
        "échantillonnage déterministe (jamais de RNG)"
    )
    assert len(first) == 8
    assert all(r.human is None for r in first), "feuille vierge : décision humaine à remplir"
    assert all(set(r.to_dict()) == ann.SHEET_FIELDS for r in first), (
        "aucun signal machine dans la feuille (aveuglement)"
    )
    assert {r.split for r in first} <= {"dev", "test"}
    assert all(r.split == ann.split_for(r.segment_id[:8]) for r in first)
    covered = {r.segment_type for r in first}
    assert "dialogue" in covered and "poem" in covered, "chaque strate reste représentée"
    assert all(r.segment_type != "author_note" for r in first)
    ids = {r.segment_id for r in first}
    assert "w1.c0001.p00099" not in ids, "jamais un segment sans ligne publiée"


async def test_merge_annotations_builds_calibrate_rows(
    session: AsyncSession, tmp_path
) -> None:
    await _seed(session)
    # QA de fenêtre (convention `_persist_qa`) : ancrée sur p00001, issues des
    # deux segments, contrôle en échec qui ne suspecte que p00002.
    await _seed_window_qa(
        session,
        "w1.c0001.p00001",
        ["w1.c0001.p00001", "w1.c0001.p00002"],
        legacy=True,
        failing_suspects=["w1.c0001.p00002"],
    )
    rows = await ann.export_sheet(session, "w1", sample_size=16)
    filled = [
        ann.SheetRow(
            segment_id=r.segment_id,
            split=r.split,
            segment_type=r.segment_type,
            source=r.source,
            target=r.target,
            human="flagged",
            notes="note de travail",
        )
        for r in rows
        if r.segment_id in ("w1.c0001.p00001", "w1.c0001.p00002")
    ]
    merged = await ann.merge_annotations(session, "w1", filled)
    by_id = {row["segment_id"]: row for row in merged["dev"] + merged["test"]}
    assert set(by_id) == {"w1.c0001.p00001", "w1.c0001.p00002"}
    first, second = by_id["w1.c0001.p00001"], by_id["w1.c0001.p00002"]
    for row in (first, second):
        assert set(row) == {
            "segment_id", "human", "issues", "confidence", "notes", "checks", "passes",
        }
        assert row["passes"] == [], "passes V-8 portées par la fusion (vides ici)"
        assert row["human"] == "flagged"
        assert row["confidence"] == 0.42
        assert row["notes"] == "note du juge", "c'est le notes du juge qui porte ce champ"
    assert [i["segment_id"] for i in first["issues"]] == ["w1.c0001.p00001"], (
        "B-3 : les issues de l'enveloppe de fenêtre sont restreintes au segment"
    )
    assert [i["segment_id"] for i in second["issues"]] == ["w1.c0001.p00002"]
    assert [c["name"] for c in first["checks"]] == ["alignment"], (
        "un contrôle qui ne suspecte que p00002 ne doute pas de p00001"
    )
    assert [c["name"] for c in second["checks"]] == ["alignment", "copy_of_source"]
    dev_path, test_path = ann.write_calibrate(merged, tmp_path, "w1")
    for path in (dev_path, test_path):
        data = path.read_text(encoding="utf-8")
        if data.strip():
            parsed = load_annotations(path)
            assert parsed, "format `calibrate` lisible par le chargeur de référence"


async def test_merge_reads_own_qa_when_contexts_differ(session: AsyncSession) -> None:
    """Conventions `evaluate_candidate` : QA propre à la ligne, contextes distincts."""
    await _seed(session)
    for seg_id, context_hash in (
        ("w1.c0001.p00001", "a" * 64),
        ("w1.c0001.p00002", "b" * 64),
    ):
        await session.execute(
            update(Translation)
            .where(Translation.segment_id == seg_id)
            .values(context_hash=context_hash)
        )
        await session.flush()
        await _seed_window_qa(session, seg_id, [seg_id], legacy=False)
    rows = await ann.export_sheet(session, "w1", sample_size=16)
    filled = [
        ann.SheetRow(
            segment_id=r.segment_id,
            split=r.split,
            segment_type=r.segment_type,
            source=r.source,
            target=r.target,
            human="accepted",
        )
        for r in rows
        if r.segment_id in ("w1.c0001.p00001", "w1.c0001.p00002")
    ]
    merged = await ann.merge_annotations(session, "w1", filled)
    by_id = {row["segment_id"]: row for row in merged["dev"] + merged["test"]}
    for seg_id in ("w1.c0001.p00001", "w1.c0001.p00002"):
        row = by_id[seg_id]
        assert [i["segment_id"] for i in row["issues"]] == [seg_id]
        assert row["confidence"] == 0.42


async def test_merge_refuses_invalid_human_and_wrong_split(session: AsyncSession) -> None:
    await _seed(session)
    rows = await ann.export_sheet(session, "w1", sample_size=4)
    base = rows[0]
    with pytest.raises(ann.AnnotationError, match="invalide"):
        await ann.merge_annotations(
            session,
            "w1",
            [ann.SheetRow(**{**base.to_dict(), "human": "maybe"})],
        )
    wrong_split = "test" if base.split == "dev" else "dev"
    with pytest.raises(ann.AnnotationError, match="contredit"):
        await ann.merge_annotations(
            session,
            "w1",
            [ann.SheetRow(**{**base.to_dict(), "split": wrong_split, "human": "accepted"})],
        )
    with pytest.raises(ann.AnnotationError, match="sans décision"):
        await ann.merge_annotations(session, "w1", [base])


async def test_merge_refuses_stale_sheet_after_republish(session: AsyncSession) -> None:
    """Jamais de ré-appariement : une republication entre export et fusion est refusée."""
    await _seed(session)
    rows = await ann.export_sheet(session, "w1", sample_size=4)
    base = rows[0]
    filled = [ann.SheetRow(**{**base.to_dict(), "human": "accepted"})]
    await session.execute(
        update(Translation)
        .where(Translation.segment_id == base.segment_id)
        .values(texte="texte republié après l'export")
    )
    await session.flush()
    with pytest.raises(ann.AnnotationError, match="changé"):
        await ann.merge_annotations(session, "w1", filled)
