"""Cross-work inheritance: series relations and bible copy (invariants 1/6/9).

A work can be declared `sequel` (direct continuation), `same_universe` (same
universe, not a sequel) or `prequel` of an existing work - table
`work_relations`. Two distinct regimes:

- **relations**: validated declaration (never a self-link, acyclicity of the
  reading chain, same target language) then idempotent persistence;
- **lexicon inheritance**: **material copy** of the parent's bible families to
  the child (`auteur="inherited"`, provenance `origin_work_id` /
  `origin_ref_id`) - the per-work scoping is preserved, each volume can
  diverge locally, invalidation stays local (invariant 6). **Summaries**,
  however, are read through (never copied): `persist.load_bible`
  serves the previous work's summary to the translation context
  (`prior_summary` / `prior_kind`).

Profiles (`PROFILES`): a prequel inherits neither facts nor summary
(anachronistic); `same_universe` by default inherits neither facts nor relations
(anti-spoiler) and limits the lexicon to the entities actually present in the
child's text.

Propagation (invariant 6): `refresh_inheritance` takes up the parent's versions
not yet inherited. A line **locally diverged** (a `human` edit more recent than
the last copy) is never overwritten - the divergence is assumed and counted in
the inheritance report. The invalidation of stale chapters goes through
`refresh_and_invalidate` / `invalidate_context_change`
(webui and CLI share the same routine) - it does not depend on the number of
copied lines: the summary read through still enters the `context_hash`.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from factory.context.alias_index import AliasIndex
from factory.db import persist
from factory.db.orm import AddressRule as AddressRuleRow
from factory.db.orm import Alias as AliasRow
from factory.db.orm import Chapter as ChapterRow
from factory.db.orm import CharacterFact as CharacterFactRow
from factory.db.orm import Entity as EntityRow
from factory.db.orm import EntityRelation as EntityRelationRow
from factory.db.orm import Segment as SegmentRow
from factory.db.orm import StyleGuide as StyleGuideRow
from factory.db.orm import TermDecision as TermDecisionRow
from factory.db.orm import Work as WorkRow
from factory.db.orm import WorkRelation as WorkRelationRow
from factory.models.bible import AddressRule, Bible, EntityRelation
from factory.models.relations import SEQUENCE_KINDS, RelationKind, WorkRelation
from factory.prepass.reduce import entity_id as mint_entity_id
from factory.translation_policy import default_times, is_explicit, normalize_policy

#: "Already revealed before this work" convention (D4): chapter index `0`.
#: `_facts_a_date` and `_evidence_a_date` filter `revealed <= current chapter`:
#  `0` is therefore visible from chapter 1 of the child, without rebasing.
REVEALED_BEFORE = 0

#: Provenance label of copied lines (`auteur`, invariants 2/9).
INHERITED_AUTHOR = "inherited"

#: Size of a chapter batch for the presence filter (never the whole novel
#: in memory - R7, web-novel scale).
_PRESENCE_CHAPTER_BATCH = 200


class RelationError(ValueError):
    """Relation declaration refused (self-link, cycle, target language...)."""


class InheritanceError(ValueError):
    """Inheritance impossible (absent parent, unknown work...)."""


@dataclass(frozen=True)
class InheritanceProfile:
    """What a relation kind allows to inherit (D3)."""

    facts: bool = False
    relations: bool = False
    address: bool = True
    style: bool = True
    #: Summary of the previous work served to the context (continuity / universe).
    summary: bool = True
    #: Filter the lexicon to entities whose an alias appears in the child text.
    filter_present: bool = False
    #: Copy the naming translation policy when the child has none.
    #: The three relation kinds propagate it: it is an editorial choice
    #: of the series, not anachronistic material like facts.
    policy: bool = True


PROFILES: dict[RelationKind, InheritanceProfile] = {
    RelationKind.SEQUEL: InheritanceProfile(facts=True, relations=True),
    RelationKind.SAME_UNIVERSE: InheritanceProfile(facts=False, relations=False, filter_present=True),
    RelationKind.PREQUEL: InheritanceProfile(
        facts=False, relations=False, summary=False, filter_present=True
    ),
}


@dataclass
class InheritanceReport:
    """Inheritance report: what was copied, skipped or diverged (per family)."""

    related_work_id: str
    kind: RelationKind
    entities: int = 0
    aliases: int = 0
    decisions: int = 0
    facts: int = 0
    relations: int = 0
    address_rules: int = 0
    style_versions: int = 0
    skipped: int = 0
    diverged: int = 0
    summary_ref: str | None = None
    summary_version: int | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "related_work_id": self.related_work_id,
            "kind": self.kind.value,
            "entities": self.entities,
            "aliases": self.aliases,
            "decisions": self.decisions,
            "facts": self.facts,
            "relations": self.relations,
            "address_rules": self.address_rules,
            "style_versions": self.style_versions,
            "skipped": self.skipped,
            "diverged": self.diverged,
            "summary_ref": self.summary_ref,
            "summary_version": self.summary_version,
        }

    @property
    def copied(self) -> int:
        """Total of lines actually copied (all families combined)."""
        return (
            self.entities
            + self.aliases
            + self.decisions
            + self.facts
            + self.relations
            + self.address_rules
            + self.style_versions
        )


@dataclass
class InheritanceOutcome:
    """Set of the inheritance reports of a work (one entry per relation)."""

    reports: list[InheritanceReport] = field(default_factory=list)

    @property
    def copied(self) -> int:
        """Total of copied lines, all relations combined."""
        return sum(r.copied for r in self.reports)


# --- Relations: validation and declaration -------------------------------------


async def _sequence_rows(session: AsyncSession) -> list[tuple[str, str, RelationKind]]:
    rows = (
        (
            await session.execute(
                select(WorkRelationRow.work_id, WorkRelationRow.related_work_id, WorkRelationRow.kind)
            )
        )
        .all()
    )
    return [(str(w), str(r), RelationKind(str(k))) for w, r, k in rows]


def _before_edges(rows: list[tuple[str, str, RelationKind]]) -> dict[str, set[str]]:
    """Reading-order graph ("X => Y = X is read before Y") for cycle detection.

    `sequel(w, r)`: r is read before w; `prequel(w, r)`: w is read before r.
    `same_universe` carries no reading order: out of the graph.
    """
    edges: dict[str, set[str]] = {}
    for work_id, related_work_id, kind in rows:
        if kind is RelationKind.SEQUEL:
            edges.setdefault(related_work_id, set()).add(work_id)
        elif kind is RelationKind.PREQUEL:
            edges.setdefault(work_id, set()).add(related_work_id)
    return edges


def _reaches(edges: dict[str, set[str]], start: str, target: str) -> bool:
    seen: set[str] = set()
    stack = [start]
    while stack:
        node = stack.pop()
        if node == target:
            return True
        if node in seen:
            continue
        seen.add(node)
        stack.extend(edges.get(node, ()))
    return False


def _would_cycle(
    rows: list[tuple[str, str, RelationKind]], work_id: str, related_work_id: str, kind: RelationKind
) -> bool:
    """`True` if the new relation closes a reading cycle.

    Only **sequence** relations (`SEQUENCE_KINDS`) order the reading;
    `same_universe` expresses no order and never enters the graph.
    """
    if kind not in SEQUENCE_KINDS:
        return False
    a, b = (
        (related_work_id, work_id)
        if kind is RelationKind.SEQUEL
        else (work_id, related_work_id)
    )
    edges = _before_edges(rows)
    edges.setdefault(a, set()).add(b)
    return _reaches(edges, b, a)


async def validate_relation(
    session: AsyncSession,
    work_id: str,
    related_work_id: str,
    kind: RelationKind,
    *,
    child_languages: tuple[str, str] | None = None,
) -> list[str]:
    """Validate the declaration (D7); raise `RelationError` otherwise.

    Return the non-blocking warnings (different source language).
    `child_languages` = `(source, target)` allows validating **before** the child
    card creation (import in progress) - otherwise the languages come from the DB.

    An **already declared** relation (identical) is not re-validated: the
    re-ingestion replays the validation with the same parameters, and the rule
    "a single `sequel` predecessor" would contradict itself.
    """
    if work_id == related_work_id:
        raise RelationError("une œuvre ne peut pas être liée à elle-même")
    if await persist.get_work_relation(session, work_id, related_work_id, kind) is not None:
        return []
    if child_languages is None:
        child = await session.get(WorkRow, work_id)
        if child is None:
            raise RelationError(f"œuvre inconnue : {work_id}")
        child_source, child_target = child.source_language, child.target_language
    else:
        child_source, child_target = child_languages
    parent = await session.get(WorkRow, related_work_id)
    if parent is None:
        raise RelationError(f"œuvre de référence inconnue : {related_work_id}")
    if parent.archived_at is not None:
        raise RelationError(f"œuvre de référence archivée : {related_work_id}")

    warnings: list[str] = []
    if child_target != parent.target_language:
        raise RelationError(
            f"langue cible différente ({child_target} ≠ {parent.target_language}) : "
            "l'héritage du lexique exige la même cible"
        )
    if child_source != parent.source_language:
        warnings.append(f"langue source différente ({child_source} ≠ {parent.source_language})")

    rows = await _sequence_rows(session)
    if kind is RelationKind.SEQUEL:
        for w, _r, k in rows:
            if w == work_id and k is RelationKind.SEQUEL:
                raise RelationError(f"{work_id} a déjà un prédécesseur `sequel`")
    if _would_cycle(rows + [(work_id, related_work_id, kind)], work_id, related_work_id, kind):
        raise RelationError("cette relation fermerait un cycle de lecture")
    return warnings


async def declare_relation(
    session: AsyncSession, work_id: str, related_work_id: str, kind: RelationKind
) -> tuple[WorkRelation, list[str]]:
    """Validate then record the relation (idempotent) - D1/D7.

    An already declared relation is returned as is (no re-validation:
    it would contradict the "a single `sequel` predecessor" rule with itself).
    The parent's naming translation policy is copied into the child
    **only** if the latter has no local one (see
    `inherit_translation_policy`).
    """
    existing = await persist.get_work_relation(session, work_id, related_work_id, kind)
    if existing is not None:
        await inherit_translation_policy(session, existing)
        return existing, []
    warnings = await validate_relation(session, work_id, related_work_id, kind)
    relation = await persist.add_work_relation(session, work_id, related_work_id, kind)
    await inherit_translation_policy(session, relation)
    return relation, warnings


async def inherit_translation_policy(
    session: AsyncSession, relation: WorkRelation
) -> bool:
    """Copy the translation policy (names + measurements) if the child has no local choice.

    Idempotent. Rules:

    - the relation kind must allow inheritance (`PROFILES[kind].policy`);
    - an **explicit** local policy (at least one name category not
      ``auto``, a measurement not ``original`` or a time convention not
      ``auto``) is never overwritten;
    - a parent without an explicit policy transmits nothing (no misleading
      ``origin``);
    - the time convention is **local to the work**: it is never
      inherited (the child restarts on ``auto`` and resolves from its own target
      language), as the time choice is a reading setting of the work;
    - when the copy happens, ``translation_policy_origin`` carries the parent's id.

    Return ``True`` if the child policy was written, ``False`` otherwise.
    """
    if not PROFILES[relation.kind].policy:
        return False
    child = await session.get(WorkRow, relation.work_id)
    parent = await session.get(WorkRow, relation.related_work_id)
    if child is None or parent is None:
        return False
    if is_explicit(child.translation_policy):
        return False
    if not is_explicit(parent.translation_policy):
        return False
    inherited = normalize_policy(parent.translation_policy)
    # Local setting: the time convention is never copied from the
    # series. A parent whose only explicit choice is time-based therefore transmits
    # nothing (no misleading origin).
    inherited["times"] = default_times()
    if not is_explicit(inherited):
        return False
    child.translation_policy = inherited
    child.translation_policy_origin = parent.id
    # The explicit confirmation (`translation_policy_confirmed_at`) is
    # never copied: the child starts unconfirmed so that the user
    # re-reads and validates its settings. A confirmation already set on the
    # child is not reset to zero either.
    await session.flush()
    return True


async def remove_relation(
    session: AsyncSession, work_id: str, related_work_id: str, kind: RelationKind
) -> bool:
    return await persist.remove_work_relation(session, work_id, related_work_id, kind)


# --- Lexicon inheritance -------------------------------------------------------


async def _present_entity_ids(
    session: AsyncSession,
    work_id: str,
    index: AliasIndex,
    *,
    chapter_batch: int = _PRESENCE_CHAPTER_BATCH,
) -> set[str]:
    """Entities whose an alias appears in the child text, by chapter batches.

    Never a concatenation of the whole novel (web-novel scale): the matching
    runs on a batch of chapters and the results are merged - aliases
    crossing a batch boundary cannot cross it between
    two segments either (`\n` join, invariant 3).
    """
    chapter_ids = (
        (
            await session.execute(
                select(ChapterRow.id).where(ChapterRow.work_id == work_id).order_by(ChapterRow.index)
            )
        )
        .scalars()
        .all()
    )
    present: set[str] = set()
    for start in range(0, len(chapter_ids), chapter_batch):
        batch_ids = list(chapter_ids[start : start + chapter_batch])
        texts = (
            (
                await session.execute(
                    select(SegmentRow.source_text)
                    .where(SegmentRow.chapter_id.in_(batch_ids))
                    .order_by(SegmentRow.index)
                )
            )
            .scalars()
            .all()
        )
        present |= index.entities_in("\n".join(str(t) for t in texts))
    return present


async def _copy_entities(
    session: AsyncSession,
    parent: Bible,
    child_id: str,
    selected: set[str],
    report: InheritanceReport,
) -> dict[str, str]:
    """Copy the selected entities; return the parent_id -> child_id map."""
    existing_ids = set(
        (
            await session.execute(select(EntityRow.id).where(EntityRow.work_id == child_id))
        ).scalars()
    )
    id_map: dict[str, str] = {}
    created: list[tuple[EntityRow, Any]] = []
    for entity in parent.entities:
        if entity.id not in selected:
            report.skipped += 1
            continue
        child_entity_id = mint_entity_id(child_id, entity.canonical_form)
        id_map[entity.id] = child_entity_id
        if child_entity_id in existing_ids:
            report.skipped += 1
            continue
        row = EntityRow(
            id=child_entity_id,
            work_id=child_id,
            type=entity.type.value,
            canonical_form=entity.canonical_form,
            first_chapter=REVEALED_BEFORE,
            revealed_at_chapter=REVEALED_BEFORE,
            # C-2/D-8: the gender and role known from the reference work are
            # **revealed before** the heir volume (never re-decided, invariant 2).
            gender=entity.gender,
            gender_from_chapter=(
                REVEALED_BEFORE if entity.gender is not None else entity.gender_from_chapter
            ),
            role=entity.role,
            disambiguator=entity.disambiguator,
            origin_work_id=parent.work_id,
            origin_ref_id=entity.id,
        )
        session.add(row)
        created.append((row, entity))
        existing_ids.add(child_entity_id)
        report.entities += 1
    # D-4: alias links are remapped to the heir work's IDs -
    # the target must also have been copied for the link to survive.
    for row, entity in created:
        if entity.alias_of and entity.alias_of in id_map:
            row.alias_of = id_map[entity.alias_of]
            row.alias_of_from_chapter = REVEALED_BEFORE
    return id_map


async def _copy_aliases(
    session: AsyncSession, parent: Bible, id_map: dict[str, str], report: InheritanceReport
) -> None:
    child_ids = sorted(set(id_map.values()))
    rows = (
        ((await session.execute(select(AliasRow).where(AliasRow.entity_id.in_(child_ids))))).scalars().all()
        if child_ids
        else []
    )
    latest: dict[tuple[str, str], AliasRow] = {}
    max_version: dict[tuple[str, str], int] = {}
    for row in rows:
        key = (row.entity_id, row.alias_form)
        prev = latest.get(key)
        if prev is None or (int(row.version), row.id) >= (int(prev.version), prev.id):
            latest[key] = row
        max_version[key] = max(max_version.get(key, 0), int(row.version))
    for alias in parent.aliases:
        child_entity_id = id_map.get(alias.entity_id)
        if child_entity_id is None:
            continue
        key = (child_entity_id, alias.alias_form)
        existing = latest.get(key)
        if existing is not None and (
            existing.origin_ref_id == str(alias.id) or existing.auteur == "human"
        ):
            diverged = existing.auteur == "human" and existing.origin_ref_id != str(alias.id)
            if diverged:
                report.diverged += 1
            else:
                report.skipped += 1
            continue
        next_version = max_version.get(key, 0) + 1
        session.add(
            AliasRow(
                entity_id=child_entity_id,
                alias_form=alias.alias_form,
                from_chapter=None,
                to_chapter=None,
                frequency=alias.frequency,
                version=next_version,
                auteur=INHERITED_AUTHOR,
                origin_work_id=alias.origin_work_id or parent.work_id,
                origin_ref_id=str(alias.id),
            )
        )
        max_version[key] = next_version
        report.aliases += 1


async def _copy_decisions(
    session: AsyncSession, parent: Bible, id_map: dict[str, str], report: InheritanceReport
) -> None:
    child_ids = sorted(set(id_map.values()))
    rows = (
        (
            (await session.execute(select(TermDecisionRow).where(TermDecisionRow.entity_id.in_(child_ids))))
        )
        .scalars()
        .all()
        if child_ids
        else []
    )
    latest: dict[str, TermDecisionRow] = {}
    max_version: dict[str, int] = {}
    for row in rows:
        eid = row.entity_id
        prev = latest.get(eid)
        if prev is None or (int(row.version), row.id) >= (int(prev.version), prev.id):
            latest[eid] = row
        max_version[eid] = max(max_version.get(eid, 0), int(row.version))
    for decision in parent.decisions:
        child_entity_id = id_map.get(decision.entity_id)
        if child_entity_id is None:
            continue
        existing = latest.get(child_entity_id)
        if existing is not None:
            if existing.auteur == "human":
                report.diverged += 1
                continue
            if existing.origin_ref_id == str(decision.id):
                report.skipped += 1
                continue
        next_version = max_version.get(child_entity_id, 0) + 1
        session.add(
            TermDecisionRow(
                entity_id=child_entity_id,
                target_form=decision.target_form,
                strategie=decision.strategie,
                justification=decision.justification,
                valid_from_chapter=None,
                valid_to_chapter=None,
                version=next_version,
                auteur=INHERITED_AUTHOR,
                # Declared confidence of the namer (N5): copied with the decision -
                # the inherited one is never re-decided, its provenance remains
                # complete (invariant 9).
                confidence=decision.confidence,
                origin_work_id=decision.origin_work_id or parent.work_id,
                origin_ref_id=str(decision.id),
            )
        )
        max_version[child_entity_id] = next_version
        report.decisions += 1


async def _copy_facts(
    session: AsyncSession, parent: Bible, id_map: dict[str, str], report: InheritanceReport
) -> None:
    child_ids = sorted(set(id_map.values()))
    rows = (
        (
            (await session.execute(select(CharacterFactRow).where(CharacterFactRow.entity_id.in_(child_ids))))
        )
        .scalars()
        .all()
        if child_ids
        else []
    )
    seen = {(row.entity_id, row.origin_ref_id) for row in rows}
    max_version: dict[str, int] = {}
    for row in rows:
        max_version[row.entity_id] = max(max_version.get(row.entity_id, 0), int(row.version))
    for fact in parent.facts:
        child_entity_id = id_map.get(fact.entity_id)
        if child_entity_id is None:
            continue
        if (child_entity_id, str(fact.id)) in seen:
            report.skipped += 1
            continue
        next_version = max_version.get(child_entity_id, 0) + 1
        session.add(
            CharacterFactRow(
                entity_id=child_entity_id,
                fact=fact.fact,
                revealed_at_chapter=REVEALED_BEFORE,
                version=next_version,
                auteur=INHERITED_AUTHOR,
                supersedes_id=None,
                origin_work_id=fact.origin_work_id or parent.work_id,
                origin_ref_id=str(fact.id),
            )
        )
        seen.add((child_entity_id, str(fact.id)))
        max_version[child_entity_id] = next_version
        report.facts += 1


async def _copy_relations(
    session: AsyncSession, parent: Bible, id_map: dict[str, str], report: InheritanceReport
) -> None:
    child_ids = sorted(set(id_map.values()))
    rows = (
        (
            await session.execute(
                select(EntityRelationRow).where(EntityRelationRow.subject_id.in_(child_ids))
            )
        )
        .scalars()
        .all()
        if child_ids
        else []
    )
    # Last version on the child side per (subject, object, label) - same regime
    # as `_copy_decisions`: a `human` divergence is never overwritten
    # (invariant 2), and the re-copy is identified by its provenance.
    latest: dict[tuple[str, str, str], EntityRelationRow] = {}
    max_version: dict[tuple[str, str], int] = {}
    for row in rows:
        key = (row.subject_id, row.object_id, row.relation)
        prev = latest.get(key)
        if prev is None or (int(row.version), row.id) >= (int(prev.version), prev.id):
            latest[key] = row
        pair = (row.subject_id, row.object_id)
        max_version[pair] = max(max_version.get(pair, 0), int(row.version))
    # Last version on the parent side (`load_bible` exposes all revisions,
    # append-only): only the current state of the relation is inherited (D6).
    parent_latest: dict[tuple[str, str, str], EntityRelation] = {}
    for relation in parent.relations:
        key = (relation.subject_id, relation.object_id, relation.relation)
        prev_parent = parent_latest.get(key)
        if prev_parent is None or (int(relation.version), relation.id or 0) >= (
            int(prev_parent.version),
            prev_parent.id or 0,
        ):
            parent_latest[key] = relation
    for relation in parent_latest.values():
        subject = id_map.get(relation.subject_id)
        obj = id_map.get(relation.object_id)
        if subject is None or obj is None:
            continue
        source_ref = str(relation.id) if relation.id is not None else None
        key = (subject, obj, relation.relation)
        existing = latest.get(key)
        if existing is not None:
            if existing.auteur == "human":
                report.diverged += 1
                continue
            if source_ref is not None and existing.origin_ref_id == source_ref:
                report.skipped += 1
                continue
        pair = (subject, obj)
        next_version = max_version.get(pair, 0) + 1
        evidence = [
            {"c": REVEALED_BEFORE, "q": e.quote} for e in relation.evidence
        ]
        session.add(
            EntityRelationRow(
                subject_id=subject,
                object_id=obj,
                relation=relation.relation,
                evidence=json.dumps(evidence, ensure_ascii=False) if evidence else None,
                from_chapter=None,
                version=next_version,
                auteur=INHERITED_AUTHOR,
                origin_work_id=relation.origin_work_id or parent.work_id,
                origin_ref_id=source_ref,
            )
        )
        max_version[pair] = next_version
        report.relations += 1


async def _copy_address_rules(
    session: AsyncSession, parent: Bible, id_map: dict[str, str], report: InheritanceReport
) -> None:
    child_ids = sorted(set(id_map.values()))
    rows = (
        (
            (await session.execute(select(AddressRuleRow).where(AddressRuleRow.entity_a.in_(child_ids))))
        )
        .scalars()
        .all()
        if child_ids
        else []
    )
    # Last version on the child side per (entity_a, entity_b, form) - same regime
    # as `_copy_decisions`: a `human` divergence is never overwritten
    # (invariant 2), and the re-copy is identified by its provenance.
    latest: dict[tuple[str, str, str], AddressRuleRow] = {}
    max_version: dict[tuple[str, str], int] = {}
    for row in rows:
        key = (row.entity_a, row.entity_b, row.form)
        prev = latest.get(key)
        if prev is None or (int(row.version), row.id) >= (int(prev.version), prev.id):
            latest[key] = row
        pair = (row.entity_a, row.entity_b)
        max_version[pair] = max(max_version.get(pair, 0), int(row.version))
    # Last version on the parent side (`load_bible` exposes all revisions,
    # append-only): only the current state of the rule is inherited (D6).
    parent_latest: dict[tuple[str, str, str], AddressRule] = {}
    for rule in parent.address_rules:
        key = (rule.entity_a, rule.entity_b, rule.form)
        prev_parent = parent_latest.get(key)
        if prev_parent is None or (int(rule.version), rule.id or 0) >= (
            int(prev_parent.version),
            prev_parent.id or 0,
        ):
            parent_latest[key] = rule
    for rule in parent_latest.values():
        entity_a = id_map.get(rule.entity_a)
        entity_b = id_map.get(rule.entity_b)
        if entity_a is None or entity_b is None:
            continue
        source_ref = str(rule.id) if rule.id is not None else None
        key = (entity_a, entity_b, rule.form)
        existing = latest.get(key)
        if existing is not None:
            if existing.auteur == "human":
                report.diverged += 1
                continue
            if source_ref is not None and existing.origin_ref_id == source_ref:
                report.skipped += 1
                continue
        pair = (entity_a, entity_b)
        next_version = max_version.get(pair, 0) + 1
        session.add(
            AddressRuleRow(
                entity_a=entity_a,
                entity_b=entity_b,
                form=rule.form,
                from_chapter=None,
                to_chapter=None,
                version=next_version,
                auteur=INHERITED_AUTHOR,
                origin_work_id=rule.origin_work_id or parent.work_id,
                origin_ref_id=source_ref,
            )
        )
        max_version[pair] = next_version
        report.address_rules += 1


async def _copy_style_guide(
    session: AsyncSession, parent: Bible, child_id: str, report: InheritanceReport
) -> None:
    if parent.style_guide is None:
        return
    # Parent-qualified ref: two parents carrying the same version number never
    # mask each other (invariant 6: the key carries the IDs and versions).
    source_ref = f"{parent.work_id}:v{parent.style_guide.version}"
    rows = (
        (
            await session.execute(
                select(StyleGuideRow)
                .where(StyleGuideRow.work_id == child_id)
                .order_by(StyleGuideRow.version.desc())
            )
        )
        .scalars()
        .all()
    )
    # Idempotency: the copy is identified by its provenance, even when a
    # local derivation (`prepass`) or a `human` edit has stacked above.
    if any(r.origin_ref_id == source_ref for r in rows):
        report.skipped += 1
        return
    human_version = max((int(r.version) for r in rows if r.auteur == "human"), default=0)
    copied_version = max(
        (int(r.version) for r in rows if r.origin_work_id == parent.work_id), default=0
    )
    if human_version > copied_version:
        report.diverged += 1
        return
    next_version = (int(rows[0].version) if rows else 0) + 1
    session.add(
        StyleGuideRow(
            work_id=child_id,
            version=next_version,
            content=dict(parent.style_guide.content),
            auteur=INHERITED_AUTHOR,
            origin_work_id=parent.work_id,
            origin_ref_id=source_ref,
        )
    )
    report.style_versions += 1


async def inherit_bible(
    session: AsyncSession,
    relation: WorkRelation,
) -> InheritanceReport:
    """Copy the parent's lexicon to the child according to the relation profile.

    Idempotent: an already copied line (same `origin_ref_id`) is skipped; a
    local divergence (`auteur="human"`) is respected and counted. `flush` at
    the end of the copy - the lines are visible in the current transaction;
    it is the caller that commits, **after** the invalidation of stale chapters
    (invariant 6: copy and invalidation in the same transaction).
    """
    child_id, parent_id = relation.work_id, relation.related_work_id
    profile = PROFILES[relation.kind]
    parent = await persist.load_bible(session, parent_id)
    if parent is None:
        raise InheritanceError(f"bible du parent introuvable : {parent_id}")

    report = InheritanceReport(related_work_id=parent_id, kind=relation.kind)
    selected = {e.id for e in parent.entities}
    if profile.filter_present:
        index = AliasIndex([(a.alias_form, a.entity_id) for a in parent.aliases])
        selected &= await _present_entity_ids(session, child_id, index)

    id_map = await _copy_entities(session, parent, child_id, selected, report)
    await _copy_aliases(session, parent, id_map, report)
    await _copy_decisions(session, parent, id_map, report)
    if profile.facts:
        await _copy_facts(session, parent, id_map, report)
    if profile.relations:
        await _copy_relations(session, parent, id_map, report)
    if profile.address:
        await _copy_address_rules(session, parent, id_map, report)
    if profile.style:
        await _copy_style_guide(session, parent, child_id, report)

    if profile.summary:
        for summary in parent.summaries:
            if summary.scope == "work" and summary.ref_id == parent_id:
                report.summary_ref = summary.ref_id
                report.summary_version = summary.version
                break

    await session.flush()
    return report


async def refresh_inheritance(session: AsyncSession, work_id: str) -> InheritanceOutcome:
    """Propagate the parent's versions not yet inherited toward `work_id` (D6).

    Replays `inherit_bible` for each declared relation (idempotent); then
    `refresh_and_invalidate` (or `invalidate_context_change`) marks stale the
    stale chapters - without condition on the number of copied lines.
    """
    outcome = InheritanceOutcome()
    relations = await persist.list_work_relations(session, work_id)
    for relation in relations:
        # A parental policy published after the declaration propagates on the
        # explicit refresh, without ever overwriting a local choice.
        await inherit_translation_policy(session, relation)
        report = await inherit_bible(session, relation)
        outcome.reports.append(report)
    return outcome


async def invalidate_context_change(
    session: AsyncSession, work_id: str, settings: Any
) -> list[int]:
    """Recompute the fingerprints and mark stale the stale chapters (invariant 6).

    To call after **any** effective context change - inherited copy,
    read-through summary appeared or updated, relation added or removed - and
    not only after a copy of lines: the reference work's summary
    enters the `context_hash` without ever being copied.
    """
    from factory.audit.invalidation import invalidate_stale
    from factory.llm.config_store import effective_models

    models = await effective_models(session)
    bible = await persist.load_bible(session, work_id)
    if bible is None:
        return []
    alias_index = AliasIndex([(a.alias_form, a.entity_id) for a in bible.aliases])
    return [
        int(i)
        for i in await invalidate_stale(
            session,
            work_id,
            bible,
            alias_index,
            models.get("translator"),
            settings.prompts_version,
        )
    ]


async def refresh_and_invalidate(
    session: AsyncSession, work_id: str, settings: Any
) -> tuple[InheritanceOutcome, list[int]]:
    """`refresh_inheritance` then systematic invalidation (webui/CLI shared routine).

    Invalidation does not depend on the number of copied lines: a change of the
    parent's summary (read through) alone must mark stale the chapters.
    """
    outcome = await refresh_inheritance(session, work_id)
    stale = await invalidate_context_change(session, work_id, settings)
    return outcome, stale
