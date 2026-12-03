"""Boucle audit → invalidation ciblée → re-traduction → ré-audit (G-1).

Ferme l'écart de l'invariant 8 : l'audit de cohérence ne se contente plus de
rapporter. Les signalements `blocking` qui portent un `segment_id` (G-4)
rouvrent **ces segments** — invalidation ciblée, jamais le chapitre entier —
sont re-traduits par `retranslate_segments` (but `reformulate`, mêmes garde-fous
QA que la production), puis re-audités. Boucle bornée par
`Settings.audit_max_rounds` (2 par défaut, pré-enregistré §6.3), arrêtée dès que
le nombre d'écarts `blocking` ne baisse plus.

Chaque ronde est persistée dans `audit_findings` (`round`, `kind`,
`segment_id`, `status`) : `reported` (warning, jamais réécrit), `repaired`
(absent de la ronde suivante), `remaining` (toujours présent à la fin de la
boucle). Append-only, invariant 9.

Aucune décision de bible n'est prise ici : une entité sans décision reste un
`warning` (`new_entity`), un `tu_vous` agrégé sans segment reste rapporté —
G-3 fournira la cible par segment.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from factory.audit.arc_audit import audit_work, load_final_translation_rows
from factory.audit.findings import WARNING, AuditFinding
from factory.audit.style import (
    audit_style_llm,
    load_style_audit_prompt,
    sample_style_boundaries,
)
from factory.config import Settings
from factory.context.alias_index import AliasIndex
from factory.db import persist
from factory.db.orm import AuditFindingRow
from factory.llm.client import LlmGateway
from factory.models.ir import Work
from factory.orchestration.progress import counter, progress_event
from factory.translation.pipeline import retranslate_segments

ProgressFn = Callable[[dict[str, Any]], Awaitable[None]]
Checkpoint = Callable[[], Awaitable[None]]
GatewayFactory = Callable[[], Awaitable[LlmGateway]]

#: Statuts persistés d'un signalement (`audit_findings.status`).
STATUS_OPEN = "open"
STATUS_REPORTED = "reported"
STATUS_REPAIRED = "repaired"
STATUS_REMAINING = "remaining"


@dataclass
class AuditLoopResult:
    """Bilan d'une exécution de la boucle fermée."""

    work_id: str
    rounds: int = 0
    segments_checked: int = 0
    initial_findings: int = 0
    final_findings: int = 0
    initial_blocking: int = 0
    final_blocking: int = 0
    retranslated_segments: int = 0
    repaired_segments: list[str] = field(default_factory=list)
    #: Segments encore visés par un écart `blocking` en fin de boucle.
    unresolved: list[str] = field(default_factory=list)
    #: Tous les écarts `blocking` restants (y compris non localisés, G-3).
    unresolved_findings: int = 0
    #: `clean` | `reported` (blocking non localisé) | `max_rounds` |
    #: `no_progress` | `disabled`
    stop_reason: str = "clean"
    findings: list[AuditFinding] = field(default_factory=list)
    persisted: int = 0


def _finding_key(
    kind: str, entity_id: str | None, segment_id: str | None, details: str = ""
) -> tuple[str, str, str]:
    """Clé stable de rapprochement entre deux rondes (jamais du texte de traduction).

    `details` est un libellé humain qui peut changer d'une ronde à l'autre
    (ex. forme parasite citée) : il est persisté mais **exclu** de la clé —
    le locus `(type, entité, segment)` décide si l'écart est le même.
    """
    del details
    return (kind, entity_id or "", segment_id or "")


def _keys(findings: list[AuditFinding]) -> set[tuple[str, str, str]]:
    return {_finding_key(f.kind, f.entity_id, f.segment_id) for f in findings}


async def _persist_round(
    session: AsyncSession, work_id: str, round_no: int, findings: list[AuditFinding]
) -> int:
    """Écrit une ronde de signalements (append-only)."""
    rows = [
        AuditFindingRow(
            work_id=work_id,
            round=round_no,
            kind=finding.kind,
            severity=finding.severity,
            entity_id=finding.entity_id,
            segment_id=finding.segment_id,
            details=finding.details,
            status=STATUS_REPORTED if finding.severity == WARNING else STATUS_OPEN,
        )
        for finding in findings
    ]
    session.add_all(rows)
    await session.flush()
    return len(rows)


async def _resolve_round(
    session: AsyncSession, work_id: str, round_no: int, findings: list[AuditFinding]
) -> None:
    """Solde la ronde précédente : `repaired` si l'écart a disparu, sinon `remaining`.

    Résolution **en masse** : deux `UPDATE` par ronde, jamais une requête par
    signalement (le nombre de lignes d'une ronde est borné par la taille du
    corpus).
    """
    current = _keys(findings)
    rows = (
        await session.execute(
            select(
                AuditFindingRow.id,
                AuditFindingRow.kind,
                AuditFindingRow.entity_id,
                AuditFindingRow.segment_id,
            ).where(
                AuditFindingRow.work_id == work_id,
                AuditFindingRow.round == round_no,
                AuditFindingRow.status == STATUS_OPEN,
            )
        )
    ).all()
    resolved = {
        STATUS_REPAIRED: [
            row.id
            for row in rows
            if _finding_key(row.kind, row.entity_id, row.segment_id) not in current
        ],
        STATUS_REMAINING: [
            row.id
            for row in rows
            if _finding_key(row.kind, row.entity_id, row.segment_id) in current
        ],
    }
    for status, ids in resolved.items():
        if ids:
            await session.execute(
                update(AuditFindingRow)
                .where(AuditFindingRow.id.in_(ids))
                .values(status=status)
            )
    await session.flush()


async def _close_open(session: AsyncSession, work_id: str) -> None:
    """Tout `open` restant devient `remaining` (boucle bornée terminée)."""
    await session.execute(
        update(AuditFindingRow)
        .where(
            AuditFindingRow.work_id == work_id,
            AuditFindingRow.status == STATUS_OPEN,
        )
        .values(status=STATUS_REMAINING)
    )
    await session.flush()


async def run_audit_correction(
    session: AsyncSession,
    session_factory: async_sessionmaker[AsyncSession],
    work_id: str,
    settings: Settings,
    gateway_factory: GatewayFactory,
    *,
    max_rounds: int | None = None,
    checkpoint: Checkpoint | None = None,
    progress: ProgressFn | None = None,
    job_id: int | None = None,
) -> AuditLoopResult:
    """Audite, rouvre les segments `blocking`, re-traduit et re-audite (G-1).

    Depuis G-2, l'audit inclut un étage LLM échantillonné (rôle `analyst`) aux
    frontières d'arcs ; `settings.style_audit_enabled=False` le désactive
    complètement (aucun modèle requis). L'IR de l'œuvre n'est chargée que si
    l'audit stylistique LLM est actif ou si une correction est réellement
    lancée. `max_rounds` défaut : `settings.audit_max_rounds` (2, pré-enregistré
    §6.3) ; `0` rend la correction seule lecture seule (l'audit stylistique
    reste actif).
    """
    bible = await persist.load_bible(session, work_id)
    if bible is None:
        raise ValueError(f"bible introuvable pour l'œuvre {work_id} (pré-passe requis)")
    alias_index = AliasIndex([(alias.alias_form, alias.entity_id) for alias in bible.aliases])
    limit = settings.audit_max_rounds if max_rounds is None else max_rounds
    limit = max(0, int(limit))

    gateway: LlmGateway | None = None

    async def _gateway() -> LlmGateway:
        nonlocal gateway
        if gateway is None:
            gateway = await gateway_factory()
        return gateway

    work: Work | None = None
    deterministic = await audit_work(
        session,
        work_id,
        bible,
        alias_index,
        progress=progress,
        style_z=settings.style_drift_z,
        style_min_arcs=settings.style_drift_min_arcs,
    )
    style_findings: list[AuditFinding] = []
    if settings.style_audit_enabled and settings.style_audit_max_pairs > 0:
        work = await persist.load_work(session, work_id)
        if work is None:
            raise ValueError(f"œuvre introuvable : {work_id}")
        segment_ids = [
            segment.id for chapter in work.chapters for segment in chapter.segments
        ]
        finals = await load_final_translation_rows(session, segment_ids)
        # Aucun extrait jugeable (œuvre mono-arc, traductions trop courtes) :
        # aucun appel LLM, aucun modèle requis.
        samples = sample_style_boundaries(
            work,
            finals,
            segments=settings.style_audit_segments,
            min_chars=settings.style_audit_min_chars,
            max_pairs=settings.style_audit_max_pairs,
        )
        if samples:
            style_findings = await audit_style_llm(
                session,
                work,
                bible,
                settings,
                await _gateway(),
                finals,
                prompt=load_style_audit_prompt(
                    settings.prompts_dir, settings.prompts_version
                ),
                progress=progress,
            )
        await session.commit()

    round0 = deterministic.findings + style_findings
    result = deterministic
    loop = AuditLoopResult(
        work_id=work_id,
        segments_checked=result.segments_checked,
        initial_findings=len(round0),
        final_findings=len(round0),
        initial_blocking=len(result.blocking_findings()),
        final_blocking=len(result.blocking_findings()),
        findings=round0,
        persisted=await _persist_round(session, work_id, 0, round0),
    )
    await session.commit()
    while True:
        targets = result.blocking_targets()
        loop.findings = result.findings
        loop.final_findings = len(result.findings)
        loop.final_blocking = len(result.blocking_findings())
        loop.segments_checked = result.segments_checked
        if not targets:
            # Des écarts non localisés (tu/vous agrégé, G-3) ne peuvent pas
            # être rouverts : ils sont rapportés, la boucle n'est pas « propre ».
            loop.stop_reason = "clean" if not result.blocking_findings() else "reported"
            break
        if limit == 0:
            loop.stop_reason = "disabled"
            break
        if loop.rounds >= limit:
            loop.stop_reason = "max_rounds"
            break
        if checkpoint is not None:
            await checkpoint()
        loop.rounds += 1
        if progress is not None:
            await progress(
                progress_event(
                    "audit · correction",
                    loop.rounds,
                    limit,
                    f"ronde {loop.rounds} · {len(targets)} segment(s)",
                    overall=counter(
                        loop.segments_checked,
                        loop.segments_checked,
                        "segments",
                        "audit",
                    ),
                    task=counter(loop.rounds, max(1, limit), "rounds", "audit_correction"),
                )
            )
        if work is None:
            # IR chargée seulement quand une correction est réellement lancée.
            work = await persist.load_work(session, work_id)
            if work is None:
                raise ValueError(f"œuvre introuvable : {work_id}")
        gateway = await _gateway()
        summary = await retranslate_segments(
            session,
            session_factory,
            work,
            gateway,
            settings,
            gateway.models,
            targets,
            checkpoint=checkpoint,
            progress=progress,
            invalidate=True,
            job_id=job_id,
        )
        loop.retranslated_segments += int(summary.get("segments", 0))

        # Les sessions de re-traduction ont commité : la nôtre termine sa
        # transaction avant de rejouer l'audit (aucun instantané périmé).
        await session.commit()
        current = await audit_work(
            session,
            work_id,
            bible,
            alias_index,
            progress=progress,
            style_z=settings.style_drift_z,
            style_min_arcs=settings.style_drift_min_arcs,
        )
        # Un segment n'est « réparé » que si aucun écart `blocking` ne le vise
        # plus : une re-traduction qui n'a pas corrigé l'écart reste comptée
        # comme non résolue (le statut persisté le dit aussi).
        after = set(current.blocking_targets())
        loop.repaired_segments = sorted(set(loop.repaired_segments) | (set(targets) - after))
        await _resolve_round(session, work_id, loop.rounds - 1, current.findings)
        loop.persisted += await _persist_round(session, work_id, loop.rounds, current.findings)
        await session.commit()

        previous_blocking = loop.final_blocking
        result = current
        if len(result.blocking_findings()) >= previous_blocking:
            loop.stop_reason = "no_progress"
            break

    await _close_open(session, work_id)
    await session.commit()
    loop.findings = result.findings + style_findings
    loop.final_findings = len(loop.findings)
    loop.final_blocking = len(result.blocking_findings())
    loop.segments_checked = result.segments_checked
    loop.unresolved = result.blocking_targets()
    loop.unresolved_findings = len(result.blocking_findings())
    return loop
