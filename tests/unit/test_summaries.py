"""Tests des résumés hiérarchiques (C1.2) : réduction chapitre → arc → œuvre."""

from __future__ import annotations

from pathlib import Path

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from factory.db.orm import Summary
from factory.db.persist import save_work
from factory.models.ir import Arc, Chapter, Work
from factory.prepass import summaries as summaries_mod
from tests.helpers import build_stub_gateway, make_transport, never_called


def _work(n_chapters: int = 4) -> Work:
    chapters = [
        Chapter(index=i, char_count=10, segments=[]) for i in range(1, n_chapters + 1)
    ]
    return Work(
        id="w1",
        title="T",
        chapters=chapters,
        arcs=[
            Arc(index=0, chapter_start=1, chapter_end=2),
            Arc(index=1, chapter_start=3, chapter_end=4),
        ],
    )


async def _store_chapters(session: AsyncSession, work: Work, text: str = "Résumé.") -> None:
    # IR persistée (comme en prod, post-ingest) : `summaries.work_id` est une FK.
    await save_work(session, work)
    for chapter in work.chapters:
        await summaries_mod.store_summary(
            session, work.id, "chapter", f"{work.id}.c{chapter.index:04d}", text
        )


def _fold_handler(model: str, body: dict) -> str:
    system = body["messages"][0]["content"]
    assert "résumé de synthèse" in system
    return '{"summary": "Résumé de synthèse."}'


async def test_arc_summaries_one_per_arc(session: AsyncSession, tmp_path: Path) -> None:
    work = _work()
    await _store_chapters(session, work)
    gateway = build_stub_gateway(session, make_transport(_fold_handler), tmp_path)
    n = await summaries_mod.build_arc_summaries(
        gateway, session, work, prompt_version="v1", model="m"
    )
    await session.commit()
    assert n == 2
    rows = (await session.execute(select(Summary))).scalars().all()
    arcs = {r.ref_id for r in rows if r.scope == "arc"}
    assert arcs == {f"{work.id}.a00", f"{work.id}.a01"}


async def test_work_summary_from_arc_summaries(session: AsyncSession, tmp_path: Path) -> None:
    work = _work()
    await _store_chapters(session, work)
    gateway = build_stub_gateway(session, make_transport(_fold_handler), tmp_path)
    await summaries_mod.build_arc_summaries(
        gateway, session, work, prompt_version="v1", model="m"
    )
    text = await summaries_mod.build_work_summary(
        gateway, session, work, prompt_version="v1", model="m"
    )
    await session.commit()
    assert text == "Résumé de synthèse."
    rows = (
        await session.execute(select(Summary).where(Summary.scope == "work"))
    ).scalars().all()
    assert len(rows) == 1
    assert rows[0].ref_id == work.id


async def test_work_summary_without_arcs_falls_back_to_chapters(
    session: AsyncSession, tmp_path: Path
) -> None:
    work = Work(id="w1", title="T", chapters=[Chapter(index=1, char_count=10, segments=[])])
    await _store_chapters(session, work)
    gateway = build_stub_gateway(session, make_transport(_fold_handler), tmp_path)
    text = await summaries_mod.build_work_summary(
        gateway, session, work, prompt_version="v1", model="m"
    )
    assert text == "Résumé de synthèse."


async def test_summaries_idempotent_no_new_version(session: AsyncSession, tmp_path: Path) -> None:
    work = _work(n_chapters=2)
    await _store_chapters(session, work)
    calls = {"n": 0}

    def handler(model: str, body: dict) -> str:
        calls["n"] += 1
        return '{"summary": "Résumé de synthèse."}'

    gateway = build_stub_gateway(session, make_transport(handler), tmp_path)
    await summaries_mod.build_arc_summaries(
        gateway, session, work, prompt_version="v1", model="m"
    )
    first = calls["n"]
    await summaries_mod.build_arc_summaries(
        gateway, session, work, prompt_version="v1", model="m"
    )
    assert calls["n"] == first, "même entrée → même clé d'idempotence, pas de nouvel appel"
    await session.commit()
    rows = (
        await session.execute(select(Summary).where(Summary.scope == "arc"))
    ).scalars().all()
    assert len(rows) == 1, "texte inchangé : pas de nouvelle version"


async def test_chapter_change_retriggers_fold(session: AsyncSession, tmp_path: Path) -> None:
    """Nouvelle version d'un résumé de chapitre → la réduction re-tourne."""
    work = _work(n_chapters=2)
    await _store_chapters(session, work)
    calls = {"n": 0}

    def handler(model: str, body: dict) -> str:
        calls["n"] += 1
        return '{"summary": "Résumé de synthèse."}'

    gateway = build_stub_gateway(session, make_transport(handler), tmp_path)
    await summaries_mod.build_arc_summaries(
        gateway, session, work, prompt_version="v1", model="m"
    )
    first = calls["n"]
    await summaries_mod.store_summary(
        session, work.id, "chapter", f"{work.id}.c0001", "Résumé corrigé."
    )
    await summaries_mod.build_arc_summaries(
        gateway, session, work, prompt_version="v1", model="m"
    )
    assert calls["n"] > first, "l'entrée a changé : la clé d'idempotence diffère"


async def test_fold_chunks_large_inputs(session: AsyncSession, tmp_path: Path) -> None:
    """Au-delà de CHUNK entrées : réduction hiérarchique par lots."""
    n = summaries_mod.CHUNK * 2 + 1
    work_all = Work(
        id="w2",
        title="T",
        chapters=[Chapter(index=i, char_count=10, segments=[]) for i in range(1, n + 1)],
        arcs=[Arc(index=0, chapter_start=1, chapter_end=n)],
    )
    await _store_chapters(session, work_all)
    gateway = build_stub_gateway(session, make_transport(_fold_handler), tmp_path)
    n_arcs = await summaries_mod.build_arc_summaries(
        gateway, session, work_all, prompt_version="v1", model="m"
    )
    assert n_arcs == 1
    rows = (
        await session.execute(
            select(Summary).where(Summary.work_id == "w2", Summary.scope == "arc")
        )
    ).scalars().all()
    assert rows[0].text == "Résumé de synthèse."


async def test_multilevel_fold_retriggers_on_input_change(
    session: AsyncSession, tmp_path: Path
) -> None:
    """Régression critique : la clé du pliage FINAL dépend des vraies entrées.

    Au-delà de CHUNK, les entrées intermédiaires sont synthétiques (`s{i}@1`) :
    si la clé finale n'en dépendait pas, un changement de résumé de chapitre
    rejouerait un résumé d'arc périmé depuis le cache (trou invariant 6).
    """
    n = summaries_mod.CHUNK + 5  # force le pliage multi-niveaux
    work_all = Work(
        id="w3",
        title="T",
        chapters=[Chapter(index=i, char_count=10, segments=[]) for i in range(1, n + 1)],
        arcs=[Arc(index=0, chapter_start=1, chapter_end=n)],
    )
    await _store_chapters(session, work_all)
    calls = {"n": 0}

    def handler(model: str, body: dict) -> str:
        calls["n"] += 1
        return '{"summary": "Résumé de synthèse."}'

    gateway = build_stub_gateway(session, make_transport(handler), tmp_path)
    await summaries_mod.build_arc_summaries(
        gateway, session, work_all, prompt_version="v1", model="m"
    )
    first = calls["n"]
    assert first >= 2, "pliage hiérarchique : au moins un lot + le pliage final"

    # Re-jeu à entrées identiques : tout est caché.
    await summaries_mod.build_arc_summaries(
        gateway, session, work_all, prompt_version="v1", model="m"
    )
    assert calls["n"] == first, "entrées inchangées → aucun nouvel appel"

    # Une entrée change → le pliage final doit re-tourner (pas de cache périmé).
    await summaries_mod.store_summary(
        session, work_all.id, "chapter", f"{work_all.id}.c0001", "Résumé corrigé."
    )
    await summaries_mod.build_arc_summaries(
        gateway, session, work_all, prompt_version="v1", model="m"
    )
    assert calls["n"] > first, "entrée changée → le pliage final re-tourne"


async def test_no_summaries_no_llm_call(session: AsyncSession, tmp_path: Path) -> None:
    work = _work()
    gateway = build_stub_gateway(session, never_called(), tmp_path)
    n = await summaries_mod.build_arc_summaries(
        gateway, session, work, prompt_version="v1", model="m"
    )
    text = await summaries_mod.build_work_summary(
        gateway, session, work, prompt_version="v1", model="m"
    )
    assert n == 0 and text is None


def test_arc_summary_consumer_reads_stored_ref() -> None:
    """Le consommateur lit la ref produite par le pré-passe (bloc ARC renseigné)."""
    from factory.models.bible import Bible, Summary
    from factory.translation.pipeline import _arc_summary

    work = _work(n_chapters=2)
    bible = Bible(
        work_id=work.id,
        version=1,
        summaries=[
            Summary(
                work_id=work.id,
                scope="arc",
                ref_id=summaries_mod.arc_ref_id(work.id, 0),
                text="Résumé de l'arc 0.",
                version=1,
            )
        ],
    )
    assert _arc_summary(bible, work, 1) == "Résumé de l'arc 0."
    assert _arc_summary(bible, work, 3) is None
