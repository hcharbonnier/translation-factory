"""Édition humaine des décisions de terminologie (invariants 2/6/9).

- Append-only : chaque édition insère une nouvelle ligne `term_decisions`
  (`version = max + 1`, `auteur="human"`) — jamais d'écrasement ;
- Verrou optimiste : `expected_version` doit valoir la version courante (0 si
  aucune décision), sinon `VersionConflict` (deux éditeurs simultanés) ;
- Invalidation : `invalidate_stale` (M4) après la nouvelle version, ou aperçu
  d'impact **sans écriture** (`impact_preview`) avant validation.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from factory.audit.invalidation import find_stale_chapters, invalidate_stale
from factory.context.alias_index import AliasIndex
from factory.db import persist
from factory.db.orm import Entity as EntityRow
from factory.db.orm import Segment
from factory.db.orm import TermDecision as TermDecisionRow
from factory.llm.roles import RoleConfig
from factory.models.bible import Bible, TermDecision

DIFF_FIELDS = ("target_form", "strategie", "justification", "valid_from_chapter", "valid_to_chapter")


class VersionConflict(Exception):
    """Verrou optimiste : la version attendue n'est pas la version courante."""


class EntityNotFound(Exception):
    pass


@dataclass(frozen=True)
class Impact:
    """Impact d'une décision sur les traductions finalisées (invariant 6)."""

    stale_chapters: list[int]
    chapter_count: int
    segment_count: int


def alias_index_of(bible: Bible) -> AliasIndex:
    return AliasIndex([(a.alias_form, a.entity_id) for a in bible.aliases])


async def latest_decision(session: AsyncSession, entity_id: str) -> TermDecisionRow | None:
    return (
        (
            await session.execute(
                select(TermDecisionRow)
                .where(TermDecisionRow.entity_id == entity_id)
                .order_by(TermDecisionRow.version.desc())
            )
        )
        .scalars()
        .first()
    )


async def decision_history(session: AsyncSession, entity_id: str) -> list[TermDecisionRow]:
    rows = (
        (
            await session.execute(
                select(TermDecisionRow)
                .where(TermDecisionRow.entity_id == entity_id)
                .order_by(TermDecisionRow.version)
            )
        )
        .scalars()
        .all()
    )
    return list(rows)


def decision_diff(old: TermDecisionRow | None, new: TermDecisionRow) -> dict[str, dict[str, Any]]:
    """Diff ciblé (v_n → v_n+1) : champs modifiés avec leurs valeurs avant/après."""
    changes: dict[str, dict[str, Any]] = {}
    for field in DIFF_FIELDS:
        before = getattr(old, field) if old is not None else None
        after = getattr(new, field)
        if before != after:
            changes[field] = {"from": before, "to": after}
    return changes


async def entity_or_404(session: AsyncSession, work_id: str, entity_id: str) -> EntityRow:
    row = await session.get(EntityRow, entity_id)
    if row is None or row.work_id != work_id:
        raise EntityNotFound(f"entité introuvable : {entity_id}")
    return row


def _with_decision(bible: Bible, entity_id: str, decision: TermDecision) -> Bible:
    """Bible en mémoire avec la décision de `entity_id` remplacée (aperçu d'impact)."""
    modified = bible.model_copy(deep=True)
    modified.decisions = [d for d in modified.decisions if d.entity_id != entity_id]
    modified.decisions.append(decision)
    modified.version = max(modified.version, decision.version)
    return modified


async def _segment_count(session: AsyncSession, work_id: str, chapters: list[int]) -> int:
    if not chapters:
        return 0
    chapter_ids = [f"{work_id}.c{index:04d}" for index in chapters]
    count = (
        await session.execute(select(func.count(Segment.id)).where(Segment.chapter_id.in_(chapter_ids)))
    ).scalar_one()
    return int(count)


async def _impact_from(
    session: AsyncSession, work_id: str, stale_chapters: list[int]
) -> Impact:
    return Impact(
        stale_chapters=stale_chapters,
        chapter_count=len(stale_chapters),
        segment_count=await _segment_count(session, work_id, stale_chapters),
    )


def _draft_decision(
    entity_id: str, version: int, fields: dict[str, Any], auteur: str
) -> TermDecision:
    return TermDecision(
        id="draft",
        entity_id=entity_id,
        target_form=str(fields["target_form"]),
        strategie=fields.get("strategie"),
        justification=fields.get("justification"),
        valid_from_chapter=fields.get("valid_from_chapter"),
        valid_to_chapter=fields.get("valid_to_chapter"),
        version=version,
        auteur=auteur,
    )


async def impact_preview(
    session: AsyncSession,
    work_id: str,
    bible: Bible,
    alias_index: AliasIndex,
    translator_cfg: RoleConfig,
    prompt_version: str,
    entity_id: str,
    fields: dict[str, Any],
    *,
    auteur: str = "human",
) -> Impact:
    """Aperçu d'impact **sans écriture** : chapitres/segments qui passeraient `stale`."""
    current = await latest_decision(session, entity_id)
    version = (current.version if current is not None else 0) + 1
    draft = _draft_decision(entity_id, version, fields, auteur)
    modified = _with_decision(bible, entity_id, draft)
    stale = await find_stale_chapters(
        session, work_id, modified, alias_index, translator_cfg, prompt_version
    )
    return await _impact_from(session, work_id, stale)


async def edit_decision(
    session: AsyncSession,
    work_id: str,
    bible: Bible,
    alias_index: AliasIndex,
    translator_cfg: RoleConfig,
    prompt_version: str,
    entity_id: str,
    fields: dict[str, Any],
    *,
    expected_version: int,
    invalidate: bool = True,
    auteur: str = "human",
) -> tuple[TermDecisionRow, Impact | None]:
    """Nouvelle version de la décision (append-only) + invalidation optionnelle."""
    current = await latest_decision(session, entity_id)
    current_version = current.version if current is not None else 0
    if expected_version != current_version:
        raise VersionConflict(
            f"version attendue {expected_version}, version courante {current_version}"
        )
    row = TermDecisionRow(
        entity_id=entity_id,
        target_form=str(fields["target_form"]),
        strategie=fields.get("strategie"),
        justification=fields.get("justification"),
        valid_from_chapter=fields.get("valid_from_chapter"),
        valid_to_chapter=fields.get("valid_to_chapter"),
        version=current_version + 1,
        auteur=auteur,
    )
    session.add(row)
    await session.flush()

    impact: Impact | None = None
    if invalidate:
        # Bible rechargée après flush : la nouvelle version y est déjà portée
        # (invariant 2/6) — l'invalidation se fait comme dans un build.
        updated = await _reload_bible(session, work_id, bible)
        stale = await invalidate_stale(
            session, work_id, updated, alias_index, translator_cfg, prompt_version
        )
        impact = await _impact_from(session, work_id, stale)
    return row, impact


async def _reload_bible(session: AsyncSession, work_id: str, fallback: Bible) -> Bible:
    reloaded = await persist.load_bible(session, work_id)
    return reloaded if reloaded is not None else fallback
