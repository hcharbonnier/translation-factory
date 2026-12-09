"""Audit -> targeted invalidation -> re-translation -> re-audit loop (G-1).

Closes the gap of invariant 8: the consistency audit no longer only reports.
`blocking` findings that carry a `segment_id` (G-4) reopen **those segments** --
targeted invalidation, never the whole chapter -- are re-translated by
`retranslate_segments` (goal `reformulate`, same QA safeguards as production),
then re-audited. Loop bounded by `Settings.audit_max_rounds` (2 by default,
pre-registered section 6.3), stopped as soon as the number of `blocking`
discrepancies no longer decreases.

Each round is persisted in `audit_findings` (`round`, `kind`, `segment_id`,
`status`): `reported` (warning, never rewritten), `repaired` (absent from the
next round), `remaining` (still present at the end of the loop). Append-only,
invariant 9. **A finding is written only once**: the stable key `(kind,
entity_id, segment_id)` deduplicates successive rounds -- `round` keeps the
first detection, `status` carries the final outcome. Without this
deduplication, the same finding present in round 0 and 1 was counted twice
(finding w002: 428 rows for 214 findings).

No bible decision is made here: an entity without a decision remains a
`warning` (`new_entity`), an aggregate `tu_vous` without a segment remains
reported -- G-3 will provide the per-segment target.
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

#: Persisted statuses of a finding (`audit_findings.status`).
STATUS_OPEN = "open"
STATUS_REPORTED = "reported"
STATUS_REPAIRED = "repaired"
STATUS_REMAINING = "remaining"


@dataclass
class AuditLoopResult:
    """Summary of a closed loop run."""

    work_id: str
    rounds: int = 0
    segments_checked: int = 0
    initial_findings: int = 0
    final_findings: int = 0
    initial_blocking: int = 0
    final_blocking: int = 0
    retranslated_segments: int = 0
    #: Segments **re-translated** by the loop (effective attempts, not only the
    #: discrepancies actually closed -- see `unresolved`).
    repaired_segments: list[str] = field(default_factory=list)
    #: Segments still targeted by a `blocking` discrepancy at the end of the loop.
    unresolved: list[str] = field(default_factory=list)
    #: All remaining `blocking` discrepancies (including non-localized ones, G-3).
    unresolved_findings: int = 0
    #: `clean` | `reported` (non-localized blocking) | `max_rounds` |
    #: `no_progress` | `disabled`
    stop_reason: str = "clean"
    findings: list[AuditFinding] = field(default_factory=list)
    persisted: int = 0


def _finding_key(
    kind: str, entity_id: str | None, segment_id: str | None, details: str = ""
) -> tuple[str, str, str, str]:
    """Stable matching key between two rounds (never translation text).

    `details` is part of the key: two **distinct** defects of the same locus
    (two tu/vous rules on a segment, two drifts of different arcs, two stray
    forms) must never merge. A finding that repeats identically from one round
    to the next carries the same `details` and is therefore persisted only once;
    a finding that changes nature is a new defect, traced separately
    (append-only). The translation text itself never enters the key
    (invariant 1).
    """
    return (kind, entity_id or "", segment_id or "", details)


def _unique_findings(findings: list[AuditFinding]) -> list[AuditFinding]:
    """A single entry per locus and per defect (`kind, locus, details`).

    The checks may produce the same finding several times (several aliases of
    an entity on a segment, same discrepancy re-read after a round): counters
    and persistence must never count it twice. Distinct defects of the same
    locus remain separated by their `details`.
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
    """Audit defects passed to the targeted repair, per segment.

    An audit re-translation is not a blind reformulation: the model must know
    **the deterministic defect** (absent/variant term, tu/vous rule, absent
    number) to fix it. These issues feed `retranslate_segments` with the goal
    `repair` (not `reformulate`). For a `term_variant`, the description carries
    the exact `source -> target` decision: the model must not invent a variant.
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
    """Exact decisions of the term discrepancies, per segment (invariant 2).

    The targeted repair renders them in the prompt and checks their literal
    presence. A finding without a target form (historical audit) falls back to
    the current decision of the entity; without a decision, no constraint is
    invented.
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
    """Write a round of findings (append-only, no duplicate).

    A finding already persisted for the work (all rounds combined) is never
    re-inserted: its `status` is updated by `_sync_findings`. A regression after
    repair reopens the same row rather than creating a second one.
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
    """Settle **all** persisted rows according to the current findings.

    Bulk resolution (one read, one `UPDATE` per status): a present finding
    remains `remaining` (blocking) or `reported` (warning), a disappeared
    finding becomes `repaired`. A regression reopens the existing row
    (`repaired` -> `remaining`/`reported`) without duplicating the history.

    `seal_current=False` (round 0) leaves the `open` rows of the current
    detection open: they will be settled by the first comparison or by
    `_close_open`, but the rows of previous runs are indeed reopened/settled.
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
    """Any remaining `open` becomes `remaining` (bounded loop finished)."""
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
    """Audit, reopen the `blocking` segments, re-translate and re-audit (G-1).

    Since G-2, the audit includes a sampled LLM stage (role `analyst`) at arc
    boundaries; `settings.style_audit_enabled=False` disables it completely (no
    model required). The work IR is loaded only if the LLM stylistic audit is
    active or if a correction is actually launched. `max_rounds` default:
    `settings.audit_max_rounds` (2, pre-registered section 6.3); `0` makes the
    correction read-only (the stylistic audit remains active).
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
        # No judgeable excerpt (single-arc work, translations too short):
        # no LLM call, no model required.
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
    # A finding already traced by a previous run (repaired) that reappears is
    # reopened as early as round 0, even if the loop is bounded to zero rounds
    # or stops without re-translation.
    await _sync_findings(session, work_id, round0, seal_current=False)
    await session.commit()
    while True:
        targets = result.blocking_targets()
        loop.findings = _unique_findings(result.findings)
        loop.final_findings = len(loop.findings)
        loop.final_blocking = len([finding for finding in loop.findings if finding.blocking])
        loop.segments_checked = result.segments_checked
        if not targets:
            # Non-localized discrepancies (aggregate tu/vous, G-3) cannot be
            # reopened: they are reported, the loop is not "clean".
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
            # IR loaded only when a correction is actually launched.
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
        # `repaired_segments` reflects the re-translations **actually
        # performed** (targeted segments not missing), not only those that made
        # the discrepancy disappear: an attempted repair without success is an
        # attempted repair (finding w002: 95 re-translations, counter 0).
        attempted = set(targets) - set(summary.get("missing") or [])
        loop.repaired_segments = sorted(set(loop.repaired_segments) | attempted)

        # The re-translation sessions committed: ours ends its transaction
        # before replaying the audit (no stale snapshot).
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
