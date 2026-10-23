"""Intégration : pipeline de traduction complet (M2).

Ingestion → pré-passe (bible) → traduction (contexte → scène → traduction → QA →
réparation) sur un corpus miniature avec LLM stub. Critère M2 : traductions
persistées, QA enregistrée, idempotence (re-run sans doublon). Base SQLite fichier
(le map parallèle du pré-passe ouvre une session par chapitre).
"""

from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path

import pytest
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from factory.config import Settings
from factory.db import persist
from factory.db.orm import Arc as ArcRow
from factory.db.orm import Base, LlmCall, QaResult, Segment, SegmentRisk, Translation
from factory.db.orm import Chapter as ChapterRow
from factory.ingestion import pipeline
from factory.llm.gateway import Usage, idempotency_key
from factory.llm.roles import escalate_effort
from factory.models.qa import DeterministicCheck, QaCategory, QaIssue, QaSeverity
from factory.prepass import pipeline as prepass_pipeline
from factory.translation import pipeline as translation_pipeline
from factory.translation import repair as repair_mod
from tests.helpers import build_stub_gateway, default_models, make_transport

REPO_ROOT = Path(__file__).resolve().parents[2]

WORK = """第一章 醒来
他睁开眼睛。
"你醒了。"林黛玉说。
第二章 入城
他来到洛阳城。
林黛玉在等他。
"""


def _handler(model: str, body: dict) -> str:
    system = body["messages"][0]["content"]
    user = body["messages"][1]["content"]
    # --- Analyse de scène (M2) : détectée sur le message utilisateur — le prompt
    # système partage « guide de style » avec le prompt de pré-passe. ---
    if "Analyse la scène de la fenêtre source" in user:
        return json.dumps(
            {
                "register": "martial",
                "speakers": [],
                "implicits": [],
                "references": [],
                "risk_segments": [],
            },
            ensure_ascii=False,
        )
    # --- Pré-passe (M1) ---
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
    # --- Traduction (M2) ---
    if "correcteur bilingue" in system:
        return json.dumps({"issues": [], "confidence": 0.9, "notes": "ok"}, ensure_ascii=False)
    if "Réparation ciblée" in system:
        seg_ids = re.findall(r"\[(w1\.c\d+\.p\d+)\]", user)
        return json.dumps(
            {"translations": [{"id": sid, "target": f"Lin Daiyu {sid}"} for sid in seg_ids]},
            ensure_ascii=False,
        )
    if "traducteur littéraire" in system:
        window_block = user.split("== FENÊTRE SOURCE")[1]
        translations = []
        for match in re.finditer(r"\[(w1\.c\d+\.p\d+)\]\s*(.+)", window_block):
            seg_id, source = match.group(1), match.group(2).strip()
            fr = "Lin Daiyu." if "林黛玉" in source else "Il vint."
            translations.append({"id": seg_id, "target": fr})
        return json.dumps({"translations": translations}, ensure_ascii=False)
    if "résumé de synthèse" in system:
        return json.dumps({"summary": "Résumé de synthèse."}, ensure_ascii=False)
    raise AssertionError(f"prompt inattendu : {system[:60]}")


def _settings() -> Settings:
    return Settings(prompts_dir=REPO_ROOT / "prompts", artifacts_dir=REPO_ROOT / "artifacts")


@pytest.fixture
async def file_engine(tmp_path: Path):
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{tmp_path / 'test.db'}",
        connect_args={"timeout": 30},
    )
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield engine
    await engine.dispose()


async def _ingest_and_prepass(session_factory, tmp_path: Path):
    async with session_factory() as session:
        path = tmp_path / "w.txt"
        path.write_text(WORK, encoding="utf-8")
        work, rep = await pipeline.ingest_file(session, path, work_id="w1")
        assert not rep.fatal
        gateway = build_stub_gateway(session, make_transport(_handler), tmp_path / "art", run_id="prepass-w1")
        await prepass_pipeline.run_prepass(
            session, session_factory, work, gateway, _settings(), default_models(), concurrency=2
        )
        await session.commit()


async def test_translation_pipeline(file_engine, tmp_path: Path) -> None:
    session_factory = async_sessionmaker(file_engine, expire_on_commit=False)
    await _ingest_and_prepass(session_factory, tmp_path)

    async with session_factory() as session:
        work = await persist.load_work(session, "w1")
        assert work is not None
        gateway = build_stub_gateway(
            session, make_transport(_handler), tmp_path / "art", run_id="translate-w1"
        )
        result = await translation_pipeline.run_translation(
            session, session_factory, work, gateway, _settings(), default_models()
        )
        await session.commit()

        assert len(result.chapters) == 2
        assert result.total_segments == 4  # 2 segments par chapitre
        assert result.total_accepted + result.total_flagged == result.total_segments

        # Les traductions sont persistées avec le terme de bible respecté.
        translations = (await session.execute(select(Translation))).scalars().all()
        final = [t for t in translations if t.status in ("accepted", "flagged")]
        assert len(final) == 4
        for t in final:
            assert t.context_hash
            assert t.idempotency_key
        # Le segment contenant 林黛玉 doit contenir "Lin Daiyu" (contrôle names).
        daiyu_final = [t for t in final if "林黛玉" in (await session.get(Segment, t.segment_id)).source_text]
        assert daiyu_final
        assert all("Lin Daiyu" in t.texte for t in daiyu_final)

        # Les résultats QA sont enregistrés (déterministe + juge).
        qa = (await session.execute(select(QaResult))).scalars().all()
        kinds = {q.kind for q in qa}
        assert "deterministic" in kinds
        assert "judge" in kinds


async def test_translation_is_idempotent(file_engine, tmp_path: Path) -> None:
    session_factory = async_sessionmaker(file_engine, expire_on_commit=False)
    await _ingest_and_prepass(session_factory, tmp_path)

    async with session_factory() as session:
        work = await persist.load_work(session, "w1")
        assert work is not None
        settings = _settings()
        models = default_models()

        gateway = build_stub_gateway(
            session, make_transport(_handler), tmp_path / "art", run_id="translate-w1"
        )
        await translation_pipeline.run_translation(session, session_factory, work, gateway, settings, models)
        await session.commit()
        n1 = len((await session.execute(select(Translation))).scalars().all())

        gateway2 = build_stub_gateway(
            session, make_transport(_handler), tmp_path / "art", run_id="translate-w1"
        )
        await translation_pipeline.run_translation(session, session_factory, work, gateway2, settings, models)
        await session.commit()
        n2 = len((await session.execute(select(Translation))).scalars().all())

        assert n1 == n2, "le re-run ne doit pas créer de doublon (idempotence par context_hash)"


async def test_stop_keeps_finalized_chapters_and_reuses_paid_calls(
    file_engine, tmp_path: Path
) -> None:
    """Un arrêt en cours de route ne perd pas le travail déjà fait (invariant 6).

    Scénario : le chapitre 1 est finalisé, le chapitre 2 est interrompu (le
    juge du chapitre 2 est annulé). Au relancement :

    - le chapitre 1 **reste en base** et n'est **pas re-traduit** (`skipped`) ;
    - le chapitre 2 est repris, mais ses appels LLM déjà payés (analyse de
      scène, passe de traduction) sont **repris du cache idempotent** : le
      relancement ne paie que ce qui a été interrompu.
    """
    session_factory = async_sessionmaker(file_engine, expire_on_commit=False)
    await _ingest_and_prepass(session_factory, tmp_path)

    def kind_of(body: dict) -> str:
        system = body["messages"][0]["content"]
        user = body["messages"][1]["content"]
        if "Réparation ciblée" in system:
            return "repair"
        if "correcteur bilingue" in system:
            return "judge"
        if "traducteur littéraire" in system:
            return "translate"
        if "Analyse la scène de la fenêtre source" in user:
            return "scene"
        return "other"

    # --- Passe 1 : interrompue sur le juge du chapitre 2 --------------------
    async def interrupting(model: str, body: dict) -> tuple[str, Usage, int]:
        user = body["messages"][1]["content"]
        if kind_of(body) == "judge" and "w1.c0002" in user:
            raise asyncio.CancelledError()
        return _handler(model, body), Usage(input_tokens=10, output_tokens=5), 1

    async with session_factory() as session:
        work = await persist.load_work(session, "w1")
        assert work is not None
        gateway = build_stub_gateway(
            session, interrupting, tmp_path / "art", run_id="translate-w1"
        )
        with pytest.raises(asyncio.CancelledError):
            await translation_pipeline.run_translation(
                session, session_factory, work, gateway, _settings(), default_models()
            )
        await session.commit()
        final = [
            t
            for t in (await session.execute(select(Translation))).scalars().all()
            if t.status in ("accepted", "flagged")
        ]
        assert len(final) == 2, "le chapitre 1 finalisé doit rester en base"

    # --- Passe 2 : relance -------------------------------------------------
    replayed: list[str] = []

    def counting(model: str, body: dict) -> str:
        replayed.append(kind_of(body))
        return _handler(model, body)

    async with session_factory() as session:
        work = await persist.load_work(session, "w1")
        assert work is not None
        gateway = build_stub_gateway(
            session, make_transport(counting), tmp_path / "art", run_id="translate-w1"
        )
        result = await translation_pipeline.run_translation(
            session, session_factory, work, gateway, _settings(), default_models()
        )
        await session.commit()

    skipped = {c.chapter_index for c in result.chapters if c.skipped}
    assert skipped == {1}, f"le chapitre 1 finalisé doit être sauté, pas retraduit ({skipped})"
    # La scène et la traduction du chapitre 2 ont été payées ET journalisées
    # avant l'arrêt (frontières de commit de l'étape) : le relancement ne les
    # rejoue pas — il ne paie que les passes de juge interrompues et les
    # rondes de réparation, qui sont postérieures à l'arrêt.
    assert "scene" not in replayed, f"analyse de scène rejouée : {replayed}"
    assert "translate" not in replayed, f"passe de traduction rejouée : {replayed}"
    assert replayed, "le chapitre 2 doit bien reprendre son QA"


WORK4 = """第一章 醒来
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


async def test_run_translation_multi_arc_reaches_fixed_point(file_engine, tmp_path: Path) -> None:
    """Œuvre multi-arcs : le run clôture sur un point fixe M4, le re-run est un no-op.

    Les arcs tournent en parallèle (invariant 8) : une couture peut être
    traduite avec la continuité retombée sur la source, et le `context_hash`
    (qui inclut la continuité verbatim) rend alors les chapitres suivants
    périmés. La stabilisation de `run_translation` reprend tout cela dans
    l'ordre de dépendance : le re-run ne re-traduit strictement rien — toute
    requête LLM lèverait `AssertionError` — et n'ajoute aucune ligne
    (invariant 6, une seule ligne finale par segment).
    """
    session_factory = async_sessionmaker(file_engine, expire_on_commit=False)
    async with session_factory() as session:
        path = tmp_path / "w4.txt"
        path.write_text(WORK4, encoding="utf-8")
        work, rep = await pipeline.ingest_file(session, path, work_id="w1")
        assert not rep.fatal
        # Découpage multi-arcs forcé : ch 1-2 / ch 3-4 (frontière de couture M4).
        arc0 = (
            (await session.execute(select(ArcRow).where(ArcRow.work_id == "w1"))).scalars().first()
        )
        assert arc0 is not None
        arc0.chapter_end = 2
        session.add(ArcRow(id="w1.a02", work_id="w1", index=arc0.index + 1, chapter_start=3, chapter_end=4))
        await session.flush()
        await session.execute(
            update(ChapterRow)
            .where(ChapterRow.work_id == "w1", ChapterRow.index >= 3)
            .values(arc_id="w1.a02")
        )
        await session.commit()
        work = await persist.load_work(session, "w1")
        assert work is not None and len(work.arcs) >= 2
        gateway = build_stub_gateway(
            session, make_transport(_handler), tmp_path / "art", run_id="prepass-w1"
        )
        await prepass_pipeline.run_prepass(
            session, session_factory, work, gateway, _settings(), default_models(), concurrency=2
        )
        await session.commit()

    async with session_factory() as session:
        work2 = await persist.load_work(session, "w1")
        assert work2 is not None
        assert len(work2.arcs) >= 2, "corpus multi-arcs attendu"
        gateway = build_stub_gateway(
            session, make_transport(_handler), tmp_path / "art", run_id="translate-w1"
        )
        result = await translation_pipeline.run_translation(
            session, session_factory, work2, gateway, _settings(), default_models()
        )
        await session.commit()
        assert result.total_segments == 8
        assert result.total_accepted + result.total_flagged == result.total_segments

    async with session_factory() as session:
        finals = (
            await session.execute(
                select(Translation).where(Translation.status.in_(("accepted", "flagged")))
            )
        ).scalars().all()
        assert len(finals) == 8, "une seule ligne finale par segment"
        assert len({t.segment_id for t in finals}) == 8
        rows_before = len((await session.execute(select(Translation))).scalars().all())

    def _boom(model: str, body: dict) -> str:
        raise AssertionError("appel LLM inattendu au re-run : point fixe non atteint")

    async with session_factory() as session:
        work3 = await persist.load_work(session, "w1")
        assert work3 is not None
        gateway2 = build_stub_gateway(
            session, make_transport(_boom), tmp_path / "art", run_id="translate-w1-re"
        )
        result2 = await translation_pipeline.run_translation(
            session, session_factory, work3, gateway2, _settings(), default_models()
        )
        await session.commit()
        assert all(c.skipped for c in result2.chapters)

    async with session_factory() as session:
        rows_after = len((await session.execute(select(Translation))).scalars().all())
        assert rows_after == rows_before, "re-run : aucune ligne ajoutée"


async def test_hard_window_escalates_effort(file_engine, tmp_path: Path) -> None:
    """C2.2 : note de risque persistée → passe traducteur à effort élevé.

    Le corps de requête porte `reasoning_effort: high` + `enable_thinking` pour
    la fenêtre dure seulement ; l'autre chapitre reste en passe basse. Et
    l'invalidation immédiate ne signale aucun stale (mêmes entrées des deux
    côtés — pas d'invalidation de masse).
    """
    session_factory = async_sessionmaker(file_engine, expire_on_commit=False)
    await _ingest_and_prepass(session_factory, tmp_path)

    async with session_factory() as session:
        seg = (await session.execute(select(Segment).order_by(Segment.id))).scalars().first()
        assert seg is not None
        # Note de risque du pré-passe persistée sur un segment du chapitre 1.
        session.add(
            SegmentRisk(
                segment_id=seg.id,
                note="jeu de mots intraduisible",
                chapter_index=1,
                version=1,
                auteur="prepass",
            )
        )
        await session.commit()

    bodies: list[dict] = []

    def handler(model: str, body: dict) -> str:
        bodies.append(body)
        return _handler(model, body)

    async with session_factory() as session:
        work = await persist.load_work(session, "w1")
        assert work is not None
        gateway = build_stub_gateway(
            session, make_transport(handler), tmp_path / "art", run_id="translate-w1"
        )
        await translation_pipeline.run_translation(
            session, session_factory, work, gateway, _settings(), default_models()
        )
        await session.commit()

    translate_bodies = [
        b for b in bodies if any("traducteur littéraire" in m["content"] for m in b["messages"])
    ]
    assert len(translate_bodies) == 2
    hard = [b for b in translate_bodies if b.get("reasoning_effort") == "high"]
    easy = [b for b in translate_bodies if "reasoning_effort" not in b]
    assert len(hard) == 1, "la fenêtre dure passe à effort élevé"
    assert hard[0].get("metadata") == {"enable_thinking": "true"}
    assert len(easy) == 1, "l'autre chapitre reste en passe basse"

    # Mêmes entrées traduction / invalidation : aucun stale fantôme.
    from factory.audit.invalidation import find_stale_chapters
    from factory.context.alias_index import AliasIndex

    async with session_factory() as session:
        bible = await persist.load_bible(session, "w1")
        assert bible is not None
        index = AliasIndex([(a.alias_form, a.entity_id) for a in bible.aliases])
        stale = await find_stale_chapters(
            session, "w1", bible, index,
            default_models().get("translator"), _settings().prompts_version,
        )
    assert stale == [], "invalidation de masse si le spec escaladé n'est pas reproduit"


async def test_scene_risks_escalate_repair_only(file_engine, tmp_path: Path) -> None:
    """C2.2 : `scene.risk_segments` (post-analyse) n'escalade que la réparation.

    La traduction reste en passe basse (le contexte est déjà assemblé) ; le
    corps de réparation, lui, porte l'effort élevé.
    """
    session_factory = async_sessionmaker(file_engine, expire_on_commit=False)
    await _ingest_and_prepass(session_factory, tmp_path)

    async with session_factory() as session:
        seg = (await session.execute(select(Segment).order_by(Segment.id))).scalars().first()
        assert seg is not None
        seg_id = seg.id

    bodies: list[dict] = []

    def handler(model: str, body: dict) -> str:
        bodies.append(body)
        system = body["messages"][0]["content"]
        user = body["messages"][1]["content"]
        if "Analyse la scène de la fenêtre source" in user:
            return json.dumps(
                {
                    "register": "martial",
                    "speakers": [],
                    "implicits": [],
                    "references": [],
                    "risk_segments": [seg_id],
                },
                ensure_ascii=False,
            )
        if "correcteur bilingue" in system:
            return json.dumps(
                {
                    "issues": [
                        {
                            "segment_id": seg_id,
                            "category": "accuracy",
                            "severity": "major",
                            "description": "omission",
                        }
                    ],
                    "confidence": 0.9,
                    "notes": "",
                },
                ensure_ascii=False,
            )
        return _handler(model, body)

    async with session_factory() as session:
        gateway = build_stub_gateway(
            session, make_transport(handler), tmp_path / "art", run_id="translate-w1"
        )
        result = await translation_pipeline.translate_chapter(
            session, "w1", 1, gateway=gateway, settings=_settings(), models=default_models()
        )
        await session.commit()
    assert result.repair_attempts >= 1

    translate_bodies = [
        b for b in bodies if any("traducteur littéraire" in m["content"] for m in b["messages"])
    ]
    repair_bodies = [
        b for b in bodies if any("Réparation ciblée" in m["content"] for m in b["messages"])
    ]
    assert translate_bodies and repair_bodies
    assert all("reasoning_effort" not in b for b in translate_bodies), (
        "la traduction reste en passe basse (contexte déjà assemblé)"
    )
    assert any(b.get("reasoning_effort") == "high" for b in repair_bodies), (
        "les risques de scène n'escaladent que la réparation"
    )


# --- Tests ciblés (correctifs de revue) : clés de réparation, persistance,    ---
# --- ciblage des suspects, arrêt après 2 rondes, passes de juge renforcées.   ---


def test_repair_keys_ignore_llm_descriptions() -> None:
    """Invariant 1 : la description libre du juge (texte LLM) n'entre pas dans les clés.

    Deux séries de défauts identiques (mêmes IDs, catégories, gravités) mais
    décrites avec d'autres mots partagent la même clé d'appel et de ligne.
    """
    from factory.context.alias_index import AliasIndex
    from factory.context.assembler import Continuity, Window, assemble_context
    from factory.models.bible import Bible
    from factory.models.ir import Segment as IrSegment

    seg = IrSegment(
        id="w1.c0001.p00001",
        chapter_index=1,
        index=1,
        source_text="他说话。",
        source_hash="h" * 64,
        char_count=4,
    )
    window = Window(work_id="w1", chapter_index=1, segments=(seg,))
    ctx = assemble_context(
        window=window,
        bible=Bible(work_id="w1", version=1),
        alias_index=AliasIndex([]),
        arc=None,
        arc_summary=None,
        continuity=Continuity(),
        translator_model="m/t",
        prompt_version="v1",
    )
    issues_a = [
        QaIssue(
            segment_id="s1",
            category=QaCategory.ACCURACY,
            severity=QaSeverity.MAJOR,
            description="omission de X",
        )
    ]
    issues_b = [
        QaIssue(
            segment_id="s1",
            category=QaCategory.ACCURACY,
            severity=QaSeverity.MAJOR,
            description="X absent du texte cible",
        )
    ]
    assert repair_mod.repair_key(ctx, ["s1"], issues_a, [], 1, "m") == repair_mod.repair_key(
        ctx, ["s1"], issues_b, [], 1, "m"
    )
    assert repair_mod.repair_row_key(ctx, ["s1"], issues_a, [], 1, "m", "s1") == repair_mod.repair_row_key(
        ctx, ["s1"], issues_b, [], 1, "m", "s1"
    )
    assert repair_mod.repair_row_key(ctx, ["s1"], issues_a, [], 1, "m", "s1") != repair_mod.repair_row_key(
        ctx, ["s1"], issues_a, [], 1, "m", "s2"
    ), "la clé de ligne = matériel de l'appel + segment"


LONG_WORK = """第一章 窗前
他睁开眼睛看向窗外的景色，阳光洒在地板上。
他想起昨夜的那场大雨，心中不禁感慨万千。
林黛玉说她已经等了很久很久的时间了。
"""

SEG1 = "w1.c0001.p00001"
SEG2 = "w1.c0001.p00002"
SEG3 = "w1.c0001.p00003"


def _long_work_handler(model: str, body: dict) -> str:
    """Stub : traduction réelle (la branche `traducteur littéraire` est servie la
    première), omission sur SEG2, juge sans défaut, réparation qui corrige."""
    system = body["messages"][0]["content"]
    user = body["messages"][1]["content"]
    if "traducteur littéraire" in system and "FENÊTRE SOURCE" in user:
        return json.dumps(
            {
                "translations": [
                    {"id": SEG1, "target": "Il ouvrit les yeux sur le paysage dehors."},
                    {"id": SEG2, "target": "Il y songea."},  # cible trop courte : omission
                    {"id": SEG3, "target": "Lin Daiyu dit qu'elle avait attendu très longtemps déjà."},
                ]
            },
            ensure_ascii=False,
        )
    if "Analyse la scène de la fenêtre source" in user:
        return json.dumps(
            {
                "register": "martial",
                "speakers": [],
                "implicits": [],
                "references": [],
                "risk_segments": [SEG2],
            },
            ensure_ascii=False,
        )
    if "correcteur bilingue" in system:
        return json.dumps({"issues": [], "confidence": 0.9, "notes": "ok"}, ensure_ascii=False)
    if "Réparation ciblée" in system:
        seg_ids = re.findall(r"\[(w1\.c\d+\.p\d+)\]", user)
        return json.dumps(
            {
                "translations": [
                    {"id": sid, "target": "Il se remémora la pluie de la veille avec émotion."}
                    for sid in seg_ids
                ]
            },
            ensure_ascii=False,
        )
    return _handler(model, body)


async def test_partial_repair_targets_only_suspects(file_engine, tmp_path: Path) -> None:
    """F10/F7/F6 : échec omission seul → réparation ciblée, provenance préservée.

    - le message de réparation nomme le segment suspect et n'emporte que lui ;
    - les segments intacts gardent modèle traducteur + tentative 1 ;
    - le segment réparé porte le modèle de réparation (escaladé) + sa tentative ;
    - la clé de ligne dérive du matériel pré-réparation (pas du QA post-réparation).
    """
    session_factory = async_sessionmaker(file_engine, expire_on_commit=False)
    async with session_factory() as session:
        path = tmp_path / "w.txt"
        path.write_text(LONG_WORK, encoding="utf-8")
        work, rep = await pipeline.ingest_file(session, path, work_id="w1")
        assert not rep.fatal
        gateway = build_stub_gateway(
            session, make_transport(_handler), tmp_path / "art", run_id="prepass-w1"
        )
        await prepass_pipeline.run_prepass(
            session, session_factory, work, gateway, _settings(), default_models(), concurrency=2
        )
        await session.commit()

    bodies: list[dict] = []

    def handler(model: str, body: dict) -> str:
        bodies.append(body)
        return _long_work_handler(model, body)

    async with session_factory() as session:
        gateway = build_stub_gateway(
            session, make_transport(handler), tmp_path / "art", run_id="translate-w1"
        )
        result = await translation_pipeline.translate_chapter(
            session, "w1", 1, gateway=gateway, settings=_settings(), models=default_models()
        )
        await session.commit()
        assert result.accepted == 3
        assert result.repair_attempts == 1

        repair_bodies = [
            b for b in bodies if any("Réparation ciblée" in m["content"] for m in b["messages"])
        ]
        assert len(repair_bodies) == 1
        repair_user = repair_bodies[0]["messages"][1]["content"]
        assert SEG2 in repair_user, "le message nomme le segment suspect"
        assert "segments suspects" in repair_user, "les suspects des contrôles sont nommés"
        assert SEG1 not in repair_user and SEG3 not in repair_user, (
            "réparation ciblée : les segments sains ne sont pas envoyés"
        )

        rows = {
            t.segment_id: t
            for t in (await session.execute(select(Translation))).scalars().all()
            if t.status in ("accepted", "flagged")
        }
        assert set(rows) == {SEG1, SEG2, SEG3}
        translator_spec = default_models().get("translator").spec
        repair_spec = escalate_effort(default_models().get("translator"))[0].spec
        # Segments intacts : ligne initiale (modèle traducteur, tentative 1).
        for seg_id in (SEG1, SEG3):
            assert rows[seg_id].model == translator_spec
            assert rows[seg_id].attempt == 1
        # Segment réparé : modèle de réparation escaladé, tentative de la ronde.
        repaired = rows[SEG2]
        assert repaired.model == repair_spec
        assert repaired.model != translator_spec
        assert repaired.attempt == 1
        # F6 : la clé de ligne dérive du QA pré-réparation (omission en échec),
        # jamais du QA post-réparation (où plus aucun contrôle ne manque).
        pre_material = repair_mod._issues_digest(
            [SEG2], [], [DeterministicCheck(name="omission", passed=False)]
        )
        expected = idempotency_key(
            "repair", repaired.context_hash, pre_material, "1", repaired.model, SEG2
        )
        assert repaired.idempotency_key == expected
        post_material = repair_mod._issues_digest([SEG2], [], [])
        assert repaired.idempotency_key != idempotency_key(
            "repair", repaired.context_hash, post_material, "1", repaired.model, SEG2
        )


def _sticky_judge_handler(model: str, body: dict) -> str:
    """Stub : juge qui signale toujours SEG1, réparation qui ne corrige jamais."""
    system = body["messages"][0]["content"]
    user = body["messages"][1]["content"]
    if "traducteur littéraire" in system and "FENÊTRE SOURCE" in user:
        window_block = user.split("== FENÊTRE SOURCE")[1]
        translations = []
        for match in re.finditer(r"\[(w1\.c\d+\.p\d+)\]\s*(.+)", window_block):
            seg_id, source = match.group(1), match.group(2).strip()
            fr = '"Bonjour," dit Lin Daiyu.' if "林黛玉" in source else "Il ouvrit les yeux."
            translations.append({"id": seg_id, "target": fr})
        return json.dumps({"translations": translations}, ensure_ascii=False)
    if "Analyse la scène de la fenêtre source" in user:
        return json.dumps(
            {"register": "martial", "speakers": [], "implicits": [], "references": [], "risk_segments": []},
            ensure_ascii=False,
        )
    if "correcteur bilingue" in system:
        return json.dumps(
            {
                "issues": [
                    {
                        "segment_id": SEG1,
                        "category": "accuracy",
                        "severity": "major",
                        "description": "toujours faux",
                    }
                ],
                "confidence": 0.9,
                "notes": "",
            },
            ensure_ascii=False,
        )
    if "Réparation ciblée" in system:
        return json.dumps({"translations": []}, ensure_ascii=False)
    return _handler(model, body)


async def test_repair_stops_after_two_rounds(file_engine, tmp_path: Path) -> None:
    """F8 : « max 2 tentatives » = 2 rondes de réparation, jamais une 3e.

    Le juge signale un défaut persistant et la réparation ne corrige rien :
    deux rondes s'exécutent (tentatives 1 et 2), puis la fenêtre est publiée
    flaggée.
    """
    session_factory = async_sessionmaker(file_engine, expire_on_commit=False)
    await _ingest_and_prepass(session_factory, tmp_path)

    bodies: list[dict] = []

    def handler(model: str, body: dict) -> str:
        bodies.append(body)
        return _sticky_judge_handler(model, body)

    async with session_factory() as session:
        gateway = build_stub_gateway(
            session, make_transport(handler), tmp_path / "art", run_id="translate-w1"
        )
        result = await translation_pipeline.translate_chapter(
            session, "w1", 1, gateway=gateway, settings=_settings(), models=default_models()
        )
        await session.commit()
        assert result.repair_attempts == 2, "exactement 2 rondes de réparation"
        assert result.flagged == 2, "défaut persistant → publication avec flag"

        repair_bodies = [
            b for b in bodies if any("Réparation ciblée" in m["content"] for m in b["messages"])
        ]
        assert len(repair_bodies) == 2, "la 3e ronde ne s'exécute jamais"


async def test_hard_window_runs_reinforced_judge_passes(file_engine, tmp_path: Path) -> None:
    """F3 : une fenêtre dure exécute bien le mode renforcé (10 passes distinctes).

    Le chapitre à note de risque passe à `judge_passes_reinforced` (10 amorces
    distinctes) ; l'autre chapitre reste à `judge_passes` (3).
    """
    session_factory = async_sessionmaker(file_engine, expire_on_commit=False)
    await _ingest_and_prepass(session_factory, tmp_path)

    async with session_factory() as session:
        seg = (await session.execute(select(Segment).order_by(Segment.id))).scalars().first()
        assert seg is not None
        session.add(
            SegmentRisk(
                segment_id=seg.id,
                note="jeu de mots intraduisible",
                chapter_index=1,
                version=1,
                auteur="prepass",
            )
        )
        await session.commit()

    bodies: list[dict] = []

    def handler(model: str, body: dict) -> str:
        bodies.append(body)
        return _clean_handler(model, body)

    async with session_factory() as session:
        work = await persist.load_work(session, "w1")
        assert work is not None
        gateway = build_stub_gateway(
            session, make_transport(handler), tmp_path / "art", run_id="translate-w1"
        )
        await translation_pipeline.run_translation(
            session, session_factory, work, gateway, _settings(), default_models()
        )
        await session.commit()

    judge_bodies = [
        b for b in bodies if any("correcteur bilingue" in m["content"] for m in b["messages"])
    ]
    reinforced = [
        b for b in judge_bodies if re.search(r"\(passe \d+/10\)", b["messages"][1]["content"])
    ]
    default = [
        b for b in judge_bodies if re.search(r"\(passe \d+/3\)", b["messages"][1]["content"])
    ]
    assert len(reinforced) == 10, "fenêtre dure : 10 passes de juge"
    assert len(default) == 3, "fenêtre normale : 3 passes de juge"
    assert len({b["messages"][1]["content"] for b in reinforced}) == 10, (
        "chaque passe renforcée reçoit une amorce distincte"
    )


def _clean_handler(model: str, body: dict) -> str:
    """Stub : traductions saines (aucune réparation), juge sans défaut."""
    system = body["messages"][0]["content"]
    user = body["messages"][1]["content"]
    if "traducteur littéraire" in system and "FENÊTRE SOURCE" in user:
        window_block = user.split("== FENÊTRE SOURCE")[1]
        translations = []
        for match in re.finditer(r"\[(w1\.c\d+\.p\d+)\]\s*(.+)", window_block):
            seg_id, source = match.group(1), match.group(2).strip()
            if "林黛玉" in source:
                fr = '"Bonjour," dit Lin Daiyu.'
            elif "洛阳城" in source:
                fr = 'Il vit "Luoyang (ville)".'
            else:
                fr = "Il ouvrit les yeux."
            translations.append({"id": seg_id, "target": fr})
        return json.dumps({"translations": translations}, ensure_ascii=False)
    if "Analyse la scène de la fenêtre source" in user:
        return json.dumps(
            {"register": "martial", "speakers": [], "implicits": [], "references": [], "risk_segments": []},
            ensure_ascii=False,
        )
    if "correcteur bilingue" in system:
        return json.dumps({"issues": [], "confidence": 0.9, "notes": "ok"}, ensure_ascii=False)
    return _handler(model, body)

async def test_translation_progress_and_chapter_status(file_engine, tmp_path: Path) -> None:
    """W6 fine : sous-étapes de progression (traduction + QA) et statut de chapitre.

    Chaque chapitre déroule ses sous-étapes (scène, traduction, juge,
    finalisation) ; `chapters.status` reflète le verdict QA de la fenêtre.
    """
    session_factory = async_sessionmaker(file_engine, expire_on_commit=False)
    await _ingest_and_prepass(session_factory, tmp_path)

    events: list[dict] = []

    async def collect(event: dict) -> None:
        events.append(event)

    async with session_factory() as session:
        work = await persist.load_work(session, "w1")
        assert work is not None
        gateway = build_stub_gateway(
            session, make_transport(_handler), tmp_path / "art", run_id="translate-w1"
        )
        await translation_pipeline.run_translation(
            session, session_factory, work, gateway, _settings(), default_models(), progress=collect
        )
        await session.commit()

        trad_events = [e for e in events if e["phase"] == "traduction"]
        qa_events = [e for e in events if e["phase"] == "qa"]
        assert trad_events, "phase « traduction » absente de la progression"
        assert qa_events, "phase « qa » absente de la progression"
        trad_messages = " ".join(str(e.get("message", "")) for e in trad_events)
        qa_messages = " ".join(str(e.get("message", "")) for e in qa_events)
        assert "analyse de scène" in trad_messages
        assert "passe de traduction" in trad_messages
        assert "finalisation" in trad_messages
        assert "juge" in qa_messages
        assert "verdict " in qa_messages
        # Sous-étapes et paliers partagent l'échelle des chapitres de l'œuvre.
        for e in trad_events + qa_events:
            assert e["total"] == 2
        # Paliers de fin de chapitre : `chapitre i` sans détail de sous-étape.
        completions = [e for e in trad_events if " · " not in str(e.get("message", ""))]
        assert [(e["message"], e["current"]) for e in completions] == [
            ("chapitre 1", 1),
            ("chapitre 2", 2),
        ]
        # Les messages de sous-étape portent le chapitre courant.
        assert all(str(e.get("message", "")).startswith("chapitre ") for e in qa_events)

        statuses = dict(
            (await session.execute(select(ChapterRow.index, ChapterRow.status))).all()
        )
        assert set(statuses) == {1, 2}
        # `chapters.status` suit le verdict QA de chaque fenêtre.
        for e in qa_events:
            message = str(e.get("message", ""))
            verdict = "translated" if "verdict accepted" in message else None
            verdict = "flagged" if "verdict flagged" in message else verdict
            if verdict is None:
                continue
            chapter_index = int(message.split(" ")[1])
            assert statuses[chapter_index] == verdict


async def test_qa_progress_reports_repair_rounds(file_engine, tmp_path: Path) -> None:
    """W6 fine : les rondes de réparation et le verdict flaggé sont visibles en progression."""
    session_factory = async_sessionmaker(file_engine, expire_on_commit=False)
    await _ingest_and_prepass(session_factory, tmp_path)

    events: list[dict] = []

    async def collect(event: dict) -> None:
        events.append(event)

    async with session_factory() as session:
        work = await persist.load_work(session, "w1")
        assert work is not None
        gateway = build_stub_gateway(
            session, make_transport(_sticky_judge_handler), tmp_path / "art", run_id="translate-w1"
        )
        result = await translation_pipeline.run_translation(
            session, session_factory, work, gateway, _settings(), default_models(), progress=collect
        )
        await session.commit()
        assert result.total_flagged == result.total_segments

        qa_messages = [str(e.get("message", "")) for e in events if e["phase"] == "qa"]
        assert any("réparation ronde 1" in m for m in qa_messages)
        assert any("réparation ronde 2" in m for m in qa_messages)
        assert not any("réparation ronde 3" in m for m in qa_messages)
        assert any("verdict flagged" in m for m in qa_messages)

        statuses = dict(
            (await session.execute(select(ChapterRow.index, ChapterRow.status))).all()
        )
        assert statuses == {1: "flagged", 2: "flagged"}


# ---------------------------------------------------------------------------
# Seconde chance sur les segments flaggés (gate `settings.second_chance`) :
# tentative de re-traduction guidée avec le modèle dédié, re-QA complet,
# sélection du meilleur candidat (jamais contre le verdict du juge) — puis
# publication ou statu quo, avec provenance complète (invariant 9).
# ---------------------------------------------------------------------------

SC_MODEL = "unsloth/qwen3.8-27b"
SC_ROLE = "second_chance_translator"


def _sc_settings() -> Settings:
    return Settings(
        second_chance=True,
        prompts_dir=REPO_ROOT / "prompts",
        artifacts_dir=REPO_ROOT / "artifacts",
    )


def _base_text(source: str) -> str:
    """Traduction initiale stub : termes de bible respectés (contrôle `names`)."""
    if "林黛玉" in source:
        return "Lin Daiyu."
    if "洛阳城" in source:
        return "Luoyang (ville)."
    return "Il vint."


def _sc_text(source: str) -> str:
    """Re-traduction de seconde chance : même contenu, marqueur `Sc`."""
    return "Sc " + _base_text(source)


def _second_chance_handler(*, judge_flags_sc: bool):
    """Handler avec seconde chance : le juge flaggue (confiance basse) les
    traductions initiales et — sauf `judge_flags_sc` — valide les re-traductions
    du modèle dédié (marqueur `Sc` dans le texte)."""

    def handler(model: str, body: dict) -> str:
        system = body["messages"][0]["content"]
        user = body["messages"][1]["content"]
        # Tentative de seconde chance : même prompt de réparation ciblée, rôle
        # (modèle) dédié — ciblage par les IDs de segments du message.
        if model == SC_MODEL and "Réparation ciblée" in system:
            pairs = re.findall(r"\[(w1\.c\d+\.p\d+)\] source : (.+)", user)
            return json.dumps(
                {"translations": [{"id": sid, "target": _sc_text(src)} for sid, src in pairs]},
                ensure_ascii=False,
            )
        # Traduction initiale : dispatchée ici — le prompt de traduction cite
        # « guide de style » (préfixe stable) et `_handler` répondrait avec le
        # JSON du guide de style.
        if "traducteur littéraire" in system:
            window_block = user.split("== FENÊTRE SOURCE")[1]
            translations = [
                {"id": m.group(1), "target": _base_text(m.group(2).strip())}
                for m in re.finditer(r"\[(w1\.c\d+\.p\d+)\]\s*(.+)", window_block)
            ]
            return json.dumps({"translations": translations}, ensure_ascii=False)
        if "correcteur bilingue" in system:
            flagged = judge_flags_sc or "Sc " not in user
            confidence = 0.35 if flagged else 0.95
            return json.dumps(
                {"issues": [], "confidence": confidence, "notes": "ok"}, ensure_ascii=False
            )
        return _handler(model, body)

    return handler


async def test_second_chance_rescues_flagged_window(file_engine, tmp_path: Path) -> None:
    """Fenêtre flaggée → seconde chance → `accepted` publié avec `attempt=2` et le
    modèle dédié ; compteurs et provenance (`llm_calls` rôle dédié, lignes
    `translations`) à l'appui."""
    session_factory = async_sessionmaker(file_engine, expire_on_commit=False)
    await _ingest_and_prepass(session_factory, tmp_path)

    async with session_factory() as session:
        work = await persist.load_work(session, "w1")
        assert work is not None
        gateway = build_stub_gateway(
            session,
            make_transport(_second_chance_handler(judge_flags_sc=False)),
            tmp_path / "art",
            run_id="translate-w1",
        )
        result = await translation_pipeline.run_translation(
            session, session_factory, work, gateway, _sc_settings(), default_models()
        )
        await session.commit()

        # Le candidat de seconde chance (accepted) l'emporte sur le candidat
        # initial (flagged) : publié, compté.
        assert result.total_accepted == result.total_segments == 4
        assert result.total_flagged == 0
        assert result.total_second_chance == 4
        assert result.total_second_chance_attempts == 2  # une tentative par fenêtre (2 chapitres)
        assert result.total_repairs == 0

        rows = (await session.execute(select(Translation))).scalars().all()
        final = [t for t in rows if t.status in ("accepted", "flagged")]
        assert len(final) == 4
        for t in final:
            assert t.model == SC_MODEL, "ligne publiée = spec du modèle de seconde chance"
            assert t.attempt == 2, "tentative = max + 1 (lignes précédentes conservées)"
            assert t.status == "accepted"
            assert t.idempotency_key

        # Provenance : chaque appel de la seconde chance est journalisé sous le
        # rôle dédié (invariant 9).
        calls = (
            (await session.execute(select(LlmCall).where(LlmCall.role == SC_ROLE))).scalars().all()
        )
        assert len(calls) == 2, "une tentative de seconde chance par fenêtre"
        assert all(c.model == SC_MODEL and c.idempotency_key for c in calls)


async def test_second_chance_keeps_initial_candidate_when_still_flagged(
    file_engine, tmp_path: Path
) -> None:
    """Seconde chance sans amélioration : le candidat initial est conservé et le
    flag est publié comme avant — la tentative écartée reste lisible (bornage à
    une seule tentative, provenance conservée)."""
    session_factory = async_sessionmaker(file_engine, expire_on_commit=False)
    await _ingest_and_prepass(session_factory, tmp_path)

    async with session_factory() as session:
        work = await persist.load_work(session, "w1")
        assert work is not None
        gateway = build_stub_gateway(
            session,
            make_transport(_second_chance_handler(judge_flags_sc=True)),
            tmp_path / "art",
            run_id="translate-w1",
        )
        result = await translation_pipeline.run_translation(
            session, session_factory, work, gateway, _sc_settings(), default_models()
        )
        await session.commit()

        # Toujours flaggé des deux côtés, scores égaux → statu quo (jamais
        # contre le verdict du juge, jamais de rejeu du candidat initial).
        assert result.total_flagged == result.total_segments == 4
        assert result.total_second_chance == 0
        assert result.total_second_chance_attempts == 2  # bornage : une tentative par fenêtre

        rows = (await session.execute(select(Translation))).scalars().all()
        final = [t for t in rows if t.status in ("accepted", "flagged")]
        assert len(final) == 4
        for t in final:
            assert t.model == "anthropic/claude-opus-4-1", "candidat initial conservé"
            assert t.attempt == 1
            assert t.status == "flagged"
        # La tentative écartée est conservée, jamais publiée (invariant 9).
        discarded = [t for t in rows if t.model == SC_MODEL]
        assert len(discarded) == 4
        assert all(t.status == "superseded" and t.attempt == 2 for t in discarded)

        # Bornage : une seule tentative de seconde chance par fenêtre (2 chapitres).
        calls = (
            (await session.execute(select(LlmCall).where(LlmCall.role == SC_ROLE))).scalars().all()
        )
        assert len(calls) == 2

        # Le re-QA de la tentative écartée est rattaché à sa ligne (provenance).
        qa_on_discarded = (
            (
                await session.execute(
                    select(QaResult)
                    .join(Translation, QaResult.translation_id == Translation.id)
                    .where(Translation.model == SC_MODEL, QaResult.kind == "judge")
                )
            )
            .scalars()
            .all()
        )
        assert qa_on_discarded


async def test_second_chance_gate_off_is_a_noop(file_engine, tmp_path: Path) -> None:
    """Gate fermé (défaut) : comportement inchangé — aucune tentative, aucun
    compteur, aucune ligne sous le modèle dédié."""
    session_factory = async_sessionmaker(file_engine, expire_on_commit=False)
    await _ingest_and_prepass(session_factory, tmp_path)

    async with session_factory() as session:
        work = await persist.load_work(session, "w1")
        assert work is not None
        gateway = build_stub_gateway(
            session,
            make_transport(_second_chance_handler(judge_flags_sc=False)),
            tmp_path / "art",
            run_id="translate-w1",
        )
        result = await translation_pipeline.run_translation(
            session, session_factory, work, gateway, _settings(), default_models()
        )
        await session.commit()

        assert result.total_flagged == result.total_segments == 4
        assert result.total_second_chance == 0
        assert result.total_second_chance_attempts == 0

        rows = (await session.execute(select(Translation))).scalars().all()
        assert [t for t in rows if t.model == SC_MODEL] == []
        calls = (
            (await session.execute(select(LlmCall).where(LlmCall.role == SC_ROLE))).scalars().all()
        )
        assert calls == []
