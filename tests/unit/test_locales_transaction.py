"""Traduction i18n : un commit par lot, verrou SQLite relâché entre deux lots.

Régression : `translate_bundle` ouvrait une seule transaction pour tout le
bundle. Sur SQLite, le premier `INSERT` du journal `llm_calls` prenait le verrou
d'écriture et le gardait jusqu'au commit final — les autres jobs (pré-passe,
finalisation) échouaient alors en `database is locked` après le délai d'attente.

Ces tests utilisent une vraie base SQLite fichier avec un délai de verrou court :
pendant que la traduction tourne, une **seconde session** met à jour une ligne
`jobs` entre deux lots et relit les lignes `llm_calls` commitées.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest_asyncio
from sqlalchemy import event, func, select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine

from factory.db.orm import Base, Job, LlmCall, Work
from factory.locales.bundle import Bundle, BundleString
from factory.locales.translate import TranslatedChunk, TranslatedItem, translate_bundle


class RecordingGateway:
    """Passerelle factice : journalise un `llm_calls` par lot.

    Entre deux lots (index > 0), une session distincte met à jour la ligne
    `jobs` puis compte les lignes `llm_calls` visibles. Avec l'ancien code
    (transaction unique), l'UPDATE se heurte au verrou d'écriture encore tenu par
    le lot précédent ; avec un commit par lot, il passe et le compteur vaut
    exactement le nombre de lots déjà commités.
    """

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        job_id: int,
        *,
        fail_at: int | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._job_id = job_id
        self._fail_at = fail_at
        self.calls = 0
        self.committed_counts: list[int] = []
        self.last_progress_done = 0

    async def complete(
        self,
        *,
        session: AsyncSession,
        role: str,
        messages: list[dict[str, str]],
        schema: type[Any],
        idempotency_key: str,
        prompt_version: str | None = None,
        **_kwargs: Any,
    ) -> tuple[Any, LlmCall]:
        index = self.calls
        self.calls += 1
        if index > 0:
            async with self._session_factory() as other:
                job = await other.get(Job, self._job_id)
                assert job is not None
                job.progress = {"chunk": index}
                await other.commit()
                count = (
                    await other.execute(select(func.count()).select_from(LlmCall))
                ).scalar_one()
            self.committed_counts.append(count)
            # La progression annoncée pour les lots précédents correspond aux
            # lignes réellement commitées : le callback n'a pas couru en avance
            # sur le commit.
            assert self.last_progress_done == index
        if self._fail_at is not None and index == self._fail_at:
            raise RuntimeError("panne simulée après des lots commités")
        payload = json.loads(messages[-1]["content"])
        items = [
            TranslatedItem(key=item["key"], text=f"fr:{item.get('text', '')}")
            for item in payload["items"]
        ]
        call = LlmCall(
            role=role,
            model="stub-model",
            prompt_version=prompt_version,
            idempotency_key=idempotency_key,
            status="ok",
        )
        session.add(call)
        await session.flush()
        return schema(items=items), call


@pytest_asyncio.fixture
async def lock_engine(tmp_path: Path) -> AsyncIterator[AsyncEngine]:
    """Engine SQLite réel, WAL et délai de verrou court (échec rapide en test)."""
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{tmp_path / 'locales-lock.db'}",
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


def _source_bundle(items: int = 85) -> Bundle:
    """85 chaînes = 3 lots de 40 (`chunk_items` borne à 40 éléments)."""
    return Bundle(
        locale="en",
        label="English",
        generator="source",
        strings={
            f"key.{index}": BundleString(text=f"source {index}") for index in range(items)
        },
    )


async def _seed_job(session_factory: async_sessionmaker[AsyncSession]) -> int:
    async with session_factory() as session:
        session.add(Work(id="w-i18n", title="Oeuvre"))
        await session.commit()
    async with session_factory() as session:
        job = Job(work_id="w-i18n", stage="prepass", status="running")
        session.add(job)
        await session.commit()
        await session.refresh(job)
        return job.id


def _write_prompt(tmp_path: Path) -> Path:
    prompt_dir = tmp_path / "prompts" / "v-test"
    prompt_dir.mkdir(parents=True)
    (prompt_dir / "ui_locales.md").write_text("Translate the UI bundle.", encoding="utf-8")
    return tmp_path / "prompts"


async def test_translate_bundle_commits_each_chunk_and_lets_jobs_write(
    lock_engine: AsyncEngine, tmp_path: Path
) -> None:
    session_factory = async_sessionmaker(lock_engine, expire_on_commit=False)
    job_id = await _seed_job(session_factory)
    gateway = RecordingGateway(session_factory, job_id)
    progress: list[tuple[int, int]] = []

    def on_progress(done: int, total: int) -> None:
        progress.append((done, total))
        gateway.last_progress_done = done

    async with session_factory() as session:
        bundle, calls = await translate_bundle(
            session,
            gateway,  # type: ignore[arg-type]
            source=_source_bundle(),
            target_locale="fr",
            target_language="Français",
            prompts_dir=_write_prompt(tmp_path),
            prompt_version="v-test",
            on_progress=on_progress,
        )

    assert len(calls) == 3
    assert gateway.committed_counts == [1, 2]
    assert progress == [(1, 3), (2, 3), (3, 3)]
    assert bundle.locale == "fr"
    assert (await _scalar_count(session_factory, LlmCall)) == 3
    async with session_factory() as session:
        job = await session.get(Job, job_id)
        assert job is not None
        assert job.progress == {"chunk": 2}


async def test_translate_bundle_failure_keeps_committed_chunks(
    lock_engine: AsyncEngine, tmp_path: Path
) -> None:
    session_factory = async_sessionmaker(lock_engine, expire_on_commit=False)
    job_id = await _seed_job(session_factory)
    gateway = RecordingGateway(session_factory, job_id, fail_at=2)
    progress: list[tuple[int, int]] = []

    def on_progress(done: int, total: int) -> None:
        progress.append((done, total))
        gateway.last_progress_done = done

    async with session_factory() as session:
        try:
            await translate_bundle(
                session,
                gateway,  # type: ignore[arg-type]
                source=_source_bundle(),
                target_locale="fr",
                target_language="Français",
                prompts_dir=_write_prompt(tmp_path),
                prompt_version="v-test",
                on_progress=on_progress,
            )
        except RuntimeError as exc:
            assert "panne simulée" in str(exc)
        else:  # pragma: no cover - le test doit voir la panne
            raise AssertionError("la panne du troisième lot aurait dû remonter")

    # Les deux premiers lots sont acquis malgré l'échec du troisième.
    assert gateway.committed_counts == [1, 2]
    assert progress == [(1, 3), (2, 3)]
    assert (await _scalar_count(session_factory, LlmCall)) == 2
    async with session_factory() as session:
        job = await session.get(Job, job_id)
        assert job is not None
        assert job.progress == {"chunk": 2}


async def _scalar_count(
    session_factory: async_sessionmaker[AsyncSession], model: type[Any]
) -> int:
    async with session_factory() as session:
        return (await session.execute(select(func.count()).select_from(model))).scalar_one()
