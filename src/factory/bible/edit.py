"""Human editing of the bible (invariants 2/6/9).

- Append-only: every edit inserts a new line (terminology decision
  or family `alias` / `fact` / `address-rules` / `relations` / `style`) - never
  an overwrite. `auteur="human"` carries the provenance;
- Optimistic lock: `expected_version` must equal the current version of the
  edited line/family, otherwise `VersionConflict` (two simultaneous editors);
- Invalidation: `invalidate_stale` (M4) after the new version, or impact
  preview **without writing** (`impact_preview`) before validation.

Regime per family (W6, parity report section 4.3):

- **alias**: versioned per (entity, form); edit = new line for the
  same form (chapter bounds); a new form is added, a removed form
  bounds its validity (`to_chapter`). `human` lines survive the
  pre-pass re-derivation;
- **facts**: versioned per entity (counter 1..n); edit = new line
  that **replaces** the old one (`supersedes_id`);
- **address matrix**: versioned per pair (disjoint ranges); edit =
  new line of the pair (`version = max + 1`) that prevails over the
  overlapping range;
- **relations**: versioned per (subject, object, label); the edit revises the
  evidence and the dating; a new label is an evolution (POST), never
  a rewrite of the history;
- **gender** (C-5): append-only per person marker `auteur="human"` (the
  dated regime derives from it); the current-regime column follows; a
  pre-pass re-derivation never overwrites it;
- **style guide**: versioned per work; edit = new version.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from factory.audit.invalidation import find_stale_chapters, invalidate_stale
from factory.context.alias_index import AliasIndex
from factory.db import persist
from factory.db.orm import AddressRule as AddressRuleRow
from factory.db.orm import Alias as AliasRow
from factory.db.orm import CharacterFact as CharacterFactRow
from factory.db.orm import Entity as EntityRow
from factory.db.orm import EntityRelation as EntityRelationRow
from factory.db.orm import PersonMarker as PersonMarkerRow
from factory.db.orm import Segment
from factory.db.orm import StyleGuide as StyleGuideRow
from factory.db.orm import TermDecision as TermDecisionRow
from factory.llm.roles import RoleConfig
from factory.models.bible import Bible, TermDecision

# The declared confidence (N5, migration 0020) is part of the diff: an
# inherited/edited version never loses sight of it.
DIFF_FIELDS = (
    "target_form",
    "strategie",
    "justification",
    "valid_from_chapter",
    "valid_to_chapter",
    "confidence",
)


class VersionConflict(Exception):
    """Optimistic lock: the expected version is not the current version."""


class EntityNotFound(Exception):
    pass


class RowNotFound(Exception):
    """Family line not found (alias, fact, address rule, relation)."""


class InvalidEdit(Exception):
    """Edit refused (immutable field, inconsistent family)."""


@dataclass(frozen=True)
class Impact:
    """Impact of a decision on finalized translations (invariant 6)."""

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
    """Targeted diff (v_n -> v_n+1): changed fields with their before/after values."""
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
    """In-memory bible with the decision of `entity_id` replaced (impact preview)."""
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
    """Impact preview **without writing**: chapters/segments that would become `stale`."""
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
    """New version of the decision (append-only) + optional invalidation."""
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
        # Bible reloaded after flush: the new version is already carried there
        # (invariant 2/6) - invalidation is done as in a build.
        updated = await _reload_bible(session, work_id, bible)
        stale = await invalidate_stale(
            session, work_id, updated, alias_index, translator_cfg, prompt_version
        )
        impact = await _impact_from(session, work_id, stale)
    return row, impact


# ------------------------------------------------------------ proposals (N6)
#
# Mass ratification of the namer's proposals (Bible screen). The namer
# proposes and justifies (D-N3): its current decisions (`auteur="namer"`) are
# the work's proposals. "Applying" them writes a v+1 version
# `auteur="human"` **identically** (form, strategy, justification,
# bounds) - the confidence is not copied (NULL for a human edit, N5).
# A ratified decision is never re-decided (D-N8) and can no longer be
# corrected by the review: that is the meaning of the action.


def proposal_snapshot(bible: Bible, entity_ids: list[str] | None = None) -> list[TermDecision]:
    """**Current** namer proposals (D-N3), stable sort by entity ID.

    `entity_ids` restricts the scope (otherwise: all the work's
    proposals); an entity absent from the bible or whose current decision
    is not a namer proposal is ignored - the actual scope is
    exactly what will be ratifiable, the caller displays it.
    """
    wanted = set(entity_ids) if entity_ids is not None else None
    out = [
        d
        for d in bible.decisions
        if d.auteur == "namer" and (wanted is None or d.entity_id in wanted)
    ]
    return sorted(out, key=lambda d: d.entity_id)


async def proposals_preview(
    session: AsyncSession,
    work_id: str,
    bible: Bible,
    alias_index: AliasIndex,
    translator_cfg: RoleConfig,
    prompt_version: str,
    *,
    entity_ids: list[str] | None = None,
) -> tuple[int, Impact]:
    """Ratification preview: scope + impact, **without writing**.

    Ratification changes neither the form nor the rendered text - only the
    version of each decision advances (v+1, `auteur="human"`): the fingerprint
    changes for any chapter mentioning a ratified entity, as for an
    edit (invariant 6). No global bump beyond the max of the v+1.
    """
    selection = proposal_snapshot(bible, entity_ids)
    empty = Impact(stale_chapters=[], chapter_count=0, segment_count=0)
    if not selection:
        return 0, empty
    modified = bible.model_copy(deep=True)
    bumped = {d.entity_id: d.version + 1 for d in selection}
    modified.decisions = [
        (
            d.model_copy(update={"version": bumped[d.entity_id], "auteur": "human"})
            if d.entity_id in bumped
            else d
        )
        for d in modified.decisions
    ]
    modified.version = max(bible.version, max(bumped.values()))
    stale = await find_stale_chapters(
        session, work_id, modified, alias_index, translator_cfg, prompt_version
    )
    return len(selection), await _impact_from(session, work_id, stale)


async def apply_proposals(
    session: AsyncSession,
    work_id: str,
    bible: Bible,
    alias_index: AliasIndex,
    translator_cfg: RoleConfig,
    prompt_version: str,
    *,
    entity_ids: list[str] | None = None,
    expected_versions: dict[str, int] | None = None,
    invalidate: bool = True,
) -> tuple[int, int, Impact | None]:
    """Ratify the current proposals: v+1 `auteur="human"` per entity.

    Optimistic lock **per entity**, anchored on what the user has
    **previewed**: `expected_versions` carries the versions returned by
    the preview (`proposals_preview`) - a proposal absent from the preview or
    whose version has moved since (concurrent edit, council correction,
    running naming job) is discarded (`skipped`), never a global
    failure and never ratified without the reviewer's knowledge. Without
    `expected_versions` (programmatic call), the lock falls back on the
    current snapshot; an **empty** map (`{}`) ratifies nothing - everything
    that exists without having been previewed is discarded. Returns
    `(applied, skipped, impact)`; invalidation follows the shared path
    `_apply_edit` (invariant 6).
    """
    selection = proposal_snapshot(bible, entity_ids)
    expected = expected_versions
    applied = 0
    skipped = 0
    if expected is not None:
        # Previewed but no longer a namer proposal: discarded without writing.
        snapshotted = {d.entity_id for d in selection}
        skipped += sum(1 for eid in expected if eid not in snapshotted)
    for d in selection:
        current = await latest_decision(session, d.entity_id)
        if (
            current is None
            or current.auteur != "namer"
            or current.version != d.version
            or (expected is not None and expected.get(d.entity_id) != d.version)
        ):
            skipped += 1
            continue
        session.add(
            TermDecisionRow(
                entity_id=current.entity_id,
                target_form=current.target_form,
                strategie=current.strategie,
                justification=current.justification,
                valid_from_chapter=current.valid_from_chapter,
                valid_to_chapter=current.valid_to_chapter,
                version=current.version + 1,
                auteur="human",
            )
        )
        applied += 1
    await session.flush()
    impact = await _apply_edit(
        session,
        work_id,
        bible,
        alias_index,
        translator_cfg,
        prompt_version,
        invalidate=invalidate,
    )
    return applied, skipped, impact


async def _reload_bible(session: AsyncSession, work_id: str, fallback: Bible) -> Bible:
    reloaded = await persist.load_bible(session, work_id)
    return reloaded if reloaded is not None else fallback


async def _apply_edit(
    session: AsyncSession,
    work_id: str,
    bible: Bible,
    alias_index: AliasIndex,
    translator_cfg: RoleConfig,
    prompt_version: str,
    *,
    invalidate: bool,
) -> Impact | None:
    """Shared end of edit: reload + invalidation (invariant 6)."""
    if not invalidate:
        return None
    updated = await _reload_bible(session, work_id, bible)
    stale = await invalidate_stale(
        session, work_id, updated, alias_index, translator_cfg, prompt_version
    )
    return await _impact_from(session, work_id, stale)


def _alias_key(row: AliasRow) -> tuple[str, str]:
    return (row.entity_id, row.alias_form)


async def _latest_alias_version(session: AsyncSession, entity_id: str, alias_form: str) -> int:
    value = (
        await session.execute(
            select(func.coalesce(func.max(AliasRow.version), 0)).where(
                AliasRow.entity_id == entity_id, AliasRow.alias_form == alias_form
            )
        )
    ).scalar_one()
    return int(value)


async def _alias_or_404(session: AsyncSession, work_id: str, alias_id: int) -> AliasRow:
    row = await session.get(AliasRow, alias_id)
    if row is None:
        raise RowNotFound(f"alias introuvable : {alias_id}")
    entity = await session.get(EntityRow, row.entity_id)
    if entity is None or entity.work_id != work_id:
        raise RowNotFound(f"alias introuvable : {alias_id}")
    return row


async def add_alias(
    session: AsyncSession,
    work_id: str,
    bible: Bible,
    alias_index: AliasIndex,
    translator_cfg: RoleConfig,
    prompt_version: str,
    entity_id: str,
    fields: dict[str, Any],
    *,
    invalidate: bool = True,
    auteur: str = "human",
) -> tuple[AliasRow, Impact | None]:
    """Add an alias form (append-only, `version = max + 1` for the form)."""
    await entity_or_404(session, work_id, entity_id)
    alias_form = str(fields["alias_form"])
    version = await _latest_alias_version(session, entity_id, alias_form) + 1
    row = AliasRow(
        entity_id=entity_id,
        alias_form=alias_form,
        from_chapter=fields.get("from_chapter"),
        to_chapter=fields.get("to_chapter"),
        frequency=int(fields.get("frequency", 0) or 0),
        version=version,
        auteur=auteur,
    )
    session.add(row)
    await session.flush()
    impact = await _apply_edit(
        session,
        work_id,
        bible,
        alias_index,
        translator_cfg,
        prompt_version,
        invalidate=invalidate,
    )
    return row, impact


async def edit_alias(
    session: AsyncSession,
    work_id: str,
    bible: Bible,
    alias_index: AliasIndex,
    translator_cfg: RoleConfig,
    prompt_version: str,
    alias_id: int,
    fields: dict[str, Any],
    *,
    expected_version: int,
    invalidate: bool = True,
    auteur: str = "human",
) -> tuple[AliasRow, Impact | None]:
    """Edit of an alias: new line for the same form (append-only).

    Optimistic lock on the **last version of the form**: re-editing a stale
    line (a more recent version exists) is refused (409). The form is
    immutable: a new form is added (`add_alias`), a removed form bounds
    its validity (`to_chapter`).
    """
    current = await _alias_or_404(session, work_id, alias_id)
    latest = await _latest_alias_version(session, current.entity_id, current.alias_form)
    if current.version != latest:
        raise VersionConflict(
            f"alias déjà mis à jour (version courante {latest}, ligne éditée {current.version})"
        )
    if expected_version != current.version:
        raise VersionConflict(
            f"version attendue {expected_version}, version courante {current.version}"
        )
    if fields.get("alias_form") not in (None, current.alias_form):
        raise InvalidEdit(
            "forme d'alias immuable : ajouter la nouvelle forme et borner l'ancienne"
        )
    version = latest + 1
    row = AliasRow(
        entity_id=current.entity_id,
        alias_form=current.alias_form,
        from_chapter=fields.get("from_chapter", current.from_chapter),
        to_chapter=fields.get("to_chapter", current.to_chapter),
        frequency=int(fields.get("frequency", current.frequency) or 0),
        version=version,
        auteur=auteur,
    )
    session.add(row)
    await session.flush()
    impact = await _apply_edit(
        session,
        work_id,
        bible,
        alias_index,
        translator_cfg,
        prompt_version,
        invalidate=invalidate,
    )
    return row, impact


async def edit_gender(
    session: AsyncSession,
    work_id: str,
    bible: Bible,
    alias_index: AliasIndex,
    translator_cfg: RoleConfig,
    prompt_version: str,
    entity_id: str,
    gender: str | None,
    *,
    from_chapter: int | None = None,
    invalidate: bool = True,
    auteur: str = "human",
) -> tuple[PersonMarkerRow, Impact | None]:
    """Human gender edit (C-5): **decision**, never re-decided.

    Append-only: a person marker `auteur="human"` carries the decision -
    the dated regime derives from it (`models.bible.gender_at_date`) - and the
    entity's current-regime column is aligned for display. A pre-pass
    re-derivation does not overwrite it (guard of human markers,
    `prepass.reduce.persist_entities`). `gender=None` (or `unknown`) erases the
    regime: undecided, never guessed.
    """
    if gender not in (None, "unknown", "masculine", "feminine", "neuter", "plural"):
        raise InvalidEdit(f"genre inconnu : {gender}")
    row = await entity_or_404(session, work_id, entity_id)
    entry = from_chapter if from_chapter is not None else (row.first_chapter or 1)
    version = (
        await session.execute(
            select(func.coalesce(func.max(PersonMarkerRow.version), 0)).where(
                PersonMarkerRow.entity_id == entity_id, PersonMarkerRow.kind == "gender"
            )
        )
    ).scalar_one() + 1
    marker = PersonMarkerRow(
        entity_id=entity_id,
        kind="gender",
        form="genre (webui)",
        chapter=entry,
        gender=gender,
        evidence="",
        version=version,
        auteur=auteur,
    )
    session.add(marker)
    row.gender = gender if gender not in (None, "unknown") else None
    row.gender_from_chapter = entry
    await session.flush()
    impact = await _apply_edit(
        session,
        work_id,
        bible,
        alias_index,
        translator_cfg,
        prompt_version,
        invalidate=invalidate,
    )
    return marker, impact


async def _latest_fact_version(session: AsyncSession, entity_id: str) -> int:
    value = (
        await session.execute(
            select(func.coalesce(func.max(CharacterFactRow.version), 0)).where(
                CharacterFactRow.entity_id == entity_id
            )
        )
    ).scalar_one()
    return int(value)


async def _fact_or_404(session: AsyncSession, work_id: str, fact_id: int) -> CharacterFactRow:
    row = await session.get(CharacterFactRow, fact_id)
    if row is None:
        raise RowNotFound(f"fait introuvable : {fact_id}")
    entity = await session.get(EntityRow, row.entity_id)
    if entity is None or entity.work_id != work_id:
        raise RowNotFound(f"fait introuvable : {fact_id}")
    return row


async def add_fact(
    session: AsyncSession,
    work_id: str,
    bible: Bible,
    alias_index: AliasIndex,
    translator_cfg: RoleConfig,
    prompt_version: str,
    entity_id: str,
    fields: dict[str, Any],
    *,
    invalidate: bool = True,
    auteur: str = "human",
) -> tuple[CharacterFactRow, Impact | None]:
    """Add a fact (append-only, versioned per entity like the pre-pass)."""
    await entity_or_404(session, work_id, entity_id)
    row = CharacterFactRow(
        entity_id=entity_id,
        fact=str(fields["fact"]),
        revealed_at_chapter=int(fields["revealed_at_chapter"]),
        version=await _latest_fact_version(session, entity_id) + 1,
        auteur=auteur,
    )
    session.add(row)
    await session.flush()
    impact = await _apply_edit(
        session,
        work_id,
        bible,
        alias_index,
        translator_cfg,
        prompt_version,
        invalidate=invalidate,
    )
    return row, impact


async def edit_fact(
    session: AsyncSession,
    work_id: str,
    bible: Bible,
    alias_index: AliasIndex,
    translator_cfg: RoleConfig,
    prompt_version: str,
    fact_id: int,
    fields: dict[str, Any],
    *,
    expected_version: int,
    invalidate: bool = True,
    auteur: str = "human",
) -> tuple[CharacterFactRow, Impact | None]:
    """Edit of a fact: new line that **replaces** the old one (append-only)."""
    current = await _fact_or_404(session, work_id, fact_id)
    if current.version != expected_version:
        raise VersionConflict(
            f"version attendue {expected_version}, version courante {current.version}"
        )
    already = (
        await session.execute(
            select(func.count(CharacterFactRow.id)).where(
                CharacterFactRow.supersedes_id == current.id
            )
        )
    ).scalar_one()
    if already:
        raise VersionConflict(f"fait déjà remplacé (ligne {current.id})")
    row = CharacterFactRow(
        entity_id=current.entity_id,
        fact=str(fields.get("fact", current.fact)),
        revealed_at_chapter=int(fields.get("revealed_at_chapter", current.revealed_at_chapter)),
        version=await _latest_fact_version(session, current.entity_id) + 1,
        auteur=auteur,
        supersedes_id=current.id,
    )
    session.add(row)
    await session.flush()
    impact = await _apply_edit(
        session,
        work_id,
        bible,
        alias_index,
        translator_cfg,
        prompt_version,
        invalidate=invalidate,
    )
    return row, impact


async def _latest_address_version(session: AsyncSession, entity_a: str, entity_b: str) -> int:
    value = (
        await session.execute(
            select(func.coalesce(func.max(AddressRuleRow.version), 0)).where(
                AddressRuleRow.entity_a == entity_a, AddressRuleRow.entity_b == entity_b
            )
        )
    ).scalar_one()
    return int(value)


async def _address_or_404(session: AsyncSession, work_id: str, rule_id: int) -> AddressRuleRow:
    row = await session.get(AddressRuleRow, rule_id)
    if row is None:
        raise RowNotFound(f"règle d'appel introuvable : {rule_id}")
    entity = await session.get(EntityRow, row.entity_a)
    if entity is None or entity.work_id != work_id:
        raise RowNotFound(f"règle d'appel introuvable : {rule_id}")
    return row


def _address_fields(fields: dict[str, Any]) -> dict[str, Any]:
    if "form" not in fields:
        raise InvalidEdit("champ `form` requis (tu | vous)")
    form = str(fields["form"])
    if form not in ("tu", "vous"):
        raise InvalidEdit(f"forme d'appel inconnue : {form} (tu | vous)")
    return {
        "form": form,
        "from_chapter": fields.get("from_chapter"),
        "to_chapter": fields.get("to_chapter"),
    }


async def add_address_rule(
    session: AsyncSession,
    work_id: str,
    bible: Bible,
    alias_index: AliasIndex,
    translator_cfg: RoleConfig,
    prompt_version: str,
    fields: dict[str, Any],
    *,
    invalidate: bool = True,
    auteur: str = "human",
) -> tuple[AddressRuleRow, Impact | None]:
    """Add an address rule (pair `entity_a` -> `entity_b`, append-only)."""
    entity_a = str(fields["entity_a"])
    entity_b = str(fields["entity_b"])
    await entity_or_404(session, work_id, entity_a)
    await entity_or_404(session, work_id, entity_b)
    if entity_a == entity_b:
        raise InvalidEdit("couple d'appel identique")
    values = _address_fields(fields)
    row = AddressRuleRow(
        entity_a=entity_a,
        entity_b=entity_b,
        version=await _latest_address_version(session, entity_a, entity_b) + 1,
        auteur=auteur,
        **values,
    )
    session.add(row)
    await session.flush()
    impact = await _apply_edit(
        session,
        work_id,
        bible,
        alias_index,
        translator_cfg,
        prompt_version,
        invalidate=invalidate,
    )
    return row, impact


async def edit_address_rule(
    session: AsyncSession,
    work_id: str,
    bible: Bible,
    alias_index: AliasIndex,
    translator_cfg: RoleConfig,
    prompt_version: str,
    rule_id: int,
    fields: dict[str, Any],
    *,
    expected_version: int,
    invalidate: bool = True,
    auteur: str = "human",
) -> tuple[AddressRuleRow, Impact | None]:
    """Edit of an address range: new line of the pair (append-only).

    The new version prevails over the overlapping range (assembly: a
    single rule per pair and per chapter).
    """
    current = await _address_or_404(session, work_id, rule_id)
    if current.version != expected_version:
        raise VersionConflict(
            f"version attendue {expected_version}, version courante {current.version}"
        )
    values = _address_fields(
        {
            "form": fields.get("form", current.form),
            "from_chapter": fields.get("from_chapter", current.from_chapter),
            "to_chapter": fields.get("to_chapter", current.to_chapter),
        }
    )
    row = AddressRuleRow(
        entity_a=current.entity_a,
        entity_b=current.entity_b,
        version=await _latest_address_version(session, current.entity_a, current.entity_b) + 1,
        auteur=auteur,
        **values,
    )
    session.add(row)
    await session.flush()
    impact = await _apply_edit(
        session,
        work_id,
        bible,
        alias_index,
        translator_cfg,
        prompt_version,
        invalidate=invalidate,
    )
    return row, impact


def _evidence_json(evidence: list[dict[str, Any]] | None) -> str | None:
    if not evidence:
        return None
    items = []
    for item in evidence:
        chapter = int(item["chapter"])
        quote = str(item["quote"])
        if not quote:
            raise InvalidEdit("citation de preuve vide")
        items.append({"c": chapter, "q": quote})
    return json.dumps(items, ensure_ascii=False)


async def _latest_relation_version(
    session: AsyncSession, subject_id: str, object_id: str, relation: str
) -> int:
    value = (
        await session.execute(
            select(func.coalesce(func.max(EntityRelationRow.version), 0)).where(
                EntityRelationRow.subject_id == subject_id,
                EntityRelationRow.object_id == object_id,
                EntityRelationRow.relation == relation,
            )
        )
    ).scalar_one()
    return int(value)


async def _relation_or_404(session: AsyncSession, work_id: str, relation_id: int) -> EntityRelationRow:
    row = await session.get(EntityRelationRow, relation_id)
    if row is None:
        raise RowNotFound(f"relation introuvable : {relation_id}")
    entity = await session.get(EntityRow, row.subject_id)
    if entity is None or entity.work_id != work_id:
        raise RowNotFound(f"relation introuvable : {relation_id}")
    return row


async def add_relation(
    session: AsyncSession,
    work_id: str,
    bible: Bible,
    alias_index: AliasIndex,
    translator_cfg: RoleConfig,
    prompt_version: str,
    fields: dict[str, Any],
    *,
    invalidate: bool = True,
    auteur: str = "human",
) -> tuple[EntityRelationRow, Impact | None]:
    """Add a relation (append-only, versioned per (subject, object, label)).

    A new label coexists with earlier labels (dated evolution),
    never a rewrite of the history (invariant 9).
    """
    subject_id = str(fields["subject_id"])
    object_id = str(fields["object_id"])
    relation = str(fields["relation"])
    await entity_or_404(session, work_id, subject_id)
    await entity_or_404(session, work_id, object_id)
    if subject_id == object_id:
        raise InvalidEdit("relation sur la même entité")
    row = EntityRelationRow(
        subject_id=subject_id,
        object_id=object_id,
        relation=relation,
        evidence=_evidence_json(fields.get("evidence")),
        from_chapter=fields.get("from_chapter"),
        version=await _latest_relation_version(session, subject_id, object_id, relation) + 1,
        auteur=auteur,
    )
    session.add(row)
    await session.flush()
    impact = await _apply_edit(
        session,
        work_id,
        bible,
        alias_index,
        translator_cfg,
        prompt_version,
        invalidate=invalidate,
    )
    return row, impact


async def edit_relation(
    session: AsyncSession,
    work_id: str,
    bible: Bible,
    alias_index: AliasIndex,
    translator_cfg: RoleConfig,
    prompt_version: str,
    relation_id: int,
    fields: dict[str, Any],
    *,
    expected_version: int,
    invalidate: bool = True,
    auteur: str = "human",
) -> tuple[EntityRelationRow, Impact | None]:
    """Revision of a relation (evidence, dating): new version of the label.

    The label is immutable on a revision: a new label is an
    evolution (`add_relation`), dated - two successive labels coexist.
    Optimistic lock on the **last version of the label**.
    """
    current = await _relation_or_404(session, work_id, relation_id)
    latest = await _latest_relation_version(
        session, current.subject_id, current.object_id, current.relation
    )
    if current.version != latest:
        raise VersionConflict(
            f"relation déjà mise à jour (version courante {latest}, ligne éditée {current.version})"
        )
    if expected_version != current.version:
        raise VersionConflict(
            f"version attendue {expected_version}, version courante {current.version}"
        )
    if "relation" in fields and str(fields["relation"]) != current.relation:
        raise InvalidEdit(
            "libellé de relation immuable : ajouter une nouvelle relation (évolution datée)"
        )
    row = EntityRelationRow(
        subject_id=current.subject_id,
        object_id=current.object_id,
        relation=current.relation,
        evidence=_evidence_json(fields.get("evidence"))
        if "evidence" in fields
        else current.evidence,
        from_chapter=fields.get("from_chapter", current.from_chapter),
        version=await _latest_relation_version(
            session, current.subject_id, current.object_id, current.relation
        )
        + 1,
        auteur=auteur,
    )
    session.add(row)
    await session.flush()
    impact = await _apply_edit(
        session,
        work_id,
        bible,
        alias_index,
        translator_cfg,
        prompt_version,
        invalidate=invalidate,
    )
    return row, impact


async def edit_style(
    session: AsyncSession,
    work_id: str,
    bible: Bible,
    alias_index: AliasIndex,
    translator_cfg: RoleConfig,
    prompt_version: str,
    content: dict[str, Any],
    *,
    expected_version: int,
    invalidate: bool = True,
    auteur: str = "human",
) -> tuple[StyleGuideRow, Impact | None]:
    """New version of the style guide (append-only, versioned per work)."""
    current = (
        (
            await session.execute(
                select(StyleGuideRow)
                .where(StyleGuideRow.work_id == work_id)
                .order_by(StyleGuideRow.version.desc())
            )
        )
        .scalars()
        .first()
    )
    current_version = current.version if current is not None else 0
    if expected_version != current_version:
        raise VersionConflict(
            f"version attendue {expected_version}, version courante {current_version}"
        )
    row = StyleGuideRow(
        work_id=work_id,
        version=current_version + 1,
        content=dict(content),
        auteur=auteur,
    )
    session.add(row)
    await session.flush()
    impact = await _apply_edit(
        session,
        work_id,
        bible,
        alias_index,
        translator_cfg,
        prompt_version,
        invalidate=invalidate,
    )
    return row, impact
