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
boucle). Append-only, invariant 9. **Une finding n'est écrite qu'une fois** :
la clé stable `(kind, entity_id, segment_id)` déduplique les rondes successives
— `round` garde la première détection, `status` porte le devenir final. Sans
cette déduplication, une même finding présente en ronde 0 et 1 était comptée
deux fois (constat w002 : 428 lignes pour 214 findings).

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
from factory.models.bible import Bible
from factory.models.ir import Work
from factory.models.qa import QaCategory, QaIssue, QaSeverity
from factory.orchestration.progress import counter, progress_event
from factory.qa import term_check
from factory.translation.pipeline import retranslate_segments
from factory.translation.repair import TermConstraint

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
    #: Segments **re-traduits** par la boucle (tentatives effectives, pas
    #: seulement les écarts effectivement fermés — voir `unresolved`).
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
) -> tuple[str, str, str, str]:
    """Clé stable de rapprochement entre deux rondes (jamais du texte de traduction).

    `details` fait partie de la clé : deux défauts **distincts** de même locus
    (deux règles tu/vous sur un segment, deux dérives d'arcs différents, deux
    formes parasites) ne doivent jamais fusionner. Une finding qui se répète à
    l'identique d'une ronde à l'autre porte les mêmes `details` et n'est donc
    persistée qu'une fois ; une finding qui change de nature est un nouveau
    défaut, tracé séparément (append-only). Le texte de traduction lui-même
    n'entre jamais dans la clé (invariant 1).
    """
    return (kind, entity_id or "", segment_id or "", details)


def _unique_findings(findings: list[AuditFinding]) -> list[AuditFinding]:
    """Une seule entrée par locus et par défaut (`kind, locus, details`).

    Les contrôles peuvent produire plusieurs fois la même finding (plusieurs
    alias d'une entité sur un segment, même écart relu après une ronde) : les
    compteurs et la persistance ne doivent jamais la compter deux fois. Les
    défauts distincts de même locus restent séparés par leur `details`.
    """
    seen: set[tuple[str, str, str, str]] = set()
    unique: list[AuditFinding] = []
    for finding in findings:
        key = _finding_key(
            finding.kind, finding.entity_id, finding.segment_id, finding.details
        )
        if key in seen:
            continue
        seen.add(key)
        unique.append(finding)
    return unique


def _defect_instructions(
    findings: list[AuditFinding],
) -> dict[str, list[QaIssue]]:
    """Défauts d'audit transmis à la réparation ciblée, par segment.

    Une re-traduction d'audit n'est pas une reformulation aveugle : le modèle
    doit connaître **le défaut déterministe** (terme absent/variante, règle
    tu/vous, nombre absent) pour le corriger. Ces issues alimentent
    `retranslate_segments` avec le but `repair` (et non `reformulate`).
    Pour un `term_variant`, la description porte la décision exacte
    `source -> cible` : le modèle ne doit pas inventer une variante.
    """
    by_segment: dict[str, list[QaIssue]] = {}
    for finding in _unique_findings(findings):
        if not finding.blocking or not finding.segment_id:
            continue
        category = (
            QaCategory.TERMINOLOGY
            if finding.kind == "term_variant"
            else (
                QaCategory.ACCURACY
                if finding.kind == "numbers"
                else QaCategory.STYLE
            )
        )
        description = finding.details or finding.kind
        if finding.kind == "term_variant" and finding.target_form:
            source = finding.source_form or finding.entity_id or "?"
            description = (
                f"terme imposé « {source} » → « {finding.target_form} » "
                f"(forme cible exacte obligatoire ; {description})"
            )
        by_segment.setdefault(finding.segment_id, []).append(
            QaIssue(
                segment_id=finding.segment_id,
                category=category,
                severity=QaSeverity.MAJOR,
                description=description,
            )
        )
    return by_segment


def _term_constraints(
    findings: list[AuditFinding], bible: Bible
) -> dict[str, list[TermConstraint]]:
    """Décisions exactes des écarts de terme, par segment (invariant 2).

    La réparation ciblée les rend dans le prompt et vérifie leur présence
    littérale. Une finding sans forme cible (audit historique) retombe sur la
    décision courante de l'entité ; sans décision, aucune contrainte n'est
    inventée.
    """
    decisions = {decision.entity_id: decision for decision in bible.decisions}
    entities = {entity.id: entity for entity in bible.entities}
    constraints: dict[str, list[TermConstraint]] = {}
    for finding in _unique_findings(findings):
        if (
            finding.kind != "term_variant"
            or not finding.blocking
            or not finding.segment_id
            or not finding.entity_id
        ):
            continue
        decision = decisions.get(finding.entity_id)
        target_form = finding.target_form or (
            decision.target_form if decision is not None else None
        )
        if not target_form:
            continue
        entity = entities.get(finding.entity_id)
        source_form = finding.source_form or (
            entity.canonical_form if entity is not None else finding.entity_id
        )
        mode = term_check.mode_for(entity.type if entity is not None else None)
        constraints.setdefault(finding.segment_id, []).append(
            TermConstraint(
                source_form=source_form, target_form=target_form, mode=mode.value
            )
        )
    return constraints


async def _persist_round(
    session: AsyncSession, work_id: str, round_no: int, findings: list[AuditFinding]
) -> int:
    """Écrit une ronde de signalements (append-only, sans doublon).

    Une finding déjà persistée pour l'œuvre (toutes rondes confondues) n'est
    jamais réinsérée : son `status` est mis à jour par `_sync_findings`. Une
    régression après réparation ré-ouvre la même ligne plutôt que d'en créer
    une seconde.
    """
    unique = _unique_findings(findings)
    if not unique:
        return 0
    existing = {
        _finding_key(row.kind, row.entity_id, row.segment_id, row.details)
        for row in (
            await session.execute(
                select(
                    AuditFindingRow.kind,
                    AuditFindingRow.entity_id,
                    AuditFindingRow.segment_id,
                    AuditFindingRow.details,
                ).where(AuditFindingRow.work_id == work_id)
            )
        ).all()
    }
    fresh = [
        finding
        for finding in unique
        if _finding_key(
            finding.kind, finding.entity_id, finding.segment_id, finding.details
        )
        not in existing
    ]
    if not fresh:
        return 0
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
        for finding in fresh
    ]
    session.add_all(rows)
    await session.flush()
    return len(rows)


async def _sync_findings(
    session: AsyncSession,
    work_id: str,
    findings: list[AuditFinding],
    *,
    seal_current: bool = True,
) -> None:
    """Solde **toutes** les lignes persistées selon les findings courants.

    Résolution en masse (une lecture, un `UPDATE` par statut) : une finding
    présente reste `remaining` (blocking) ou `reported` (warning), une finding
    disparue devient `repaired`. Une régression ré-ouvre la ligne existante
    (`repaired` → `remaining`/`reported`) sans dupliquer l'historique.

    `seal_current=False` (ronde 0) laisse les lignes `open` de la détection
    courante ouvertes : elles seront soldées à la première comparaison ou par
    `_close_open`, mais les lignes d'exécutions précédentes sont bien
    ré-ouvertes/soldées.
    """
    desired_by_key = {
        _finding_key(
            finding.kind, finding.entity_id, finding.segment_id, finding.details
        ): (STATUS_REPORTED if finding.severity == WARNING else STATUS_REMAINING)
        for finding in _unique_findings(findings)
    }
    rows = (
        await session.execute(
            select(
                AuditFindingRow.id,
                AuditFindingRow.kind,
                AuditFindingRow.entity_id,
                AuditFindingRow.segment_id,
                AuditFindingRow.details,
                AuditFindingRow.status,
            ).where(AuditFindingRow.work_id == work_id)
        )
    ).all()
    resolved: dict[str, list[int]] = {}
    for row in rows:
        desired = desired_by_key.get(
            _finding_key(row.kind, row.entity_id, row.segment_id, row.details)
        )
        if desired is None:
            if row.status not in (STATUS_OPEN, STATUS_REMAINING):
                continue
            desired = STATUS_REPAIRED
        elif row.status == STATUS_OPEN and not seal_current:
            continue
        if row.status != desired:
            resolved.setdefault(desired, []).append(row.id)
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

    round0 = _unique_findings(deterministic.findings + style_findings)
    result = deterministic
    loop = AuditLoopResult(
        work_id=work_id,
        segments_checked=result.segments_checked,
        initial_findings=len(round0),
        final_findings=len(round0),
        initial_blocking=len([finding for finding in round0 if finding.blocking]),
        final_blocking=len([finding for finding in round0 if finding.blocking]),
        findings=round0,
        persisted=await _persist_round(session, work_id, 0, round0),
    )
    # Une finding déjà tracée par une exécution précédente (repaired) qui
    # réapparaît est ré-ouverte dès la ronde 0, même si la boucle est bornée à
    # zéro ronde ou s'arrête sans re-traduction.
    await _sync_findings(session, work_id, round0, seal_current=False)
    await session.commit()
    while True:
        targets = result.blocking_targets()
        loop.findings = _unique_findings(result.findings)
        loop.final_findings = len(loop.findings)
        loop.final_blocking = len([finding for finding in loop.findings if finding.blocking])
        loop.segments_checked = result.segments_checked
        if not targets:
            # Des écarts non localisés (tu/vous agrégé, G-3) ne peuvent pas
            # être rouverts : ils sont rapportés, la boucle n'est pas « propre ».
            loop.stop_reason = "clean" if not loop.final_blocking else "reported"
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
            issues_by_segment=_defect_instructions(result.findings),
            term_constraints_by_segment=_term_constraints(result.findings, bible),
        )
        loop.retranslated_segments += int(summary.get("segments", 0))
        # `repaired_segments` reflète les re-traductions **réellement
        # effectuées** (segments ciblés non manquants), pas seulement celles qui
        # ont fait disparaître l'écart : une réparation tentée sans succès est
        # une réparation tentée (constat w002 : 95 re-traductions, compteur 0).
        attempted = set(targets) - set(summary.get("missing") or [])
        loop.repaired_segments = sorted(set(loop.repaired_segments) | attempted)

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
        await _sync_findings(session, work_id, current.findings)
        loop.persisted += await _persist_round(session, work_id, loop.rounds, current.findings)
        await session.commit()

        previous_blocking = loop.final_blocking
        result = current
        new_blocking = len(
            [finding for finding in _unique_findings(result.findings) if finding.blocking]
        )
        if new_blocking >= previous_blocking:
            loop.stop_reason = "no_progress"
            break

    await _close_open(session, work_id)
    await session.commit()
    loop.findings = _unique_findings(result.findings + style_findings)
    loop.final_findings = len(loop.findings)
    loop.final_blocking = len([finding for finding in loop.findings if finding.blocking])
    loop.segments_checked = result.segments_checked
    loop.unresolved = result.blocking_targets()
    loop.unresolved_findings = len(
        [finding for finding in _unique_findings(result.findings) if finding.blocking]
    )
    return loop
