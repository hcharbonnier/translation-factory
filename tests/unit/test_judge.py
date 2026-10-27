"""Tests du juge multi-pass (C2.1) : amorces, clés par passe, agrégation."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from factory.context.alias_index import AliasIndex
from factory.context.assembler import AssembledContext, Continuity, Window, assemble_context
from factory.models.bible import Bible, Summary
from factory.models.ir import Segment
from factory.models.qa import JudgeResult, QaCategory, QaIssue, QaSeverity
from factory.qa import judge as judge_mod
from tests.helpers import build_stub_gateway, make_transport


def _context() -> AssembledContext:
    seg = Segment(
        id="w1.c0002.p00001",
        chapter_index=2,
        index=1,
        source_text="林黛玉说话。",
        source_hash="h" * 64,
        char_count=6,
    )
    window = Window(work_id="w1", chapter_index=2, segments=(seg,))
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


def _mk_issue(
    description: str,
    *,
    seg_id: str = "w1.c0002.p00001",
    category: QaCategory = QaCategory.ACCURACY,
    severity: QaSeverity = QaSeverity.MAJOR,
) -> QaIssue:
    return QaIssue(
        segment_id=seg_id, category=category, severity=severity, description=description
    )


def _issue_payload(description: str) -> dict:
    return {
        "segment_id": "w1.c0002.p00001",
        "category": "accuracy",
        "severity": "major",
        "description": description,
    }


def test_judge_messages_carry_distinct_seeds() -> None:
    """C2.1 : chaque passe reçoit une amorce distincte (angle tournant)."""
    ctx = _context()
    contents = [
        judge_mod.build_judge_messages(ctx, {"s": "x"}, "PROMPT", pass_index=i, passes=3)[1][
            "content"
        ]
        for i in range(3)
    ]
    assert len(set(contents)) == 3, "amorces distinctes par passe"
    assert "(passe 1/3)" in contents[0] and "(passe 3/3)" in contents[2]


def test_judge_key_per_pass_and_model() -> None:
    """C2.1 : clé d'idempotence par passe ; le spec du juge entre dedans (invariant 6)."""
    ctx = _context()
    translations = {"w1.c0002.p00001": "trad"}
    k0 = judge_mod.judge_key(ctx, translations, "m/judge", 0, judge_prompt="PROMPT")
    k1 = judge_mod.judge_key(ctx, translations, "m/judge", 1, judge_prompt="PROMPT")
    assert k0 != k1, "une clé par passe"
    assert k0 != judge_mod.judge_key(ctx, translations, "m/judge-2", 0, judge_prompt="PROMPT"), (
        "spec épinglé"
    )
    assert k0 != judge_mod.judge_key(
        ctx, {"w1.c0002.p00001": "autre"}, "m/judge", 0, judge_prompt="PROMPT"
    )


def test_judge_key_tracks_prompt_content() -> None:
    """Éditer `judge.md` en place re-juge : l'empreinte de contenu entre dans la clé.

    §6.1 du plan qualité (arbitrage du 27/10) : la clé ne porte pas seulement le
    **nom** de version (`v5`), sinon une édition silencieuse servirait les
    anciens verdicts depuis le cache (invariant 6).
    """
    ctx = _context()
    translations = {"w1.c0002.p00001": "trad"}
    k_old = judge_mod.judge_key(ctx, translations, "m/judge", 0, judge_prompt="ancien prompt")
    k_new = judge_mod.judge_key(ctx, translations, "m/judge", 0, judge_prompt="nouveau prompt")
    assert k_old != k_new, "l'édition du prompt doit re-juger, pas rejouer le cache"
    assert k_old == judge_mod.judge_key(
        ctx, translations, "m/judge", 0, judge_prompt="ancien prompt"
    ), "clé stable à prompt égal"


def test_aggregate_majority_and_median() -> None:
    """Majorité stricte des issues, description de la première passe, médiane."""
    results = [
        JudgeResult(issues=[_mk_issue("omission de X")], confidence=0.9, notes="passe A"),
        JudgeResult(issues=[_mk_issue("X absent")], confidence=0.8, notes="passe B"),
        JudgeResult(
            issues=[
                _mk_issue("style plat", category=QaCategory.STYLE, severity=QaSeverity.MINOR)
            ],
            confidence=0.2,
            notes="passe C",
        ),
    ]
    agg = judge_mod.aggregate_judge_results(results)
    # Même (segment, category, severity) = même issue pour le vote : 2 passes sur 3
    # la signalent (descriptions différentes), la troisième passe signale une autre
    # issue à elle seule → elle tombe.
    assert len(agg.issues) == 1
    assert agg.issues[0].description == "omission de X", "description de la 1re passe signante"
    assert agg.confidence == pytest.approx(0.8), "médiane des confiances"
    assert agg.notes == "passe A; passe B; passe C"


def test_aggregate_single_pass_passthrough() -> None:
    issue = _mk_issue("d")
    agg = judge_mod.aggregate_judge_results([JudgeResult(issues=[issue], confidence=0.5)])
    assert agg.issues == [issue] and agg.confidence == 0.5


async def test_judge_window_multipass(session: AsyncSession, tmp_path: Path) -> None:
    """N passes réelles : votes majoritaires, provenance par passe, clés distinctes."""
    responses = [
        json.dumps({"issues": [_issue_payload("omission de X")], "confidence": 0.9, "notes": "A"}),
        json.dumps({"issues": [_issue_payload("X absent")], "confidence": 0.8, "notes": "B"}),
        json.dumps(
            {
                "issues": [
                    {
                        "segment_id": "w1.c0002.p00001",
                        "category": "style",
                        "severity": "minor",
                        "description": "style plat",
                    }
                ],
                "confidence": 0.2,
                "notes": "C",
            }
        ),
    ]
    bodies: list[dict] = []

    def handler(model: str, body: dict) -> str:
        bodies.append(body)
        return responses[len(bodies) - 1]

    gateway = build_stub_gateway(session, make_transport(handler), tmp_path)
    outcome = await judge_mod.judge_window(
        gateway,
        session,
        _context(),
        {"w1.c0002.p00001": "trad"},
        judge_prompt="PROMPT",
        prompt_version="v1",
        judge_model="m/judge",
        passes=3,
    )
    assert len(bodies) == 3, "une passe = un appel (clé par passe)"
    assert len({b["messages"][1]["content"] for b in bodies}) == 3, "amorces distinctes"
    assert len(outcome.result.issues) == 1, "l'issue minoritaire (1 passe) est écartée"
    assert outcome.result.issues[0].description == "omission de X"
    assert outcome.result.confidence == pytest.approx(0.8)
    assert [p.index for p in outcome.passes] == [0, 1, 2]
    assert {p.judge_model for p in outcome.passes} == {"m/judge"}, "modèle épinglé par passe"
    assert len({p.idempotency_key for p in outcome.passes}) == 3, "clé par passe"
    assert [p.confidence for p in outcome.passes] == [0.9, 0.8, 0.2]


async def test_judge_window_default_three_passes(session: AsyncSession, tmp_path: Path) -> None:
    calls = {"n": 0}

    def handler(model: str, body: dict) -> str:
        calls["n"] += 1
        return json.dumps({"issues": [], "confidence": 0.9, "notes": "ok"})

    gateway = build_stub_gateway(session, make_transport(handler), tmp_path)
    outcome = await judge_mod.judge_window(
        gateway,
        session,
        _context(),
        {"w1.c0002.p00001": "trad"},
        judge_prompt="PROMPT",
        prompt_version="v1",
        judge_model="m/judge",
    )
    assert calls["n"] == judge_mod.JUDGE_PASSES_DEFAULT == 3
    assert len(outcome.passes) == 3


async def test_judge_window_rejects_zero_passes(session: AsyncSession, tmp_path: Path) -> None:
    gateway = build_stub_gateway(session, make_transport(lambda m, b: "{}"), tmp_path)
    with pytest.raises(ValueError):
        await judge_mod.judge_window(
            gateway,
            session,
            _context(),
            {"s": "t"},
            judge_prompt="PROMPT",
            prompt_version="v1",
            judge_model="m/judge",
            passes=0,
        )


def test_aggregate_one_vote_per_key_per_pass() -> None:
    """Une passe = un vote par clé : les doublons d'une même passe ne pèsent rien.

    3 passes, une seule signe (la même issue en double) → 1 vote < majorité
    stricte (1.5) → l'issue tombe. Deux passes distinctes signent → conservée.
    """
    dup = _mk_issue("X manquant")
    agg = judge_mod.aggregate_judge_results(
        [
            JudgeResult(issues=[dup, _mk_issue("X absent")], confidence=0.9),
            JudgeResult(confidence=0.5),
            JudgeResult(confidence=0.5),
        ]
    )
    assert agg.issues == [], "une seule passe signante, même en double, ne fait pas majorité"

    agg2 = judge_mod.aggregate_judge_results(
        [
            JudgeResult(issues=[_mk_issue("a")], confidence=0.9),
            JudgeResult(issues=[_mk_issue("b")], confidence=0.5),
            JudgeResult(confidence=0.5),
        ]
    )
    assert len(agg2.issues) == 1, "2 passes signantes sur 3 → majorité stricte"
    assert agg2.issues[0].description == "a", "description de la première passe signante"


def test_judge_key_includes_passes_total_and_seeds(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Le décompte de passes et les amorces entrent dans la clé (invariant 6)."""
    ctx = _context()
    translations = {"w1.c0002.p00001": "trad"}
    k3 = judge_mod.judge_key(ctx, translations, "m/judge", 0, passes=3, judge_prompt="PROMPT")
    assert k3 != judge_mod.judge_key(
        ctx, translations, "m/judge", 0, passes=10, judge_prompt="PROMPT"
    ), (
        "changer `judge_passes` 3↔10 doit re-juger, pas rejouer le cache"
    )
    monkeypatch.setattr(
        judge_mod, "_JUDGE_SEEDS", (*judge_mod._JUDGE_SEEDS, "Nouvel angle d'inspection.")
    )
    assert judge_mod.judge_key(ctx, translations, "m/judge", 0, passes=3, judge_prompt="PROMPT") != k3, (
        "éditer la table d'amorces doit re-juger"
    )


def _context_with_work_summary() -> AssembledContext:
    seg = Segment(
        id="w1.c0002.p00001",
        chapter_index=2,
        index=1,
        source_text="林黛玉说话。",
        source_hash="h" * 64,
        char_count=6,
    )
    window = Window(work_id="w1", chapter_index=2, segments=(seg,))
    bible = Bible(
        work_id="w1",
        version=1,
        summaries=[
            Summary(work_id="w1", scope="work", ref_id="w1", text="résumé global", version=1)
        ],
    )
    return assemble_context(
        window=window,
        bible=bible,
        alias_index=AliasIndex([]),
        arc=None,
        arc_summary=None,
        continuity=Continuity(),
        translator_model="m/translator",
        prompt_version="v1",
    )


def test_judge_messages_carry_work_summary() -> None:
    """Le juge reçoit le résumé de l'œuvre : il note la cohérence diégétique."""
    user = judge_mod.build_judge_messages(_context_with_work_summary(), {"s": "x"}, "PROMPT")[1][
        "content"
    ]
    assert "RÉSUMÉ DE L'ŒUVRE" in user
    assert "résumé global" in user
    # Sans résumé : pas de section (message inchangé, cache du juge préservé).
    user_bare = judge_mod.build_judge_messages(_context(), {"s": "x"}, "PROMPT")[1]["content"]
    assert "RÉSUMÉ DE L'ŒUVRE" not in user_bare


def test_judge_seeds_distinct_for_reinforced_mode() -> None:
    """Mode renforcé : les 10 passes reçoivent 10 amorces distinctes (pas de modulo 4)."""
    ctx = _context()
    contents = [
        judge_mod.build_judge_messages(
            ctx, {"s": "x"}, "PROMPT", pass_index=i, passes=judge_mod.JUDGE_PASSES_REINFORCED
        )[1]["content"]
        for i in range(judge_mod.JUDGE_PASSES_REINFORCED)
    ]
    assert len(set(contents)) == judge_mod.JUDGE_PASSES_REINFORCED


async def test_judge_window_rejects_more_passes_than_seeds(
    session: AsyncSession, tmp_path: Path
) -> None:
    """Au-delà du nombre d'amorces : échec explicite, jamais de passe jumelle."""
    gateway = build_stub_gateway(session, make_transport(lambda m, b: "{}"), tmp_path)
    with pytest.raises(ValueError):
        await judge_mod.judge_window(
            gateway,
            session,
            _context(),
            {"s": "t"},
            judge_prompt="PROMPT",
            prompt_version="v1",
            judge_model="m/judge",
            passes=len(judge_mod._JUDGE_SEEDS) + 1,
        )


def test_judge_pass_counts_single_source() -> None:
    """Une seule définition des décomptes de passes : les constantes de `qa.judge`.

    `config.Settings` les importe comme défauts (plus aucune valeur en double).
    """
    from factory.config import Settings

    assert judge_mod.JUDGE_PASSES_DEFAULT == 3
    assert judge_mod.JUDGE_PASSES_REINFORCED == 10
    assert Settings.model_fields["judge_passes"].default == judge_mod.JUDGE_PASSES_DEFAULT
    assert (
        Settings.model_fields["judge_passes_reinforced"].default
        == judge_mod.JUDGE_PASSES_REINFORCED
    )


@pytest.mark.parametrize("target_language,expected", [("fr", "français"), ("en", "anglais")])
def test_judge_messages_declare_output_language(target_language: str, expected: str) -> None:
    """Les messages Python du juge déclarent la langue de sortie (convention v3)."""
    ctx = _context()
    user = judge_mod.build_judge_messages(
        ctx, {"s": "x"}, "PROMPT", target_language=target_language
    )[1]["content"]
    assert "Langue de sortie" in user
    assert expected in user, "libellé du profil cible interpolé"


async def test_judge_window_parallel_passes_aggregate_in_pass_order(
    session: AsyncSession, session_factory, tmp_path: Path
) -> None:
    """Passes en parallèle (session dédiée par passe) : agrégation dans l'ordre des passes.

    Le stub répond par le numéro de passe (insensible à l'ordre d'arrivée) :
    provenance et médiane sont celles du mode séquentiel. Chaque passe commit
    son journal `llm_calls` sur sa propre session.
    """
    import re

    from sqlalchemy import select

    from factory.db.orm import LlmCall

    confidences = {"1": 0.9, "2": 0.8, "3": 0.2}

    def handler(model: str, body: dict) -> str:
        user = body["messages"][1]["content"]
        match = re.search(r"\(passe (\d+)/\d+\)", user)
        assert match is not None, "amorce de passe absente"
        n = match.group(1)
        return json.dumps(
            {"issues": [], "confidence": confidences[n], "notes": f"passe {n}"}
        )

    gateway = build_stub_gateway(session, make_transport(handler), tmp_path)
    outcome = await judge_mod.judge_window(
        gateway,
        session,
        _context(),
        {"w1.c0002.p00001": "trad"},
        judge_prompt="PROMPT",
        prompt_version="v1",
        judge_model="m/judge",
        passes=3,
        session_factory=session_factory,
    )
    assert [p.index for p in outcome.passes] == [0, 1, 2]
    assert [p.confidence for p in outcome.passes] == [0.9, 0.8, 0.2], "ordre des passes"
    assert outcome.result.confidence == pytest.approx(0.8), "médiane inchangée"
    rows = (await session.execute(select(LlmCall))).scalars().all()
    assert len(rows) == 3, "chaque passe journalisée sur sa session dédiée (commit)"
