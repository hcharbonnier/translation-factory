"""Tests du lotissement du juge et du refus des sorties structurées tronquées.

La sortie du juge croît **linéairement** avec la fenêtre (39 000 tokens et 645
issues mesurés sur 88 segments) et le décodeur du backend n'applique ni
`maxItems` ni `maxLength` : la seule borne possible est la taille de la fenêtre.
D'où le lotissement (25 segments par lot) et le refus d'une sortie tronquée —
une sortie tronquée « sauvée » produirait un verdict faux, silencieusement
accepté.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from factory.context.alias_index import AliasIndex
from factory.context.assembler import (
    AssembledContext,
    Continuity,
    Window,
    assemble_context,
    slice_context,
)
from factory.llm.artifacts import ArtifactStore
from factory.llm.budget import Budget
from factory.llm.gateway import LlmError, LlmGateway
from factory.llm.roles import ModelsConfig, RoleConfig
from factory.models.bible import Bible
from factory.models.ir import Segment
from factory.models.qa import JudgeResult
from factory.qa import judge as judge_mod
from tests.helpers import build_stub_gateway, make_transport


def _context(n_segments: int = 5) -> AssembledContext:
    segments = tuple(
        Segment(
            id=f"w1.c0002.p{i:05d}",
            chapter_index=2,
            index=i,
            source_text=f"林黛玉说话{i}。",
            source_hash=f"{i:064d}",
            char_count=6,
        )
        for i in range(n_segments)
    )
    window = Window(work_id="w1", chapter_index=2, segments=segments)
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


# --- lotissement ---------------------------------------------------------------


def test_judge_batches_splits_preserving_order() -> None:
    ids = [f"s{i}" for i in range(7)]
    assert judge_mod.judge_batches(ids, 3) == [["s0", "s1", "s2"], ["s3", "s4", "s5"], ["s6"]]
    assert judge_mod.judge_batches(ids, 10) == [ids], "une fenêtre courte = un seul lot"
    assert judge_mod.judge_batches([], 3) == [[]]


def test_judge_batches_rejects_invalid_size() -> None:
    with pytest.raises(ValueError, match="batch_size"):
        judge_mod.judge_batches(["s0"], 0)


def test_slice_context_restricts_source_block() -> None:
    """Le lot ne voit que ses segments : le bloc source est restreint, le reste est kept."""
    ctx = _context(5)
    sliced = slice_context(ctx, [ctx.window.segments[1].id, ctx.window.segments[3].id])
    assert len(sliced.window.segments) == 2
    assert "[w1.c0002.p00000]" not in sliced.blocks[4]
    assert "[w1.c0002.p00001]" in sliced.blocks[4]
    assert "[w1.c0002.p00003]" in sliced.blocks[4]
    assert sliced.blocks[0] == ctx.blocks[0], "le préfixe stable est conservé"
    assert sliced.blocks[2] == ctx.blocks[2], "les entités présentes sont conservées"
    assert sliced.context_hash == ctx.context_hash, "le hash couvre la fenêtre complète"


async def test_judge_window_batches_calls(
    session: AsyncSession, tmp_path: Path
) -> None:
    """La fenêtre est lotie : un appel par (lot × passe), issues agrégées par lot.

    Une issue n'est émise que par les passes du lot qui contient son segment : la
    majorité doit se décider sur les P passes de ce lot, pas sur le total B×P — sinon,
    dès qu'il y a plus d'un lot, aucune issue ne peut atteindre la majorité et le
    juge se tait (bug d'agrégation).
    """
    target = "w1.c0002.p00000"
    bodies: list[dict] = []

    def handler(model: str, body: dict) -> str:
        bodies.append(body)
        user = body["messages"][1]["content"]
        issues = []
        if target in user:
            issues = [
                {
                    "segment_id": target,
                    "category": "accuracy",
                    "severity": "major",
                    "description": "défaut",
                }
            ]
        return json.dumps({"issues": issues, "confidence": 0.5, "notes": None})

    ctx = _context(5)
    translations = {s.id: "trad" for s in ctx.window.segments}
    gateway = build_stub_gateway(session, make_transport(handler), tmp_path)
    outcome = await judge_mod.judge_window(
        gateway,
        session,
        ctx,
        translations,
        judge_prompt="PROMPT",
        prompt_version="v1",
        judge_model="m/judge",
        passes=3,
        batch_size=2,
    )
    # 5 segments / lot de 2 = 3 lots × 3 passes = 9 appels.
    assert len(bodies) == 9
    assert len(outcome.passes) == 9
    assert {p.batch_index for p in outcome.passes} == {0, 1, 2}
    # L'issue n'est signalée que par les 3 passes du lot 0 (le seul contenant
    # `target`) : la majorité se calcule sur ces 3 passes, elle survit donc.
    assert len(outcome.result.issues) == 1
    assert outcome.result.issues[0].segment_id == target


async def test_judge_window_single_batch_keeps_one_call_per_pass(
    session: AsyncSession, tmp_path: Path
) -> None:
    """Une fenêtre plus courte qu'un lot : comportement historique (1 appel par passe)."""
    bodies: list[dict] = []

    def handler(model: str, body: dict) -> str:
        bodies.append(body)
        return json.dumps({"issues": [], "confidence": 0.9, "notes": None})

    ctx = _context(2)
    translations = {s.id: "trad" for s in ctx.window.segments}
    gateway = build_stub_gateway(session, make_transport(handler), tmp_path)
    outcome = await judge_mod.judge_window(
        gateway,
        session,
        ctx,
        translations,
        judge_prompt="PROMPT",
        prompt_version="v1",
        judge_model="m/judge",
        passes=3,
        batch_size=25,
    )
    assert len(bodies) == 3
    assert len(outcome.passes) == 3


async def test_rejudge_after_repair_reuses_cached_unchanged_batches(
    session: AsyncSession, tmp_path: Path
) -> None:
    """Après une réparation, seuls les lots touchés sont re-jugés (N4).

    La clé d'une passe inclut l'empreinte des traductions **du lot** : un lot
    inchangé partage sa clé avec la passe précédente et est servi depuis le cache
    d'idempotence, sans appel LLM — le re-sweep complet du chapitre ne re-paie
    que les lots réellement modifiés.
    """
    bodies: list[dict] = []

    def handler(model: str, body: dict) -> str:
        bodies.append(body)
        return json.dumps({"issues": [], "confidence": 0.9, "notes": None})

    ctx = _context(5)
    translations = {s.id: "trad" for s in ctx.window.segments}
    gateway = build_stub_gateway(session, make_transport(handler), tmp_path)
    await judge_mod.judge_window(
        gateway,
        session,
        ctx,
        translations,
        judge_prompt="PROMPT",
        prompt_version="v1",
        judge_model="m/judge",
        passes=3,
        batch_size=2,
    )
    # 5 segments / lot de 2 = 3 lots × 3 passes = 9 appels.
    assert len(bodies) == 9

    # Réparation d'un segment du premier lot → re-sweep complet de la fenêtre,
    # mais seul le lot 0 (3 passes) doit re-payer un appel LLM.
    repaired = dict(translations)
    repaired["w1.c0002.p00000"] = "trad corrigé"
    outcome = await judge_mod.judge_window(
        gateway,
        session,
        ctx,
        repaired,
        judge_prompt="PROMPT",
        prompt_version="v1",
        judge_model="m/judge",
        passes=3,
        batch_size=2,
    )
    assert len(bodies) == 12, "seul le lot touché est re-jugé ; les autres sont en cache"
    assert len(outcome.passes) == 9, "l'agrégation couvre toujours toute la fenêtre"


# --- sortie tronquée -----------------------------------------------------------


class _TruncatedClient(httpx.AsyncClient):
    """Backend qui atteint le plafond `max_tokens` (`finish_reason: length`)."""

    def __init__(self, content: str = '{"issues": [], "confidence": 0.0, "notes": null}') -> None:
        super().__init__(base_url="http://stub")
        self.content = content

    async def post(self, url: str, **kwargs: Any) -> httpx.Response:  # type: ignore[override]
        return httpx.Response(
            200,
            json={
                "choices": [
                    {"finish_reason": "length", "message": {"role": "assistant", "content": self.content}}
                ],
                "usage": {"prompt_tokens": 10, "completion_tokens": 8192},
            },
        )


async def test_truncated_structured_output_is_refused(
    session: AsyncSession, tmp_path: Path
) -> None:
    """Une sortie structurée tronquée n'est pas « sauvée » : elle est refusée.

    Le salvagement (premier objet JSON équilibré) d'une sortie tronquée
    produirait un verdict faux — 0 issue, confiance 0.0 — silencieusement
    accepté par le pipeline.
    """
    client = _TruncatedClient()
    models = ModelsConfig(
        version=1, roles={"judge": RoleConfig(model="m/j", output_mode="json_schema")}
    )
    gateway = LlmGateway(
        models=models,
        artifacts=ArtifactStore(tmp_path),
        budget=Budget(limit_usd=100.0, run_id=None),
        base_url="http://stub",
        client=client,
    )
    async with gateway:
        with pytest.raises(LlmError):
            await gateway.complete(
                session=session,
                role="judge",
                messages=[{"role": "user", "content": "x"}],
                schema=JudgeResult,
                idempotency_key="k1",
            )


async def test_truncated_text_output_is_accepted(
    session: AsyncSession, tmp_path: Path
) -> None:
    """En sortie texte, une troncature est légitime : le texte est rendu tel quel."""
    client = _TruncatedClient(content="début de phrase")
    models = ModelsConfig(version=1, roles={"judge": RoleConfig(model="m/j")})
    gateway = LlmGateway(
        models=models,
        artifacts=ArtifactStore(tmp_path),
        budget=Budget(limit_usd=100.0, run_id=None),
        base_url="http://stub",
        client=client,
    )
    async with gateway:
        text, _call = await gateway.complete_text(
            session=session,
            role="judge",
            messages=[{"role": "user", "content": "x"}],
            idempotency_key="k1",
        )
    assert text == "début de phrase"
