"""Regression : les appels LLM de traduction ne tiennent pas le verrou SQLite.

Les helpers de traduction journalisent chaque appel LLM dans `llm_calls` avec
un flush. Quand un helper lance un second appel LLM (reprise des segments
manquants, fenetre divisee, reprise de proposition IA) avant le commit de
l'appelant, la ligne flushee tient le verrou d'ecriture SQLite pendant tout le
second appel : les autres writers echouent en `database is locked` apres le
delai d'attente.

Ces tests utilisent une vraie base SQLite fichier avec un delai de verrou
court. Une passerelle factice journalise une ligne par appel (comme la vraie
passerelle) et, au second appel, ouvre une session distincte qui met a jour
une ligne `jobs` et compte les `llm_calls` visibles : l'ecriture doit passer et
le premier appel doit deja etre visible avant l'emission de la reprise.
"""

from __future__ import annotations

import re
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest_asyncio
from sqlalchemy import event, func, select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine

from factory.context.alias_index import AliasIndex
from factory.context.assembler import (
    AssembledContext,
    Continuity,
    Window,
    assemble_context,
)
from factory.db.orm import Base, Job, LlmCall, Work
from factory.llm.client import LlmTruncatedError
from factory.models.bible import Bible
from factory.models.ir import Segment, SegmentType, source_hash
from factory.models.translation import SceneAnalysis, TranslationItem, TranslationOutput
from factory.translation import translator as translator_mod


def _seg(index: int) -> Segment:
    source = f"Source {index}."
    return Segment(
        id=f"w1.c0001.p{index:05d}",
        chapter_index=1,
        index=index,
        source_text=source,
        source_hash=source_hash(source),
        char_count=len(source),
        type=SegmentType.NARRATION,
    )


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


def _window_ids(messages: list[dict[str, str]]) -> list[str]:
    """IDs de segment reellement portes par le bloc fenetre d'un appel."""
    content = messages[-1]["content"]
    return list(dict.fromkeys(re.findall(r"\[(w1\.c\d+\.p\d+)\|", content)))


class ProbeGateway:
    """Passerelle factice : journalise `llm_calls` et sonde la base.

    `probe_before` liste les index d'appel qui ouvrent d'abord une seconde
    session, mettent a jour la ligne `jobs` semee et comptent les `llm_calls`
    visibles. Si l'appelant tient encore le verrou d'ecriture, la mise a jour
    leve `database is locked` (delai court) ; apres un commit elle passe et le
    compte prouve que l'appel precedent est visible avant la reprise.
    """

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        job_id: int,
        *,
        probe_before: set[int] | None = None,
        truncate_at: int | None = None,
        returns: list[list[str] | None] | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._job_id = job_id
        self._probe_before = probe_before or set()
        self._truncate_at = truncate_at
        self._returns = returns
        self.calls = 0
        self.keys: list[str] = []
        self.visible_counts: list[int] = []

    async def complete_resilient(
        self,
        *,
        session: AsyncSession,
        plan: Any,
        schema: type[Any],
        prompt_version: str | None = None,
        replays: Any = (),
        bible_version: int | None = None,
        call_context: Any = None,
        **_kwargs: Any,
    ) -> tuple[TranslationOutput, LlmCall]:
        index = self.calls
        self.calls += 1
        self.keys.append(plan.key)
        if index in self._probe_before:
            async with self._session_factory() as other:
                job = await other.get(Job, self._job_id)
                assert job is not None
                job.progress = {"probe": index}
                await other.commit()
                count = (
                    await other.execute(select(func.count()).select_from(LlmCall))
                ).scalar_one()
            self.visible_counts.append(count)
        ids = _window_ids(plan.messages)
        truncate = self._truncate_at == index
        call = LlmCall(
            role=plan.role,
            model="stub-model",
            prompt_version=prompt_version,
            idempotency_key=plan.key,
            status="error" if truncate else "ok",
        )
        session.add(call)
        await session.flush()
        if truncate:
            raise LlmTruncatedError("tronque")
        wanted = ids
        if self._returns is not None and index < len(self._returns):
            override = self._returns[index]
            if override is not None:
                wanted = override
        return (
            TranslationOutput(
                translations=[
                    TranslationItem(id=segment_id, target=f"T({segment_id})")
                    for segment_id in wanted
                ]
            ),
            call,
        )


@pytest_asyncio.fixture
async def lock_engine(tmp_path: Path) -> AsyncIterator[AsyncEngine]:
    """Vraie base SQLite fichier, WAL et delai d'attente court (echec rapide)."""
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{tmp_path / 'translator-lock.db'}",
        connect_args={"timeout": 0.1},
    )

    @event.listens_for(engine.sync_engine, "connect")
    def _pragmas(dbapi_connection: Any, _record: Any) -> None:
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    try:
        yield engine
    finally:
        await engine.dispose()


async def _seed_job(session_factory: async_sessionmaker[AsyncSession]) -> int:
    async with session_factory() as session:
        session.add(Work(id="w1", title="Oeuvre"))
        await session.commit()
    async with session_factory() as session:
        job = Job(work_id="w1", stage="translate", status="running")
        session.add(job)
        await session.commit()
        await session.refresh(job)
        return job.id


async def test_missing_segment_retry_commits_before_second_call(
    lock_engine: AsyncEngine,
) -> None:
    """Le premier appel est commite avant la reprise des segments manquants."""
    session_factory = async_sessionmaker(lock_engine, expire_on_commit=False)
    job_id = await _seed_job(session_factory)
    segments = [_seg(0), _seg(1)]
    context = _assembled(segments)
    gateway = ProbeGateway(
        session_factory,
        job_id,
        probe_before={1},
        returns=[[segments[0].id], None],
    )

    async with session_factory() as session:
        result = await translator_mod.translate_window(
            gateway,  # type: ignore[arg-type]
            session,
            context,
            SceneAnalysis(),
            translate_prompt="PROMPT",
            prompt_version="v1",
            analyst_model="m/analyst",
            translator_model="m/translator",
        )

    assert result == {segment.id: f"T({segment.id})" for segment in segments}
    assert gateway.calls == 2
    assert gateway.visible_counts == [1]


async def test_divided_window_commits_each_part(lock_engine: AsyncEngine) -> None:
    """Chaque partie divisee est commitee avant l'appel LLM de la suivante."""
    session_factory = async_sessionmaker(lock_engine, expire_on_commit=False)
    job_id = await _seed_job(session_factory)
    segments = [_seg(index) for index in range(4)]
    context = _assembled(segments)
    gateway = ProbeGateway(
        session_factory,
        job_id,
        probe_before={1, 2},
        truncate_at=0,
    )

    async with session_factory() as session:
        result = await translator_mod.translate_window(
            gateway,  # type: ignore[arg-type]
            session,
            context,
            SceneAnalysis(),
            translate_prompt="PROMPT",
            prompt_version="v1",
            analyst_model="m/analyst",
            translator_model="m/translator",
        )

    assert result == {segment.id: f"T({segment.id})" for segment in segments}
    assert gateway.calls == 3
    # Partie 1 voit la tentative tronquee commitee (1), partie 2 voit la 1 (2).
    assert gateway.visible_counts == [1, 2]


async def test_ai_proposal_retry_commits_before_second_call(
    lock_engine: AsyncEngine,
) -> None:
    """L'appel de proposition IA est commite avant sa reprise."""
    session_factory = async_sessionmaker(lock_engine, expire_on_commit=False)
    job_id = await _seed_job(session_factory)
    segment = _seg(0)
    context = _assembled([segment])
    gateway = ProbeGateway(
        session_factory,
        job_id,
        probe_before={1},
        returns=[[], None],
    )

    async with session_factory() as session:
        text, _call = await translator_mod.translate_segment_proposal(
            gateway,  # type: ignore[arg-type]
            session,
            context,
            SceneAnalysis(),
            key="proposal-key",
            translate_prompt="PROMPT",
            prompt_version="v1",
            analyst_model="m/analyst",
            translator_model="m/translator",
        )

    assert text == f"T({segment.id})"
    assert gateway.calls == 2
    assert gateway.visible_counts == [1]
