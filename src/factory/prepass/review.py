"""Pré-passe, revue croisée (2e famille) + conseil.

Le rôle `judge` (famille ≠ traducteur, invariant 5) relit les décisions les plus
fréquentes + les collisions ; les désaccords sont tranchés par le rôle `council`.
Les corrections sont persistées en nouvelles versions (append-only). Critère M1 :
collisions résolues, décisions justifiées.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from factory.db.orm import TermDecision
from factory.llm.gateway import LlmGateway, idempotency_key
from factory.models.ir import Work
from factory.models.prepass import CouncilDecision, ReviewResult, ReviewVerdict
from factory.prepass.nomenclature import NomenclatureDecision
from factory.prepass.reduce import entity_id

TOP_N = 200

JUDGE_SYSTEM_PROMPT = (
    "Tu es un relecteur indépendant (famille de modèles différente du traducteur) d'une "
    "bible de terminologie pour un web-novel chinois traduit en français. Pour chaque "
    "décision, indique si tu es d'accord ; sinon propose une traduction française meilleure "
    "et justifie. Signale aussi les collisions (plusieurs entités avec la même traduction). "
    "Réponds UNIQUEMENT en JSON conforme au schéma."
)

COUNCIL_SYSTEM_PROMPT = (
    "Tu es un conseil de traduction. Un désaccord oppose la nomenclature et le relecteur sur "
    "une traduction de terme. Tranche de manière définitive et justifie. Réponds UNIQUEMENT "
    "en JSON conforme au schéma."
)


@dataclass(frozen=True)
class Collision:
    traduction_fr: str
    entity_ids: list[str]


@dataclass(frozen=True)
class Correction:
    entity_id: str
    traduction_fr: str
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
        eid = entity_id(work_id, d.entity.canonical_zh)
        by_fr.setdefault(d.traduction_fr, []).append(eid)
    return [
        Collision(traduction_fr=fr, entity_ids=sorted(eids))
        for fr, eids in sorted(by_fr.items())
        if len(eids) > 1
    ]


def _decisions_payload(work_id: str, decisions: list[NomenclatureDecision]) -> list[dict[str, str]]:
    return [
        {
            "entity_id": entity_id(work_id, d.entity.canonical_zh),
            "canonical_zh": d.entity.canonical_zh,
            "type": d.entity.type.value,
            "traduction_fr": d.traduction_fr,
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
    judge_model: str,
    council_model: str,
) -> ReviewOutcome:
    top = decisions[:TOP_N]
    collisions = detect_collisions(work.id, top)

    result = await _judge(gateway, session, work, top, collisions, prompt_version, judge_model)

    corrections: list[Correction] = []
    for verdict in result.verdicts:
        if verdict.agree or not verdict.proposed_traduction_fr:
            continue
        final = await _council(gateway, session, work, verdict, prompt_version, council_model)
        corrections.append(
            Correction(
                entity_id=verdict.entity_id,
                traduction_fr=final.traduction_fr,
                justification=final.justification or verdict.reason or "tranché par le conseil",
                auteur="council",
            )
        )

    await persist_corrections(session, work, corrections)

    # Collisions résiduelles après corrections (les entités corrigées changent de traduction).
    corrected = {c.entity_id: c.traduction_fr for c in corrections}
    effective = [
        NomenclatureDecision(
            entity=d.entity,
            traduction_fr=corrected.get(entity_id(work.id, d.entity.canonical_zh), d.traduction_fr),
            strategie=d.strategie,
            justification=d.justification,
        )
        for d in top
    ]
    remaining = detect_collisions(work.id, effective)
    return ReviewOutcome(
        verdicts=result.verdicts, corrections=corrections, remaining_collisions=remaining
    )


async def _judge(
    gateway: LlmGateway,
    session: AsyncSession,
    work: Work,
    decisions: list[NomenclatureDecision],
    collisions: list[Collision],
    prompt_version: str,
    model: str,
) -> ReviewResult:
    payload = _decisions_payload(work.id, decisions)
    user = (
        f"Collisions détectées : {json.dumps([c.traduction_fr for c in collisions], ensure_ascii=False)}\n"
        f"Décisions à relire :\n{json.dumps(payload, ensure_ascii=False)}\n\n"
        f"Schéma JSON attendu :\n{json.dumps(ReviewResult.model_json_schema(), ensure_ascii=False)}"
    )
    key = idempotency_key(
        "review-judge", work.id, _decisions_digest(work.id, decisions), prompt_version, model
    )
    result, _call = await gateway.complete(
        session=session,
        role="judge",
        messages=[
            {"role": "system", "content": JUDGE_SYSTEM_PROMPT},
            {"role": "user", "content": user},
        ],
        schema=ReviewResult,
        idempotency_key=key,
        prompt_version=prompt_version,
        temperature=0.0,
    )
    return result


async def _council(
    gateway: LlmGateway,
    session: AsyncSession,
    work: Work,
    verdict: ReviewVerdict,
    prompt_version: str,
    model: str,
) -> CouncilDecision:
    user = (
        f"Entité : {verdict.entity_id}\n"
        f"Proposition du relecteur : {verdict.proposed_traduction_fr}\n"
        f"Motif : {verdict.reason}\n\n"
        f"Schéma JSON attendu :\n{json.dumps(CouncilDecision.model_json_schema(), ensure_ascii=False)}"
    )
    key = idempotency_key("review-council", work.id, verdict.entity_id, prompt_version, model)
    decision, _call = await gateway.complete(
        session=session,
        role="council",
        messages=[
            {"role": "system", "content": COUNCIL_SYSTEM_PROMPT},
            {"role": "user", "content": user},
        ],
        schema=CouncilDecision,
        idempotency_key=key,
        prompt_version=prompt_version,
        temperature=0.0,
    )
    return decision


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
                        TermDecision.traduction_fr == c.traduction_fr,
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
                traduction_fr=c.traduction_fr,
                justification=c.justification,
                version=(max_version or 0) + 1,
                auteur=c.auteur,
            )
        )
    await session.flush()
