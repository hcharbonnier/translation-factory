"""Hierarchical summary tests (C1.2): chapter -> arc -> work reduction."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from factory.db.orm import Summary
from factory.db.persist import save_work
from factory.llm.client import LlmTruncatedError
from factory.llm.roles import ModelsConfig, RoleConfig
from factory.models.ir import Arc, Chapter, Segment, Work, source_hash
from factory.prepass import summaries as summaries_mod
from tests.helpers import build_stub_gateway, default_models, make_transport, never_called


def _segment(chapter_index: int, index: int, text: str) -> Segment:
    return Segment(
        id=f"w1.c{chapter_index:04d}.p{index:05d}",
        chapter_index=chapter_index,
        index=index,
        source_text=text,
        source_hash=source_hash(text),
        char_count=len(text),
    )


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
    # IR persisted (as in prod, post-ingest): `summaries.work_id` is an FK.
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
    outcome = await summaries_mod.build_arc_summaries(
        gateway, session, work, prompt_version="v1", model="m"
    )
    await session.commit()
    assert outcome.units == 2
    assert outcome.degraded == 0
    rows = (await session.execute(select(Summary))).scalars().all()
    arcs = {r.ref_id for r in rows if r.scope == "arc"}
    assert arcs == {f"{work.id}.a00", f"{work.id}.a01"}


async def test_arc_summaries_unlimited_keeps_chunk_folds_unlimited(
    session: AsyncSession,
    session_factory,
    tmp_path: Path,
    monkeypatch,
) -> None:
    """0 = unlimited: no division by zero, the folds receive 0 + factory."""
    work = _work()
    await _store_chapters(session, work)
    await session.commit()  # releases the write lock before the fold sessions
    captured: list[tuple[int, object]] = []

    async def fake_fold(gateway, fold_session, work, label, entries, **kwargs):
        captured.append((kwargs["concurrency"], kwargs["session_factory"]))
        return "Resume de synthese.", False, 0, False

    async def fake_store(*args, **kwargs):
        return None

    monkeypatch.setattr(summaries_mod, "_fold", fake_fold)
    monkeypatch.setattr(summaries_mod, "store_summary", fake_store)
    gateway = build_stub_gateway(session, never_called(), tmp_path)
    outcome = await summaries_mod.build_arc_summaries(
        gateway,
        session,
        work,
        prompt_version="v1",
        model="m",
        session_factory=session_factory,
        concurrency=0,
    )
    await session.commit()
    assert outcome.units == 2
    assert captured == [(0, session_factory), (0, session_factory)]


async def test_work_summary_from_arc_summaries(session: AsyncSession, tmp_path: Path) -> None:
    work = _work()
    await _store_chapters(session, work)
    gateway = build_stub_gateway(session, make_transport(_fold_handler), tmp_path)
    await summaries_mod.build_arc_summaries(
        gateway, session, work, prompt_version="v1", model="m"
    )
    outcome = await summaries_mod.build_work_summary(
        gateway, session, work, prompt_version="v1", model="m"
    )
    await session.commit()
    assert outcome.summary == "Résumé de synthèse."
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
    outcome = await summaries_mod.build_work_summary(
        gateway, session, work, prompt_version="v1", model="m"
    )
    assert outcome.summary == "Résumé de synthèse."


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
    """New version of a chapter summary -> the reduction runs again."""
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
    """Beyond CHUNK entries: hierarchical reduction in batches."""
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
    assert n_arcs.units == 1
    rows = (
        await session.execute(
            select(Summary).where(Summary.work_id == "w2", Summary.scope == "arc")
        )
    ).scalars().all()
    assert rows[0].text == "Résumé de synthèse."


async def test_multilevel_fold_retriggers_on_input_change(
    session: AsyncSession, tmp_path: Path
) -> None:
    """Critical regression: the key of the FINAL fold depends on the real inputs.

    Beyond CHUNK, the intermediate inputs are synthetic (`s{i}@1`):
    if the final key did not depend on them, a change of chapter summary
    would replay a stale arc summary from the cache (invariant 6 hole).
    """
    n = summaries_mod.CHUNK + 5  # forces the multi-level fold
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

    # Replay with identical inputs: everything is cached.
    await summaries_mod.build_arc_summaries(
        gateway, session, work_all, prompt_version="v1", model="m"
    )
    assert calls["n"] == first, "entrées inchangées → aucun nouvel appel"

    # An input changes -> the final fold must run again (no stale cache).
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
    arcs = await summaries_mod.build_arc_summaries(
        gateway, session, work, prompt_version="v1", model="m"
    )
    whole = await summaries_mod.build_work_summary(
        gateway, session, work, prompt_version="v1", model="m"
    )
    assert arcs.units == 0 and whole.units == 0 and whole.summary is None


def test_arc_summary_consumer_reads_stored_ref() -> None:
    """The consumer reads the ref produced by the pre-pass (populated ARC block)."""
    from factory.context.assembler import arc_summary_for
    from factory.models.bible import Bible, Summary
    from factory.translation.pipeline import _arc_for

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
    # Production expression (invalidation replay): arc lookup + read.
    assert arc_summary_for(bible, work.id, _arc_for(work, 1)).text == "Résumé de l'arc 0."
    assert arc_summary_for(bible, work.id, _arc_for(work, 3)).text is None


def test_fold_call_count_matches_chunking() -> None:
    """Scale of a fold: CHUNK batches + final fold.

    21 entries -> 2 batches then a final fold on 2 intermediate summaries = 3 calls.
    """
    assert summaries_mod.fold_call_count(1) == 1
    assert summaries_mod.fold_call_count(summaries_mod.CHUNK) == 1
    assert summaries_mod.fold_call_count(summaries_mod.CHUNK + 1) == 3
    assert summaries_mod.fold_call_count(summaries_mod.CHUNK * 2 + 1) == 4
    assert summaries_mod.fold_call_count(summaries_mod.CHUNK * 20) == 21


async def test_summary_fold_plan_counts_arcs_then_work(session: AsyncSession) -> None:
    work = _work()
    await _store_chapters(session, work)
    await session.commit()
    plan = await summaries_mod.summary_fold_plan(session, work)
    # 2 arcs x 2 chapters -> 1 fold each, then 1 work fold on 2 arcs.
    assert plan == 3


async def test_summary_fold_plan_matches_emitted_ticks(
    session: AsyncSession, tmp_path: Path
) -> None:
    """The announced plan is exactly the number of emitted milestones (invariant W6)."""
    n = summaries_mod.CHUNK * 2 + 1  # multi-level fold
    work = Work(
        id="w-plan",
        title="T",
        chapters=[Chapter(index=i, char_count=10, segments=[]) for i in range(1, n + 1)],
        arcs=[Arc(index=0, chapter_start=1, chapter_end=n)],
    )
    await _store_chapters(session, work)
    await session.commit()
    plan = await summaries_mod.summary_fold_plan(session, work)
    # arc: 41 chapters -> 4 calls; work: 1 arc summary -> 1 call.
    assert plan == 5

    ticks: list[str] = []

    async def on_fold(message: str) -> None:
        ticks.append(message)

    gateway = build_stub_gateway(session, make_transport(_fold_handler), tmp_path)
    await summaries_mod.build_arc_summaries(
        gateway, session, work, prompt_version="v1", model="m", progress=on_fold
    )
    await summaries_mod.build_work_summary(
        gateway, session, work, prompt_version="v1", model="m", progress=on_fold
    )
    assert len(ticks) == plan
    assert all("pliage" in t for t in ticks)


# --- bounded output (fold) ----------------------------------------------------


def test_bound_summary_cuts_on_a_sentence_boundary() -> None:
    """The fallback bound cuts **from the head** (D-7), on a sentence end.

    The end of the summary is kept as-is (never the end of the arc); the
    head is snapped to a sentence end, never inside a word.
    """
    text = "Première phrase. Deuxième phrase. Troisième phrase."
    bounded, dropped = summaries_mod.bound_summary(text, limit=25)
    assert bounded == "Troisième phrase."
    assert bounded.endswith(".")
    assert dropped == len(text) - len(bounded)
    assert text.endswith(bounded)


def test_bound_summary_keeps_short_text_untouched() -> None:
    text = "Un résumé court."
    assert summaries_mod.bound_summary(text, limit=100) == (text, 0)


async def test_fold_announces_the_output_budget() -> None:
    """The output budget is requested in the prompt (otherwise: the model reproduces)."""
    messages = summaries_mod.build_fold_messages("l'arc 1", [("w1.c0001", "Un résumé.")])
    system = messages[0]["content"]
    assert str(summaries_mod.MAX_SUMMARY_CHARS) in system


async def test_fold_repairs_a_summary_over_the_budget(
    session: AsyncSession, tmp_path: Path
) -> None:
    """An over-budget summary is retaken by a repair (distinct call)."""
    work = _work(n_chapters=1)
    await _store_chapters(session, work)
    long_text = "x" * (summaries_mod.MAX_SUMMARY_CHARS + 100)
    bodies: list[dict] = []

    def handler(model: str, body: dict) -> str:
        bodies.append(body)
        if len(bodies) == 1:
            return json.dumps({"summary": long_text})
        return json.dumps({"summary": "Résumé resserré."})

    gateway = build_stub_gateway(session, make_transport(handler), tmp_path)
    outcome = await summaries_mod.build_arc_summaries(
        gateway, session, work, prompt_version="v1", model="m"
    )
    assert outcome.degraded == 0, "la réparation a produit un résumé dans le budget"
    assert len(bodies) == 2, "hors budget → un appel de réparation"
    assert "caractères" in bodies[1]["messages"][1]["content"], "la correction est demandée"
    rows = (await session.execute(select(Summary))).scalars().all()
    assert [r.text for r in rows if r.scope == "arc"] == ["Résumé resserré."]


async def test_fold_bounds_a_summary_that_stays_over_the_budget(
    session: AsyncSession, tmp_path: Path
) -> None:
    """Insufficient repair -> **bounded** summary (visible degradation, run saved)."""
    work = _work(n_chapters=1)
    await _store_chapters(session, work)
    long_text = "Phrase. " * (summaries_mod.MAX_SUMMARY_CHARS // 4)

    def handler(model: str, body: dict) -> str:
        return json.dumps({"summary": long_text})

    gateway = build_stub_gateway(session, make_transport(handler), tmp_path)
    outcome = await summaries_mod.build_arc_summaries(
        gateway, session, work, prompt_version="v1", model="m"
    )
    assert outcome.degraded == 1, "la dégradation est comptée (invariant 9)"
    rows = (await session.execute(select(Summary))).scalars().all()
    stored = [r.text for r in rows if r.scope == "arc"][0]
    assert len(stored) <= summaries_mod.MAX_SUMMARY_CHARS
    assert stored.endswith(".")


async def test_fold_repairs_a_truncated_call(
    session: AsyncSession, tmp_path: Path
) -> None:
    """A truncation does not kill the fold: it is repaired by another call.

    Regression: final fold of arc 5 of w009 - 16,384 output tokens, truncated
    output, pre-pass failing after two identical attempts.
    """
    work = _work(n_chapters=1)
    await _store_chapters(session, work)
    calls: list[str] = []

    def handler(model: str, body: dict) -> str:
        calls.append(body["messages"][0]["content"])
        if len(calls) == 1:
            raise LlmTruncatedError("réponse structurée tronquée")
        return json.dumps({"summary": "Résumé de synthèse."})

    # Role without fallback: the truncation propagates to the fold, which repairs it.
    models = ModelsConfig(
        version=1, roles={"analyst": RoleConfig(model="anthropic/claude-sonnet-4-5")}
    )
    gateway = build_stub_gateway(session, make_transport(handler), tmp_path, models=models)
    outcome = await summaries_mod.build_arc_summaries(
        gateway, session, work, prompt_version="v1", model="m"
    )
    assert outcome.units == 1
    assert outcome.degraded == 0
    assert len(calls) == 2, "troncature → un appel de réparation, pas un abandon"


async def test_fold_uses_the_given_role(session: AsyncSession, tmp_path: Path) -> None:
    """The fold goes through the requested role (the pipeline uses `summarizer`)."""
    work = _work(n_chapters=1)
    await _store_chapters(session, work)
    roles: list[str] = []

    def handler(model: str, body: dict) -> str:
        roles.append(model)
        return '{"summary": "Résumé de synthèse."}'

    models = default_models()
    models.roles["summarizer"] = models.roles["analyst"]
    gateway = build_stub_gateway(
        session, make_transport(handler), tmp_path, models=models
    )
    await summaries_mod.build_arc_summaries(
        gateway, session, work, prompt_version="v1", model="m", role="summarizer"
    )
    assert roles == ["anthropic/claude-sonnet-4-5"]


# --- summary coverage and anchoring (w002) -----------------------------------


def test_chapter_source_text_covers_the_last_segment() -> None:
    """The control window is the whole chapter, last segment included.

    w002 regression: the summary of chapter 20 stopped before the final segment
    (the end-of-chapter hook), absent from the coverage.
    """
    chapter = Chapter(
        index=20,
        segments=[
            _segment(20, 0, "Chapitre 20"),
            _segment(20, 1, "Le combat commence."),
            _segment(20, 2, "Le dernier coup tombe."),
        ],
    )
    text = summaries_mod.chapter_source_text(chapter)
    assert text.splitlines() == ["Chapitre 20", "Le combat commence.", "Le dernier coup tombe."]
    assert text.endswith("Le dernier coup tombe.")


def test_invented_labels_detects_a_label_absent_from_the_source() -> None:
    """A label absent verbatim from the source is flagged; a real form passes."""
    source = "李耀遇见了对手。"
    assert summaries_mod.invented_labels("李耀遇见了「小丑男」。", source) == ["小丑男"]
    assert summaries_mod.invented_labels("李耀遇见了对手。", source) == []


def test_invented_labels_accepts_latin_spelling_variants() -> None:
    """Spelling variants of a Latin name are not inventions."""
    reference = "Le vaisseau de Li Yao et de O'Brien arrive."
    assert summaries_mod.invented_labels("Li-Yao et OBrien sont là.", reference) == []
    assert (
        summaries_mod.invented_labels("Li Yao rencontre Joker ici.", reference)
        == ["Joker"]
    )


def test_chapter_summary_issues_flags_missing_last_segment() -> None:
    """The last distinctive segment omitted from the summary is a coverage anomaly."""
    chapter = Chapter(
        index=20,
        segments=[
            _segment(20, 1, "李耀进入格斗室。"),
            _segment(20, 2, "最后一击落在胸口。"),
        ],
    )
    partial = "李耀进入格斗室，准备接受三分钟考验。"
    issue = summaries_mod.chapter_summary_issues("w1", chapter, partial)
    assert issue is not None
    assert issue.missing_last_segment is True
    assert issue.invented == ()

    complete = "李耀进入格斗室。最后一击落在胸口。"
    assert summaries_mod.chapter_summary_issues("w1", chapter, complete) is None


def test_chapter_summary_issues_skips_an_inconclusive_last_segment() -> None:
    """A last segment without a distinctive token produces no false signal."""
    chapter = Chapter(
        index=1,
        segments=[_segment(1, 1, "Le calme revient."), _segment(1, 2, "……")],
    )
    assert summaries_mod.chapter_summary_issues("w1", chapter, "Le calme revient.") is None


async def test_audit_chapter_summaries_reports_unanchored_chapters(
    session: AsyncSession,
) -> None:
    """The deterministic audit flags an invented label and an omitted last segment."""
    work = Work(
        id="w1",
        title="T",
        chapters=[
            Chapter(
                index=20,
                segments=[
                    _segment(20, 1, "李耀进入格斗室。"),
                    _segment(20, 2, "最后一击落在胸口。"),
                ],
            )
        ],
        arcs=[Arc(index=1, chapter_start=20, chapter_end=20)],
    )
    await _store_chapters(session, work)
    await summaries_mod.store_summary(
        session,
        work.id,
        "chapter",
        "w1.c0020",
        "李耀遇见了「小丑男」。",
    )
    issues = await summaries_mod.audit_chapter_summaries(session, work)
    assert len(issues) == 1
    assert issues[0].ref_id == "w1.c0020"
    assert issues[0].invented == ("小丑男",)
    assert issues[0].missing_last_segment is True


async def test_fold_repairs_an_invented_label(
    session: AsyncSession, tmp_path: Path
) -> None:
    """A label invented by the fold is repaired (distinct call, own key)."""
    work = _work(n_chapters=1)
    await _store_chapters(session, work)
    bodies: list[dict] = []

    def handler(model: str, body: dict) -> str:
        bodies.append(body)
        if len(bodies) == 1:
            return json.dumps({"summary": "李耀遇见了「小丑男」。"})
        return json.dumps({"summary": "李耀遇见了对手。"})

    gateway = build_stub_gateway(session, make_transport(handler), tmp_path)
    outcome = await summaries_mod.build_arc_summaries(
        gateway, session, work, prompt_version="v1", model="m"
    )
    assert len(bodies) == 2, "label inventé → un appel de réparation"
    assert "小丑男" in bodies[1]["messages"][1]["content"]
    assert outcome.unanchored == 0
    rows = (await session.execute(select(Summary))).scalars().all()
    assert [r.text for r in rows if r.scope == "arc"] == ["李耀遇见了对手。"]


async def test_fold_anchor_repair_is_idempotent(
    session: AsyncSession, tmp_path: Path
) -> None:
    """The replay of an anchored fold reuses nominal and repair (no call)."""
    work = _work(n_chapters=1)
    await _store_chapters(session, work)
    calls = {"n": 0}

    def handler(model: str, body: dict) -> str:
        calls["n"] += 1
        if calls["n"] == 1:
            return json.dumps({"summary": "李耀遇见了「小丑男」。"})
        return json.dumps({"summary": "李耀遇见了对手。"})

    gateway = build_stub_gateway(session, make_transport(handler), tmp_path)
    await summaries_mod.build_arc_summaries(
        gateway, session, work, prompt_version="v1", model="m"
    )
    first = calls["n"]
    await summaries_mod.build_arc_summaries(
        gateway, session, work, prompt_version="v1", model="m"
    )
    assert first == 2
    assert calls["n"] == first, "nominal et reparation sont caches (cle anchor)"


async def test_fold_anchor_repair_truncation_is_not_fatal(
    session: AsyncSession, tmp_path: Path
) -> None:
    """A truncated anchor repair keeps the nominal and flags (non-fatal)."""
    work = _work(n_chapters=1)
    await _store_chapters(session, work)
    calls = {"n": 0}

    def handler(model: str, body: dict) -> str:
        calls["n"] += 1
        if calls["n"] == 1:
            return json.dumps({"summary": "李耀遇见了「小丑男」。"})
        raise LlmTruncatedError("réponse d'ancrage tronquée")

    models = ModelsConfig(
        version=1, roles={"analyst": RoleConfig(model="anthropic/claude-sonnet-4-5")}
    )
    gateway = build_stub_gateway(
        session, make_transport(handler), tmp_path, models=models
    )
    outcome = await summaries_mod.build_arc_summaries(
        gateway, session, work, prompt_version="v1", model="m"
    )
    assert outcome.units == 1
    assert outcome.unanchored == 1
    rows = (await session.execute(select(Summary))).scalars().all()
    assert [r.text for r in rows if r.scope == "arc"] == ["李耀遇见了「小丑男」。"]
    assert calls["n"] == 2


async def test_fold_signals_an_invented_label_it_cannot_repair(
    session: AsyncSession, tmp_path: Path
) -> None:
    """A persistent violation is flagged, never fatal (invariant 9)."""
    work = _work(n_chapters=1)
    await _store_chapters(session, work)

    def handler(model: str, body: dict) -> str:
        return json.dumps({"summary": "李耀遇见了「小丑男」。"})

    gateway = build_stub_gateway(session, make_transport(handler), tmp_path)
    outcome = await summaries_mod.build_arc_summaries(
        gateway, session, work, prompt_version="v1", model="m"
    )
    assert outcome.units == 1
    assert outcome.unanchored == 1
    rows = (await session.execute(select(Summary))).scalars().all()
    assert [r.text for r in rows if r.scope == "arc"] == ["李耀遇见了「小丑男」。"]


# --- w006 false positives and bounded chapter summary retake ----------------

_W006_FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "w006_summaries.json"


def _w006_fixture() -> dict:
    return json.loads(_W006_FIXTURE.read_text(encoding="utf-8"))


def test_w006_generic_locutions_are_not_invented_labels() -> None:
    """The generic phrases of w006 are no longer invented labels.

    w006 regression: `靠近落点`, `修复后`, `为了省钱`, `跑步上学` and `他使用`
    were flagged as proper names absent from the chapter. The shape filter
    (grammatical characters, surname/prefix/suffix) discards them without losing
    the true positives.
    """
    fixture = _w006_fixture()
    for ref in ("w006.c0001", "w006.c0002", "w006.c0003"):
        assert (
            summaries_mod.invented_labels(
                fixture["summaries"][ref], fixture["sources"][ref]
            )
            == []
        )


def test_invented_labels_keeps_a_real_invented_name() -> None:
    """A real invented proper name stays flagged (quoted or delimited)."""
    source = "李耀遇见了对手。"
    assert summaries_mod.invented_labels("李耀遇见了「小丑男」。", source) == ["小丑男"]
    assert (
        summaries_mod.invented_labels("李耀遇见了对手。小丑男，转身离开。", source)
        == ["小丑男"]
    )
    assert summaries_mod.invented_labels("对手。大家，都很高兴。", source) == []


def test_invented_labels_keeps_structured_proper_names() -> None:
    """Structured names (surname, faction suffix) stay detected."""
    source = "他遇见了对手。"
    assert summaries_mod.invented_labels("李耀，转身离开。", source) == ["李耀"]
    assert summaries_mod.invented_labels("千幻宗，派人来了。", source) == ["千幻宗"]
    assert summaries_mod.invented_labels("无影剑派，派人来了。", source) == ["无影剑派"]


def test_invented_labels_ignores_a_quoted_label_without_name_shape() -> None:
    """Accepted compromise: a quoted label without a name marker is no longer flagged.

    The filter favors the absence of generic false positives; a quoted object
    ("天雷珠") therefore remains a documented non-detection.
    """
    assert summaries_mod.invented_labels("他拾起了「天雷珠」。", "他拾起了一件法宝。") == []


def test_invented_labels_accepts_fullwidth_punctuation_variants() -> None:
    """A quote reproduced in half-width is recognized in a full-width source.

    w007 case: the source writes `，`/`？`, the summary `,`/`?`. The comparison folds
    the CJK punctuation and the spaces before concluding an invented label.
    """
    source = "李耀想起老爹的话：“梦想总是要有的，万一实现了呢？”"
    summary = "李耀想起老爹的话：“梦想总是要有的,万一实现了呢?”"
    assert summaries_mod.invented_labels(summary, source) == []

    assert (
        summaries_mod.invented_labels("他喊道「李耀，快走！」", "他喊道:李耀,快走!")
        == []
    )


def test_invented_labels_ignores_a_long_quoted_citation() -> None:
    """A long quote (more than six ideographs) is never a proper name.

    A proverb or a quoted sentence absent from the text must not trigger a
    repair: only a short label (`小丑男`) or a structured name is examined.
    """
    summary = "他引用道：“这是一句完全杜撰的格言，并不存在于正文。”"
    assert summaries_mod.invented_labels(summary, "他沉默不语。") == []


@pytest.mark.parametrize(
    ("fullwidth", "ascii"),
    [
        ("，", ","),
        ("。", "."),
        ("？", "?"),
        ("！", "!"),
        ("：", ":"),
        ("；", ";"),
        ("、", ","),
    ],
)
def test_invented_labels_folds_each_cjk_punctuation_variant(
    fullwidth: str, ascii: str
) -> None:
    """Each listed CJK punctuation is folded onto its ASCII equivalent."""
    source = f"他喊道李耀{fullwidth}快走"
    summary = f"他喊道「李耀{ascii}快走」"
    assert summaries_mod.invented_labels(summary, source) == []


def test_invented_labels_ignores_spaces_in_quoted_labels() -> None:
    """The spaces of a quote do not change the label recognition."""
    assert (
        summaries_mod.invented_labels("他喊道「李 耀,快走」", "他喊道李耀,快走") == []
    )


def test_invented_labels_does_not_fold_ideographs() -> None:
    """Normalization applies to punctuation and spaces, not to ideographs."""
    assert summaries_mod.invented_labels("李曜，转身离开。", "李耀，转身离开。") == ["李曜"]


def _w006_chapter_two() -> Chapter:
    return Chapter(
        index=2,
        segments=[
            _segment(2, 0, "光幕仪"),
            _segment(2, 1, "夜幕降临,李耀在朝阳新村的家中修理法宝."),
            _segment(2, 2, '"梦想总是要有的,万一实现了呢?"'),
        ],
    )


async def _store_w006_chapter_two(session: AsyncSession, summary: str) -> Work:
    chapter = _w006_chapter_two()
    work = Work(id="w1", title="T", chapters=[chapter], arcs=[])
    await save_work(session, work)
    await summaries_mod.store_summary(session, work.id, "chapter", "w1.c0002", summary)
    await session.commit()
    return work


def _w007_chapter_two() -> Chapter:
    """w007 chapter: the source uses full-width punctuation."""
    return Chapter(
        index=2,
        segments=[
            _segment(2, 0, "光幕仪"),
            _segment(2, 1, "夜幕降临，李耀在朝阳新村的家中修理法宝。"),
            _segment(2, 2, "“梦想总是要有的，万一实现了呢？”"),
        ],
    )


async def test_chapter_summary_regeneration_accepts_punctuation_width_variant(
    session: AsyncSession, tmp_path: Path
) -> None:
    """A retake that covers the proverb in half-width is accepted (w007)."""
    chapter = _w007_chapter_two()
    work = Work(id="w1", title="T", chapters=[chapter], arcs=[])
    await save_work(session, work)
    await summaries_mod.store_summary(
        session, work.id, "chapter", "w1.c0002", "李耀在朝阳新村的家中修理法宝。"
    )
    await session.commit()
    calls = {"n": 0}

    def handler(model: str, body: dict) -> str:
        calls["n"] += 1
        return json.dumps(
            {
                "summary": (
                    "李耀修理光幕仪，想起老爹的话："
                    "“梦想总是要有的,万一实现了呢?”"
                )
            }
        )

    gateway = build_stub_gateway(session, make_transport(handler), tmp_path)
    outcome = await summaries_mod.build_arc_summaries(
        gateway, session, work, prompt_version="v1", model="m"
    )
    assert outcome.chapter_regenerated == 1
    assert outcome.chapter_unrepaired == 0
    assert outcome.chapter_issues == 0
    assert calls["n"] == 1


async def test_chapter_summary_regeneration_covers_the_last_segment(
    session: AsyncSession, tmp_path: Path
) -> None:
    """The final proverb of c0002 is covered after a bounded retake."""
    fixture = _w006_fixture()
    work = await _store_w006_chapter_two(session, fixture["summaries"]["w006.c0002"])
    bodies: list[dict] = []

    def handler(model: str, body: dict) -> str:
        bodies.append(body)
        return json.dumps(
            {
                "summary": (
                    "李耀修理光幕仪后，想起老爹的遗言，决心成为炼器大师。"
                    "梦想总是要有的,万一实现了呢?"
                )
            }
        )

    gateway = build_stub_gateway(session, make_transport(handler), tmp_path)
    outcome = await summaries_mod.build_arc_summaries(
        gateway, session, work, prompt_version="v1", model="m"
    )
    assert outcome.chapter_regenerated == 1
    assert outcome.chapter_unrepaired == 0
    assert outcome.chapter_issues == 0
    assert len(bodies) == 1
    system = bodies[0]["messages"][0]["content"]
    prompt = bodies[0]["messages"][1]["content"]
    assert "langue source" in system
    assert "ne le traduis pas" in system
    assert fixture["last_segments"]["w006.c0002"] in prompt
    latest = (
        await session.execute(
            select(Summary)
            .where(Summary.scope == "chapter", Summary.ref_id == "w1.c0002")
            .order_by(Summary.version.desc())
        )
    ).scalars().first()
    assert latest is not None
    assert "梦想总是要有的" in latest.text


async def test_chapter_summary_regeneration_failure_is_not_fatal(
    session: AsyncSession, tmp_path: Path
) -> None:
    """A persistent retake does not kill the run and keeps the original summary."""
    fixture = _w006_fixture()
    original = fixture["summaries"]["w006.c0002"]
    work = await _store_w006_chapter_two(session, original)
    calls = {"n": 0}

    def handler(model: str, body: dict) -> str:
        calls["n"] += 1
        return json.dumps({"summary": original})

    gateway = build_stub_gateway(session, make_transport(handler), tmp_path)
    outcome = await summaries_mod.build_arc_summaries(
        gateway, session, work, prompt_version="v1", model="m"
    )
    assert outcome.chapter_regenerated == 0
    assert outcome.chapter_unrepaired == 1
    assert outcome.chapter_issues == 1
    assert calls["n"] == 1
    rows = (
        await session.execute(
            select(Summary).where(
                Summary.scope == "chapter", Summary.ref_id == "w1.c0002"
            )
        )
    ).scalars().all()
    assert [row.text for row in rows] == [original], "le résumé d'origine est conservé"

    # Replay: the retake is cached, no additional call.
    await summaries_mod.build_arc_summaries(
        gateway, session, work, prompt_version="v1", model="m"
    )
    assert calls["n"] == 1


async def test_chapter_summary_regeneration_is_idempotent(
    session: AsyncSession, tmp_path: Path
) -> None:
    """After a clean retake, the replay launches no call."""
    fixture = _w006_fixture()
    work = await _store_w006_chapter_two(session, fixture["summaries"]["w006.c0002"])
    calls = {"n": 0}

    def handler(model: str, body: dict) -> str:
        calls["n"] += 1
        return json.dumps(
            {
                "summary": (
                    "李耀修理光幕仪后，决心成为炼器大师。"
                    "梦想总是要有的,万一实现了呢?"
                )
            }
        )

    gateway = build_stub_gateway(session, make_transport(handler), tmp_path)
    first = await summaries_mod.build_arc_summaries(
        gateway, session, work, prompt_version="v1", model="m"
    )
    assert first.chapter_regenerated == 1
    assert calls["n"] == 1
    second = await summaries_mod.build_arc_summaries(
        gateway, session, work, prompt_version="v1", model="m"
    )
    assert second.chapter_regenerated == 0
    assert second.chapter_issues == 0
    assert calls["n"] == 1, "le résumé réparé est ancré : aucune reprise au rejeu"


async def test_chapter_summary_regeneration_is_skipped_without_issues(
    session: AsyncSession, tmp_path: Path
) -> None:
    """A healthy summary triggers no retake call."""
    clean = "李耀修理光幕仪，梦想总是要有的,万一实现了呢?"
    work = await _store_w006_chapter_two(session, clean)
    gateway = build_stub_gateway(session, never_called(), tmp_path)
    outcome = await summaries_mod.build_arc_summaries(
        gateway, session, work, prompt_version="v1", model="m"
    )
    assert outcome.chapter_regenerated == 0
    assert outcome.chapter_unrepaired == 0
    assert outcome.chapter_issues == 0


async def test_chapter_and_fold_repairs_are_counted_separately(
    session: AsyncSession, tmp_path: Path
) -> None:
    """A chapter retake and a fold repair do not add up."""
    fixture = _w006_fixture()
    chapter = _w006_chapter_two()
    work = Work(
        id="w1",
        title="T",
        chapters=[chapter],
        arcs=[Arc(index=1, chapter_start=2, chapter_end=2)],
    )
    await save_work(session, work)
    await summaries_mod.store_summary(
        session, work.id, "chapter", "w1.c0002", fixture["summaries"]["w006.c0002"]
    )
    await session.commit()
    clean = "李耀修理光幕仪，梦想总是要有的,万一实现了呢?"
    calls = {"chapter": 0, "fold": 0, "fold_repair": 0}

    def handler(model: str, body: dict) -> str:
        system = body["messages"][0]["content"]
        user = body["messages"][1]["content"]
        if "Réécris le résumé du chapitre" in system:
            calls["chapter"] += 1
            return json.dumps({"summary": clean})
        if "N'emploie aucun nom propre qui ne figure" in user:
            calls["fold_repair"] += 1
            return json.dumps({"summary": clean})
        calls["fold"] += 1
        return json.dumps({"summary": "李耀遇见了「小丑男」。"})

    gateway = build_stub_gateway(session, make_transport(handler), tmp_path)
    outcome = await summaries_mod.build_arc_summaries(
        gateway, session, work, prompt_version="v1", model="m"
    )
    assert outcome.chapter_regenerated == 1
    assert outcome.chapter_unrepaired == 0
    assert outcome.unanchored == 0
    assert calls == {"chapter": 1, "fold": 1, "fold_repair": 1}


async def test_chapter_summary_regeneration_is_bounded_per_chapter(
    session: AsyncSession, tmp_path: Path
) -> None:
    """Two defective chapters: exactly two retakes, never more."""
    fixture = _w006_fixture()
    chapters = [
        Chapter(
            index=index,
            segments=[
                _segment(index, 0, "光幕仪"),
                _segment(index, 1, "夜幕降临,李耀在朝阳新村的家中修理法宝."),
                _segment(index, 2, '"梦想总是要有的,万一实现了呢?"'),
            ],
        )
        for index in (1, 2)
    ]
    work = Work(id="w1", title="T", chapters=chapters, arcs=[])
    await save_work(session, work)
    for chapter in chapters:
        await summaries_mod.store_summary(
            session,
            work.id,
            "chapter",
            f"w1.c{chapter.index:04d}",
            fixture["summaries"]["w006.c0002"],
        )
    await session.commit()
    calls = {"n": 0}

    def handler(model: str, body: dict) -> str:
        calls["n"] += 1
        return json.dumps(
            {"summary": "李耀修理光幕仪，梦想总是要有的,万一实现了呢?"}
        )

    gateway = build_stub_gateway(session, make_transport(handler), tmp_path)
    outcome = await summaries_mod.build_arc_summaries(
        gateway, session, work, prompt_version="v1", model="m"
    )
    assert outcome.chapter_regenerated == 2
    assert outcome.chapter_unrepaired == 0
    assert calls["n"] == 2, "une reprise par chapitre, pas de boucle"
