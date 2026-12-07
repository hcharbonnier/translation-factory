"""Unit tests : découverte delta d'entités (D-9, append-only)."""

from __future__ import annotations

import logging
from pathlib import Path

import pytest
from sqlalchemy import select

from factory.audit.invalidation import find_stale_chapters
from factory.context.alias_index import AliasIndex
from factory.db import persist
from factory.db.orm import Alias as AliasRow
from factory.db.orm import Entity as EntityRow
from factory.db.orm import TermDecision as DecisionRow
from factory.llm.roles import RoleConfig
from factory.models.bible import EntityType
from factory.models.ir import Arc, Chapter, Segment, SegmentType, Work, source_hash
from factory.models.prepass import DeltaEntity, DeltaExtraction
from factory.models.translation import SceneAnalysis, Speaker
from factory.prepass import delta as delta_mod
from factory.prepass.reduce import ResolvedEntity, entity_id, persist_entities
from tests.helpers import build_stub_gateway, default_models, make_transport

REPO_ROOT = Path(__file__).resolve().parents[2]


def _seg(text: str, chapter_index: int, part: int = 1) -> Segment:
    return Segment(
        id=f"w1.c{chapter_index:04d}.p{part:05d}",
        chapter_index=chapter_index,
        index=part - 1,
        source_text=text,
        source_hash=source_hash(text),
        char_count=len(text),
        type=SegmentType.NARRATION,
    )


def _make_work() -> Work:
    return Work(
        id="w1",
        title="Test",
        chapters=[
            Chapter(index=1, segments=[_seg("林黛玉醒来。", 1)]),
            Chapter(index=2, segments=[_seg("他来到洛阳城。", 2)]),
            Chapter(index=3, segments=[_seg("他离开洛阳城。", 3)]),
        ],
        arcs=[Arc(index=0, chapter_start=1, chapter_end=3)],
    )


async def _setup(session_factory) -> Work:
    work = _make_work()
    async with session_factory() as session:
        await persist.save_work(session, work)
        await persist_entities(
            session,
            work,
            [
                ResolvedEntity(
                    canonical_form="林黛玉",
                    type=EntityType.CHARACTER,
                    first_chapter=1,
                    revealed_at_chapter=1,
                    frequency=1,
                    chapters=[1],
                    aliases={"林黛玉": [1]},
                )
            ],
        )
        await session.commit()
    return work


# --- filtres et agrégation (purs) -------------------------------------------


def test_clean_form_filters_noise() -> None:
    assert delta_mod.clean_form("  林黛玉 ") == "林黛玉"
    assert delta_mod.clean_form("[w001.c0001.p00001] 王林") == "王林"
    for noise in ("", "   ", "unknown", "Unknown", "INCONNU", "inconnue", "a\nb", "x" * 200):
        assert delta_mod.clean_form(noise) is None, noise


@pytest.mark.parametrize(
    "raw", ["他", "她", "我", "你", "he", "elle", "they", "Ich", "私", "彼"]
)
def test_clean_form_rejects_pronouns_and_single_char_surfaces(raw: str) -> None:
    """F-2 : une surface pronominale n'est jamais un candidat delta.

    Sans ce garde, `他` (sous-chaîne pour les scripts sans espaces) matcherait
    presque tout le corpus : entité parasite et invalidation de tous les
    chapitres via `new_entity_chapters`.
    """
    assert delta_mod.clean_form(raw) is None


@pytest.mark.parametrize("raw,expected", [("未知", "未知"), ("  unknown  ", None)])
def test_clean_form_keeps_non_latin_surfaces(raw: str, expected: str | None) -> None:
    assert delta_mod.clean_form(raw) == expected


def test_speaker_observations_collects_non_trivial_forms() -> None:
    scene = SceneAnalysis(
        speakers=[
            Speaker(segment_id="s1", entity="unknown"),
            Speaker(segment_id="s2", entity="王林"),
            Speaker(segment_id="s3", entity="王林"),
            Speaker(segment_id="s4", entity="  "),
        ]
    )
    obs = delta_mod.speaker_observations(
        scene,
        chapter_index=7,
        source_text="王林说道。",
        source_language="zh-s",
    )
    assert [(o.form, o.chapter, o.source) for o in obs] == [("王林", 7, "scene")]
    assert obs[0].type == EntityType.CHARACTER.value


def test_speaker_observations_rejects_surface_absent_from_source() -> None:
    """Defense en profondeur : une surface cible n'est pas une sous-chaine source."""
    scene = SceneAnalysis(
        speakers=[
            Speaker(segment_id="s1", entity="Li Yao"),
            Speaker(segment_id="s2", entity="李耀"),
        ]
    )
    obs = delta_mod.speaker_observations(
        scene,
        chapter_index=2,
        source_text="李耀走了进来。",
        source_language="zh-s",
    )
    assert [o.form for o in obs] == ["李耀"]


def test_speaker_observations_rejects_foreign_script_even_if_present() -> None:
    """Une surface latine dans une source han reste une reponse cible."""
    scene = SceneAnalysis(speakers=[Speaker(segment_id="s1", entity="Li Yao")])
    obs = delta_mod.speaker_observations(
        scene,
        chapter_index=2,
        source_text="Li Yao 走了进来。",
        source_language="zh-s",
    )
    assert obs == []


def test_speaker_observations_keeps_mixed_script_surface() -> None:
    """Une forme mixte (han + latin) n'est pas clairement cible : conservee."""
    scene = SceneAnalysis(speakers=[Speaker(segment_id="s1", entity="Li耀")])
    obs = delta_mod.speaker_observations(
        scene,
        chapter_index=2,
        source_text="Li耀走了进来。",
        source_language="zh-s",
    )
    assert [o.form for o in obs] == ["Li耀"]


def test_speaker_observations_empty_source_drops_all() -> None:
    """Une source vide ne produit aucune observation (garde conservatrice)."""
    scene = SceneAnalysis(speakers=[Speaker(segment_id="s1", entity="王林")])
    obs = delta_mod.speaker_observations(
        scene,
        chapter_index=1,
        source_text="",
        source_language="zh-s",
    )
    assert obs == []


def test_speaker_observations_unknown_profile_is_inert() -> None:
    """Un profil source sans script declare ne rejette rien d'office."""
    scene = SceneAnalysis(speakers=[Speaker(segment_id="s1", entity="Li Yao")])
    obs = delta_mod.speaker_observations(
        scene,
        chapter_index=1,
        source_text="Li Yao speaks.",
        source_language="xx",
    )
    assert [o.form for o in obs] == ["Li Yao"]


def test_sweep_observations_strips_segment_ids() -> None:
    extraction = DeltaExtraction(
        entities=[
            DeltaEntity(form="[w001.c0002.p00001] 洛阳城", type=EntityType.PLACE),
            DeltaEntity(form="洛阳城", type=EntityType.PLACE),
        ]
    )
    obs = delta_mod.sweep_observations(extraction, chapter_index=2)
    assert [(o.form, o.type, o.source) for o in obs] == [
        ("洛阳城", "place", "sweep"),
    ], "même forme nettoyée → une seule observation"


def test_candidate_entities_skips_known_forms() -> None:
    obs = [
        delta_mod.DeltaObservation(form="林黛玉", chapter=1),
        delta_mod.DeltaObservation(form="洛阳城", chapter=2, type="place"),
    ]
    cands = delta_mod.candidate_entities(obs, known_forms={"林黛玉"})
    assert [c.canonical_form for c in cands] == ["洛阳城"]
    assert cands[0].type == "place"


def test_candidate_entities_groups_variants_and_picks_canonical() -> None:
    obs = [
        delta_mod.DeltaObservation(form="Wang Lin", chapter=1),
        delta_mod.DeltaObservation(form="wang lin", chapter=2),
        delta_mod.DeltaObservation(form="Wang Lin", chapter=3),
    ]
    cands = delta_mod.candidate_entities(obs, known_forms=set())
    assert len(cands) == 1
    assert cands[0].canonical_form == "Wang Lin", "surface la plus fréquente"
    assert sorted(cands[0].forms) == ["Wang Lin", "wang lin"]
    assert cands[0].first_chapter == 1


def test_candidate_entities_type_majority_deterministic() -> None:
    obs = [
        delta_mod.DeltaObservation(form="玄天剑", chapter=1, type="item"),
        delta_mod.DeltaObservation(form="玄天剑", chapter=2, type="item"),
        delta_mod.DeltaObservation(form="玄天剑", chapter=3, type="technique"),
    ]
    cands = delta_mod.candidate_entities(obs, known_forms=set())
    assert cands[0].type == "item"
    tie = [
        delta_mod.DeltaObservation(form="玄天剑", chapter=1, type="item"),
        delta_mod.DeltaObservation(form="玄天剑", chapter=2, type="technique"),
    ]
    assert delta_mod.candidate_entities(tie, known_forms=set())[0].type == "item", (
        "ex æquo → valeur d'énumération triée, jamais l'ordre des canaux"
    )


def test_form_usage_dates_by_text_occurrences() -> None:
    work = _make_work()
    usage = delta_mod.form_usage(work, ["洛阳城", "林黛玉", "forme absente"])
    assert usage["洛阳城"] == [2, 3]
    assert usage["林黛玉"] == [1]
    assert usage["forme absente"] == []


# --- persistance (append-only, non décidé) ----------------------------------


async def test_persist_delta_entities_append_only_undecided(session_factory) -> None:
    work = await _setup(session_factory)
    obs = [delta_mod.DeltaObservation(form="洛阳城", chapter=2, type="place")]
    async with session_factory() as session:
        result = await delta_mod.persist_delta_entities(session, work, obs)
        await session.commit()
    assert len(result.new_entity_ids) == 1

    async with session_factory() as session:
        entity = await session.get(EntityRow, result.new_entity_ids[0])
        assert entity is not None
        assert entity.type == "place"
        assert entity.first_chapter == 2, "daté par le texte, pas par le canal"
        assert entity.gender is None and entity.role is None
        assert entity.alias_of is None
        aliases = (
            (await session.execute(select(AliasRow).where(AliasRow.entity_id == entity.id)))
            .scalars()
            .all()
        )
        assert len(aliases) == 1
        assert aliases[0].auteur == "delta"
        assert aliases[0].version == 1, "jamais de saut du bible_version agrégé"
        assert (aliases[0].from_chapter, aliases[0].to_chapter) == (2, 3)
        decisions = (
            (
                await session.execute(
                    select(DecisionRow).where(DecisionRow.entity_id == entity.id)
                )
            )
            .scalars()
            .all()
        )
        assert decisions == [], "non décidée jusqu'au namer (invariant 2)"

    # Idempotence : un second passage ne redécouvre rien.
    async with session_factory() as session:
        again = await delta_mod.persist_delta_entities(session, work, obs)
        await session.commit()
    assert again.new_entity_ids == []


async def test_persist_delta_dating_prefers_text_over_observation(session_factory) -> None:
    """Anti-spoiler exact : la date suit les occurrences du texte source.

    Une forme observée par la scène au chapitre 3 mais présente dans le texte
    dès le chapitre 1 est datée du texte — la fiche entre au premier emploi
    réel, jamais avant, jamais après.
    """
    work = await _setup(session_factory)
    work.chapters[0].segments.append(_seg("林平之走了。", 1, part=2))
    obs = [delta_mod.DeltaObservation(form="林平之", chapter=3, type="character")]
    async with session_factory() as session:
        result = await delta_mod.persist_delta_entities(session, work, obs)
        await session.commit()
    async with session_factory() as session:
        entity = await session.get(EntityRow, result.new_entity_ids[0])
        assert entity is not None
        assert entity.first_chapter == 1
        alias = (
            (await session.execute(select(AliasRow).where(AliasRow.entity_id == entity.id)))
            .scalars()
            .one()
        )
        assert (alias.from_chapter, alias.to_chapter) == (1, 1)
        assert alias.frequency == 1


async def test_persist_delta_drops_candidate_absent_from_source(
    session_factory, caplog
) -> None:
    """Une surface cible absente de la source n'ecrit ni entite ni alias.

    Garde source : la corruption mesuree venait de candidats dont toutes les
    formes avaient `from_chapter=None`. Le rejet est journalise et compte.
    """
    work = await _setup(session_factory)
    obs = [delta_mod.DeltaObservation(form="Li Yao", chapter=3)]
    with caplog.at_level(logging.WARNING, logger="factory.prepass.delta"):
        async with session_factory() as session:
            result = await delta_mod.persist_delta_entities(session, work, obs)
            await session.commit()
    assert result.new_entity_ids == []
    assert result.dropped_forms == ["Li Yao"]
    assert result.dropped_count == 1
    assert any(
        getattr(record, "work_id", None) == "w1"
        and getattr(record, "chapter", None) == 3
        and getattr(record, "forms", None) == ["Li Yao"]
        for record in caplog.records
    ), "le rejet est journalise avec work/chapitre/formes"

    async with session_factory() as session:
        entities = (
            (await session.execute(select(EntityRow).where(EntityRow.work_id == "w1")))
            .scalars()
            .all()
        )
        assert [entity.canonical_form for entity in entities] == ["林黛玉"]
        aliases = (await session.execute(select(AliasRow))).scalars().all()
        assert [alias.alias_form for alias in aliases] == ["林黛玉"]
        decisions = (await session.execute(select(DecisionRow))).scalars().all()
        assert decisions == [], "aucune decision pour un candidat rejete"

    # Rejeu : le rejet reste idempotent, aucune entite n'apparait.
    async with session_factory() as session:
        again = await delta_mod.persist_delta_entities(session, work, obs)
        await session.commit()
    assert again.new_entity_ids == []
    assert again.dropped_forms == ["Li Yao"]


async def test_persist_delta_keeps_candidate_with_one_source_form(
    session_factory,
) -> None:
    """Un candidat n'est rejete que si TOUTES ses formes sont absentes.

    Deux graphies de la meme cle compacte, une seule presente dans la source :
    l'entite est creee et la forme presente garde ses dates de texte.
    """
    work = Work(
        id="w1",
        title="Test EN",
        source_language="en",
        chapters=[Chapter(index=1, segments=[_seg("Wang Lin arrives.", 1)])],
        arcs=[Arc(index=0, chapter_start=1, chapter_end=1)],
    )
    async with session_factory() as session:
        await persist.save_work(session, work)
        await session.commit()

    obs = [
        delta_mod.DeltaObservation(form="Wang Lin", chapter=1),
        delta_mod.DeltaObservation(form="wang lin", chapter=1),
    ]
    async with session_factory() as session:
        result = await delta_mod.persist_delta_entities(session, work, obs)
        await session.commit()
    assert result.dropped_forms == []
    assert len(result.new_entity_ids) == 1

    async with session_factory() as session:
        entity = await session.get(EntityRow, result.new_entity_ids[0])
        assert entity is not None
        assert entity.canonical_form == "Wang Lin"
        assert entity.first_chapter == 1
        aliases = (
            (await session.execute(select(AliasRow).where(AliasRow.entity_id == entity.id)))
            .scalars()
            .all()
        )
        dates = {row.alias_form: (row.from_chapter, row.to_chapter) for row in aliases}
        assert dates == {"Wang Lin": (1, 1), "wang lin": (None, None)}

    # Rejeu : idempotent, pas de doublon d'entite ni d'alias.
    async with session_factory() as session:
        again = await delta_mod.persist_delta_entities(session, work, obs)
        await session.commit()
    assert again.new_entity_ids == []
    async with session_factory() as session:
        entities = (await session.execute(select(EntityRow))).scalars().all()
        assert len(entities) == 1
        aliases = (await session.execute(select(AliasRow))).scalars().all()
        assert len(aliases) == 2


async def test_rederivation_never_deletes_delta_rows(session_factory) -> None:
    """La re-dérivation du pré-passe préserve les découvertes delta (append-only)."""
    work = await _setup(session_factory)
    obs = [delta_mod.DeltaObservation(form="洛阳城", chapter=2, type="place")]
    async with session_factory() as session:
        result = await delta_mod.persist_delta_entities(session, work, obs)
        await session.commit()
    eid = result.new_entity_ids[0]

    # Re-dérivation SANS la forme delta : l'entité et son alias survivent.
    async with session_factory() as session:
        await persist_entities(
            session,
            work,
            [
                ResolvedEntity(
                    canonical_form="林黛玉",
                    type=EntityType.CHARACTER,
                    first_chapter=1,
                    revealed_at_chapter=1,
                    frequency=1,
                    chapters=[1],
                    aliases={"林黛玉": [1]},
                )
            ],
        )
        await session.commit()
    async with session_factory() as session:
        assert await session.get(EntityRow, eid) is not None
        rows = (
            (await session.execute(select(AliasRow).where(AliasRow.entity_id == eid)))
            .scalars()
            .all()
        )
        assert [(r.alias_form, r.auteur) for r in rows] == [("洛阳城", "delta")]

    # Re-dérivation AVEC la forme comme alias d'un groupe : la ligne `delta`
    # survit à la reconstruction de la projection (protected_forms).
    async with session_factory() as session:
        await persist_entities(
            session,
            work,
            [
                ResolvedEntity(
                    canonical_form="洛阳城",
                    type=EntityType.PLACE,
                    first_chapter=2,
                    revealed_at_chapter=2,
                    frequency=2,
                    chapters=[2, 3],
                    aliases={"洛阳城": [2, 3]},
                )
            ],
        )
        await session.commit()
    async with session_factory() as session:
        rows = (
            (await session.execute(select(AliasRow).where(AliasRow.entity_id == eid)))
            .scalars()
            .all()
        )
        assert ("洛阳城", "delta") in [(r.alias_form, r.auteur) for r in rows]
        assert await session.get(EntityRow, eid) is not None


# --- invalidation ciblée ----------------------------------------------------


async def _translate_with_bible(session_factory, work, translator_cfg, prompt_version="v1"):
    """Traduit les fenêtres 1-3 avec la bible courante (hash réels stockés).

    Même chemin d'assemblage que l'invalidation (`rebuild_window_context`) :
    chaque chapitre est construit avec la continuité réellement persistée par
    les précédents — sinon le hash stocké diverge et tout paraît stale.
    """
    from factory.audit.invalidation import rebuild_window_context
    from factory.db.orm import Translation

    async with session_factory() as session:
        bible = await persist.load_bible(session, work.id)
        assert bible is not None
        index = AliasIndex([(a.alias_form, a.entity_id) for a in bible.aliases])
        for chapter in work.chapters:
            context, eff_cfg, _effort = await rebuild_window_context(
                session,
                work,
                bible,
                index,
                chapter,
                list(chapter.segments),
                translator_cfg,
                prompt_version,
            )
            session.add(
                Translation(
                    segment_id=chapter.segments[0].id,
                    attempt=1,
                    texte="traduction",
                    context_hash=context.context_hash,
                    idempotency_key=f"key-{chapter.index}",
                    model=eff_cfg.spec,
                    prompt_version=prompt_version,
                    bible_version=bible.version,
                    status="accepted",
                )
            )
            await session.commit()


async def test_delta_marks_only_windows_containing_new_form(session_factory) -> None:
    """Promesse D-9 : l'invalidation ne touche que les fenêtres contenant la forme."""
    work = await _setup(session_factory)
    cfg = RoleConfig(model="model-x")
    await _translate_with_bible(session_factory, work, cfg)

    async with session_factory() as session:
        await delta_mod.persist_delta_entities(
            session,
            work,
            [delta_mod.DeltaObservation(form="洛阳城", chapter=2, type="place")],
        )
        await session.commit()

    async with session_factory() as session:
        bible = await persist.load_bible(session, work.id)
        assert bible is not None
        index = AliasIndex([(a.alias_form, a.entity_id) for a in bible.aliases])
        stale = await find_stale_chapters(session, "w1", bible, index, cfg, "v1")
    assert stale == [2, 3], "seules les fenêtres dont le texte contient « 洛阳城 »"


async def test_no_false_stale_when_delta_finds_nothing(session_factory) -> None:
    """Aucune découverte → aucune marque : pas de stale fantôme."""
    work = await _setup(session_factory)
    cfg = RoleConfig(model="model-x")
    await _translate_with_bible(session_factory, work, cfg)

    async with session_factory() as session:
        result = await delta_mod.persist_delta_entities(
            session,
            work,
            [delta_mod.DeltaObservation(form="林黛玉", chapter=1)],
        )
        await session.commit()
    assert result.new_entity_ids == [], "forme déjà connue → rien à découvrir"

    async with session_factory() as session:
        bible = await persist.load_bible(session, work.id)
        assert bible is not None
        index = AliasIndex([(a.alias_form, a.entity_id) for a in bible.aliases])
        stale = await find_stale_chapters(session, "w1", bible, index, cfg, "v1")
    assert stale == []


# --- phase complète (balayage stub + persistance) ---------------------------


def _delta_handler(model: str, body: dict) -> str:
    import json

    system = body["messages"][0]["content"]
    assert "Balayage delta" in system
    user = body["messages"][1]["content"]
    if "Chapitre 2" in user:
        return json.dumps({"entities": [{"form": "洛阳城", "type": "place"}]})
    return json.dumps({"entities": []})


async def test_run_delta_phase_discovers_persists_and_reports(
    session_factory, tmp_path
) -> None:
    from factory.config import Settings

    work = await _setup(session_factory)
    work.chapters[2].segments.append(_seg("王林离开。", 3, part=2))
    settings = Settings(
        prompts_dir=REPO_ROOT / "prompts", artifacts_dir=tmp_path / "artifacts"
    )
    gateway = build_stub_gateway(
        None, make_transport(_delta_handler), tmp_path / "art", run_id="translate-w1"
    )
    async with session_factory() as session:
        result = await delta_mod.run_delta_phase(
            session,
            session_factory,
            work,
            list(work.chapters),
            speaker_observations=[delta_mod.DeltaObservation(form="王林", chapter=3)],
            gateway=gateway,
            settings=settings,
            models=default_models(),
        )
    assert result.sweep_skipped is False
    assert result.sweep_failures == []
    assert sorted(result.new_forms) == ["洛阳城", "王林"]
    assert len(result.new_entity_ids) == 2
    assert result.invalidated_chapters == [], "aucune traduction stockée → rien à marquer"


async def test_run_delta_phase_sweep_failure_is_announced_not_blocking(
    session_factory, tmp_path
) -> None:
    from factory.config import Settings

    def handler(model: str, body: dict) -> str:
        if "Balayage delta" in body["messages"][0]["content"]:
            raise RuntimeError("backend en panne")
        return "{}"

    work = await _setup(session_factory)
    work.chapters[2].segments.append(_seg("王林离开。", 3, part=2))
    settings = Settings(
        prompts_dir=REPO_ROOT / "prompts", artifacts_dir=tmp_path / "artifacts"
    )
    gateway = build_stub_gateway(
        None, make_transport(handler), tmp_path / "art", run_id="translate-w1"
    )
    async with session_factory() as session:
        result = await delta_mod.run_delta_phase(
            session,
            session_factory,
            work,
            list(work.chapters),
            speaker_observations=[delta_mod.DeltaObservation(form="王林", chapter=3)],
            gateway=gateway,
            settings=settings,
            models=default_models(),
        )
    assert len(result.sweep_failures) == 3
    assert all(cause for _index, cause in result.sweep_failures)
    assert result.new_forms == ["王林"], "le canal 1 (scène) survit à l'échec du balayage"


async def test_persist_delta_links_exact_variant_to_known_entity(session_factory) -> None:
    """Une graphie exacte nouvelle (même clé compacte) devient un alias `delta`."""
    work = Work(
        id="w1",
        title="Test",
        chapters=[Chapter(index=1, segments=[_seg("HAN arrive.", 1)])],
        arcs=[Arc(index=0, chapter_start=1, chapter_end=1)],
    )
    async with session_factory() as session:
        await persist.save_work(session, work)
        await persist_entities(
            session,
            work,
            [
                ResolvedEntity(
                    canonical_form="Han",
                    type=EntityType.CHARACTER,
                    first_chapter=1,
                    revealed_at_chapter=1,
                    frequency=1,
                    chapters=[1],
                    aliases={"Han": [1]},
                )
            ],
        )
        await session.commit()

    async with session_factory() as session:
        entity = (
            await session.execute(
                select(EntityRow).where(EntityRow.work_id == "w1")
            )
        ).scalar_one()
        result = await delta_mod.persist_delta_entities(
            session, work, [delta_mod.DeltaObservation(form="HAN", chapter=1)]
        )
        await session.commit()
    assert result.new_entity_ids == [], "même clé compacte : aucune entité nouvelle"
    assert result.added_aliases is True
    assert result.new_forms == ["HAN"]

    async with session_factory() as session:
        rows = (
            (await session.execute(select(AliasRow).where(AliasRow.entity_id == entity.id)))
            .scalars()
            .all()
        )
        variant = next(row for row in rows if row.alias_form == "HAN")
        assert variant.auteur == "delta"
        assert (variant.from_chapter, variant.to_chapter) == (1, 1)


async def test_find_stale_chapters_can_be_scoped(session_factory) -> None:
    """D-9 : l'invalidation ciblée ne rejoue que les chapitres du périmètre."""
    work = await _setup(session_factory)
    cfg = RoleConfig(model="model-x")
    await _translate_with_bible(session_factory, work, cfg)

    async with session_factory() as session:
        await delta_mod.persist_delta_entities(
            session,
            work,
            [delta_mod.DeltaObservation(form="洛阳城", chapter=2, type="place")],
        )
        await session.commit()

    async with session_factory() as session:
        bible = await persist.load_bible(session, work.id)
        assert bible is not None
        index = AliasIndex([(a.alias_form, a.entity_id) for a in bible.aliases])
        outside = await find_stale_chapters(
            session, "w1", bible, index, cfg, "v1", chapter_indices=[1]
        )
        inside = await find_stale_chapters(
            session, "w1", bible, index, cfg, "v1", chapter_indices=[2, 3]
        )
    assert outside == [], "le chapitre 1 ne contient pas la nouvelle forme"
    assert inside == [2, 3]


async def test_sweep_budget_exceeded_propagates(
    session_factory, tmp_path, monkeypatch
) -> None:
    """Un plafond de budget n'est jamais converti en échec de chapitre best-effort."""
    from factory.config import Settings
    from factory.llm.budget import BudgetExceeded

    work = await _setup(session_factory)
    settings = Settings(
        prompts_dir=REPO_ROOT / "prompts", artifacts_dir=tmp_path / "artifacts"
    )

    async def _boom(*_args, **_kwargs):
        raise BudgetExceeded("plafond atteint")

    monkeypatch.setattr(delta_mod, "sweep_chapter", _boom)
    async with session_factory() as session:
        with pytest.raises(BudgetExceeded):
            await delta_mod.run_delta_phase(
                session,
                session_factory,
                work,
                list(work.chapters),
                speaker_observations=[],
                gateway=None,  # jamais atteint : balayage monkeypatché
                settings=settings,
                models=default_models(),
            )


# --- quasi-doublons w003 : décorations et formes quantifiées -----------------


def test_clean_form_normalizes_decorated_title() -> None:
    """w003 (a) : `《X》` et `X` sont la même surface dans le chemin delta."""
    assert delta_mod.clean_form("《修真40000年》") == "修真40000年"
    assert delta_mod.clean_form("「修真40000年」") == "修真40000年"
    assert delta_mod.clean_form("[w001.c0001.p00001] 《修真40000年》") == "修真40000年"


def test_clean_form_is_idempotent_and_keeps_embedded_delimiters() -> None:
    """Seuls les délimiteurs **appariés aux deux bornes** sont retirés."""
    for raw in (
        "《修真40000年》",
        "「修真40000年」",
        "“修真40000年”",
        "[w001.c0001.p00001] 《修真40000年》",
    ):
        once = delta_mod.clean_form(raw)
        assert once is not None
        assert delta_mod.clean_form(once) == once, f"non idempotent : {raw!r}"
    assert delta_mod.clean_form("《修真40000年》外传") == "《修真40000年》外传"
    assert delta_mod.clean_form("外传《修真40000年》") == "外传《修真40000年》"
    assert delta_mod.clean_form("《》") is None


def test_sweep_observations_merges_decorated_and_bare_forms() -> None:
    """w003 (a) : une forme décorée ne crée plus une entité distincte."""
    extraction = DeltaExtraction(
        entities=[
            DeltaEntity(form="《修真40000年》", type=EntityType.TITLE),
            DeltaEntity(form="修真40000年", type=EntityType.TITLE),
        ]
    )
    obs = delta_mod.sweep_observations(extraction, chapter_index=1)
    assert [o.form for o in obs] == ["修真40000年"]
    candidates = delta_mod.candidate_entities(obs, known_forms=set())
    assert len(candidates) == 1
    assert candidates[0].canonical_form == "修真40000年"


@pytest.mark.parametrize(
    "short,long",
    [
        ("野马gt", "11款野马gt"),
        ("野马gt", "2011款野马gt"),
        ("野马gt", "三代野马gt"),
        ("野马gt", "十一款野马gt"),
        ("野马gt", "第11款野马gt"),
        ("野马gt", "２０１１款野马gt"),
        ("野马gt", "野马gt2011"),
        ("gt", "11 gt"),
    ],
)
def test_quantified_variant_accepts_year_edges(short: str, long: str) -> None:
    assert delta_mod.is_quantified_variant(short, long)


@pytest.mark.parametrize(
    "short,long",
    [
        ("野马gt", "福特野马gt"),  # marque, pas un millésime
        ("野马gt", "野马gt赛车"),  # modèle distinct
        ("野马gt", "野马gt2赛车"),  # bord non purement quantifié
        ("野马gt", "野马2gt"),  # nombre au milieu, pas un bord
        ("王林", "王林剑"),  # objet possédé, jamais une variante de nom
        ("han", "hannah"),  # pas de frontière de mot
        ("gt", "gt11"),  # bord chiffré collé : pas un mot entier
        ("11", "11款野马gt"),  # une forme purement numérique n'est pas un nom
        ("gt", "款gt"),  # classificateur isolé, sans nombre
        ("野马gt", "第野马gt"),  # ordinal sans nombre
        ("g", "11gt"),  # forme nue trop courte
        ("款", "11款"),  # forme nue trop courte (un caractère han)
    ],
)
def test_quantified_variant_rejects_distinct_entities(short: str, long: str) -> None:
    assert not delta_mod.is_quantified_variant(short, long)


def test_candidate_entities_merges_quantified_variants() -> None:
    """w003 (b) : la forme nue rejoint le candidat millésimé, alias unique."""
    obs = [
        delta_mod.DeltaObservation(form="野马GT", chapter=1),
        delta_mod.DeltaObservation(form="11款野马GT", chapter=2),
    ]
    candidates = delta_mod.candidate_entities(obs, known_forms=set())
    assert len(candidates) == 1
    assert candidates[0].canonical_form == "11款野马GT", "forme la plus complète"
    assert sorted(candidates[0].forms) == ["11款野马GT", "野马GT"]


def test_candidate_entities_keeps_distinct_quantified_lookalikes() -> None:
    """Non-fusion : une marque ou un modèle distinct ne sont pas des alias."""
    obs = [
        delta_mod.DeltaObservation(form="野马GT", chapter=1),
        delta_mod.DeltaObservation(form="福特野马GT", chapter=2),
    ]
    candidates = delta_mod.candidate_entities(obs, known_forms=set())
    assert sorted(c.canonical_form for c in candidates) == ["福特野马GT", "野马GT"]


def _work_with_text(text: str, *, source_language: str = "zh-s") -> Work:
    return Work(
        id="w1",
        title="Test w003",
        source_language=source_language,
        chapters=[Chapter(index=1, segments=[_seg(text, 1)])],
        arcs=[Arc(index=0, chapter_start=1, chapter_end=1)],
    )


async def _save_work(session_factory, work: Work) -> None:
    async with session_factory() as session:
        await persist.save_work(session, work)
        await session.commit()


async def _aliases_of(session_factory, eid: str) -> list[AliasRow]:
    async with session_factory() as session:
        return (
            (await session.execute(select(AliasRow).where(AliasRow.entity_id == eid)))
            .scalars()
            .all()
        )


async def _all_entities(session_factory) -> list[EntityRow]:
    async with session_factory() as session:
        return (
            (await session.execute(select(EntityRow).where(EntityRow.work_id == "w1")))
            .scalars()
            .all()
        )


async def test_persist_decorated_and_bare_form_create_one_entity(
    session_factory,
) -> None:
    """w003 (a) : une seule entité pour `《修真40000年》` et `修真40000年`."""
    work = _work_with_text("《修真40000年》很好看，修真40000年也是。")
    await _save_work(session_factory, work)
    obs = [
        delta_mod.DeltaObservation(form="《修真40000年》", chapter=1, type="title"),
        delta_mod.DeltaObservation(form="修真40000年", chapter=1, type="title"),
    ]
    async with session_factory() as session:
        result = await delta_mod.persist_delta_entities(session, work, obs)
        await session.commit()
    assert len(result.new_entity_ids) == 1
    assert result.new_forms == ["修真40000年"]

    entities = await _all_entities(session_factory)
    assert [e.canonical_form for e in entities] == ["修真40000年"]
    aliases = await _aliases_of(session_factory, result.new_entity_ids[0])
    assert sorted(a.alias_form for a in aliases) == ["修真40000年"]

    # Re-jeu : aucune entité ni alias supplémentaire.
    async with session_factory() as session:
        again = await delta_mod.persist_delta_entities(session, work, obs)
        await session.commit()
    assert again.new_entity_ids == []
    assert again.added_aliases is False


async def test_persist_decorated_known_entity_becomes_alias_not_duplicate(
    session_factory,
) -> None:
    """w003 (a), bible créée avant correctif : la mention nue rejoint l'entité décorée."""
    work = _work_with_text("《修真40000年》很好看，修真40000年也是。")
    await _save_work(session_factory, work)
    decorated = "《修真40000年》"
    eid = entity_id("w1", decorated)
    async with session_factory() as session:
        session.add(
            EntityRow(
                id=eid,
                work_id="w1",
                type=EntityType.TITLE.value,
                canonical_form=decorated,
                first_chapter=1,
            )
        )
        session.add(
            AliasRow(
                entity_id=eid,
                alias_form=decorated,
                from_chapter=1,
                frequency=1,
                version=1,
                auteur="delta",
            )
        )
        await session.commit()

    async with session_factory() as session:
        result = await delta_mod.persist_delta_entities(
            session,
            work,
            [delta_mod.DeltaObservation(form="修真40000年", chapter=1, type="title")],
        )
        await session.commit()
    assert result.new_entity_ids == [], "la clé normalisée est déjà connue"
    assert result.added_aliases is True
    assert len(await _all_entities(session_factory)) == 1
    aliases = await _aliases_of(session_factory, eid)
    assert sorted(a.alias_form for a in aliases) == [decorated, "修真40000年"]


async def test_known_form_targets_keeps_two_distinct_entities_ambiguous(
    session_factory,
) -> None:
    """Deux entités existantes `《X》` et `X` ne fusionnent jamais silencieusement."""
    work = _work_with_text("《修真40000年》很好看，修真40000年也是。")
    await _save_work(session_factory, work)
    decorated = "《修真40000年》"
    bare = "修真40000年"
    decorated_id = entity_id("w1", decorated)
    bare_id = entity_id("w1", bare)
    async with session_factory() as session:
        for eid, form in ((decorated_id, decorated), (bare_id, bare)):
            session.add(
                EntityRow(
                    id=eid,
                    work_id="w1",
                    type=EntityType.TITLE.value,
                    canonical_form=form,
                    first_chapter=1,
                )
            )
            session.add(
                AliasRow(
                    entity_id=eid,
                    alias_form=form,
                    from_chapter=1,
                    frequency=1,
                    version=1,
                    auteur="delta",
                )
            )
        await session.commit()

    async with session_factory() as session:
        targets = await delta_mod.known_form_targets(session, "w1")
    key = delta_mod.compact_form_key(bare)
    assert targets[key] == sorted([bare_id, decorated_id]), (
        "la clé normalisée reste ambiguë : deux IDs, jamais une fusion"
    )

    # Aucune troisième entité, aucun alias rattaché à tort.
    async with session_factory() as session:
        result = await delta_mod.persist_delta_entities(
            session,
            work,
            [delta_mod.DeltaObservation(form=bare, chapter=1, type="title")],
        )
        await session.commit()
    assert result.new_entity_ids == []
    assert result.added_aliases is False
    assert len(await _all_entities(session_factory)) == 2


async def test_persist_quantified_variant_creates_one_entity(session_factory) -> None:
    """w003 (b) : `野马GT` et `11款野马GT` forment une seule entité, deux alias."""
    work = _work_with_text("他开着野马GT，也想买11款野马GT。")
    await _save_work(session_factory, work)
    obs = [
        delta_mod.DeltaObservation(form="野马GT", chapter=1, type="item"),
        delta_mod.DeltaObservation(form="11款野马GT", chapter=1, type="item"),
    ]
    async with session_factory() as session:
        result = await delta_mod.persist_delta_entities(session, work, obs)
        await session.commit()
    assert len(result.new_entity_ids) == 1
    entities = await _all_entities(session_factory)
    assert [e.canonical_form for e in entities] == ["11款野马GT"]
    aliases = await _aliases_of(session_factory, result.new_entity_ids[0])
    assert sorted(a.alias_form for a in aliases) == ["11款野马GT", "野马GT"]

    # Idempotence du routage : un re-jeu ne recrée rien.
    async with session_factory() as session:
        again = await delta_mod.persist_delta_entities(session, work, obs)
        await session.commit()
    assert again.new_entity_ids == []
    assert again.added_aliases is False
    assert len(await _all_entities(session_factory)) == 1


async def test_persist_quantified_variant_links_known_entity(session_factory) -> None:
    """w003 (b), bible existante : la forme nue devient alias, jamais un doublon."""
    work = _work_with_text("他开着野马GT，也想买11款野马GT。")
    await _save_work(session_factory, work)
    specific = "11款野马GT"
    eid = entity_id("w1", specific)
    async with session_factory() as session:
        session.add(
            EntityRow(
                id=eid,
                work_id="w1",
                type=EntityType.ITEM.value,
                canonical_form=specific,
                first_chapter=1,
            )
        )
        session.add(
            AliasRow(
                entity_id=eid,
                alias_form=specific,
                from_chapter=1,
                frequency=1,
                version=1,
                auteur="delta",
            )
        )
        await session.commit()

    async with session_factory() as session:
        result = await delta_mod.persist_delta_entities(
            session,
            work,
            [delta_mod.DeltaObservation(form="野马GT", chapter=1, type="item")],
        )
        await session.commit()
    assert result.new_entity_ids == []
    assert result.added_aliases is True
    assert len(await _all_entities(session_factory)) == 1
    aliases = await _aliases_of(session_factory, eid)
    assert sorted(a.alias_form for a in aliases) == [specific, "野马GT"]


async def test_persist_keeps_quantified_lookalikes_distinct(session_factory) -> None:
    """Non-fusion : `野马GT` et `福特野马GT` restent deux entités."""
    work = _work_with_text("他开着野马GT，旁边是福特野马GT。")
    await _save_work(session_factory, work)
    obs = [
        delta_mod.DeltaObservation(form="野马GT", chapter=1, type="item"),
        delta_mod.DeltaObservation(form="福特野马GT", chapter=1, type="item"),
    ]
    async with session_factory() as session:
        result = await delta_mod.persist_delta_entities(session, work, obs)
        await session.commit()
    assert len(result.new_entity_ids) == 2
    entities = await _all_entities(session_factory)
    assert sorted(e.canonical_form for e in entities) == ["福特野马GT", "野马GT"]

