"""Intégration : pré-passe complet (map → reduce → nomenclature → style → revue → gel).

Corpus miniature + LLM stub. Critère M1 : collisions résolues, décisions justifiées,
bible v0 gelée avec manifeste, idempotence. Base SQLite fichier (le map parallèle
ouvre une session par chapitre : plusieurs connexions sûres).
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from factory.config import Settings
from factory.db.orm import Base, Entity, Run, StyleGuide, Summary, TermDecision
from factory.ingestion import pipeline
from factory.prepass import map as map_mod
from factory.prepass import naming as naming_mod
from factory.prepass import pipeline as prepass_pipeline
from tests.helpers import build_stub_gateway, default_models, make_transport

REPO_ROOT = Path(__file__).resolve().parents[2]

WORK = """第一章 醒来
他睁开眼睛。
"你醒了。"林黛玉说。
第二章 入城
他来到洛阳城。
青云宗的人在等他。
"""

WORK_EN = """Chapter 1
Gareth rode through Aldervale.
Chapter 2
The Red Company waited at the gates.
Gareth raised his hand.
"""


def _handler(model: str, body: dict) -> str:
    system = body["messages"][0]["content"]
    if "nommeur" in system:
        payload = json.loads(body["messages"][1]["content"])
        decisions = []
        for e in payload["entites_a_trancher"]:
            candidates = e.get("formes_mecaniques_candidates") or []
            if candidates:
                decisions.append(
                    {
                        "entity_id": e["entity_id"],
                        "strategie": "transliterate",
                        "target_form": candidates[0],
                        "confidence": 0.9,
                        "justification": "Candidat mécanique retenu.",
                    }
                )
            else:
                decisions.append(
                    {
                        "entity_id": e["entity_id"],
                        "strategie": "keep",
                        "target_form": e["canonical_form"],
                        "confidence": 0.9,
                        "justification": "Forme conservée.",
                    }
                )
        return json.dumps({"decisions": decisions}, ensure_ascii=False)
    if "extracteur" in system:
        return json.dumps(
            {
                "entities": [
                    {"form": "林黛玉", "type": "character", "role": "protagonist"},
                    {"form": "洛阳城", "type": "place", "role": "mention"},
                    {"form": "青云宗", "type": "faction", "role": "secondary"},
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
                "voice": "narration à la 3e personne",
                "tense": "passé",
                "register_by_scene": {"dialogue": "vivant", "narration": "soutenu"},
                "chengyu": "traduire le sens",
                "poetry": "vers libres",
                "onomatopoeia": "adaptées",
                "system_messages": "entre crochets",
            },
            ensure_ascii=False,
        )
    if "relecteur" in system:
        return json.dumps({"verdicts": []})
    if "conseil" in system:
        return json.dumps({"target_form": "X", "justification": "ok"})
    if "entité ambiguë" in system:
        return json.dumps({"type": "character", "reason": "ok"})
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


async def test_prepass_full_pipeline(file_engine, tmp_path: Path) -> None:
    session_factory = async_sessionmaker(file_engine, expire_on_commit=False)
    async with session_factory() as session:
        path = tmp_path / "w.txt"
        path.write_text(WORK, encoding="utf-8")
        work, rep = await pipeline.ingest_file(session, path, work_id="w1")
        assert not rep.fatal

        gateway = build_stub_gateway(
            session, make_transport(_handler), tmp_path / "art", run_id="prepass-w1"
        )
        result = await prepass_pipeline.run_prepass(
            session, session_factory, work, gateway, _settings(), default_models(), concurrency=2
        )
        await session.commit()

        assert result.entity_count == 3
        assert result.decision_count == 3
        assert result.collision_count == 0
        assert result.bible_version == 1
        # A-8 (D-Q9) : dégradations visibles dans le bilan — le stub réclame
        # les trois entités pour chaque chapitre, aucune n'y figure toutes :
        # les formes introuvables sont rapportées, le plafond de variantes
        # n'est pas atteint, aucun profil de langue ne tombe sur `other`.
        assert result.variant_pairs_dropped == 0
        assert result.unfound_forms == ["林黛玉", "洛阳城", "青云宗"]
        assert result.profile_fallbacks == {}


        entities = (await session.execute(select(Entity))).scalars().all()
        assert {e.canonical_form for e in entities} == {"林黛玉", "洛阳城", "青云宗"}

        decisions = (await session.execute(select(TermDecision))).scalars().all()
        by_fr = {d.target_form: d for d in decisions}
        assert by_fr["Lin Daiyu"].strategie == "namer : transliterate"
        assert by_fr["Luoyang (ville)"].strategie == "namer : transliterate"
        assert by_fr["Secte de Qingyun"].strategie == "namer : transliterate"
        assert all(d.justification for d in decisions)
        assert all(d.auteur == "namer" for d in decisions), (
            "D-N2 : le namer décide le périmètre zh-s, aucune ligne mécanique"
        )
        assert all(d.confidence == 0.9 for d in decisions), (
            "la confiance déclarée par le namer est persistée (N5)"
        )

        guides = (await session.execute(select(StyleGuide))).scalars().all()
        assert len(guides) == 1 and guides[0].version == 1
        assert guides[0].content["voice"] == "narration à la 3e personne"
        summaries = (await session.execute(select(Summary))).scalars().all()
        scopes = {s.scope for s in summaries}
        assert scopes == {"chapter", "arc", "work"}, (
            "résumés hiérarchiques produits (C1.2)"
        )
        assert sum(1 for s in summaries if s.scope == "chapter") == 2
        runs = (await session.execute(select(Run))).scalars().all()
        assert len(runs) == 1
        assert runs[0].status == "frozen"
        assert runs[0].bible_version == 1
        assert runs[0].models["judge"] != runs[0].models["translator"]
        assert runs[0].config_version == 1
        # Manifeste de run : la config par rôle (modèle, raisonnement, transport)
        # est conservée en entier — provenance complète (invariant 9). Le champ
        # `fallback` a disparu (annexe 1a) ; les anciens manifestes restent lisibles.
        manifest = runs[0].models["translator"]
        assert manifest["model"] == "anthropic/claude-opus-4-1"
        assert {
            "model", "thinking", "reasoning_effort", "reasoning_budget",
            "max_token", "output_mode", "backend_id",
        } <= set(manifest)
        assert "fallback" not in manifest


async def test_prepass_series_child_reads_prior_summary(file_engine, tmp_path: Path) -> None:
    """S12.1 : l'enfant d'une serie lit le resume du parent (v6), sans copie.

    Le parent est pre-passe d'abord (resume d'oeuvre produit), puis l'enfant
    `sequel` est pre-passe : son map recoit le resume du parent dans le prompt
    v6, la cle d'idempotence porte la reference/version, le manifeste distingue
    le contexte serie, et les autres roles restent sur la version globale.
    """
    from factory.db.orm import LlmCall
    from factory.models.relations import RelationKind

    session_factory = async_sessionmaker(file_engine, expire_on_commit=False)
    child_prompts: list[str] = []

    def handler(model: str, body: dict) -> str:
        system = body["messages"][0]["content"]
        if "extracteur" in system:
            child_prompts.append(system)
        return _handler(model, body)

    async with session_factory() as session:
        parent_path = tmp_path / "parent.txt"
        parent_path.write_text(WORK, encoding="utf-8")
        parent, rep = await pipeline.ingest_file(session, parent_path, work_id="s-parent")
        assert not rep.fatal
        gateway = build_stub_gateway(
            session, make_transport(_handler), tmp_path / "art-parent", run_id="prepass-parent"
        )
        await prepass_pipeline.run_prepass(
            session, session_factory, parent, gateway, _settings(), default_models(), concurrency=2
        )
        await session.commit()
        parent_summary = (
            (
                await session.execute(
                    select(Summary).where(Summary.work_id == "s-parent", Summary.scope == "work")
                )
            )
            .scalars()
            .first()
        )
        assert parent_summary is not None
        parent_text = parent_summary.text
        parent_version = parent_summary.version

        child_path = tmp_path / "child.txt"
        child_path.write_text(WORK, encoding="utf-8")
        child, rep = await pipeline.ingest_file(
            session,
            child_path,
            work_id="s-child",
            relation=RelationKind.SEQUEL,
            related_work_id="s-parent",
        )
        assert not rep.fatal
        child_prompts.clear()
        gateway = build_stub_gateway(
            session, make_transport(handler), tmp_path / "art-child", run_id="prepass-child"
        )
        await prepass_pipeline.run_prepass(
            session, session_factory, child, gateway, _settings(), default_models(), concurrency=2
        )
        await session.commit()

        assert child_prompts, "le map de l'enfant a appele l'extracteur"
        assert all(parent_text in prompt for prompt in child_prompts), (
            "le resume du parent est lu a travers dans le prompt d'extraction"
        )

        calls = (
            (await session.execute(select(LlmCall).where(LlmCall.run_id == "prepass-child"))).scalars().all()
        )
        extractor_versions = {c.prompt_version for c in calls if c.role == "extractor"}
        other_versions = {c.prompt_version for c in calls if c.role != "extractor"}
        assert extractor_versions == {"v6"}, "seule l'extraction passe en v6"
        assert other_versions == {"v5"}, "les autres roles restent sur la version globale"

        runs = (await session.execute(select(Run).where(Run.id.like("prepass-s-child%")))).scalars().all()
        assert len(runs) == 1
        config = runs[0].config
        assert config["extract_prompt_version"] == "v6"
        assert config["series_context"] == {
            "ref_id": "s-parent",
            "version": parent_version,
            "kind": RelationKind.SEQUEL.value,
        }
        assert config["extract_prompt_fingerprint"]

        parent_runs = (
            (await session.execute(select(Run).where(Run.id.like("prepass-s-parent%")))).scalars().all()
        )
        assert len(parent_runs) == 1
        assert "extract_prompt_version" not in parent_runs[0].config
        assert "series_context" not in parent_runs[0].config

        # Lecture a travers : le resume du parent n'est ni copie ni mute.
        refreshed = (
            (
                await session.execute(
                    select(Summary).where(Summary.work_id == "s-parent", Summary.scope == "work")
                )
            )
            .scalars()
            .first()
        )
        assert refreshed is not None
        assert refreshed.text == parent_text
        assert refreshed.version == parent_version


async def test_prepass_map_unlimited_concurrency_processes_all_chapters(
    file_engine, tmp_path: Path
) -> None:
    """`concurrency=0` = illimité : le map ne bloque pas et couvre tous les chapitres."""
    session_factory = async_sessionmaker(file_engine, expire_on_commit=False)
    async with session_factory() as session:
        path = tmp_path / "w.txt"
        path.write_text(WORK, encoding="utf-8")
        work, rep = await pipeline.ingest_file(session, path, work_id="w-unlimited")
        assert not rep.fatal

        gateway = build_stub_gateway(
            session, make_transport(_handler), tmp_path / "art", run_id="map-unlimited"
        )
        extractions = await asyncio.wait_for(
            map_mod.map_work(
                gateway,
                session_factory,
                work,
                prompt_version=_settings().prompts_version,
                model=default_models().get("extractor").spec,
                concurrency=0,
            ),
            timeout=10,
        )
        await session.commit()
        assert sorted(extractions) == [chapter.index for chapter in work.chapters]


async def test_prepass_without_namer_prompt_persists_mechanical_with_warning(
    file_engine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Prompt namer absent : repli dégradé visible — les propositions mécaniques
    sont persistées et relues, l'état est annoncé dans la progression."""
    monkeypatch.setattr(naming_mod, "namer_system_prompt", lambda *args, **kwargs: None)
    session_factory = async_sessionmaker(file_engine, expire_on_commit=False)
    async with session_factory() as session:
        path = tmp_path / "w.txt"
        path.write_text(WORK, encoding="utf-8")
        work, rep = await pipeline.ingest_file(session, path, work_id="w1")
        assert not rep.fatal

        events: list[dict] = []

        async def collect(event: dict) -> None:
            events.append(dict(event))

        gateway = build_stub_gateway(
            session, make_transport(_handler), tmp_path / "art", run_id="prepass-w1"
        )
        result = await prepass_pipeline.run_prepass(
            session,
            session_factory,
            work,
            gateway,
            _settings(),
            default_models(),
            concurrency=2,
            progress=collect,
        )
        await session.commit()

        assert result.entity_count == 3
        assert result.decision_count == 3
        decisions = (await session.execute(select(TermDecision))).scalars().all()
        assert {d.target_form for d in decisions} == {
            "Lin Daiyu",
            "Luoyang (ville)",
            "Secte de Qingyun",
        }
        assert all(d.auteur == "nomenclature" for d in decisions), (
            "repli dégradé explicite : décisions mécaniques persistées"
        )
        assert all(d.confidence is None for d in decisions)
        nommage_events = [e for e in events if e["phase"] == "nommage"]
        assert any(
            "prompt namer absent" in e["message"] and "mécaniques" in e["message"]
            for e in nommage_events
        ), "la dégradation est visible dans la progression"


async def test_prepass_naming_for_identity_profiles(file_engine, tmp_path: Path) -> None:
    """N2/D-N2 : profil sans règle mécanique (`identity`, en→fr) — le namer
    tranche toutes les entités, persiste `auteur="namer"` version 1, et les
    décisions comptent au bilan ; l'en-tête du lot embarque résumé d'œuvre et
    guide de style pour la cohérence éditoriale."""
    session_factory = async_sessionmaker(file_engine, expire_on_commit=False)
    naming_payloads: list[dict] = []

    def handler(model: str, body: dict) -> str:
        system = body["messages"][0]["content"]
        if "nommeur" in system:
            payload = json.loads(body["messages"][1]["content"])
            naming_payloads.append(payload)
            return json.dumps(
                {
                    "decisions": [
                        {
                            "entity_id": e["entity_id"],
                            "strategie": "keep",
                            "target_form": f"FR {e['canonical_form']}",
                            "confidence": 0.9,
                            "justification": "Décision éditoriale du test.",
                        }
                        for e in payload["entites_a_trancher"]
                    ]
                },
                ensure_ascii=False,
            )
        if "extracteur" in system:
            # Extraction du corpus anglais : Gareth, Aldervale, Red Company —
            # pas les entités chinoises du `_handler` du module.
            return json.dumps(
                {
                    "entities": [
                        {"form": "Gareth", "type": "character", "role": "protagonist"},
                        {"form": "Aldervale", "type": "place", "role": "mention"},
                        {"form": "Red Company", "type": "faction", "role": "secondary"},
                    ],
                    "register": {"dominant": "martial", "notes": ""},
                    "summary": "Résumé du chapitre.",
                    "risks": [],
                },
                ensure_ascii=False,
            )
        return _handler(model, body)

    async with session_factory() as session:
        path = tmp_path / "w-en.txt"
        path.write_text(WORK_EN, encoding="utf-8")
        work, rep = await pipeline.ingest_file(session, path, work_id="w-en")
        assert not rep.fatal
        assert work.source_language == "en", "texte latin détecté comme anglais"

        gateway = build_stub_gateway(
            session, make_transport(handler), tmp_path / "art", run_id="prepass-en"
        )
        result = await prepass_pipeline.run_prepass(
            session, session_factory, work, gateway, _settings(), default_models(), concurrency=2
        )
        await session.commit()

        assert result.entity_count == 3
        assert result.decision_count == 3, "les décisions du namer comptent au bilan"
        decisions = (await session.execute(select(TermDecision))).scalars().all()
        assert len(decisions) == 3
        assert all(d.auteur == "namer" for d in decisions)
        assert all(d.version == 1 for d in decisions)
        assert all(d.strategie == "namer : keep" for d in decisions)
        assert {d.target_form for d in decisions} == {
            "FR Gareth",
            "FR Aldervale",
            "FR Red Company",
        }
        # Un lot pour trois entités ; l'ordre du lot est déterministe
        # (fréquence décroissante puis forme) et l'en-tête est complet.
        assert len(naming_payloads) == 1
        assert naming_payloads[0]["resume_oeuvre"], "le résumé d'œuvre précède le nommage"
        assert naming_payloads[0]["guide_de_style"] is not None
        assert [e["canonical_form"] for e in naming_payloads[0]["entites_a_trancher"]] == [
            "Aldervale",
            "Gareth",
            "Red Company",
        ]
        assert all(
            e["forme_mecanique"] is None
            and e["formes_mecaniques_candidates"] == []
            for e in naming_payloads[0]["entites_a_trancher"]
        ), "profil identité : aucun candidat mécanique"


async def test_prepass_never_retranches_human_or_inherited(file_engine, tmp_path: Path) -> None:
    """N3/D-N6 : les décisions `human` et `inherited` sortent de la relecture.

    Une décision humaine (édition de la bible) et une héritée d'une série
    existent avant le run : la revue ne les reçoit pas — le relecteur ne les
    voit pas, le conseil ne peut pas les écraser (D-N8), et le namer ne les
    re-nomme pas (`decided_entity_ids` lit tout auteur confondu).
    """
    from factory.prepass.reduce import entity_id

    session_factory = async_sessionmaker(file_engine, expire_on_commit=False)
    reviewed: list[list[str]] = []

    def handler(model: str, body: dict) -> str:
        system = body["messages"][0]["content"]
        if "relecteur" in system:
            payload = json.loads(body["messages"][1]["content"].split("Décisions à relire :\n")[1])
            reviewed.append([item["canonical_form"] for item in payload])
            return json.dumps({"verdicts": []})
        return _handler(model, body)

    async with session_factory() as session:
        path = tmp_path / "w.txt"
        path.write_text(WORK, encoding="utf-8")
        work, rep = await pipeline.ingest_file(session, path, work_id="w1")
        assert not rep.fatal
        # Entités + décisions pré-existantes, comme après une édition humaine
        # de la bible et un héritage de série.
        seeded = [
            ("林黛玉", "character", "human", "Dai Yu la Poète"),
            ("洛阳城", "place", "inherited", "Luoyang la Cité"),
        ]
        for form, etype, _auteur, _target in seeded:
            session.add(Entity(id=entity_id("w1", form), work_id="w1", type=etype, canonical_form=form))
        await session.flush()
        for form, _etype, auteur, target in seeded:
            session.add(
                TermDecision(
                    entity_id=entity_id("w1", form),
                    target_form=target,
                    strategie=auteur,
                    justification="décision préexistante",
                    version=1,
                    auteur=auteur,
                )
            )
        await session.commit()

        gateway = build_stub_gateway(
            session, make_transport(handler), tmp_path / "art", run_id="prepass-w1"
        )
        result = await prepass_pipeline.run_prepass(
            session, session_factory, work, gateway, _settings(), default_models(), concurrency=2
        )
        await session.commit()

        assert reviewed == [["青云宗"]], (
            "seule l'entité sans décision human/inherited est relue"
        )
        assert result.decision_count == 3
        rows = (
            await session.execute(
                select(TermDecision).where(TermDecision.auteur.in_(("human", "inherited")))
            )
        ).scalars().all()
        assert len(rows) == 2, "aucune re-version, aucune réécriture"
        assert {r.target_form for r in rows} == {"Dai Yu la Poète", "Luoyang la Cité"}
        assert all(r.version == 1 for r in rows)


async def test_prepass_is_idempotent(file_engine, tmp_path: Path) -> None:
    session_factory = async_sessionmaker(file_engine, expire_on_commit=False)
    async with session_factory() as session:
        path = tmp_path / "w.txt"
        path.write_text(WORK, encoding="utf-8")
        work, _rep = await pipeline.ingest_file(session, path, work_id="w1")
        await session.commit()

        settings = _settings()
        models = default_models()

        gateway = build_stub_gateway(
            session, make_transport(_handler), tmp_path / "art", run_id="prepass-w1"
        )
        await prepass_pipeline.run_prepass(session, session_factory, work, gateway, settings, models)
        await session.commit()
        n1 = (await session.execute(select(TermDecision))).scalars().all()

        gateway2 = build_stub_gateway(
            session, make_transport(_handler), tmp_path / "art", run_id="prepass-w1"
        )
        await prepass_pipeline.run_prepass(session, session_factory, work, gateway2, settings, models)
        await session.commit()
        n2 = (await session.execute(select(TermDecision))).scalars().all()

        assert len(n1) == len(n2) == 3
        runs = (await session.execute(select(Run))).scalars().all()
        assert len(runs) == 1


async def test_map_failure_consolidates_and_keeps_successes(file_engine, tmp_path: Path) -> None:
    """Un chapitre en échec n'interrompt pas les autres : erreur consolidée.

    Parité avec le map Batch : les extractions réussies sont conservées (chaque
    chapitre commit), l'erreur finale liste les chapitres fautifs **et la cause
    racine** (indébuggable sans elle). Les tentatives échouées restent
    journalisées (`llm_calls`, invariant 9) malgré le rollback du chapitre. Le
    champ `role` normalisé (`"place"` → `mention`) ne fait plus échouer une
    extraction.
    """
    from factory.db.orm import LlmCall
    from factory.llm.client import LlmError

    session_factory = async_sessionmaker(file_engine, expire_on_commit=False)
    async with session_factory() as session:
        path = tmp_path / "w.txt"
        path.write_text(WORK, encoding="utf-8")
        work, rep = await pipeline.ingest_file(session, path, work_id="w1")
        assert not rep.fatal

        def handler(model: str, body: dict) -> str:
            system = body["messages"][0]["content"]
            user = body["messages"][1]["content"]
            if "extracteur" in system:
                if "Chapitre 2" in user:
                    return '{"entities": "pas une liste"}'
                return json.dumps(
                    {
                        "entities": [
                            {"form": "林黛玉", "type": "character", "role": "place"},
                        ],
                        "register": {"dominant": "martial", "notes": ""},
                        "summary": "Résumé du chapitre.",
                        "risks": [],
                    },
                    ensure_ascii=False,
                )
            raise AssertionError(f"prompt inattendu : {system[:60]}")

        gateway = build_stub_gateway(
            session, make_transport(handler), tmp_path / "art", run_id="prepass-w1"
        )
        with pytest.raises(LlmError, match="c0002") as excinfo:
            await prepass_pipeline.run_prepass(
                session, session_factory, work, gateway, _settings(), default_models(),
                concurrency=2,
            )
        message = str(excinfo.value)
        assert "cause(s)" in message
        assert "schéma non conforme" in message
        await session.commit()

        # Le chapitre 1 est conservé malgré l'échec du chapitre 2.
        summaries = (await session.execute(select(Summary))).scalars().all()
        assert [s.ref_id for s in summaries if s.scope == "chapter"] == ["w1.c0001"]

        # Invariant 9 : les tentatives du chapitre 2 sont journalisées `error`
        # (le rollback du chapitre ne les efface pas) — jamais un cache.
        errors = (
            (await session.execute(select(LlmCall).where(LlmCall.status == "error"))).scalars().all()
        )
        assert errors, "tentatives échouées non journalisées"
        assert all(row.idempotency_key for row in errors)


async def test_prepass_progress_per_phase(file_engine, tmp_path: Path) -> None:
    """W6 : progression par phase — chaque type de requête repart à zéro.

    Palier par chapitre sur le map, palier par appel de pliage sur les résumés
    (plan annoncé = paliers émis), une unité par phase simple. Pas d'échelle
    globale monotone : `current`/`total` sont ceux de la phase courante.
    """
    session_factory = async_sessionmaker(file_engine, expire_on_commit=False)
    async with session_factory() as session:
        path = tmp_path / "w.txt"
        path.write_text(WORK, encoding="utf-8")
        work, rep = await pipeline.ingest_file(session, path, work_id="w1")
        assert not rep.fatal

        gateway = build_stub_gateway(
            session, make_transport(_handler), tmp_path / "art", run_id="prepass-w1"
        )
        events: list[dict] = []

        async def collect(event: dict) -> None:
            events.append(dict(event))

        await prepass_pipeline.run_prepass(
            session,
            session_factory,
            work,
            gateway,
            _settings(),
            default_models(),
            concurrency=2,
            progress=collect,
        )
        await session.commit()

    phases = ["map", "résumés", "réduction", "nomenclature", "guide de style", "revue", "gel"]
    for phase in phases:
        phase_events = [e for e in events if e["phase"] == phase]
        assert phase_events, f"phase absente de la progression : {phase}"
        assert phase_events[0]["current"] == 0, f"{phase} doit repartir à zéro"
        # Segments par type de requête : total constant, paliers de 0 à total.
        segments: list[list[dict]] = []
        for e in phase_events:
            if e["current"] == 0 or not segments:
                segments.append([])
            segments[-1].append(e)
        for seg in segments:
            total = seg[0]["total"]
            assert all(e["total"] == total for e in seg), phase
            assert [e["current"] for e in seg] == list(range(total + 1)), phase

    map_events = [e for e in events if e["phase"] == "map"]
    assert map_events[0]["total"] == 2, "échelle du map : chapitres de l'œuvre"
    assert [e["current"] for e in map_events] == [0, 1, 2]

    fold_events = [e for e in events if e["phase"] == "résumés"]
    total_folds = fold_events[0]["total"]
    assert total_folds >= 2, "au moins un pliage d'arc + un pliage d'œuvre"
    assert [e["current"] for e in fold_events] == list(range(total_folds + 1))

    # Réduction : au moins le segment de persistance ; les segments « variantes »
    # et « types » s'ajoutent dès qu'il y a des validations. Le message de
    # persistance peut porter un suffixe « dégradations » (A-8) sans changer
    # l'échelle des paliers.
    reduce_events = [e for e in events if e["phase"] == "réduction"]
    assert any(
        e["message"].startswith("persistance des entités et faits") for e in reduce_events
    )

    for phase in ("nomenclature", "guide de style", "gel"):
        simple = [e for e in events if e["phase"] == phase]
        assert [e["current"] for e in simple] == [0, 1], phase
        assert simple[0]["total"] == 1

    # W6 detail : les champs legacy restent presents et chaque evenement porte
    # une jauge globale (chapitres) et une jauge de tache.
    for event in events:
        assert {"phase", "current", "total"} <= set(event)
        assert event["overall"]["unit"] == "chapters"
        assert event["overall"]["label"] == "prepass"
        assert "task" in event
        assert event["task"]["unit"] in {"chapters", "calls", "steps"}
    overall = [int(e["overall"]["current"]) for e in events]
    assert overall == sorted(overall), "jauge globale monotone"
    assert overall[-1] == 2, "jauge globale : tous les chapitres traites"


async def test_prepass_resume_after_mid_fold_failure_reuses_done_folds(
    file_engine, tmp_path: Path
) -> None:
    """Reprise après pépin : un pliage commité n'est jamais re-généré (invariant 6).

    Run 1 : panne injectée pendant les résumés, après le premier pliage. Run 2 :
    reprise — seuls les pliages non aboutis re-tournent, les appels déjà
    journalisés (`llm_calls`, commités au fil de l'eau) sont rejoués du cache.
    """
    from factory.llm.client import LlmError
    from factory.prepass import summaries as summaries_mod

    session_factory = async_sessionmaker(file_engine, expire_on_commit=False)
    state = {"run": 1, "fold_attempts": 0, "run2_folds": 0}

    def handler(model: str, body: dict) -> str:
        system = body["messages"][0]["content"]
        if "résumé de synthèse" in system:
            if state["run"] == 1:
                state["fold_attempts"] += 1
                if state["fold_attempts"] >= 2:
                    raise RuntimeError("panne injectée")
            else:
                state["run2_folds"] += 1
        return _handler(model, body)

    path = tmp_path / "w.txt"
    path.write_text(WORK, encoding="utf-8")

    # Run 1 : casse au milieu des résumés — aucune persistance de fin d'étape.
    async with session_factory() as session:
        work, rep = await pipeline.ingest_file(session, path, work_id="w1")
        assert not rep.fatal
        gateway = build_stub_gateway(
            session, make_transport(handler), tmp_path / "art", run_id="prepass-w1"
        )
        with pytest.raises(LlmError):
            await prepass_pipeline.run_prepass(
                session, session_factory, work, gateway, _settings(), default_models(),
                concurrency=2,
            )
    assert state["fold_attempts"] >= 2, "le run 1 doit casser pendant les pliages"

    # Run 2 : reprise sur une session neuve (l'ancienne a roll back son reste).
    state["run"] = 2
    async with session_factory() as session:
        plan = await summaries_mod.summary_fold_plan(session, work)
        assert plan >= 2
        gateway = build_stub_gateway(
            session, make_transport(handler), tmp_path / "art", run_id="prepass-w1"
        )
        result = await prepass_pipeline.run_prepass(
            session, session_factory, work, gateway, _settings(), default_models(),
            concurrency=2,
        )
        await session.commit()
    assert result.bible_version == 1
    assert state["run2_folds"] == plan - 1, (
        "exactement les pliages non aboutis re-tournent : le pliage commité du "
        "run 1 est rejoué du cache, jamais re-généré"
    )


async def test_prepass_stop_after_summaries_keeps_them_on_restart(
    file_engine, tmp_path: Path
) -> None:
    """Scénario réel : arrêt juste après les résumés (au seuil de la réduction).

    La reprise ne doit re-générer ni les extractions du map, ni les résumés
    déjà terminés — seule la suite (réduction…) est traitée.
    """
    from factory.orchestration.errors import JobCanceled

    session_factory = async_sessionmaker(file_engine, expire_on_commit=False)
    counts = {"fold": 0, "extract": 0}

    def handler(model: str, body: dict) -> str:
        system = body["messages"][0]["content"]
        if "résumé de synthèse" in system:
            counts["fold"] += 1
        if "extracteur" in system:
            counts["extract"] += 1
        return _handler(model, body)

    ticks = {"n": 0}

    async def stop_before_reduce() -> None:
        # 2 checkpoints du map + 1 par phase : le 4e ouvre la réduction.
        ticks["n"] += 1
        if ticks["n"] >= 4:
            raise JobCanceled()

    path = tmp_path / "w.txt"
    path.write_text(WORK, encoding="utf-8")

    async with session_factory() as session:
        work, rep = await pipeline.ingest_file(session, path, work_id="w1")
        assert not rep.fatal
        gateway = build_stub_gateway(
            session, make_transport(handler), tmp_path / "art", run_id="prepass-w1"
        )
        with pytest.raises(JobCanceled):
            await prepass_pipeline.run_prepass(
                session, session_factory, work, gateway, _settings(), default_models(),
                concurrency=2, checkpoint=stop_before_reduce,
            )
    folds_before = counts["fold"]
    extracts_before = counts["extract"]
    assert folds_before >= 1 and extracts_before >= 1

    async with session_factory() as session:
        gateway = build_stub_gateway(
            session, make_transport(handler), tmp_path / "art", run_id="prepass-w1"
        )
        result = await prepass_pipeline.run_prepass(
            session, session_factory, work, gateway, _settings(), default_models(),
            concurrency=2,
        )
        await session.commit()
    assert result.bible_version == 1
    assert counts["fold"] == folds_before, "résumés terminés : jamais re-générés"
    assert counts["extract"] == extracts_before, "extractions du map : jamais re-générées"
