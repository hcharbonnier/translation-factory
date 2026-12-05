"""Tests du lotissement du juge et du refus des sorties structurées tronquées.

La sortie du juge croît **linéairement** avec la fenêtre (39 000 tokens et 645
issues mesurés sur 88 segments) et le décodeur du backend n'applique ni
`maxItems` ni `maxLength` : la seule borne possible est la taille de la fenêtre.
D'où le lotissement dynamique par budgets de tokens (le mode fixe 25 reste couvert
pour compatibilité) et le refus d'une sortie tronquée — une sortie tronquée
« sauvée » produirait un verdict faux, silencieusement accepté.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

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
from factory.db.orm import LlmCall
from factory.llm.client import (
    LlmError,
    LlmResponseError,
    LlmSchemaError,
    LlmTruncatedError,
    idempotency_key,
)
from factory.llm.config_store import ModelWindowLimits
from factory.llm.roles import (
    ModelsConfig,
    RoleConfig,
    resolve_effective_reasoning,
    without_thinking,
)
from factory.models.bible import Bible
from factory.models.ir import Segment
from factory.models.translation import SceneAnalysis, Speaker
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


def _plan(
    context: AssembledContext,
    translations: dict[str, str],
    *,
    role: RoleConfig | None = None,
    limits: ModelWindowLimits | None = None,
) -> judge_mod.JudgeBatchPlan:
    return judge_mod.plan_judge_batches(
        context,
        translations,
        judge_prompt="PROMPT",
        passes=3,
        target_language="fr",
        role=role or RoleConfig(model="m/judge"),
        limits=limits or ModelWindowLimits(),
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
    assert "[w1.c0002.p00001|narration]" in sliced.blocks[4]
    assert "[w1.c0002.p00003|narration]" in sliced.blocks[4]
    assert sliced.blocks[0] == ctx.blocks[0], "le préfixe stable est conservé"
    assert sliced.blocks[2] == ctx.blocks[2], "les entités présentes sont conservées"
    assert sliced.context_hash == ctx.context_hash, "le hash couvre la fenêtre complète"


# --- fenêtrage dynamique -------------------------------------------------------


def test_dynamic_batches_manual_output_cap_takes_priority() -> None:
    ctx = _context(12)
    translations = {s.id: "trad" for s in ctx.window.segments}
    plan = _plan(
        ctx,
        translations,
        role=RoleConfig(model="m/judge", max_token=4096),
        limits=ModelWindowLimits(context_window=65_536, max_output_tokens=16_384),
    )
    # 4096 × 80 % = 3276 tokens : socle 512 + 5 × 512 par lot.
    assert [len(batch) for batch in plan.batches] == [5, 5, 2]
    assert plan.output_cap == 4096
    assert [sid for batch in plan.batches for sid in batch] == ctx.window.segment_ids


def test_dynamic_batches_use_published_model_output_cap() -> None:
    ctx = _context(24)
    translations = {s.id: "trad" for s in ctx.window.segments}
    plan = _plan(
        ctx,
        translations,
        limits=ModelWindowLimits(context_window=65_536, max_output_tokens=8192),
    )
    assert [len(batch) for batch in plan.batches] == [11, 11, 2]
    assert plan.output_cap == 8192


def test_dynamic_batches_unknown_limits_have_conservative_defaults() -> None:
    ctx = _context(88)
    translations = {s.id: "trad" for s in ctx.window.segments}
    plan = _plan(ctx, translations)
    # Le défaut 16 384 tokens ≈ l'ancien lot de 25, jamais une capacité infinie.
    assert [len(batch) for batch in plan.batches] == [24, 24, 24, 16]


def test_dynamic_batches_larger_model_reduces_call_count_within_quality_cap() -> None:
    ctx = _context(88)
    translations = {s.id: "trad" for s in ctx.window.segments}
    plan = _plan(
        ctx,
        translations,
        limits=ModelWindowLimits(context_window=200_000, max_output_tokens=65_536),
    )
    # La borne qualité de sortie reste 32 768 même si le modèle accepte davantage.
    assert [len(batch) for batch in plan.batches] == [50, 38]


def test_dynamic_batches_context_budget_can_be_more_restrictive() -> None:
    ctx = _context(12)
    translations = {s.id: "trad" for s in ctx.window.segments}
    roomy = _plan(
        ctx,
        translations,
        limits=ModelWindowLimits(context_window=65_536, max_output_tokens=65_536),
    )
    narrow = _plan(
        ctx,
        translations,
        limits=ModelWindowLimits(context_window=8000, max_output_tokens=65_536),
    )
    assert len(roomy.batches) == 1
    assert len(narrow.batches) > 1


def test_dynamic_batches_reserve_reasoning_tokens() -> None:
    ctx = _context(40)
    translations = {s.id: "trad" for s in ctx.window.segments}
    limits = ModelWindowLimits(context_window=65_536, max_output_tokens=16_384)
    plain = _plan(ctx, translations, role=RoleConfig(model="m/judge", thinking=False), limits=limits)
    thinking = _plan(ctx, translations, role=RoleConfig(model="m/judge", thinking=True), limits=limits)
    assert max(map(len, thinking.batches)) < max(map(len, plain.batches))


def test_dynamic_batches_reserve_explicit_and_default_reasoning_effort() -> None:
    ctx = _context(40)
    translations = {s.id: "trad" for s in ctx.window.segments}
    limits = ModelWindowLimits(context_window=65_536, max_output_tokens=16_384)
    plain = _plan(ctx, translations, role=RoleConfig(model="m/judge", thinking=False), limits=limits)
    effort = _plan(
        ctx,
        translations,
        role=RoleConfig(model="m/judge", reasoning_effort="high"),
        limits=limits,
    )
    default_effort = _plan(
        ctx,
        translations,
        role=RoleConfig(model="m/judge"),
        limits=ModelWindowLimits(
            context_window=65_536,
            max_output_tokens=16_384,
            default_reasoning_effort="medium",
        ),
    )
    assert max(map(len, effort.batches)) < max(map(len, plain.batches))
    assert max(map(len, default_effort.batches)) < max(map(len, plain.batches))


def test_dynamic_batches_reject_technically_oversized_single_segment() -> None:
    ctx = _context(1)
    translations = {ctx.window.segment_ids[0]: "trad"}
    with pytest.raises(judge_mod.JudgeWindowingError, match=ctx.window.segment_ids[0]):
        _plan(
            ctx,
            translations,
            role=RoleConfig(model="m/judge", max_token=512),
            limits=ModelWindowLimits(context_window=65_536, max_output_tokens=16_384),
        )


def test_dynamic_batches_validate_empty_window_technical_fit() -> None:
    ctx = _context(0)
    with pytest.raises(judge_mod.JudgeWindowingError, match="fenêtre vide"):
        _plan(
            ctx,
            {},
            role=RoleConfig(model="m/judge", max_token=512),
            limits=ModelWindowLimits(context_window=65_536, max_output_tokens=16_384),
        )


def test_dynamic_plan_key_is_deterministic_and_covers_limits() -> None:
    ctx = _context(12)
    translations = {s.id: "trad" for s in ctx.window.segments}
    limits = ModelWindowLimits(context_window=65_536, max_output_tokens=8192)
    first = _plan(ctx, translations, limits=limits)
    second = _plan(ctx, translations, limits=limits)
    larger = _plan(
        ctx,
        translations,
        limits=ModelWindowLimits(context_window=65_536, max_output_tokens=16_384),
    )
    assert first.key == second.key
    assert first.key != larger.key
    assert first.batch_key(first.batches[0]) != first.batch_key(first.batches[1])


def test_dynamic_batch_keys_survive_partition_changes_elsewhere() -> None:
    ctx = _context(12)
    translations = {s.id: "trad" for s in ctx.window.segments}
    role = RoleConfig(model="m/judge", max_token=4096)
    limits = ModelWindowLimits(context_window=65_536, max_output_tokens=16_384)
    before = _plan(ctx, translations, role=role, limits=limits)
    repaired = dict(translations)
    repaired[ctx.window.segment_ids[0]] = "é" * 26_000
    after = _plan(ctx, repaired, role=role, limits=limits)
    assert before.batches != after.batches
    assert before.key == after.key, "les paramètres du planificateur sont inchangés"
    common = set(before.batches) & set(after.batches)
    assert common, "le dernier lot reste identique après la réparation du premier"
    for batch in common:
        assert before.batch_key(batch) == after.batch_key(batch)


async def test_judge_window_batches_calls(session: AsyncSession, tmp_path: Path) -> None:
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
        confirm_prompt="CONFIRM",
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
        confirm_prompt="CONFIRM",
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
        confirm_prompt="CONFIRM",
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
        confirm_prompt="CONFIRM",
        prompt_version="v1",
        judge_model="m/judge",
        passes=3,
        batch_size=2,
    )
    assert len(bodies) == 12, "seul le lot touché est re-jugé ; les autres sont en cache"
    assert len(outcome.passes) == 9, "l'agrégation couvre toujours toute la fenêtre"


# --- B-7 : le contexte étendu compte au budget ----------------------------------


def _scene_with_speakers(ctx: AssembledContext, long_entity: str) -> SceneAnalysis:
    return SceneAnalysis(
        speakers=[
            Speaker(
                segment_id=s.id,
                entity=long_entity,
                addressed_to=long_entity,
                politeness="respectueux",
            )
            for s in ctx.window.segments
        ],
        register_info="registre solennel",
    )


def test_plan_counts_scene_speakers_in_weights() -> None:
    """B-7 : les locuteurs de la scène gonflent le poids des segments → lots plus petits."""
    ctx = _context(40)
    translations = {s.id: "trad" for s in ctx.window.segments}
    limits = ModelWindowLimits(context_window=8000, max_output_tokens=65_536)
    plain = _plan(ctx, translations, limits=limits)
    loaded = judge_mod.plan_judge_batches(
        ctx,
        translations,
        judge_prompt="PROMPT",
        passes=3,
        target_language="fr",
        role=RoleConfig(model="m/judge"),
        limits=limits,
        scene=_scene_with_speakers(
            ctx, "grand-maître au pennant du pavillon des nuages et de la pagode interdite"
        ),
    )
    assert [sid for batch in loaded.batches for sid in batch] == ctx.window.segment_ids
    assert len(loaded.batches) > len(plain.batches), "la scène est comptée, pas offerte"
    assert max(map(len, loaded.batches)) <= max(map(len, plain.batches))


def test_plan_keys_track_scene_and_mute_scene_is_none() -> None:
    """Deux scènes différentes ne partagent jamais un plan ; muette ≡ absente."""
    ctx = _context(6)
    translations = {s.id: "trad" for s in ctx.window.segments}
    plan_none = _plan(ctx, translations)
    assert judge_mod.plan_judge_batches(
        ctx,
        translations,
        judge_prompt="PROMPT",
        passes=3,
        target_language="fr",
        role=RoleConfig(model="m/judge"),
        limits=ModelWindowLimits(),
        scene=SceneAnalysis(),
    ).key == plan_none.key, "scène muette ≡ absence de scène (aucun bloc rendu)"
    assert judge_mod.plan_judge_batches(
        ctx,
        translations,
        judge_prompt="PROMPT",
        passes=3,
        target_language="fr",
        role=RoleConfig(model="m/judge"),
        limits=ModelWindowLimits(),
        scene=_scene_with_speakers(ctx, "林黛玉"),
    ).key != plan_none.key, "une scène qui parle change la clé du plan"


# --- sortie tronquée -----------------------------------------------------------


def _candidate_block(body: dict) -> str:
    user = body["messages"][1]["content"]
    return user.split("== TRADUCTION CANDIDATE ==\n", 1)[1].split("\n\n", 1)[0]


def _candidate_batch_size(body: dict) -> int:
    return _candidate_block(body).count("[w1.c0002.p")


def _candidate_ids(body: dict) -> tuple[str, ...]:
    return tuple(re.findall(r"\[(w1\.c0002\.p\d{5})\]", _candidate_block(body)))


async def test_truncated_batch_retries_once_without_thinking_without_split(
    session: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Troncature : **un** repli « pensée coupée », même lot, clé dérivée.

    Aucune division de lot n'est déclenchée ; la passe retenue porte la
    provenance du spec `without_thinking` et la clé du repli.
    """
    attempted_sizes: list[int] = []
    keys: list[tuple[str, bool | None]] = []

    def handler(model: str, body: dict) -> str:
        size = _candidate_batch_size(body)
        attempted_sizes.append(size)
        if body.get("thinking") != {"type": "disabled"}:
            raise LlmTruncatedError("sortie tronquée")
        return json.dumps({"issues": [], "confidence": 0.9, "notes": None})

    ctx = _context(4)
    translations = {s.id: "trad" for s in ctx.window.segments}
    gateway = build_stub_gateway(session, make_transport(handler), tmp_path)
    original_complete = gateway.complete

    async def capturing_complete(**kwargs):
        keys.append((kwargs["idempotency_key"], kwargs.get("thinking")))
        return await original_complete(**kwargs)

    monkeypatch.setattr(gateway, "complete", capturing_complete)
    outcome = await judge_mod.judge_window(
        gateway,
        session,
        ctx,
        translations,
        judge_prompt="PROMPT",
        confirm_prompt="CONFIRM",
        prompt_version="v1",
        judge_model="m/judge",
        passes=1,
        batch_size=4,
    )
    assert attempted_sizes == [4, 4], "aucune division : le repli rejoue le même lot"
    assert len(outcome.passes) == 1
    pass_info = outcome.passes[0]
    assert pass_info.segment_ids == tuple(ctx.window.segment_ids)
    assert pass_info.judge_model == without_thinking(gateway.models.get("judge")).spec
    assert len(keys) == 2
    assert keys[0][1] is None, "l'appel nominal ne force pas la pensée"
    assert keys[1][1] is False, "le repli coupe la pensée"
    assert keys[1][0] == idempotency_key(keys[0][0], "sans-pensée")
    assert pass_info.idempotency_key == keys[1][0]


async def test_schema_error_batch_is_split_into_new_idempotent_calls(
    session: AsyncSession, tmp_path: Path
) -> None:
    """D-J16 : une erreur de parsing/schéma (issues stringifyé sur les longs
    lots — modèles flash) déclenche la **division** du lot ; le lot réduit rend
    une sortie exploitable, et les clés sont celles des nouveaux lots. Un
    singleton qui la reproduit rend le juge indisponible (jamais bloquant)."""
    attempted_sizes: list[int] = []

    def handler(model: str, body: dict) -> str:
        size = _candidate_batch_size(body)
        attempted_sizes.append(size)
        if size == 4:
            raise LlmSchemaError("schéma non conforme : issues stringifyé")
        return json.dumps({"issues": [], "confidence": 0.9, "notes": None})

    ctx = _context(4)
    translations = {s.id: "trad" for s in ctx.window.segments}
    gateway = build_stub_gateway(session, make_transport(handler), tmp_path)
    outcome = await judge_mod.judge_window(
        gateway,
        session,
        ctx,
        translations,
        judge_prompt="PROMPT",
        confirm_prompt="CONFIRM",
        prompt_version="v1",
        judge_model="m/judge",
        passes=1,
        batch_size=4,
    )
    assert attempted_sizes == [4, 2, 2]
    assert len(outcome.passes) == 2
    assert {p.batch_index for p in outcome.passes} == {0, 1}
    assert len({p.idempotency_key for p in outcome.passes}) == 2


async def test_single_segment_schema_error_marks_judge_unavailable(
    session: AsyncSession, tmp_path: Path
) -> None:
    """Un singleton en dégradation de schéma est indisponible, jamais bloquant
    (le lot divisible, lui, est encore divisé — test ci-dessus)."""
    calls = 0

    def handler(model: str, body: dict) -> str:
        nonlocal calls
        calls += 1
        raise LlmSchemaError("schéma non conforme : issues stringifyé")

    ctx = _context(1)
    translations = {ctx.window.segment_ids[0]: "trad"}
    gateway = build_stub_gateway(session, make_transport(handler), tmp_path)
    with pytest.raises(judge_mod.JudgeUnavailableError) as exc_info:
        await judge_mod.judge_window(
            gateway,
            session,
            ctx,
            translations,
            judge_prompt="PROMPT",
            confirm_prompt="CONFIRM",
            prompt_version="v1",
            judge_model="m/judge",
            passes=1,
            batch_size=1,
        )
    assert exc_info.value.reason == "schema"
    assert calls == 1, "pas de repli « pensée coupée » pour une dégradation de schéma"


async def test_infra_error_propagates_without_batch_split(
    session: AsyncSession, tmp_path: Path
) -> None:
    """Une panne non liée à la longueur (auth/crédits, rate limit, `SDK : …`)
    ne déclenche **pas** la division : elle propage pour un rejeu à lot
    identique — la diviser amplifierait la panne (jusqu'à 2N−1 appels facturés
    par lot et par passe, sans jamais rendre la sortie exploitable)."""
    attempted_sizes: list[int] = []

    def handler(model: str, body: dict) -> str:
        attempted_sizes.append(_candidate_batch_size(body))
        raise LlmResponseError("SDK : 429 rate limited")

    ctx = _context(4)
    translations = {s.id: "trad" for s in ctx.window.segments}
    gateway = build_stub_gateway(session, make_transport(handler), tmp_path)
    with pytest.raises(LlmResponseError, match="429"):
        await judge_mod.judge_window(
            gateway,
            session,
            ctx,
            translations,
            judge_prompt="PROMPT",
            confirm_prompt="CONFIRM",
            prompt_version="v1",
            judge_model="m/judge",
            passes=1,
            batch_size=4,
        )
    assert attempted_sizes == [4]


async def test_known_truncation_searches_newer_errors_despite_canceled_and_legacy_rows(
    session: AsyncSession, tmp_path: Path
) -> None:
    gateway = build_stub_gateway(session, make_transport(lambda _m, _b: "{}"), tmp_path)
    key = "same-request"
    session.add(LlmCall(role="judge", model="m/judge", idempotency_key=key, status="canceled"))
    await session.flush()
    legacy = gateway.artifacts.store({"error": "ancienne troncature", "raw": "{"})
    typed = gateway.artifacts.store(
        {"error": "troncature récente", "error_type": "LlmTruncatedError", "raw": None}
    )
    session.add(
        LlmCall(
            role="judge",
            model="m/judge",
            idempotency_key=key,
            status="error",
            payload_ref=legacy,
        )
    )
    session.add(LlmCall(role="judge", model="m/judge", idempotency_key=key, status="error"))
    session.add(
        LlmCall(
            role="judge",
            model="m/judge",
            idempotency_key=key,
            status="error",
            payload_ref=typed,
        )
    )
    await session.flush()
    assert await judge_mod._known_truncation(gateway, session, key) == (
        LlmTruncatedError,
        "troncature récente",
    )
    session.add(LlmCall(role="judge", model="m/judge", idempotency_key=key, status="ok"))
    await session.flush()
    assert await judge_mod._known_truncation(gateway, session, key) is None


async def test_known_truncated_parent_skips_original_and_reuses_retry_cache(
    session: AsyncSession, tmp_path: Path
) -> None:
    """Reprise : le parent tronqué n'est pas rejoué à l'identique.

    La troncature du parent est mémorisée ; au second run, l'appel nominal est
    sauté et le repli « pensée coupée » est servi depuis le cache de succès —
    aucun nouvel appel facturé.
    """
    attempted_sizes: list[int] = []

    def handler(model: str, body: dict) -> str:
        attempted_sizes.append(_candidate_batch_size(body))
        if body.get("thinking") != {"type": "disabled"}:
            raise LlmTruncatedError("sortie tronquée")
        return json.dumps({"issues": [], "confidence": 0.9, "notes": None})

    ctx = _context(4)
    translations = {s.id: "trad" for s in ctx.window.segments}
    models = ModelsConfig(version=1, roles={"judge": RoleConfig(model="m/unknown")})
    gateway = build_stub_gateway(session, make_transport(handler), tmp_path, models=models)
    for _ in range(2):
        outcome = await judge_mod.judge_window(
            gateway,
            session,
            ctx,
            translations,
            judge_prompt="PROMPT",
            confirm_prompt="CONFIRM",
            prompt_version="v1",
            judge_model="m/unknown",
            passes=1,
        )
        assert len(outcome.passes) == 1
    # Premier run : nominal (4) tronqué + repli (4) réussi. Second run : nominal
    # sauté (mémo d'échec), repli servi par le cache — aucun appel de transport.
    assert attempted_sizes == [4, 4]
    assert [sid for p in outcome.passes for sid in p.segment_ids] == ctx.window.segment_ids


async def test_schema_error_parent_is_predivided_on_next_invocation(
    session: AsyncSession, tmp_path: Path
) -> None:
    """Reprise d'une dégradation de schéma : `LlmSchemaError` laisse le même
    mémo qu'une troncature — le second appel pré-divise le parent via
    l'artefact d'erreur **sans re-appel facturé**, et sert les enfants depuis
    le cache de succès. Sans le mémo, le parent 4 serait re-calé à sa taille
    connue défaillante (`[4, 2, 2, 4, 2, 2]`)."""
    attempted_sizes: list[int] = []

    def handler(model: str, body: dict) -> str:
        size = _candidate_batch_size(body)
        attempted_sizes.append(size)
        if size == 4:
            raise LlmSchemaError("schéma non conforme : issues stringifyé")
        return json.dumps({"issues": [], "confidence": 0.9, "notes": None})

    ctx = _context(4)
    translations = {s.id: "trad" for s in ctx.window.segments}
    models = ModelsConfig(version=1, roles={"judge": RoleConfig(model="m/unknown")})
    gateway = build_stub_gateway(session, make_transport(handler), tmp_path, models=models)
    for _ in range(2):
        outcome = await judge_mod.judge_window(
            gateway,
            session,
            ctx,
            translations,
            judge_prompt="PROMPT",
            confirm_prompt="CONFIRM",
            prompt_version="v1",
            judge_model="m/unknown",
            passes=1,
        )
        assert len(outcome.passes) == 2
    assert attempted_sizes == [4, 2, 2]
    assert [sid for p in outcome.passes for sid in p.segment_ids] == ctx.window.segment_ids


async def test_truncated_batch_retry_keeps_other_successful_batches(
    session: AsyncSession, tmp_path: Path
) -> None:
    """Un lot tronqué ne divise pas et ne relance pas les lots déjà réussis."""
    attempted_sizes: list[int] = []
    failed = False

    def handler(model: str, body: dict) -> str:
        nonlocal failed
        size = _candidate_batch_size(body)
        attempted_sizes.append(size)
        user = body["messages"][1]["content"]
        if (
            size == 2
            and "w1.c0002.p00000" in user
            and body.get("thinking") != {"type": "disabled"}
            and not failed
        ):
            failed = True
            raise LlmTruncatedError("sortie tronquée")
        return json.dumps({"issues": [], "confidence": 0.9, "notes": None})

    ctx = _context(4)
    translations = {s.id: "trad" for s in ctx.window.segments}
    gateway = build_stub_gateway(session, make_transport(handler), tmp_path)
    outcome = await judge_mod.judge_window(
        gateway,
        session,
        ctx,
        translations,
        judge_prompt="PROMPT",
        confirm_prompt="CONFIRM",
        prompt_version="v1",
        judge_model="m/judge",
        passes=1,
        batch_size=2,
    )
    # Deux lots de deux segments ; un seul appel supplémentaire (le repli du lot
    # tronqué), aucune division en singletons.
    assert attempted_sizes == [2, 2, 2]
    assert len(outcome.passes) == 2
    assert [sid for p in outcome.passes for sid in p.segment_ids] == ctx.window.segment_ids


async def test_all_truncated_batches_retry_once_without_split(
    session: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    attempted_sizes: list[int] = []

    def handler(model: str, body: dict) -> str:
        size = _candidate_batch_size(body)
        attempted_sizes.append(size)
        if body.get("thinking") != {"type": "disabled"}:
            raise LlmTruncatedError("sortie tronquée")
        return json.dumps({"issues": [], "confidence": 0.9, "notes": None})

    ctx = _context(8)
    translations = {s.id: "trad" for s in ctx.window.segments}
    gateway = build_stub_gateway(session, make_transport(handler), tmp_path)
    complete_calls = 0
    original_complete = gateway.complete

    async def counted_complete(**kwargs):
        nonlocal complete_calls
        complete_calls += 1
        return await original_complete(**kwargs)

    monkeypatch.setattr(gateway, "complete", counted_complete)
    outcome = await judge_mod.judge_window(
        gateway,
        session,
        ctx,
        translations,
        judge_prompt="PROMPT",
        confirm_prompt="CONFIRM",
        prompt_version="v1",
        judge_model="m/judge",
        passes=1,
        batch_size=2,
    )
    # Quatre lots de deux : chacun reçoit exactement un repli, aucun singleton.
    assert attempted_sizes == [2] * 8
    assert complete_calls == 8
    assert len(outcome.passes) == 4
    assert [sid for p in outcome.passes for sid in p.segment_ids] == ctx.window.segment_ids


async def test_single_segment_truncation_marks_judge_unavailable(
    session: AsyncSession, tmp_path: Path
) -> None:
    """Un singleton tronqué n'est ni sauvé ni divisé : un repli borné, puis
    `JudgeUnavailableError` (le pipeline continue, avis consultatif)."""
    calls = 0

    def handler(model: str, body: dict) -> str:
        nonlocal calls
        calls += 1
        raise LlmTruncatedError("sortie tronquée")

    ctx = _context(1)
    translations = {ctx.window.segment_ids[0]: "trad"}
    gateway = build_stub_gateway(session, make_transport(handler), tmp_path)
    with pytest.raises(judge_mod.JudgeUnavailableError) as exc_info:
        await judge_mod.judge_window(
            gateway,
            session,
            ctx,
            translations,
            judge_prompt="PROMPT",
            confirm_prompt="CONFIRM",
            prompt_version="v1",
            judge_model="m/judge",
            passes=1,
            batch_size=1,
        )
    assert exc_info.value.reason == "truncated"
    assert calls == 2, "appel nominal + un seul repli borné"
    # Reprise : les deux échecs sont mémorisés (nominal + repli), aucun re-appel.
    with pytest.raises(judge_mod.JudgeUnavailableError):
        await judge_mod.judge_window(
            gateway,
            session,
            ctx,
            translations,
            judge_prompt="PROMPT",
            confirm_prompt="CONFIRM",
            prompt_version="v1",
            judge_model="m/judge",
            passes=1,
            batch_size=1,
        )
    assert calls == 2, "le repli mémorisé n'est pas refacturé"


async def test_dynamic_window_records_batching_provenance(session: AsyncSession, tmp_path: Path) -> None:
    def handler(model: str, body: dict) -> str:
        return json.dumps({"issues": [], "confidence": 0.9, "notes": None})

    ctx = _context(2)
    translations = {s.id: "trad" for s in ctx.window.segments}
    models = ModelsConfig(version=1, roles={"judge": RoleConfig(model="m/unknown")})
    gateway = build_stub_gateway(session, make_transport(handler), tmp_path, models=models)
    outcome = await judge_mod.judge_window(
        gateway,
        session,
        ctx,
        translations,
        judge_prompt="PROMPT",
        confirm_prompt="CONFIRM",
        prompt_version="v1",
        judge_model="m/unknown",
        passes=1,
    )
    pass_info = outcome.passes[0]
    assert pass_info.batching_version == judge_mod.JUDGE_WINDOWING_VERSION
    assert pass_info.batching_key
    serialized = pass_info.to_dict()
    assert serialized["batching_version"] == judge_mod.JUDGE_WINDOWING_VERSION
    assert serialized["batching_key"] == pass_info.batching_key
    assert serialized["segment_ids"] == list(ctx.window.segment_ids)


async def test_pass_provenance_records_issue_keys_per_pass(session: AsyncSession, tmp_path: Path) -> None:
    """V-8a : chaque passe persiste ses clés `(segment, catégorie, sévérité)`, sans description."""
    ctx = _context(2)
    first, second = ctx.window.segment_ids
    translations = {s.id: "trad" for s in ctx.window.segments}

    def issue(segment_id: str, category: str, severity: str) -> dict[str, object]:
        return {
            "segment_id": segment_id,
            "category": category,
            "severity": severity,
            "description": "DESCRIPTION-SECRETE",
            "quote": None,
        }

    def handler(model: str, body: dict) -> str:
        # La passe 0 est reconnue à son amorce ; la passe 1 ne signale rien.
        if judge_mod._JUDGE_SEEDS[0] in json.dumps(body, ensure_ascii=False):
            issues = [
                issue(second, "style", "minor"),
                issue(first, "accuracy", "critical"),
                issue(first, "accuracy", "critical"),  # doublon : une seule clé par passe
            ]
        else:
            issues = []
        return json.dumps({"issues": issues, "confidence": 0.9, "notes": None})

    models = ModelsConfig(version=1, roles={"judge": RoleConfig(model="m/unknown")})
    gateway = build_stub_gateway(session, make_transport(handler), tmp_path, models=models)
    outcome = await judge_mod.judge_window(
        gateway,
        session,
        ctx,
        translations,
        judge_prompt="PROMPT",
        confirm_prompt=None,
        prompt_version="v1",
        judge_model="m/unknown",
        passes=2,
    )
    by_index = {p.index: p for p in outcome.passes}
    assert by_index[0].issue_keys == (
        (first, "accuracy", "critical"),
        (second, "style", "minor"),
    )
    assert by_index[1].issue_keys == ()
    serialized = by_index[0].to_dict()
    assert serialized["issue_keys"] == [
        [first, "accuracy", "critical"],
        [second, "style", "minor"],
    ]
    # Aucune description dans la provenance (volume borné, invariant 9).
    assert "DESCRIPTION-SECRETE" not in json.dumps(serialized, ensure_ascii=False)
    assert by_index[1].to_dict()["issue_keys"] == []


def test_pass_without_issue_keys_stays_readable() -> None:
    """Régime `batching_version` : une ligne d'avant V-8a n'a pas la clé (inconnu ≠ aucun défaut)."""
    legacy = judge_mod.JudgePass(
        index=0, judge_model="m/judge", idempotency_key="k", confidence=0.9, issue_count=0
    )
    assert legacy.issue_keys is None
    assert "issue_keys" not in legacy.to_dict()
    assert judge_mod.pass_issue_keys([]) == ()


async def test_dynamic_repair_reuses_unchanged_trailing_batch(session: AsyncSession, tmp_path: Path) -> None:
    attempted: list[tuple[str, ...]] = []

    def handler(model: str, body: dict) -> str:
        attempted.append(_candidate_ids(body))
        return json.dumps({"issues": [], "confidence": 0.9, "notes": None})

    ctx = _context(12)
    translations = {s.id: "trad" for s in ctx.window.segments}
    role = RoleConfig(model="m/unknown", max_token=4096)
    models = ModelsConfig(
        version=1,
        roles={"judge": role},
        window_limits={"judge": ModelWindowLimits(context_window=65_536, max_output_tokens=16_384)},
    )
    gateway = build_stub_gateway(session, make_transport(handler), tmp_path, models=models)
    arguments = {
        "judge_prompt": "PROMPT",
        "confirm_prompt": "CONFIRM",
        "prompt_version": "v1",
        "judge_model": role.spec,
        "passes": 1,
    }
    first = await judge_mod.judge_window(gateway, session, ctx, translations, **arguments)
    assert len(first.passes) == 3
    first_call_count = len(attempted)

    repaired = dict(translations)
    repaired[ctx.window.segment_ids[0]] = "é" * 26_000
    second = await judge_mod.judge_window(gateway, session, ctx, repaired, **arguments)
    new_attempts = attempted[first_call_count:]
    trailing = tuple(ctx.window.segment_ids[-2:])
    assert len(second.passes) == 4, "la réparation allongée repartitionne le début"
    assert trailing not in new_attempts, "le lot final inchangé est lu dans le cache"
    assert len(new_attempts) == 3


async def test_truncated_structured_output_is_refused(session: AsyncSession, tmp_path: Path) -> None:
    """Une sortie structurée tronquée n'est pas « sauvée » : elle est refusée.

    Le salvagement (premier objet JSON équilibré) d'une sortie tronquée
    produirait un verdict faux — 0 issue, confiance 0.0 — silencieusement
    accepté par le pipeline.
    """
    from factory.llm.client import parse_completion

    data = {
        "choices": [
            {
                "finish_reason": "length",
                "message": {"role": "assistant", "content": '{"issues": [], "confidence": 0.0}'},
            }
        ],
        "usage": {"prompt_tokens": 10, "completion_tokens": 8192},
    }
    with pytest.raises(LlmError):
        parse_completion(data, structured=True, latency_ms=1, cost=0.0)


async def test_truncated_text_output_is_accepted(session: AsyncSession, tmp_path: Path) -> None:
    """En sortie texte, une troncature est légitime : le texte est rendu tel quel."""
    from factory.llm.client import parse_completion

    data = {
        "choices": [
            {"finish_reason": "length", "message": {"role": "assistant", "content": "début de phrase"}}
        ],
        "usage": {"prompt_tokens": 10, "completion_tokens": 8192},
    }
    content, usage, _latency, _cost = parse_completion(data, structured=False, latency_ms=1, cost=0.0)
    assert content == "début de phrase"
    assert usage.output_tokens == 8192


def test_dynamic_batches_reserve_uses_effective_reasoning_budget() -> None:
    """Le budget effectif du role est la reserve du juge, pas l'heuristique."""
    ctx = _context(40)
    translations = {s.id: "trad" for s in ctx.window.segments}
    limits = ModelWindowLimits(context_window=65_536, max_output_tokens=16_384)
    plan = _plan(
        ctx,
        translations,
        role=RoleConfig(model="m/judge", reasoning_budget=8192),
        limits=limits,
    )
    assert plan.reasoning_reserve == 8192

    heuristic = _plan(
        ctx,
        translations,
        role=RoleConfig(model="m/judge", thinking=True),
        limits=limits,
    )
    assert heuristic.reasoning_reserve == judge_mod.JUDGE_REASONING_RESERVE_MAX
    assert plan.key != heuristic.key, "la reserve entre dans la cle du plan"


def test_dynamic_batches_effort_profile_keeps_heuristic_reserve() -> None:
    """Profil `effort` sans budget de tokens : reserve heuristique bornee."""
    ctx = _context(40)
    translations = {s.id: "trad" for s in ctx.window.segments}
    limits = ModelWindowLimits(context_window=65_536, max_output_tokens=16_384)
    plan = _plan(
        ctx,
        translations,
        role=RoleConfig(model="m/judge", reasoning_effort="low"),
        limits=limits,
    )
    assert plan.reasoning_reserve == judge_mod.JUDGE_REASONING_RESERVE_MAX


def test_dynamic_batches_reserve_matches_resolved_effective_budget() -> None:
    """De bout en bout : le defaut resolu est exactement la reserve du juge."""
    ctx = _context(40)
    translations = {s.id: "trad" for s in ctx.window.segments}
    limits = ModelWindowLimits(context_window=65_536, max_output_tokens=16_384)
    resolved = resolve_effective_reasoning(
        RoleConfig(model="m/judge", max_token=16_384),
        limits,
        {"type": "budget_tokens", "min": 1024, "max": 16384},
    )
    assert resolved.reasoning_budget == 3_276
    plan = _plan(ctx, translations, role=resolved, limits=limits)
    assert plan.reasoning_reserve == resolved.reasoning_budget
