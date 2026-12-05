"""Unit tests : fenêtrage adaptatif de la traduction (F-7).

Découpage a priori des sous-fenêtres (`plan_translation_windows`, modèle
`plan_judge_batches`), repli par division sur `LlmTruncatedError`, et
chevauchement de continuité intra-chapitre (`window_tail`) — la règle uniforme
partagée avec le replay d'invalidation.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from factory.context.alias_index import AliasIndex
from factory.context.assembler import AssembledContext, Continuity, Window, assemble_context
from factory.context.continuity import window_tail
from factory.db import persist
from factory.db.orm import Base, Translation
from factory.llm.client import LlmTruncatedError
from factory.llm.roles import ModelWindowLimits, RoleConfig, resolve_effective_reasoning
from factory.models.bible import Bible
from factory.models.ir import Chapter, Segment, SegmentType, Work, source_hash
from factory.models.translation import SceneAnalysis
from factory.translation import translator as translator_mod
from tests.helpers import build_stub_gateway, make_transport


def _seg(chapter_index: int, index: int, text: str | None = None) -> Segment:
    source = text if text is not None else f"Texte source numéro {index}."
    return Segment(
        id=f"w1.c{chapter_index:04d}.p{index:05d}",
        chapter_index=chapter_index,
        index=index,
        source_text=source,
        source_hash=source_hash(source),
        char_count=len(source),
        type=SegmentType.NARRATION,
    )


@pytest_asyncio.fixture
async def db():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    yield factory
    await engine.dispose()


# --- plan_translation_windows (découpage a priori) -----------------------------


def test_plan_translation_windows_splits_on_output_budget() -> None:
    segments = [_seg(1, i) for i in range(6)]
    role = RoleConfig(model="m", max_token=100)
    limits = ModelWindowLimits(max_output_tokens=1000)
    units = translator_mod.plan_translation_windows(segments, role=role, limits=limits)
    assert len(units) >= 2
    # Contiguïté et ordre : la partition couvre chaque segment exactement une fois.
    assert [s.index for unit in units for s in unit] == list(range(6))
    # Déterminisme : la même entrée donne la même partition (replay possible).
    assert units == translator_mod.plan_translation_windows(
        segments, role=role, limits=limits
    )


def test_plan_translation_windows_keeps_oversized_segment_alone() -> None:
    segments = [_seg(1, i) for i in range(3)]
    # Budget (10 × 0.8) < coût d'un seul segment (enveloppe JSON de 64 tokens) :
    # chaque segment reste dans sa propre fenêtre, jamais abandonné.
    role = RoleConfig(model="m", max_token=10)
    units = translator_mod.plan_translation_windows(
        segments, role=role, limits=ModelWindowLimits()
    )
    assert tuple(len(unit) for unit in units) == (1, 1, 1)


def test_plan_translation_windows_empty() -> None:
    assert (
        translator_mod.plan_translation_windows(
            [], role=RoleConfig(model="m"), limits=ModelWindowLimits()
        )
        == ()
    )


def test_translation_division_keys_are_distinct_per_membership() -> None:
    base = "clef"
    left = translator_mod.translation_division_key(base, ["a", "b"])
    right = translator_mod.translation_division_key(base, ["c"])
    swapped = translator_mod.translation_division_key(base, ["b", "a"])
    assert len({base, left, right, swapped}) == 4


# --- Repli par division sur LlmTruncatedError ---------------------------------


def _assembled(segments: list[Segment]) -> AssembledContext:
    window = Window(work_id="w1", chapter_index=1, segments=tuple(segments))
    return assemble_context(
        window=window,
        bible=Bible(work_id="w1", version=1),
        alias_index=AliasIndex([]),
        arc=None,
        arc_summary=None,
        continuity=Continuity(),
        translator_model="m/translator",
        prompt_version="v1",
    )


async def test_translate_window_divides_on_truncation(
    db: async_sessionmaker[AsyncSession], tmp_path: Path
) -> None:
    """F-7 : une fenêtre tronquée est divisée en deux — elle ne échoue pas entière."""
    segments = [_seg(1, i) for i in range(4)]
    context = _assembled(segments)
    seen: list[int] = []

    def handler(model: str, body: dict[str, Any]) -> str:
        content = body["messages"][-1]["content"]
        ids = [s.id for s in segments if f"[{s.id}|" in content]
        seen.append(len(ids))
        if len(ids) > 2:
            raise LlmTruncatedError("réponse structurée tronquée")
        return json.dumps(
            {"translations": [{"id": seg_id, "target": f"T({seg_id})"} for seg_id in ids]}
        )

    gateway = build_stub_gateway(None, make_transport(handler), tmp_path)
    async with db() as session:
        result = await translator_mod.translate_window(
            gateway,
            session,
            context,
            SceneAnalysis(),
            translate_prompt="PROMPT",
            prompt_version="v1",
            analyst_model="m/analyst",
            translator_model="m/translator",
        )
    assert set(result) == {s.id for s in segments}
    # Tentative entière (×2 : le repli « pensée » de complete_resilient), puis
    # les deux moitiés — jamais de nouvelle tentative entière.
    assert seen == [4, 4, 2, 2]


async def test_translate_window_rethrows_on_single_segment_truncation(
    db: async_sessionmaker[AsyncSession], tmp_path: Path
) -> None:
    """Une unité indivisible (un seul segment) re-lève la troncature : explicite."""
    segments = [_seg(1, 0)]
    context = _assembled(segments)

    def handler(model: str, body: dict[str, Any]) -> str:
        raise LlmTruncatedError("réponse structurée tronquée")

    gateway = build_stub_gateway(None, make_transport(handler), tmp_path)
    async with db() as session:
        with pytest.raises(LlmTruncatedError):
            await translator_mod.translate_window(
                gateway,
                session,
                context,
                SceneAnalysis(),
                translate_prompt="PROMPT",
                prompt_version="v1",
                analyst_model="m/analyst",
                translator_model="m/translator",
            )


# --- window_tail : chevauchement de continuité intra-chapitre ------------------


def _two_chapter_work() -> Work:
    return Work(
        id="w1",
        title="Test",
        chapters=[
            Chapter(index=1, segments=[_seg(1, 0, "Chapitre précédent.")]),
            Chapter(index=2, segments=[_seg(2, i) for i in range(4)]),
        ],
    )


async def test_window_tail_prefers_intra_chapter_translations(
    db: async_sessionmaker[AsyncSession],
) -> None:
    """F-7 : une fenêtre médiane reprend la fin de la fenêtre précédente du
    chapitre (traductions verbatim), pas la queue du chapitre précédent."""
    work = _two_chapter_work()
    async with db() as session:
        await persist.save_work(session, work)
        for index in (0, 1, 2):
            session.add(
                Translation(
                    segment_id=f"w1.c0002.p{index:05d}",
                    attempt=1,
                    texte=f"T{index}",
                    context_hash="h",
                    idempotency_key=f"k{index}",
                    model="m",
                    prompt_version="v1",
                    bible_version=1,
                    status="accepted",
                )
            )
        await session.commit()

    async with db() as session:
        loaded = await persist.load_work(session, "w1")
        assert loaded is not None
        chapter2 = next(c for c in loaded.chapters if c.index == 2)
        tail = await window_tail(session, loaded, chapter2, 3, 3)
        assert tail == [(f"w1.c0002.p{i:05d}", f"T{i}", True) for i in (0, 1, 2)]


async def test_window_tail_falls_back_to_previous_chapter(
    db: async_sessionmaker[AsyncSession],
) -> None:
    """Fenêtre en tête de chapitre → queue du chapitre précédent (historique)."""
    work = _two_chapter_work()
    async with db() as session:
        await persist.save_work(session, work)
        await session.commit()

    async with db() as session:
        loaded = await persist.load_work(session, "w1")
        assert loaded is not None
        chapter2 = next(c for c in loaded.chapters if c.index == 2)
        tail = await window_tail(session, loaded, chapter2, 0, 3)
        assert tail == [("w1.c0001.p00000", "Chapitre précédent.", False)]


def test_plan_translation_windows_subtracts_effective_reasoning_budget() -> None:
    """Le budget de raisonnement effectif reduit le budget de sortie disponible."""
    text = "x" * 600
    segments = [_seg(1, i, text) for i in range(30)]
    limits = ModelWindowLimits(max_output_tokens=10_000)
    plain = translator_mod.plan_translation_windows(
        segments, role=RoleConfig(model="m", max_token=10_000), limits=limits
    )
    budgeted = translator_mod.plan_translation_windows(
        segments,
        role=RoleConfig(model="m", max_token=10_000, reasoning_budget=4_000),
        limits=limits,
    )
    assert len(budgeted[0]) < len(plain[0]), "la reserve retire des segments au lot"
    assert sum(len(unit) for unit in budgeted) == len(segments)


def test_plan_translation_windows_effort_only_has_no_reserve() -> None:
    """Profil `effort` (sans budget de tokens) : comportement historique."""
    text = "x" * 600
    segments = [_seg(1, i, text) for i in range(12)]
    limits = ModelWindowLimits(max_output_tokens=10_000)
    plain = translator_mod.plan_translation_windows(
        segments, role=RoleConfig(model="m", max_token=10_000), limits=limits
    )
    effort = translator_mod.plan_translation_windows(
        segments,
        role=RoleConfig(model="m", max_token=10_000, reasoning_effort="high"),
        limits=limits,
    )
    assert effort == plain


def test_plan_translation_windows_subtracts_resolved_effective_budget() -> None:
    """De bout en bout : le defaut resolu produit la meme fenetre qu'explicite."""
    text = "x" * 600
    segments = [_seg(1, i, text) for i in range(30)]
    limits = ModelWindowLimits(max_output_tokens=10_000)
    resolved = resolve_effective_reasoning(
        RoleConfig(model="m", max_token=10_000),
        limits,
        {"type": "budget_tokens", "min": 1_024, "max": 16_384},
    )
    assert resolved.reasoning_budget == 2_000
    budgeted = translator_mod.plan_translation_windows(
        segments, role=resolved, limits=limits
    )
    explicit = translator_mod.plan_translation_windows(
        segments,
        role=RoleConfig(model="m", max_token=10_000, reasoning_budget=2_000),
        limits=limits,
    )
    assert budgeted == explicit
