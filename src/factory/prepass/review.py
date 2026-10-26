"""Pré-passe, revue croisée (2e famille) + conseil.

Le rôle `reviewer` relit les décisions les plus fréquentes + les collisions ; les
désaccords sont tranchés par le rôle `council`. La relecture est portée par un
rôle **distinct du `judge`** : le juge est un petit modèle dédié à la
traduction (volume élevé, QA des fenêtres), tandis que la relecture de la bible
porte sur des décisions de *terminologie* et mérite le modèle le plus capable
(AGENTS.md : « la pré-passe mérite le plus gros investissement de QA »). Les
corrections sont persistées en nouvelles versions (append-only). Critère M1 :
collisions résolues, décisions justifiées.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from factory.db.orm import TermDecision
from factory.languages import get_profile
from factory.llm.client import LlmGateway, idempotency_key
from factory.llm.parallel import DEFAULT_PHASE_CONCURRENCY, fan_out, unit_limit, unit_session
from factory.models.ir import Work
from factory.models.prepass import CouncilBatchDecision, CouncilVerdict, ReviewResult, ReviewVerdict
from factory.prepass.nomenclature import NomenclatureDecision
from factory.prepass.reduce import entity_id

TOP_N = 200
# Taille d'un lot de relecture : borne la sortie du juge (verdicts + raisonnement)
# pour rester sous le timeout de la passerelle — au-delà d'un seul lot de 200
# décisions, la génération dépassait les 20 min et l'appel tombait en timeout.
JUDGE_CHUNK = 40
# Taille d'un lot d'arbitrage du conseil : un appel par désaccord représentait
# 84 % des tokens de sortie du projet (225 appels, ~1 900 tokens de sortie pour
# ~540 d'entrée) ; par lot, le même travail coûte ~1/15 des appels.
COUNCIL_CHUNK = 15

# Palier de progression de la revue : événement `{phase, current, total, message}`.
ReviewProgressFn = Callable[[dict[str, Any]], Awaitable[None]]


async def _review_report(
    progress: ReviewProgressFn | None, current: int, total: int, message: str
) -> None:
    """Segment de progression de la revue : repart à zéro par type de requête."""
    if progress is not None:
        await progress(
            {"phase": "revue", "current": current, "total": total, "message": message}
        )


def _judge_system_prompt(source_language: str = "zh-s", target_language: str = "fr") -> str:
    profile = get_profile(source_language)
    src = profile.name
    tgt = get_profile(target_language).name
    hepburn_note = ""
    if profile.nomenclature == "hepburn":
        hepburn_note = (
            " Les formes cibles sont des romanisations Hepburn automatiques : vérifie en "
            "particulier la lecture des noms propres (lectures arbitraires fréquentes en "
            "japonais) et corrige celles qui sont manifestement erronées."
        )
    return (
        f"Tu es un relecteur indépendant (famille de modèles différente du traducteur) d'une "
        f"bible de terminologie pour une œuvre en {src} traduite en {tgt}. Pour chaque "
        f"décision, indique si tu es d'accord ; sinon propose une forme cible meilleure et "
        "justifie. Signale aussi les collisions (plusieurs entités avec la même forme cible). "
        f"Langue de sortie : les justifications et raisons sont rédigées en {tgt}."
        f"{hepburn_note} Réponds UNIQUEMENT en JSON conforme au schéma."
    )


def _council_system_prompt(source_language: str = "zh-s", target_language: str = "fr") -> str:
    src = get_profile(source_language).name
    tgt = get_profile(target_language).name
    return (
        f"Tu es un conseil de traduction. Un désaccord oppose la nomenclature et le relecteur "
        f"sur la forme cible d'un terme (œuvre en {src}, cible {tgt}). Tranche de manière "
        f"définitive et justifie. Langue de sortie : la justification est rédigée en {tgt}. "
        "Réponds UNIQUEMENT en JSON conforme au schéma."
    )


def _council_batch_system_prompt(source_language: str = "zh-s", target_language: str = "fr") -> str:
    """Prompt système du conseil pour un **lot** de désaccords."""
    src = get_profile(source_language).name
    tgt = get_profile(target_language).name
    return (
        f"Tu es un conseil de traduction. Plusieurs désaccords opposent la nomenclature et le "
        f"relecteur sur la forme cible d'un terme (œuvre en {src}, cible {tgt}). Tranche "
        "**chaque** désaccord de manière définitive et justifie. Langue de sortie : les "
        f"justifications sont rédigées en {tgt}. Réponds UNIQUEMENT en JSON conforme au "
        "schéma : une décision par désaccord, avec le même `entity_id` que celui du désaccord."
    )


@dataclass(frozen=True)
class Collision:
    target_form: str
    entity_ids: list[str]


@dataclass(frozen=True)
class Correction:
    entity_id: str
    target_form: str
    justification: str
    auteur: str


@dataclass
class ReviewOutcome:
    verdicts: list[ReviewVerdict] = field(default_factory=list)
    corrections: list[Correction] = field(default_factory=list)
    remaining_collisions: list[Collision] = field(default_factory=list)


def detect_collisions(work_id: str, decisions: list[NomenclatureDecision]) -> list[Collision]:
    by_fr: dict[str, list[str]] = {}
    for d in decisions:
        eid = entity_id(work_id, d.entity.canonical_form)
        by_fr.setdefault(d.target_form, []).append(eid)
    return [
        Collision(target_form=fr, entity_ids=sorted(eids))
        for fr, eids in sorted(by_fr.items())
        if len(eids) > 1
    ]


def _decisions_payload(work_id: str, decisions: list[NomenclatureDecision]) -> list[dict[str, str]]:
    return [
        {
            "entity_id": entity_id(work_id, d.entity.canonical_form),
            "canonical_form": d.entity.canonical_form,
            "type": d.entity.type.value,
            "target_form": d.target_form,
            "justification": d.justification,
        }
        for d in decisions
    ]


def _decisions_digest(work_id: str, decisions: list[NomenclatureDecision]) -> str:
    payload = json.dumps(_decisions_payload(work_id, decisions), ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


async def review_decisions(
    gateway: LlmGateway,
    session: AsyncSession,
    work: Work,
    decisions: list[NomenclatureDecision],
    *,
    prompt_version: str,
    reviewer_model: str,
    council_model: str,
    reviewer_role: str = "judge",
    progress: ReviewProgressFn | None = None,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
    concurrency: int = DEFAULT_PHASE_CONCURRENCY,
) -> ReviewOutcome:
    """Relecture croisée des décisions de nomenclature + arbitrage des désaccords.

    `reviewer_role` : rôle de la passerelle pour la relecture — `reviewer` dans
    la configuration cible (le modèle le plus capable, hors du petit `judge`
    dédié à la traduction) ; repli `judge` pour les configurations qui ne
    définissent pas ce rôle. `reviewer_model` : le spec effectif du rôle, qui
    entre dans la clé d'idempotence (invariant 6) — un changement de modèle
    re-joue la relecture.
    """
    top = decisions[:TOP_N]
    collisions = detect_collisions(work.id, top)

    result = await _review(
        gateway, session, work, top, collisions, prompt_version, reviewer_model,
        role=reviewer_role,
        progress=progress, session_factory=session_factory, concurrency=concurrency,
    )

    disagreements = [v for v in result.verdicts if not v.agree and v.proposed_target_form]
    await _review_report(progress, 0, len(disagreements), "arbitrage des désaccords")
    done = 0

    # Contexte des entités en désaccord (forme canonique, type, forme de la
    # nomenclature) : le conseil tranche une forme cible, il ne peut pas le faire
    # sur un identifiant haché.
    context_by_entity = {
        entity_id(work.id, d.entity.canonical_form): {
            "canonical_form": d.entity.canonical_form,
            "type": d.entity.type.value,
            "target_form": d.target_form,
        }
        for d in top
    }

    # Arbitrage par lots : un appel par désaccord coûtait 84 % des tokens de
    # sortie du projet (225 appels mesurés, ~1 900 tokens de sortie pour ~540
    # d'entrée). Le conseil tranche désormais COUNCIL_CHUNK désaccords par appel ;
    # la décision est rattachée à son désaccord par `entity_id`, jamais par
    # l'ordre d'apparition.
    async def _one(indexed: tuple[int, list[ReviewVerdict]]) -> list[Correction]:
        nonlocal done
        lot, chunk = indexed
        async with unit_session(session_factory, session) as s:
            decisions = await _council_batch(
                gateway, s, work, chunk, prompt_version, council_model, context_by_entity
            )
            await s.commit()
        done += 1
        await _review_report(
            progress, done, len(disagreements), f"lot {lot + 1}/{len(chunks)} — {len(chunk)} désaccord(s)"
        )
        return [
            Correction(
                entity_id=verdict.entity_id,
                target_form=(
                    decisions[verdict.entity_id].target_form
                    if verdict.entity_id in decisions
                    else (verdict.proposed_target_form or "")
                ),
                justification=(
                    (decisions[verdict.entity_id].justification or verdict.reason)
                    if verdict.entity_id in decisions
                    else verdict.reason
                )
                or "tranché par le conseil",
                auteur="council",
            )
            for verdict in chunk
        ]

    chunks = [
        disagreements[i : i + COUNCIL_CHUNK] for i in range(0, len(disagreements), COUNCIL_CHUNK)
    ]
    # Désaccords indépendants : arbitrage en parallèle, corrections rendues
    # dans l'ordre des verdicts (jamais à l'arrivée).
    grouped = await fan_out(
        list(enumerate(chunks)), _one, limit=unit_limit(session_factory, concurrency)
    )
    corrections: list[Correction] = []
    for chunk_corrections in grouped:
        corrections.extend(chunk_corrections)

    await _review_report(progress, 0, 1, "persistance des corrections")
    await persist_corrections(session, work, corrections)
    await _review_report(progress, 1, 1, "persistance des corrections")
    await session.commit()

    # Collisions résiduelles après corrections (les entités corrigées changent de traduction).
    corrected = {c.entity_id: c.target_form for c in corrections}
    effective = [
        NomenclatureDecision(
            entity=d.entity,
            target_form=corrected.get(entity_id(work.id, d.entity.canonical_form), d.target_form),
            strategie=d.strategie,
            justification=d.justification,
        )
        for d in top
    ]
    remaining = detect_collisions(work.id, effective)
    return ReviewOutcome(
        verdicts=result.verdicts, corrections=corrections, remaining_collisions=remaining
    )


async def _review(
    gateway: LlmGateway,
    session: AsyncSession,
    work: Work,
    decisions: list[NomenclatureDecision],
    collisions: list[Collision],
    prompt_version: str,
    model: str,
    *,
    role: str = "judge",
    progress: ReviewProgressFn | None = None,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
    concurrency: int = DEFAULT_PHASE_CONCURRENCY,
) -> ReviewResult:
    """Relecture par lots de `JUDGE_CHUNK` décisions (sortie bornée).

    Un seul lot de `TOP_N` décisions dépassait le timeout de la passerelle : la
    sortie du relecteur (verdicts + raisonnement) se comptait en dizaines de
    milliers de tokens et les deux tentatives tombaient en timeout. Chaque lot
    porte sa clé d'idempotence : la reprise ne re-joue que les lots non aboutis
    (invariant 6). Les lots sont indépendants : ils tournent en parallèle, les
    verdicts sont agrégés dans l'ordre des lots (jamais à l'arrivée).
    """
    chunks = [decisions[i : i + JUDGE_CHUNK] for i in range(0, len(decisions), JUDGE_CHUNK)]
    await _review_report(progress, 0, len(chunks), "relecture des décisions")
    done = 0

    async def _one(indexed: tuple[int, list[NomenclatureDecision]]) -> list[ReviewVerdict]:
        nonlocal done
        lot, chunk = indexed
        payload = _decisions_payload(work.id, chunk)
        user = (
            f"Collisions détectées : {json.dumps([c.target_form for c in collisions], ensure_ascii=False)}\n"
            f"Décisions à relire :\n{json.dumps(payload, ensure_ascii=False)}"
        )
        key = idempotency_key(
            "review-judge",
            work.id,
            f"b{lot}.{_decisions_digest(work.id, chunk)}",
            prompt_version,
            model,
        )
        async with unit_session(session_factory, session) as s:
            result, _call = await gateway.complete(
                session=s,
                role=role,
                messages=[
                    {
                        "role": "system",
                        "content": _judge_system_prompt(work.source_language, work.target_language),
                    },
                    {"role": "user", "content": user},
                ],
                schema=ReviewResult,
                idempotency_key=key,
                prompt_version=prompt_version,
                temperature=0.0,
            )
            await s.commit()
        done += 1
        await _review_report(
            progress, done, len(chunks), f"lot {lot + 1}/{len(chunks)} — {len(chunk)} décision(s)"
        )
        return result.verdicts

    grouped = await fan_out(
        list(enumerate(chunks)), _one, limit=unit_limit(session_factory, concurrency)
    )
    verdicts: list[ReviewVerdict] = []
    for chunk_verdicts in grouped:
        verdicts.extend(chunk_verdicts)
    return ReviewResult(verdicts=verdicts)


async def _council_batch(
    gateway: LlmGateway,
    session: AsyncSession,
    work: Work,
    verdicts: list[ReviewVerdict],
    prompt_version: str,
    model: str,
    context_by_entity: dict[str, dict[str, str]] | None = None,
) -> dict[str, CouncilVerdict]:
    """Arbitre un lot de désaccords en un appel ; renvoie les décisions par `entity_id`.

    Chaque désaccord est décrit par sa forme **canonique** (source), son type et
    la forme cible de la nomenclature, pas seulement par un identifiant haché :
    le conseil ne peut pas trancher « quelle forme cible choisir » sans savoir
    de quelle forme il s'agit. Un désaccord sans décision dans la réponse n'en
    reçoit pas : la proposition du relecteur fait alors foi (dégradation sûre,
    jamais d'entité perdue).
    """
    context_by_entity = context_by_entity or {}
    payload = []
    for v in verdicts:
        context = context_by_entity.get(v.entity_id, {})
        payload.append(
            {
                "entity_id": v.entity_id,
                "canonical_form": context.get("canonical_form", ""),
                "type": context.get("type", ""),
                "nomenclature_target_form": context.get("target_form", ""),
                "proposed_target_form": v.proposed_target_form,
                "reason": v.reason,
            }
        )
    user = f"Désaccords à trancher :\n{json.dumps(payload, ensure_ascii=False)}"
    digest = hashlib.sha256(
        json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
    ).hexdigest()
    key = idempotency_key("review-council", work.id, digest, prompt_version, model)
    decision, _call = await gateway.complete(
        session=session,
        role="council",
        messages=[
            {
                "role": "system",
                "content": _council_batch_system_prompt(work.source_language, work.target_language),
            },
            {"role": "user", "content": user},
        ],
        schema=CouncilBatchDecision,
        idempotency_key=key,
        prompt_version=prompt_version,
        temperature=0.0,
    )
    return {d.entity_id: d for d in decision.decisions}


async def persist_corrections(
    session: AsyncSession, work: Work, corrections: list[Correction]
) -> None:
    """Persiste les corrections en nouvelles versions (append-only, idempotent)."""
    for c in corrections:
        existing = (
            (
                await session.execute(
                    select(TermDecision).where(
                        TermDecision.entity_id == c.entity_id,
                        TermDecision.auteur == c.auteur,
                        TermDecision.target_form == c.target_form,
                    )
                )
            )
            .scalars()
            .all()
        )
        if existing:
            continue
        max_version = (
            await session.execute(
                select(func.max(TermDecision.version)).where(TermDecision.entity_id == c.entity_id)
            )
        ).scalar_one()
        session.add(
            TermDecision(
                entity_id=c.entity_id,
                target_form=c.target_form,
                justification=c.justification,
                version=(max_version or 0) + 1,
                auteur=c.auteur,
            )
        )
    await session.flush()
