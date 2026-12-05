"""Traduction i18n : un commit par lot, verrou SQLite relache entre deux lots.

Regression : `translate_bundle` ouvrait une seule transaction pour tout le
bundle. Sur SQLite, le premier `INSERT` du journal `llm_calls` prenait le verrou
d'ecriture et le gardait jusqu'au commit final - les autres jobs (pre-passe,
finalisation) echouaient alors en `database is locked` apres le delai d'attente.

Ces tests utilisent une vraie base SQLite fichier avec un delai de verrou court :
pendant que la traduction tourne, une **seconde session** met a jour une ligne
`jobs` entre deux lots et relit les lignes `llm_calls` commitees.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio
from sqlalchemy import event, func, select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine

from factory.db.orm import Base, Job, LlmCall, Work
from factory.llm.client import find_llm_call
from factory.locales.bundle import Bundle, BundleString, bundle_items
from factory.locales.translate import TranslatedItem, translate_bundle


class RecordingGateway:
    """Passerelle factice : journalise un `llm_calls` par lot.

    Entre deux lots (index > 0), une session distincte met a jour la ligne
    `jobs` puis compte les lignes `llm_calls` visibles. Avec l'ancien code
    (transaction unique), l'UPDATE se heurte au verrou d'ecriture encore tenu par
    le lot precedent ; avec un commit par lot, il passe et le compteur vaut
    exactement le nombre de lots deja commites.

    `cache_aware` simule la reprise de la passerelle reelle : une ligne `ok`
    existante pour la cle d'idempotence est reutilisee sans nouvel insert.
    """

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        job_id: int,
        *,
        fail_at: int | None = None,
        fail_after_flush_at: int | None = None,
        cache_aware: bool = False,
    ) -> None:
        self._session_factory = session_factory
        self._job_id = job_id
        self._fail_at = fail_at
        self._fail_after_flush_at = fail_after_flush_at
        self._cache_aware = cache_aware
        self.calls = 0
        self.keys: list[str] = []
        self.cache_hits = 0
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
        self.keys.append(idempotency_key)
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
            # La progression annoncee pour les lots precedents correspond aux
            # lignes reellement commitees : le callback n'a pas couru en avance
            # sur le commit.
            assert self.last_progress_done == index, (
                f"progression {self.last_progress_done} pour {index} lots visibles"
            )
        if self._fail_at is not None and index == self._fail_at:
            raise RuntimeError("panne simulee apres des lots commites")
        payload = json.loads(messages[-1]["content"])
        items = [
            TranslatedItem(key=item["key"], text=f"fr:{item.get('text', '')}")
            for item in payload["items"]
        ]
        if self._cache_aware:
            existing = await find_llm_call(session, idempotency_key)
            if existing is not None and existing.status == "ok":
                self.cache_hits += 1
                return schema(items=items), existing
        call = LlmCall(
            role=role,
            model="stub-model",
            prompt_version=prompt_version,
            idempotency_key=idempotency_key,
            status="ok",
        )
        session.add(call)
        await session.flush()
        if self._fail_after_flush_at is not None and index == self._fail_after_flush_at:
            raise RuntimeError("panne simulee apres le flush du lot")
        return schema(items=items), call


class ConcurrentGateway:
    """Passerelle factice concurrente : mesure le recouvrement, n'ecrit pas en base.

    `delays` fixe un delai par index de lot (lu dans la cle d'idempotence) : les
    lots peuvent ainsi finir dans un ordre different de leur ordre d'emission.
    """

    def __init__(self, delay: float = 0.02, delays: dict[int, float] | None = None) -> None:
        self.live = 0
        self.peak = 0
        self.sessions: list[Any] = []
        self.completion_order: list[int] = []
        self._delay = delay
        self._delays = delays or {}
        self._lock = asyncio.Lock()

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
        chunk_index = int(idempotency_key.rsplit(":c", 1)[1].split(":", 1)[0])
        async with self._lock:
            self.live += 1
            self.peak = max(self.peak, self.live)
            self.sessions.append(session)
        try:
            await asyncio.sleep(self._delays.get(chunk_index, self._delay))
        finally:
            async with self._lock:
                self.live -= 1
                self.completion_order.append(chunk_index)
        payload = json.loads(messages[-1]["content"])
        items = [
            TranslatedItem(key=item["key"], text=f"fr:{item.get('text', '')}") for item in payload["items"]
        ]
        call = LlmCall(
            role=role,
            model=f"stub-{chunk_index}",
            prompt_version=prompt_version,
            idempotency_key=idempotency_key,
            status="ok",
        )
        return schema(items=items), call


@pytest_asyncio.fixture
async def lock_engine(tmp_path: Path) -> AsyncIterator[AsyncEngine]:
    """Engine SQLite reel, WAL et delai de verrou court (echec rapide en test)."""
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
    """85 chaines = 3 lots de 40 (`chunk_items` borne a 40 elements)."""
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
    prompt_dir.mkdir(parents=True, exist_ok=True)
    (prompt_dir / "ui_locales.md").write_text("Translate the UI bundle.", encoding="utf-8")
    return tmp_path / "prompts"


async def _run(
    session_factory: async_sessionmaker[AsyncSession],
    gateway: RecordingGateway,
    tmp_path: Path,
    progress: list[tuple[int, int]],
    *,
    on_progress_raises_at: int | None = None,
) -> Any:
    def on_progress(done: int, total: int) -> None:
        progress.append((done, total))
        gateway.last_progress_done = done
        if on_progress_raises_at is not None and done == on_progress_raises_at:
            raise RuntimeError("echec de l'ecriture de progression")

    async with session_factory() as session:
        return await translate_bundle(
            session,
            gateway,  # type: ignore[arg-type]
            source=_source_bundle(),
            target_locale="fr",
            target_language="Francais",
            prompts_dir=_write_prompt(tmp_path),
            prompt_version="v-test",
            on_progress=on_progress,
        )


async def test_translate_bundle_commits_each_chunk_and_lets_jobs_write(
    lock_engine: AsyncEngine, tmp_path: Path
) -> None:
    session_factory = async_sessionmaker(lock_engine, expire_on_commit=False)
    job_id = await _seed_job(session_factory)
    gateway = RecordingGateway(session_factory, job_id)
    progress: list[tuple[int, int]] = []

    bundle, calls = await _run(session_factory, gateway, tmp_path, progress)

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

    with pytest.raises(RuntimeError, match="panne simulee"):
        await _run(session_factory, gateway, tmp_path, progress)

    # Les deux premiers lots sont acquis malgre l'echec du troisieme.
    assert gateway.committed_counts == [1, 2]
    assert progress == [(1, 3), (2, 3)]
    assert (await _scalar_count(session_factory, LlmCall)) == 2
    async with session_factory() as session:
        job = await session.get(Job, job_id)
        assert job is not None
        assert job.progress == {"chunk": 2}


async def test_failed_chunk_is_rolled_back_after_its_flush(
    lock_engine: AsyncEngine, tmp_path: Path
) -> None:
    """Un lot qui echoue apres son flush n'est pas commite a moitie."""
    session_factory = async_sessionmaker(lock_engine, expire_on_commit=False)
    job_id = await _seed_job(session_factory)
    gateway = RecordingGateway(session_factory, job_id, fail_after_flush_at=1)
    progress: list[tuple[int, int]] = []

    with pytest.raises(RuntimeError, match="flush du lot"):
        await _run(session_factory, gateway, tmp_path, progress)

    # Le lot 0 est commite, le lot 1 (deja flushe) est annule a la fermeture.
    assert gateway.committed_counts == [1]
    assert progress == [(1, 3)]
    assert (await _scalar_count(session_factory, LlmCall)) == 1


async def test_progress_failure_happens_after_the_chunk_commit(
    lock_engine: AsyncEngine, tmp_path: Path
) -> None:
    """Un echec de progression survient apres le commit et ne le defait pas."""
    session_factory = async_sessionmaker(lock_engine, expire_on_commit=False)
    job_id = await _seed_job(session_factory)
    gateway = RecordingGateway(session_factory, job_id)
    progress: list[tuple[int, int]] = []

    with pytest.raises(RuntimeError, match="ecriture de progression"):
        await _run(
            session_factory,
            gateway,
            tmp_path,
            progress,
            on_progress_raises_at=1,
        )

    # Le lot 0 est deja commite quand le callback echoue ; la progression reste
    # en phase avec les lignes visibles (jamais en avance).
    assert progress == [(1, 3)]
    assert (await _scalar_count(session_factory, LlmCall)) == 1


async def test_resume_reuses_committed_chunks_by_idempotency_key(
    lock_engine: AsyncEngine, tmp_path: Path
) -> None:
    """Apres un echec, la reprise reutilise les lots commites (cles inchangees)."""
    session_factory = async_sessionmaker(lock_engine, expire_on_commit=False)
    job_id = await _seed_job(session_factory)
    first = RecordingGateway(session_factory, job_id, fail_at=2)

    with pytest.raises(RuntimeError, match="panne simulee"):
        await _run(session_factory, first, tmp_path, [])
    assert (await _scalar_count(session_factory, LlmCall)) == 2

    second = RecordingGateway(session_factory, job_id, cache_aware=True)
    bundle, calls = await _run(session_factory, second, tmp_path, [])

    assert second.keys == first.keys
    assert second.cache_hits == 2
    assert len(calls) == 3
    assert (await _scalar_count(session_factory, LlmCall)) == 3
    assert bundle.locale == "fr"


@pytest.mark.parametrize("concurrency", [0, 3])
async def test_translate_bundle_runs_chunks_concurrently_in_order(
    lock_engine: AsyncEngine, tmp_path: Path, concurrency: int
) -> None:
    """Avec une fabrique, les lots tournent en parallele mais restent ordonnes.

    `concurrency=0` (illimite) et `3` couvrent les deux bornes ; les delais
    inverses forcent des arrivees non monotones, pour prouver que la progression
    l'est malgre tout.
    """
    session_factory = async_sessionmaker(lock_engine, expire_on_commit=False)
    gateway = ConcurrentGateway(delays={0: 0.05, 1: 0.02, 2: 0.005})
    progress: list[tuple[int, int]] = []

    async with session_factory() as session:
        bundle, calls = await translate_bundle(
            session,
            gateway,  # type: ignore[arg-type]
            source=_source_bundle(),
            target_locale="fr",
            target_language="Francais",
            prompts_dir=_write_prompt(tmp_path),
            prompt_version="v-test",
            on_progress=lambda done, total: progress.append((done, total)),
            session_factory=session_factory,
            concurrency=concurrency,
        )

    # Les lots finissent dans l'ordre inverse de leur emission : le resultat ne
    # doit pas en dependre.
    assert gateway.completion_order == [2, 1, 0]

    # Tous les lots sont traduits, et les resultats suivent l'ordre des lots.
    assert len(calls) == 3
    assert [call.idempotency_key.split(":c")[1].split(":")[0] for call in calls] == [
        "0",
        "1",
        "2",
    ]
    assert [call.model for call in calls] == ["stub-0", "stub-1", "stub-2"]
    assert [item.key for item in bundle_items(bundle)] == [f"key.{index}" for index in range(85)]
    assert bundle.strings["key.0"].text == "fr:source 0"
    assert bundle.strings["key.84"].text == "fr:source 84"
    assert len(bundle.strings) == 85
    # `first_model` vient du premier lot, jamais de la premiere arrivee.
    assert bundle.generator == "llm:stub-0"

    # Progression monotone (compteur partage sous verrou), jamais l'ordre d'arrivee.
    assert progress == [(1, 3), (2, 3), (3, 3)]

    # Le fan-out est reellement parallele : plusieurs lots en vol, sessions dediees.
    assert gateway.peak > 1
    assert len({id(session) for session in gateway.sessions}) == 3


async def _scalar_count(
    session_factory: async_sessionmaker[AsyncSession], model: type[Any]
) -> int:
    async with session_factory() as session:
        return (await session.execute(select(func.count()).select_from(model))).scalar_one()
