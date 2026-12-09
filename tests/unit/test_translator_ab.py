"""Extensions of the A/B bench for the prompt test campaign (handover section 6).

`--prompt` (variant outside `prompts/{version}/`, mandatory constraints token),
`--thinking/--no-thinking` (distinct spec per config, invariant 6), `--label`
(cost attributable per `run_id`) and double-bar report (D-J8 major +
E.6 refusal, never confused).
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from factory.db.orm import LlmCall
from factory.evaluation.translator_ab import (
    AbPair,
    AbReport,
    JudgeScore,
    candidate_translator_config,
    load_variant_prompt,
    run_llm_usage,
    score_texts,
)
from factory.llm.roles import ModelsConfig, RoleConfig
from factory.translation.translator import CONSTRAINTS_TOKEN
from tests.helpers import build_stub_gateway, make_transport


def _prompts_tree(tmp_path: Path) -> Path:
    prompts_dir = tmp_path / "prompts"
    (prompts_dir / "v5").mkdir(parents=True)
    (prompts_dir / "v5" / "translate-constraints.md").write_text(
        "# - contrainte partagée\n", encoding="utf-8"
    )
    return prompts_dir


def test_load_variant_prompt_expands_shared_constraints(tmp_path: Path) -> None:
    prompts_dir = _prompts_tree(tmp_path)
    variant = tmp_path / "variant-a.md"
    variant.write_text(f"Stratégie A.\n{CONSTRAINTS_TOKEN}\n", encoding="utf-8")

    effective = load_variant_prompt(prompts_dir, "v5", variant)

    assert "Stratégie A." in effective
    assert "contrainte partagée" in effective, "fragment de la version de production"
    assert CONSTRAINTS_TOKEN not in effective, "jamais de jeton nu dans un prompt effectif"


def test_load_variant_prompt_requires_constraints_token(tmp_path: Path) -> None:
    prompts_dir = _prompts_tree(tmp_path)
    variant = tmp_path / "variant-a.md"
    variant.write_text("Stratégie sans fragment partagé.", encoding="utf-8")

    with pytest.raises(ValueError, match=CONSTRAINTS_TOKEN):
        load_variant_prompt(prompts_dir, "v5", variant)


def test_candidate_translator_config_thinking_toggle() -> None:
    base = RoleConfig(model="m/base", thinking=True, reasoning_budget=1024, backend_id="bk1")

    same = candidate_translator_config(base, "m/candidat", None)
    on = candidate_translator_config(base, "m/candidat", True)
    off = candidate_translator_config(base, "m/candidat", False)

    assert same.model == on.model == off.model == "m/candidat"
    assert same.backend_id == "bk1", "jamais de bascule de backend silencieuse (D-M17)"
    assert same.thinking is True and same.reasoning_budget == 1024
    assert on.thinking is True and on.reasoning_budget == 1024
    assert off.thinking is False
    assert off.reasoning_budget is None, "thinking: false + levier : combinaison refusée"
    assert off.reasoning_effort is None
    assert on.spec != off.spec, "specs distincts → clés d'idempotence distinctes (invariant 6)"
    assert same.spec != off.spec


def test_candidate_translator_config_on_adds_spec_component() -> None:
    base = RoleConfig(model="m/candidat")

    on = candidate_translator_config(base, "m/candidat", True)

    assert base.spec == "m/candidat", "aucun levier : pas de composant thinking"
    assert on.spec == "m/candidat|thinking:on"


async def test_score_texts_context_is_in_message_and_in_key(
    session: AsyncSession,
    session_factory: async_sessionmaker[AsyncSession],
    tmp_path: Path,
) -> None:
    bodies: list[dict] = []

    def handler(model: str, body: dict) -> str:
        bodies.append(body)
        return json.dumps({"score": 7, "justification": None})

    gateway = build_stub_gateway(
        session,
        make_transport(handler),
        tmp_path,
        models=ModelsConfig(version=0, roles={"judge": RoleConfig(model="m/judge")}),
    )
    items = [("w1.c0001.p00001", "source 1", "cible 1")]

    await score_texts(
        gateway,
        session_factory,
        items,
        source_language="zh-s",
        target_language="fr",
        contexts={
            "w1.c0001.p00001": "== ENTITÉS ==\n- 李甲 → Li Jia (decided)\n\n"
            "== NEIGHBOR CONTEXT (for assessment, do not score) ==\n[précédent]\ns0\nt0"
        },
    )
    user = bodies[0]["messages"][-1]["content"]
    assert user.index("ENTITÉS") < user.index("== SOURCE =="), "contexte avant la source"
    assert "[précédent]" in user
    assert "Li Jia" in user, "décisions de bible visibles du juge"

    await score_texts(
        gateway,
        session_factory,
        items,
        source_language="zh-s",
        target_language="fr",
    )
    assert len(bodies) == 2, "contexte différent → clé différente, pas de rejeu (invariant 6)"


def test_build_score_messages_without_context_is_minimal() -> None:
    from factory.evaluation.translator_ab import build_score_messages

    messages = build_score_messages("src", "tgt", "zh-s", "fr")
    assert messages[1]["content"] == "== SOURCE ==\nsrc\n\n== TRANSLATION ==\ntgt"


def test_ab_report_double_bar_counts() -> None:
    pairs = (
        AbPair("s1", "repair", "accepted", candidate_rejected=False, published_rejected=True),
        AbPair("s2", "accepted", "repair", candidate_rejected=True, published_rejected=False),
        AbPair("s3", "flagged", "flagged", candidate_rejected=True, published_rejected=True),
        AbPair("s4", "accepted", "accepted", candidate_rejected=False, published_rejected=False),
    )

    report = AbReport.from_pairs(
        "m/candidat", pairs, config={"label": "A-on"}, usage={"translator": {"calls": 1}}
    )

    assert report.n == 4
    assert report.published_majors == 1
    assert report.candidate_majors == 1
    assert report.major_improved == 1, "s1 : majeur publié réparé"
    assert report.major_degraded == 1, "s2 : majeur introduit"
    assert report.published_rejected == 2
    assert report.candidate_rejected == 2
    assert report.improved == 1
    assert report.degraded == 1
    data = report.as_dict()
    assert data["config"] == {"label": "A-on"}
    assert data["usage"] == {"translator": {"calls": 1}}
    assert data["published_major_rate"] == 0.25
    assert data["candidate_major_rate"] == 0.25


async def test_run_llm_usage_aggregates_by_role_full_precision(session: AsyncSession) -> None:
    session.add_all(
        [
            LlmCall(
                run_id="ab-A-on",
                role="translator",
                model="m",
                input_tokens=10,
                output_tokens=5,
                reasoning_tokens=3,
                cost_usd=0.000123456789,
            ),
            LlmCall(
                run_id="ab-A-on",
                role="translator",
                model="m",
                input_tokens=7,
                output_tokens=2,
                reasoning_tokens=1,
                cost_usd=0.000000001234,
            ),
            LlmCall(
                run_id="ab-A-on",
                role="annotator",
                model="m2",
                input_tokens=4,
                output_tokens=1,
                reasoning_tokens=0,
                cost_usd=0.5,
            ),
            LlmCall(
                run_id="ab-B-on",
                role="translator",
                model="m",
                input_tokens=99,
                output_tokens=99,
                reasoning_tokens=99,
                cost_usd=9.0,
            ),
        ]
    )
    await session.commit()

    usage = await run_llm_usage(session, "ab-A-on")

    assert set(usage) == {"translator", "annotator"}, "les runs étrangers sont exclus"
    translator = usage["translator"]
    assert translator["calls"] == 2
    assert translator["input_tokens"] == 17
    assert translator["output_tokens"] == 7
    assert translator["reasoning_tokens"] == 4
    assert translator["cost_usd"] == pytest.approx(0.000123458023)
    assert translator["cost_usd"] != round(translator["cost_usd"], 6), (
        "pleine précision au stockage : seuls les affichages arrondissent (§5.5)"
    )
    assert usage["annotator"]["cost_usd"] == 0.5


async def test_run_llm_usage_without_run_id_is_empty(session: AsyncSession) -> None:
    assert await run_llm_usage(session, None) == {}


def test_judge_score_is_bounded_0_to_10() -> None:
    assert JudgeScore(score=0).score == 0
    assert JudgeScore(score=10, justification="parfait").score == 10
    with pytest.raises(ValidationError):
        JudgeScore(score=11)
    with pytest.raises(ValidationError):
        JudgeScore(score=-1)


async def test_score_texts_blind_and_idempotent(
    session: AsyncSession,
    session_factory: async_sessionmaker[AsyncSession],
    tmp_path: Path,
) -> None:
    bodies: list[dict] = []

    def handler(model: str, body: dict) -> str:
        bodies.append(body)
        return json.dumps({"score": 8, "justification": "sens intact"})

    gateway = build_stub_gateway(
        session,
        make_transport(handler),
        tmp_path,
        models=ModelsConfig(version=0, roles={"judge": RoleConfig(model="m/judge")}),
    )
    items = [("w1.c0001.p00001", "source 1", "cible 1")]

    scores = await score_texts(
        gateway,
        session_factory,
        items,
        source_language="zh-s",
        target_language="fr",
    )
    assert scores == {"w1.c0001.p00001": 8.0}

    user = bodies[0]["messages"][-1]["content"]
    assert user == "== SOURCE ==\nsource 1\n\n== TRANSLATION ==\ncible 1"
    assert "m/judge" not in bodies[0]["messages"][0]["content"], "aucune fuite de config"

    again = await score_texts(
        gateway,
        session_factory,
        items,
        source_language="zh-s",
        target_language="fr",
    )
    assert again == scores
    assert len(bodies) == 1, "même texte → rejeu gratuit du cache d'idempotence"

    async with session_factory() as lookup:
        rows = (await lookup.execute(select(LlmCall))).scalars().all()
    assert len(rows) == 1
    assert rows[0].role == "judge"
    assert rows[0].prompt_version == "ab-judge-score-v2"


async def test_score_texts_unlimited_concurrency_does_not_block(
    session: AsyncSession,
    session_factory: async_sessionmaker[AsyncSession],
    tmp_path: Path,
) -> None:
    """`concurrency=0` = unlimited: both scorings start without a semaphore at 0."""

    def handler(model: str, body: dict) -> str:
        return json.dumps({"score": 8, "justification": "ok"})

    gateway = build_stub_gateway(
        session,
        make_transport(handler),
        tmp_path,
        models=ModelsConfig(version=0, roles={"judge": RoleConfig(model="m/judge")}),
    )
    items = [
        ("w1.c0001.p00001", "source 1", "cible 1"),
        ("w1.c0001.p00002", "source 2", "cible 2"),
    ]
    scores = await score_texts(
        gateway,
        session_factory,
        items,
        source_language="zh-s",
        target_language="fr",
        concurrency=0,
    )
    assert scores == {"w1.c0001.p00001": 8.0, "w1.c0001.p00002": 8.0}


def test_ab_report_judge_aggregates() -> None:
    pairs = (
        AbPair(
            "s1", "repair", "accepted", False, True, judge_published=4.0, judge_candidate=8.0
        ),
        AbPair(
            "s2", "accepted", "accepted", False, False, judge_published=7.0, judge_candidate=6.0
        ),
        AbPair("s3", "accepted", "accepted", False, False),
    )

    report = AbReport.from_pairs("m/candidat", pairs)

    assert report.judge_n == 2, "la paire sans note est exclue des moyennes"
    assert report.judge_published_mean == 5.5
    assert report.judge_candidate_mean == 7.0
    assert report.judge_delta_mean == 1.5
    assert report.judge_wins == 1
    assert report.judge_losses == 1
    assert report.judge_ties == 0
    data = report.as_dict()
    assert data["judge_delta_mean"] == 1.5
    pair_dicts = data["pairs"]
    assert "judge_published" in pair_dicts[0]
    assert "judge_published" not in pair_dicts[2], "jamais de note fantôme"
