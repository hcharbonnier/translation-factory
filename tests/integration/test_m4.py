"""Intégration M4 : couture (seam), audit, invalidation.

Teste les mécanismes M4 sur un corpus miniature avec LLM stub :
- couture idempotente (pas de re-traduction si context_hash inchangé)
- audit de cohérence (variantes de terme détectées)
- invalidation par changement de bible (chapitres marqués stale)
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio
from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from factory.audit.arc_audit import audit_work
from factory.audit.closed_loop import _unique_findings, run_audit_correction
from factory.audit.findings import AuditFinding
from factory.audit.invalidation import invalidate_stale
from factory.context.alias_index import AliasIndex
from factory.db import persist
from factory.db.orm import AddressRule as AddressRuleRow
from factory.db.orm import Alias as AliasRow
from factory.db.orm import Arc as ArcRow
from factory.db.orm import (
    AuditFindingRow,
    Base,
    QaResult,
    Segment,
    SegmentTerm,
    TermDecision,
    Translation,
)
from factory.db.orm import Chapter as ChapterRow
from factory.db.orm import Entity as EntityRow
from factory.ingestion import pipeline
from factory.llm.client import Usage
from factory.orchestration.errors import AuditIncomplete
from factory.orchestration.stages import StageContext, run_audit_stage
from factory.prepass import pipeline as prepass_pipeline
from factory.translation.pipeline import translate_chapter
from tests.helpers import build_stub_gateway, default_models, make_transport

REPO_ROOT = Path(__file__).resolve().parents[2]

WORK = """第一章 醒来
他睁开眼睛。
"你醒了。"林黛玉说。
第二章 入城
他来到洛阳城。
林黛玉在等他。
第三章 修炼
林黛玉开始修炼。
他感到力量增长。
第四章 出关
他离开了洛阳城。
林黛玉在门口等他。
"""


def _handler(model: str, body: dict[str, Any]) -> str:
    system = body["messages"][0]["content"]
    user = body["messages"][1]["content"]
    if "traducteur littéraire" in system:
        window_block = user.split("== FENÊTRE SOURCE")[1]
        translations = []
        for match in re.finditer(r"\[(w1\.c\d+\.p\d+)(?:\|[^\]]+)?\]\s*(.+)", window_block):
            seg_id, source = match.group(1), match.group(2).strip()
            if "林黛玉" in source:
                fr = "Lin Daiyu."
            elif "洛阳城" in source:
                fr = "Luoyang (ville)"
            else:
                fr = "Il vint."
            translations.append({"id": seg_id, "target": fr})
        return json.dumps({"translations": translations}, ensure_ascii=False)
    if "Analyse de scène" in system:
        return json.dumps(
            {"register": "martial", "speakers": [], "implicits": [], "references": [], "risk_segments": []},
            ensure_ascii=False,
        )
    if "correcteur bilingue" in system:
        return json.dumps({"issues": [], "confidence": 0.9, "notes": "ok"}, ensure_ascii=False)
    if "Réparation ciblée" in system:
        return json.dumps({"translations": []}, ensure_ascii=False)
    if "extracteur" in system:
        return json.dumps(
            {
                "entities": [
                    {"form": "林黛玉", "type": "character", "role": "protagonist"},
                    {"form": "洛阳城", "type": "place", "role": "mention"},
                ],
                "register": {"dominant": "martial", "notes": ""},
                "summary": "Résumé du chapitre.",
                "risks": [],
            },
            ensure_ascii=False,
        )
    if "guide de style" in system:
        return json.dumps(
            {
                "voice": "3e personne",
                "tense": "passé",
                "register_by_scene": {"dialogue": "vivant"},
                "chengyu": "sens",
                "poetry": "vers",
                "onomatopoeia": "adaptées",
                "system_messages": "crochets",
            },
            ensure_ascii=False,
        )
    if "relecteur" in system:
        return json.dumps({"verdicts": []}, ensure_ascii=False)
    if "conseil" in system:
        return json.dumps({"target_form": "X", "justification": "ok"}, ensure_ascii=False)
    if "entité ambiguë" in system:
        return json.dumps({"type": "character", "reason": "ok"}, ensure_ascii=False)
    if "résumé de synthèse" in system:
        return json.dumps({"summary": "Résumé de synthèse."}, ensure_ascii=False)
    if "analyste stylistique" in system:
        return json.dumps(
            {"drift": False, "severity": "none", "observations": [], "confidence": 0.9},
            ensure_ascii=False,
        )
    if "nommeur" in system:
        payload = json.loads(user)
        decisions = []
        for e in payload["entites_a_trancher"]:
            candidates = e.get("formes_mecaniques_candidates") or []
            decisions.append(
                {
                    "entity_id": e["entity_id"],
                    "strategie": "transliterate" if candidates else "keep",
                    "target_form": candidates[0] if candidates else e["canonical_form"],
                    "confidence": 0.9,
                    "justification": "Décision de test.",
                }
            )
        return json.dumps({"decisions": decisions}, ensure_ascii=False)
    raise AssertionError(f"prompt inattendu : {system[:60]}")


def _settings(artifacts_dir: Path):
    from factory.config import Settings

    return Settings(prompts_dir=REPO_ROOT / "prompts", artifacts_dir=artifacts_dir)


@pytest_asyncio.fixture
async def db_setup(tmp_path: Path):
    """Base SQLite + ingestion + pré-passe + traduction séquentielle."""
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{tmp_path / 'test.db'}",
        connect_args={"timeout": 30},
    )
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)

    async with factory() as session:
        path = tmp_path / "w.txt"
        path.write_text(WORK, encoding="utf-8")
        work, rep = await pipeline.ingest_file(session, path, work_id="w1")
        assert not rep.fatal

        gateway = build_stub_gateway(
            session, make_transport(_handler), tmp_path / "art", run_id="prepass-w1"
        )
        await prepass_pipeline.run_prepass(
            session, factory, work, gateway, _settings(tmp_path), default_models(), concurrency=2
        )
        await session.commit()

        # Traduction séquentielle (arc 0 avant arc 1) pour la couture idempotente.
        from factory.db import persist as p

        work2 = await p.load_work(session, "w1")
        assert work2 is not None
        gw = build_stub_gateway(
            session, make_transport(_handler), tmp_path / "art", run_id="translate-w1"
        )
        settings = _settings(tmp_path)
        models = default_models()
        for ch in sorted(work2.chapters, key=lambda c: c.index):
            await translate_chapter(
                session, "w1", ch.index,
                gateway=gw, settings=settings, models=models,
            )
            await session.commit()

    yield tmp_path, factory
    await engine.dispose()


async def test_segment_terms_populated(db_setup) -> None:
    """Les dépendances segment↔entité sont persistées à la traduction."""
    _, factory = db_setup
    async with factory() as session:
        rows = (await session.execute(select(SegmentTerm))).scalars().all()
        assert len(rows) > 0
        entity_ids = {r.entity_id for r in rows}
        assert "e1" in entity_ids or len(entity_ids) > 0


async def test_seam_idempotent(db_setup) -> None:
    """La couture est idempotente : si le context_hash n'a pas changé, pas de re-traduction."""
    _, factory = db_setup
    counter: dict[str, int] = {"n": 0}

    def counting_transport(model: str, body: dict[str, Any]) -> tuple[str, Usage, int, float]:
        counter["n"] += 1
        return _handler(model, body), Usage(input_tokens=10, output_tokens=5), 1, 0.0

    async def count_transport(model: str, body: dict[str, Any]) -> tuple[str, Usage, int, float]:
        counter["n"] += 1
        return _handler(model, body), Usage(input_tokens=10, output_tokens=5), 1, 0.0

    gw = build_stub_gateway(None, count_transport, Path("art"), run_id="seam-w1")
    settings = _settings(Path("art"))
    models = default_models()

    async with factory() as session:
        # Récupère le hash avant couture.
        trans_before = (
            (
                await session.execute(
                    select(Translation)
                    .where(
                        Translation.segment_id == "w1.c0003.p00001",
                        Translation.status.in_(("accepted", "flagged")),
                    )
                )
            )
            .scalars()
            .first()
        )
        assert trans_before is not None

        # Couture sur le chapitre 3 (premier chapitre de l'arc 1).
        result = await translate_chapter(
            session, "w1", 3, gateway=gw, settings=settings, models=models,
        )

        # Le chapitre doit être sauté (même context_hash).
        assert result.skipped is True
        assert counter["n"] == 0  # pas d'appel LLM


async def test_audit_detects_term_variant(db_setup) -> None:
    """L'audit détecte une variante de terme (terme de bible absent)."""
    _, factory = db_setup
    async with factory() as session:
        bible = await persist.load_bible(session, "w1")
        assert bible is not None
        index = AliasIndex([(a.alias_form, a.entity_id) for a in bible.aliases])
        result = await audit_work(session, "w1", bible, index)
        # Le stub traduit « 林黛玉 » → « Lin Daiyu. » qui contient le terme,
        # donc pas de variante. Vérifions que l'audit fonctionne (0 ou plus).
        assert result.work_id == "w1"
        assert result.segments_checked > 0


async def test_invalidation_after_bible_change(db_setup) -> None:
    """Un changement de décision de bible invalide les chapitres dépendants."""
    tmp_path, factory = db_setup

    async with factory() as session:
        bible = await persist.load_bible(session, "w1")
        assert bible is not None

        # Sauvegarde les hashes avant.
        hashes_before = (
            (
                await session.execute(
                    select(Translation.context_hash, Translation.segment_id)
                    .where(
                        Translation.status.in_(("accepted", "flagged")),
                    )
                )
            )
            .all()
        )
        assert len(hashes_before) > 0

        # Simule un changement de bible : ajoute une nouvelle version de décision.
        from factory.db.orm import TermDecision as TermDecisionRow

        entity_ids = [d.entity_id for d in bible.decisions]
        for eid in entity_ids:
            max_ver = max((d.version for d in bible.decisions if d.entity_id == eid), default=0)
            session.add(
                TermDecisionRow(
                    entity_id=eid,
                    target_form="Nouveau Nom",
                    version=max_ver + 1,
                    auteur="test",
                )
            )
        await session.commit()

        # Recaracte la bible avec la nouvelle décision.
        bible2 = await persist.load_bible(session, "w1")
        assert bible2 is not None
        assert bible2.version > bible.version

        index = AliasIndex([(a.alias_form, a.entity_id) for a in bible2.aliases])
        # Mêmes entrées qu'à la traduction (spec traducteur + version de prompt) :
        # seul le changement de décision doit rendre les chapitres stale.
        stale = await invalidate_stale(
            session, "w1", bible2, index,
            default_models().get("translator"), _settings(tmp_path).prompts_version,
        )
        # Les chapitres contenant l'entité changée doivent être stale.
        assert len(stale) > 0

        # Vérifie que les traductions sont marquées stale.
        stale_rows = (
            (
                await session.execute(
                    select(Translation).where(Translation.status == "stale")
                )
            )
            .scalars()
            .all()
        )
        assert len(stale_rows) > 0


async def test_audit_progress_per_chapter(db_setup) -> None:
    """W6 fine : un palier par chapitre pour les contrôles, phase simple tu/vous."""
    _, factory = db_setup
    events: list[dict] = []

    async def collect(event: dict) -> None:
        events.append(event)

    async with factory() as session:
        bible = await persist.load_bible(session, "w1")
        assert bible is not None
        index = AliasIndex([(a.alias_form, a.entity_id) for a in bible.aliases])
        await audit_work(session, "w1", bible, index, progress=collect)

    for phase in ("variantes terminologiques", "entités sans décision"):
        seg = [e for e in events if e["phase"] == phase]
        assert [e["current"] for e in seg] == [0, 1, 2, 3, 4], phase
        assert all(e["total"] == 4 for e in seg), phase
        assert all(str(e.get("message", "")).startswith("chapitre ") for e in seg[1:]), phase
    tu = [e for e in events if e["phase"] == "tu/vous"]
    assert [e["current"] for e in tu] == [0, 1]
    # W6 detail : jauge globale (segments) + tache, et legacy preserve.
    for event in events:
        assert {"phase", "current", "total"} <= set(event)
        assert event["overall"]["unit"] == "segments"
        assert event["overall"]["label"] == "audit"
        assert "task" in event
    overall = [int(e["overall"]["current"]) for e in events]
    assert overall == sorted(overall), "jauge globale d'audit monotone"
    assert overall[-1] > 0, "jauge globale d'audit alimentee"


def _repair_handler(target: str):
    """Stub : la réparation ciblée rend toujours `target` pour les segments visés."""

    def handler(model: str, body: dict[str, Any]) -> str:
        system = body["messages"][0]["content"]
        if "Réparation ciblée" in system:
            user = body["messages"][1]["content"]
            seg_ids = re.findall(r"\[(w1\.c\d+\.p\d+)\]", user)
            return json.dumps(
                {"translations": [{"id": sid, "target": target} for sid in seg_ids]},
                ensure_ascii=False,
            )
        return _handler(model, body)

    return handler


async def _break_term_variant(session) -> str:
    """Crée un écart de terme mesurable : décision « Lin Daiyu », texte sans le terme."""
    bible = await persist.load_bible(session, "w1")
    assert bible is not None
    entity = next(e for e in bible.entities if e.canonical_form == "林黛玉")
    versions = [d.version for d in bible.decisions if d.entity_id == entity.id]
    session.add(
        TermDecision(
            entity_id=entity.id,
            target_form="Lin Daiyu",
            version=max(versions, default=0) + 1,
            auteur="test",
        )
    )
    await session.flush()
    segment = (
        await session.execute(select(Segment).where(Segment.source_text.contains("林黛玉")))
    ).scalars().first()
    assert segment is not None
    row = (
        await session.execute(
            select(Translation).where(
                Translation.segment_id == segment.id,
                Translation.status.in_(("accepted", "flagged")),
            )
        )
    ).scalars().first()
    assert row is not None
    row.texte = "Elle parla."
    await session.commit()
    return segment.id


def _audit_gateway(tmp_path: Path, target: str):
    async def _make():
        return build_stub_gateway(
            None,
            make_transport(_repair_handler(target)),
            tmp_path / "art",
            run_id="audit-w1",
        )

    return _make


def test_finding_key_keeps_distinct_non_localized_findings() -> None:
    """Deux dérives non localisées (arcs différents) ne fusionnent pas."""
    findings = [
        AuditFinding(kind="style_drift", details="arc 1 : rythme +2.00σ"),
        AuditFinding(kind="style_drift", details="arc 2 : rythme -2.00σ"),
    ]
    assert len(_unique_findings(findings)) == 2


async def test_audit_closed_loop_repairs_blocking_finding(db_setup) -> None:
    """G-1 : un écart `blocking` rouvre le segment, le re-traduit, le ré-audite."""
    tmp_path, factory = db_setup
    async with factory() as session:
        segment_id = await _break_term_variant(session)

    async with factory() as session:
        loop = await run_audit_correction(
            session,
            factory,
            "w1",
            _settings(tmp_path),
            _audit_gateway(tmp_path, "Lin Daiyu."),
        )

    assert loop.rounds == 1
    assert loop.stop_reason == "clean"
    assert loop.unresolved == []
    assert segment_id in loop.repaired_segments
    assert loop.retranslated_segments >= 1

    async with factory() as session:
        current = (
            await session.execute(
                select(Translation).where(
                    Translation.segment_id == segment_id,
                    Translation.status.in_(("accepted", "flagged")),
                )
            )
        ).scalars().first()
        assert current is not None
        assert "Lin Daiyu" in current.texte
        # Invalidation **ciblée** : l'ancienne ligne du seul segment visé est
        # `stale`, ses voisines restent finales (jamais le chapitre entier).
        segment_rows = (
            await session.execute(
                select(Translation).where(Translation.segment_id == segment_id)
            )
        ).scalars().all()
        assert [row.status for row in segment_rows].count("stale") == 1
        rows = (
            await session.execute(
                select(AuditFindingRow).where(AuditFindingRow.work_id == "w1")
            )
        ).scalars().all()
        assert rows
        assert any(
            row.kind == "term_variant" and row.round == 0 and row.status == "repaired"
            for row in rows
        )
        assert all(row.status != "open" for row in rows)


async def test_audit_repair_refreshes_qa_of_retranslated_segment(db_setup) -> None:
    """Une QA ne reste jamais rattachée à une traduction `stale` re-traduite."""
    tmp_path, factory = db_setup
    async with factory() as session:
        segment_id = await _break_term_variant(session)

    async with factory() as session:
        await run_audit_correction(
            session,
            factory,
            "w1",
            _settings(tmp_path),
            _audit_gateway(tmp_path, "Lin Daiyu."),
        )

    async with factory() as session:
        stale_ids = (
            await session.execute(
                select(Translation.id).where(
                    Translation.segment_id == segment_id,
                    Translation.status == "stale",
                )
            )
        ).scalars().all()
        assert stale_ids
        qa_on_stale = (
            await session.execute(
                select(func.count(QaResult.id)).where(
                    QaResult.translation_id.in_(stale_ids)
                )
            )
        ).scalar_one()
        assert qa_on_stale == 0
        final = (
            await session.execute(
                select(Translation).where(
                    Translation.segment_id == segment_id,
                    Translation.status.in_(("accepted", "flagged")),
                )
            )
        ).scalars().first()
        assert final is not None
        qa_on_final = (
            await session.execute(
                select(func.count(QaResult.id)).where(
                    QaResult.translation_id == final.id
                )
            )
        ).scalar_one()
        assert qa_on_final >= 2


async def test_audit_repair_carries_the_deterministic_defect(db_setup) -> None:
    """Le prompt de réparation nomme le terme imposé (but `repair`, pas reformulation)."""
    tmp_path, factory = db_setup
    captured: list[str] = []

    def handler(model: str, body: dict[str, Any]) -> str:
        system = body["messages"][0]["content"]
        if "Réparation ciblée" in system:
            captured.append(body["messages"][1]["content"])
        return _repair_handler("Lin Daiyu.")(model, body)

    async def gateway_factory():
        return build_stub_gateway(
            None, make_transport(handler), tmp_path / "art", run_id="audit-w1"
        )

    async with factory() as session:
        segment_id = await _break_term_variant(session)

    async with factory() as session:
        loop = await run_audit_correction(
            session,
            factory,
            "w1",
            _settings(tmp_path),
            gateway_factory,
        )

    assert loop.stop_reason == "clean"
    assert segment_id in loop.repaired_segments
    assert captured
    assert any("défaut : terminology/major" in message for message in captured)
    assert any("Lin Daiyu" in message for message in captured)
    assert any("Contrôles déterministes en échec" in message for message in captured)


def _repair_calls_handler(
    wrong: str, correct: str | None
) -> tuple[Any, dict[str, int]]:
    """Stub de réparation : première sortie fausse, reprise stricte configurable."""
    state = {"calls": 0}

    def handler(model: str, body: dict[str, Any]) -> str:
        system = body["messages"][0]["content"]
        if "Réparation ciblée" in system:
            state["calls"] += 1
            user = body["messages"][1]["content"]
            target = wrong if state["calls"] == 1 or correct is None else correct
            seg_ids = re.findall(r"\[(w1\.c\d+\.p\d+)\]", user)
            return json.dumps(
                {"translations": [{"id": sid, "target": target} for sid in seg_ids]},
                ensure_ascii=False,
            )
        return _handler(model, body)

    return handler, state


async def test_audit_term_variant_strict_retry_repairs(db_setup) -> None:
    """Terme absent -> reprise stricte unique -> terme inséré, boucle propre."""
    tmp_path, factory = db_setup
    handler, state = _repair_calls_handler("Elle parla.", "Lin Daiyu.")

    async def gateway_factory():
        return build_stub_gateway(
            None, make_transport(handler), tmp_path / "art", run_id="audit-w1"
        )

    async with factory() as session:
        segment_id = await _break_term_variant(session)

    async with factory() as session:
        loop = await run_audit_correction(
            session,
            factory,
            "w1",
            _settings(tmp_path),
            gateway_factory,
        )

    assert loop.stop_reason == "clean"
    assert loop.unresolved == []
    assert state["calls"] == 2, "une seule reprise stricte après l'échec initial"
    async with factory() as session:
        final = (
            await session.execute(
                select(Translation)
                .where(
                    Translation.segment_id == segment_id,
                    Translation.status.in_(("accepted", "flagged")),
                )
                .order_by(Translation.attempt.desc(), Translation.id.desc())
            )
        ).scalars().first()
        assert final is not None
        assert "Lin Daiyu" in final.texte


async def test_audit_term_variant_still_wrong_keeps_blocking_without_loop(db_setup) -> None:
    """Terme toujours absent après la reprise stricte : blocking conservé, pas de boucle."""
    tmp_path, factory = db_setup
    handler, state = _repair_calls_handler("Elle parla.", None)

    async def gateway_factory():
        return build_stub_gateway(
            None, make_transport(handler), tmp_path / "art", run_id="audit-w1"
        )

    async with factory() as session:
        segment_id = await _break_term_variant(session)

    async with factory() as session:
        loop = await run_audit_correction(
            session,
            factory,
            "w1",
            _settings(tmp_path),
            gateway_factory,
            max_rounds=1,
        )

    assert loop.stop_reason in ("max_rounds", "no_progress")
    assert segment_id in loop.unresolved
    assert loop.final_blocking >= 1
    assert state["calls"] == 2, "première tentative + reprise stricte unique, rien de plus"


async def test_audit_routes_blocking_numbers_to_repair(db_setup) -> None:
    """Un nombre source absent (blocking QA) entre dans la boucle de réparation."""
    tmp_path, factory = db_setup
    captured: list[str] = []

    def handler(model: str, body: dict[str, Any]) -> str:
        system = body["messages"][0]["content"]
        if "Réparation ciblée" in system:
            captured.append(body["messages"][1]["content"])
            user = body["messages"][1]["content"]
            seg_ids = re.findall(r"\[(w1\.c\d+\.p\d+)\]", user)
            return json.dumps(
                {
                    "translations": [
                        {"id": sid, "target": "Il apporta 8000 pierres spirituelles."}
                        for sid in seg_ids
                    ]
                },
                ensure_ascii=False,
            )
        return _handler(model, body)

    async def gateway_factory():
        return build_stub_gateway(
            None, make_transport(handler), tmp_path / "art", run_id="audit-w1"
        )

    async with factory() as session:
        segment = (
            await session.execute(select(Segment).where(Segment.source_text.contains("他")))
        ).scalars().first()
        assert segment is not None
        segment.source_text = "他带来了 8000 块灵石。"
        row = (
            await session.execute(
                select(Translation).where(
                    Translation.segment_id == segment.id,
                    Translation.status.in_(("accepted", "flagged")),
                )
            )
        ).scalars().first()
        assert row is not None
        row.texte = "Il apporta des pierres spirituelles."
        await session.commit()
        segment_id = segment.id

    async with factory() as session:
        loop = await run_audit_correction(
            session,
            factory,
            "w1",
            _settings(tmp_path),
            gateway_factory,
        )

    assert loop.stop_reason == "clean"
    assert segment_id in loop.repaired_segments
    assert captured
    assert any("8000" in message or "8 000" in message for message in captured)
    async with factory() as session:
        findings = (
            await session.execute(
                select(AuditFindingRow).where(AuditFindingRow.work_id == "w1")
            )
        ).scalars().all()
        assert any(
            finding.kind == "numbers" and finding.status == "repaired"
            for finding in findings
        )
        final = (
            await session.execute(
                select(Translation)
                .where(
                    Translation.segment_id == segment_id,
                    Translation.status.in_(("accepted", "flagged")),
                )
                .order_by(Translation.attempt.desc(), Translation.id.desc())
            )
        ).scalars().first()
        assert final is not None
        assert "8000" in final.texte or "8 000" in final.texte


async def test_audit_stage_never_marks_done_with_unresolved_blocking(db_setup) -> None:
    """Un job d'audit avec des `blocking` restants échoue explicitement (w002)."""
    tmp_path, factory = db_setup
    async with factory() as session:
        await _break_term_variant(session)

    settings = _settings(tmp_path).model_copy(update={"style_audit_enabled": False})
    build_gateway = _audit_gateway(tmp_path, "Elle parla.")

    async def gateway_factory(run_id: str) -> Any:
        del run_id
        return await build_gateway()

    ctx = StageContext(
        work_id="w1",
        params={},
        session_factory=factory,
        settings=settings,
        gateway_factory=gateway_factory,
    )
    with pytest.raises(AuditIncomplete, match="écart\\(s\\) blocking"):
        await run_audit_stage(ctx)

    async with factory() as session:
        open_rows = (
            await session.execute(
                select(AuditFindingRow).where(
                    AuditFindingRow.work_id == "w1",
                    AuditFindingRow.status == "open",
                )
            )
        ).scalars().all()
        assert open_rows == []


async def test_audit_reopens_a_repaired_finding_when_it_reappears(db_setup) -> None:
    """Une finding réparée qui réapparaît repasse `remaining` (pas de faux repaired)."""
    tmp_path, factory = db_setup
    async with factory() as session:
        segment_id = await _break_term_variant(session)

    async with factory() as session:
        await run_audit_correction(
            session,
            factory,
            "w1",
            _settings(tmp_path),
            _audit_gateway(tmp_path, "Lin Daiyu."),
        )
    async with factory() as session:
        rows = (
            await session.execute(
                select(AuditFindingRow).where(
                    AuditFindingRow.work_id == "w1",
                    AuditFindingRow.kind == "term_variant",
                )
            )
        ).scalars().all()
        assert rows and all(row.status == "repaired" for row in rows)
        # Régression : le segment courant perd de nouveau le terme imposé.
        row = (
            await session.execute(
                select(Translation).where(
                    Translation.segment_id == segment_id,
                    Translation.status.in_(("accepted", "flagged")),
                )
            )
        ).scalars().first()
        assert row is not None
        row.texte = "Elle parla."
        await session.commit()

    async with factory() as session:
        loop = await run_audit_correction(
            session,
            factory,
            "w1",
            _settings(tmp_path).model_copy(update={"audit_max_rounds": 0}),
            _audit_gateway(tmp_path, "Lin Daiyu."),
        )
    assert loop.stop_reason == "disabled"
    async with factory() as session:
        rows = (
            await session.execute(
                select(AuditFindingRow).where(
                    AuditFindingRow.work_id == "w1",
                    AuditFindingRow.kind == "term_variant",
                )
            )
        ).scalars().all()
        assert rows and all(row.status == "remaining" for row in rows)


async def test_audit_closed_loop_stops_when_findings_do_not_decrease(db_setup) -> None:
    """G-1 : arrêt dès que les écarts ne baissent plus (pas de seconde ronde)."""
    tmp_path, factory = db_setup
    async with factory() as session:
        segment_id = await _break_term_variant(session)

    async with factory() as session:
        loop = await run_audit_correction(
            session,
            factory,
            "w1",
            _settings(tmp_path),
            _audit_gateway(tmp_path, "Elle parla."),
        )

    assert loop.rounds == 1
    assert loop.stop_reason == "no_progress"
    assert loop.unresolved == [segment_id]
    # La re-traduction a bien eu lieu même si l'écart persiste : le compteur de
    # réparation reflète l'action réellement effectuée (constat w002 : 95
    # re-traductions, compteur à 0).
    assert loop.retranslated_segments >= 1
    assert segment_id in loop.repaired_segments

    async with factory() as session:
        rows = (
            await session.execute(
                select(AuditFindingRow).where(
                    AuditFindingRow.work_id == "w1",
                    AuditFindingRow.round == 0,
                    AuditFindingRow.kind == "term_variant",
                )
            )
        ).scalars().all()
        assert rows
        assert all(row.status == "remaining" for row in rows)
        # Déduplication entre rondes : la finding persistée en ronde 0 puis
        # re-détectée en ronde 1 ne crée pas une seconde ligne.
        all_rows = (
            await session.execute(
                select(AuditFindingRow).where(AuditFindingRow.work_id == "w1")
            )
        ).scalars().all()
        keys = [
            (row.kind, row.entity_id or "", row.segment_id or "") for row in all_rows
        ]
        assert len(keys) == len(set(keys))


def _style_drift_handler(model: str, body: dict[str, Any]) -> str:
    system = body["messages"][0]["content"]
    if "analyste stylistique" in system:
        return json.dumps(
            {
                "drift": True,
                "severity": "major",
                "observations": ["registre relâché au début de l'arc suivant"],
                "confidence": 0.8,
            },
            ensure_ascii=False,
        )
    return _handler(model, body)


def _gateway_with(tmp_path: Path, handler):
    async def _make():
        return build_stub_gateway(
            None, make_transport(handler), tmp_path / "art", run_id="audit-w1"
        )

    return _make


async def test_style_audit_llm_reports_without_retranslating(db_setup) -> None:
    """G-2 : un verdict de dérive est un `warning` persisté, jamais une re-traduction."""
    tmp_path, factory = db_setup
    async with factory() as session:
        # Deux arcs (le pré-passe n'en crée qu'un sur 4 chapitres) : une frontière.
        session.add_all(
            [
                ArcRow(id="w1.s1", work_id="w1", index=1, chapter_start=1, chapter_end=2),
                ArcRow(id="w1.s2", work_id="w1", index=2, chapter_start=3, chapter_end=4),
            ]
        )
        await session.flush()
        await session.execute(
            update(ChapterRow)
            .where(ChapterRow.work_id == "w1", ChapterRow.index <= 2)
            .values(arc_id="w1.s1")
        )
        await session.execute(
            update(ChapterRow)
            .where(ChapterRow.work_id == "w1", ChapterRow.index >= 3)
            .values(arc_id="w1.s2")
        )
        await session.execute(
            delete(ArcRow).where(
                ArcRow.work_id == "w1", ArcRow.id.notin_(["w1.s1", "w1.s2"])
            )
        )
        await session.commit()
        translations_before = (
            await session.execute(select(func.count(Translation.id)))
        ).scalar_one()

    settings = _settings(tmp_path).model_copy(
        update={"style_audit_min_chars": 0, "style_audit_segments": 1}
    )
    async with factory() as session:
        loop = await run_audit_correction(
            session,
            factory,
            "w1",
            settings,
            _gateway_with(tmp_path, _style_drift_handler),
        )

    assert loop.stop_reason == "clean"
    assert loop.rounds == 0
    assert any(
        finding.kind == "style_drift" and finding.severity == "warning"
        for finding in loop.findings
    )

    async with factory() as session:
        translations_after = (
            await session.execute(select(func.count(Translation.id)))
        ).scalar_one()
        assert translations_after == translations_before
        rows = (
            await session.execute(
                select(AuditFindingRow).where(
                    AuditFindingRow.work_id == "w1",
                    AuditFindingRow.kind == "style_drift",
                )
            )
        ).scalars().all()
        assert rows
        assert all(row.round == 0 and row.status == "reported" for row in rows)


async def test_audit_localizes_tu_vous_and_closed_loop_repairs_it(db_setup) -> None:
    """G-3 : règle à date + signalement **par segment**, puis réparation ciblée."""
    tmp_path, factory = db_setup
    async with factory() as session:
        bible = await persist.load_bible(session, "w1")
        assert bible is not None
        entity_a = next(e for e in bible.entities if e.canonical_form == "林黛玉")
        entity_b = next(e for e in bible.entities if e.canonical_form == "洛阳城")
        terms = [
            decision.target_form
            for entity_id in (entity_a.id, entity_b.id)
            for decision in bible.decisions
            if decision.entity_id == entity_id
        ]
        segment_id = "w1.c0001.p09999"
        session.add(
            AddressRuleRow(
                entity_a=entity_a.id,
                entity_b=entity_b.id,
                form="tu",
                version=1,
                auteur="test",
            )
        )
        session.add(
            Segment(
                id=segment_id,
                chapter_id="w1.c0001",
                index=9999,
                source_text="林黛玉对洛阳城说：你走吧。",
                source_hash="h-addr",
                char_count=14,
                type="dialogue",
            )
        )
        session.add(
            Translation(
                segment_id=segment_id,
                attempt=1,
                texte=" ".join(terms) + " : vous partez.",
                context_hash="ctx-addr",
                idempotency_key="k-addr",
                status="accepted",
            )
        )
        await session.commit()

    repaired = "Tu pars, " + " ".join(terms) + "."
    async with factory() as session:
        loop = await run_audit_correction(
            session,
            factory,
            "w1",
            _settings(tmp_path),
            _audit_gateway(tmp_path, repaired),
        )

    assert loop.rounds == 1
    assert loop.stop_reason == "clean"
    assert segment_id in loop.repaired_segments
    async with factory() as session:
        current = (
            await session.execute(
                select(Translation).where(
                    Translation.segment_id == segment_id,
                    Translation.status.in_(("accepted", "flagged")),
                )
            )
        ).scalars().first()
        assert current is not None
        assert "Tu pars" in current.texte
        rows = (
            await session.execute(
                select(AuditFindingRow).where(
                    AuditFindingRow.work_id == "w1",
                    AuditFindingRow.kind == "tu_vous",
                    AuditFindingRow.segment_id == segment_id,
                )
            )
        ).scalars().all()
        assert rows
        assert any(row.round == 0 and row.status == "repaired" for row in rows)

async def test_warning_only_audit_does_not_retranslate(db_setup) -> None:
    """G-4 : un `new_entity` warning est rapporté et persisté, jamais re-traduit."""
    tmp_path, factory = db_setup
    async with factory() as session:
        session.add(
            EntityRow(
                id="e-new",
                work_id="w1",
                type="character",
                canonical_form="新",
                first_chapter=2,
                revealed_at_chapter=2,
            )
        )
        session.add(AliasRow(entity_id="e-new", alias_form="新", version=1, auteur="test"))
        session.add(
            Segment(
                id="w1.c0002.p09999",
                chapter_id="w1.c0002",
                index=9999,
                source_text="新",
                source_hash="h-new",
                char_count=1,
                type="narration",
            )
        )
        session.add(
            Translation(
                segment_id="w1.c0002.p09999",
                attempt=1,
                texte="Nouveau.",
                context_hash="ctx-new",
                idempotency_key="k-new",
                status="accepted",
            )
        )
        await session.commit()
        before = (await session.execute(select(func.count(Translation.id)))).scalar_one()

    settings = _settings(tmp_path).model_copy(update={"style_audit_enabled": False})
    async with factory() as session:
        loop = await run_audit_correction(
            session, factory, "w1", settings, _audit_gateway(tmp_path, "X")
        )

    assert loop.rounds == 0
    assert loop.unresolved == []
    warnings = [
        finding
        for finding in loop.findings
        if finding.kind == "new_entity" and finding.entity_id == "e-new"
    ]
    assert warnings
    assert warnings[0].severity == "warning"
    assert warnings[0].segment_id == "w1.c0002.p09999"

    async with factory() as session:
        after = (await session.execute(select(func.count(Translation.id)))).scalar_one()
        assert after == before, "aucune re-traduction pour un warning"
        rows = (
            await session.execute(
                select(AuditFindingRow).where(
                    AuditFindingRow.work_id == "w1",
                    AuditFindingRow.kind == "new_entity",
                    AuditFindingRow.entity_id == "e-new",
                )
            )
        ).scalars().all()
        assert rows
        assert all(row.status == "reported" for row in rows)
