"""Héritage inter-œuvres : relations de série et copie de bible (invariants 1/6/9).

Une œuvre peut être déclarée `sequel` (suite directe), `same_universe` (même
univers, pas une suite) ou `prequel` d'une œuvre existante — table
`work_relations`. Deux régimes distincts :

- **relations** : déclaration validée (jamais d'auto-lien, acyclicité de la
  chaîne de lecture, langue cible identique) puis persistance idempotente ;
- **héritage du lexique** : **copie matérielle** des familles de bible du parent
  vers l'enfant (`auteur="inherited"`, provenance `origin_work_id` /
  `origin_ref_id`) — le scoping par œuvre est préservé, chaque tome peut
  diverger localement, l'invalidation reste locale (invariant 6). Les
  **résumés**, eux, sont lus à travers (jamais copiés) : `persist.load_bible`
  sert le résumé de l'œuvre précédente au contexte de traduction
  (`prior_summary` / `prior_kind`).

Profils (`PROFILES`) : une préquelle n'hérite ni faits ni résumé
(anachroniques) ; `same_universe` n'hérite par défaut ni faits ni relations
(anti-spoiler) et limite le lexique aux entités réellement présentes dans le
texte de l'enfant.

Propagation (invariant 6) : `refresh_inheritance` reprend les versions du
parent non encore héritées. Une ligne **divergée localement** (édition
`human` plus récente que la dernière copie) n'est jamais écrasée — la
divergence est assumée et comptée dans le rapport d'héritage. L'invalidation
des chapitres périmés passe par `refresh_and_invalidate` / `invalidate_context_change`
(webui et CLI partagent la même routine) — elle ne dépend pas du nombre de
lignes copiées : le résumé lu à travers entre pourtant dans le `context_hash`.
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

#: Convention « déjà révélé avant cette œuvre » (D4) : index de chapitre `0`.
#: `_facts_a_date` et `_evidence_a_date` filtrent `révélé <= chapitre courant` :
#  `0` est donc visible dès le chapitre 1 de l'enfant, sans re-basage.
REVEALED_BEFORE = 0

#: Étiquette de provenance des lignes copiées (`auteur`, invariants 2/9).
INHERITED_AUTHOR = "inherited"

#: Taille d'un lot de chapitres pour le filtre de présence (jamais le roman
#: entier en mémoire — R7, échelle web-novel).
_PRESENCE_CHAPTER_BATCH = 200


class RelationError(ValueError):
    """Déclaration de relation refusée (auto-lien, cycle, langue cible…)."""


class InheritanceError(ValueError):
    """Héritage impossible (parent absent, œuvre inconnue…)."""


@dataclass(frozen=True)
class InheritanceProfile:
    """Ce qu'une nature de relation autorise à hériter (D3)."""

    facts: bool = False
    relations: bool = False
    address: bool = True
    style: bool = True
    #: Résumé de l'œuvre précédente servi au contexte (continuité / univers).
    summary: bool = True
    #: Filtre le lexique aux entités dont un alias apparaît dans le texte enfant.
    filter_present: bool = False
    #: Copie la politique de traduction des noms quand l'enfant n'en a pas.
    #: Les trois natures de relation la propagent : c'est un choix editorial
    #: de serie, pas une matiere anachronique comme les faits.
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
    """Rapport d'héritage : ce qui a été copié, sauté ou divergé (par famille)."""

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
        """Total des lignes effectivement copiées (toutes familles confondues)."""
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
    """Ensemble des rapports d'héritage d'une œuvre (une entrée par relation)."""

    reports: list[InheritanceReport] = field(default_factory=list)

    @property
    def copied(self) -> int:
        """Total des lignes copiées, toutes relations confondues."""
        return sum(r.copied for r in self.reports)


# --- Relations : validation et déclaration -------------------------------------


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
    """Graphe « lit avant » (X ⇒ Y = X se lit avant Y) pour la détection de cycle.

    `sequel(w, r)` : r se lit avant w ; `prequel(w, r)` : w se lit avant r.
    `same_universe` ne porte aucun ordre de lecture : hors graphe.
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
    """`True` si la nouvelle relation ferme un cycle de lecture.

    Seules les relations de **séquence** (`SEQUENCE_KINDS`) ordonnent la lecture ;
    `same_universe` n'exprime aucun ordre et n'entre jamais dans le graphe.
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
    """Valide la déclaration (D7) ; lève `RelationError` sinon.

    Retourne les avertissements non bloquants (langue source différente).
    `child_languages` = `(source, cible)` permet de valider **avant** la création
    de la fiche enfant (import en cours) — sinon les langues viennent de la base.

    Une relation **déjà déclarée** (identique) n'est pas re-validée : la
    re-ingestion rejoue la validation avec les mêmes paramètres, et la règle
    « un seul prédécesseur `sequel` » se contredirait avec elle-même.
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
    """Valide puis enregistre la relation (idempotent) — D1/D7.

    Une relation déjà déclarée est retournée telle quelle (pas de re-validation :
    elle contredirait la règle « un seul prédécesseur `sequel` » avec elle-même).
    La politique de traduction des noms du parent est copiée dans l'enfant
    **seulement** si celui-ci n'en a pas de locale (voir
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
    """Copie la politique de traduction (noms + mesures) si l'enfant n'a pas de choix local.

    Idempotent. Regles :

    - la nature de la relation doit autoriser l'heritage (`PROFILES[kind].policy`) ;
    - une politique locale **explicite** (au moins une categorie de noms non
      ``auto``, une mesure non ``original`` ou une convention horaire non
      ``auto``) n'est jamais ecrasee ;
    - un parent sans politique explicite ne transmet rien (pas d'``origin``
      trompeur) ;
    - la convention horaire est **locale a l'oeuvre** : elle n'est jamais
      heritee (l'enfant repart sur ``auto`` et resout depuis sa propre langue
      cible), comme le choix horaire est un reglage de lecture de l'oeuvre ;
    - quand la copie a lieu, ``translation_policy_origin`` porte l'id du parent.

    Retourne ``True`` si la politique enfant a ete ecrite, ``False`` sinon.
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
    # Reglage local : la convention horaire n'est jamais copiee depuis la
    # serie. Un parent dont le seul choix explicite est horaire ne transmet
    # donc rien (pas d'origin trompeur).
    inherited["times"] = default_times()
    if not is_explicit(inherited):
        return False
    child.translation_policy = inherited
    child.translation_policy_origin = parent.id
    # La confirmation explicite (`translation_policy_confirmed_at`) n'est
    # jamais copiee : l'enfant demarre non confirme pour que l'utilisateur
    # relise et valide ses reglages. On ne remet pas non plus a zero une
    # confirmation deja posee sur l'enfant.
    await session.flush()
    return True


async def remove_relation(
    session: AsyncSession, work_id: str, related_work_id: str, kind: RelationKind
) -> bool:
    return await persist.remove_work_relation(session, work_id, related_work_id, kind)


# --- Héritage du lexique -------------------------------------------------------


async def _present_entity_ids(
    session: AsyncSession,
    work_id: str,
    index: AliasIndex,
    *,
    chapter_batch: int = _PRESENCE_CHAPTER_BATCH,
) -> set[str]:
    """Entités dont un alias apparaît dans le texte enfant, par lots de chapitres.

    Jamais de concaténation du roman entier (échelle web-novel) : le matching
    tourne sur un lot de chapitres et les résultats sont réunis — les alias
    franchissant une frontière de lot ne peuvent pas plus la franchir entre
    deux segments (jointure `\n`, invariant 3).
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
    """Copie les entités sélectionnées ; renvoie la carte parent_id → child_id."""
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
            # C-2/D-8 : le genre et le rôle connus de l'œuvre de référence sont
            # **révélés avant** le tome héritier (jamais re-tranchés, invariant 2).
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
    # D-4 : les liens d'alias sont remappés sur les IDs de l'œuvre héritière —
    # la cible doit elle aussi avoir été copiée pour que le lien survive.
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
                # Confiance déclarée du namer (N5) : copiée avec la décision —
                # l'héritée n'est jamais re-tranchée, sa provenance reste
                # complète (invariant 9).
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
    # Dernière version côté enfant par (subject, object, libellé) — même régime
    # que `_copy_decisions` : une divergence `human` n'est jamais écrasée
    # (invariant 2), et la re-copie est repérée par sa provenance.
    latest: dict[tuple[str, str, str], EntityRelationRow] = {}
    max_version: dict[tuple[str, str], int] = {}
    for row in rows:
        key = (row.subject_id, row.object_id, row.relation)
        prev = latest.get(key)
        if prev is None or (int(row.version), row.id) >= (int(prev.version), prev.id):
            latest[key] = row
        pair = (row.subject_id, row.object_id)
        max_version[pair] = max(max_version.get(pair, 0), int(row.version))
    # Dernière version côté parent (`load_bible` expose toutes les révisions,
    # append-only) : seul l'état courant de la relation est hérité (D6).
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
    # Dernière version côté enfant par (entity_a, entity_b, form) — même régime
    # que `_copy_decisions` : une divergence `human` n'est jamais écrasée
    # (invariant 2), et la re-copie est repérée par sa provenance.
    latest: dict[tuple[str, str, str], AddressRuleRow] = {}
    max_version: dict[tuple[str, str], int] = {}
    for row in rows:
        key = (row.entity_a, row.entity_b, row.form)
        prev = latest.get(key)
        if prev is None or (int(row.version), row.id) >= (int(prev.version), prev.id):
            latest[key] = row
        pair = (row.entity_a, row.entity_b)
        max_version[pair] = max(max_version.get(pair, 0), int(row.version))
    # Dernière version côté parent (`load_bible` expose toutes les révisions,
    # append-only) : seul l'état courant de la règle est hérité (D6).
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
    # Réf parent-qualifiée : deux parents porteurs du même numéro de version ne
    # se masquent jamais (invariant 6 : la clé porte les IDs et versions).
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
    # Idempotence : la copie est repérée par sa provenance, même quand une
    # dérivation locale (`prepass`) ou une édition `human` s'est empilée au-dessus.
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
    """Copie le lexique du parent vers l'enfant selon le profil de la relation.

    Idempotent : une ligne déjà copiée (même `origin_ref_id`) est sautée ; une
    divergence locale (`auteur="human"`) est respectée et comptée. `flush` en
    fin de copie — les lignes sont visibles dans la transaction courante ;
    c'est l'appelant qui commit, **après** l'invalidation des chapitres périmés
    (invariant 6 : copie et invalidation dans la même transaction).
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
    """Propage les versions du parent non encore héritées vers `work_id` (D6).

    Rejoue `inherit_bible` pour chaque relation déclarée (idempotent) ; puis
    `refresh_and_invalidate` (ou `invalidate_context_change`) marque stale les
    chapitres périmés — sans condition sur le nombre de lignes copiées.
    """
    outcome = InheritanceOutcome()
    relations = await persist.list_work_relations(session, work_id)
    for relation in relations:
        # Une politique parentale publiee apres la declaration se propage sur la
        # reprise explicite, sans jamais ecraser un choix local.
        await inherit_translation_policy(session, relation)
        report = await inherit_bible(session, relation)
        outcome.reports.append(report)
    return outcome


async def invalidate_context_change(
    session: AsyncSession, work_id: str, settings: Any
) -> list[int]:
    """Recalcule les empreintes et marque stale les chapitres périmés (invariant 6).

    À appeler après **tout** changement de contexte effectif — copie héritée,
    résumé lu à travers apparu ou mis à jour, relation ajoutée ou retirée — et
    pas seulement après une copie de lignes : le résumé de l'œuvre de référence
    entre dans le `context_hash` sans jamais être copié.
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
    """`refresh_inheritance` puis invalidation systématique (routine partagée webui/CLI).

    L'invalidation ne dépend pas du nombre de lignes copiées : un changement de
    résumé du parent (lu à travers) seul doit marquer stale les chapitres.
    """
    outcome = await refresh_inheritance(session, work_id)
    stale = await invalidate_context_change(session, work_id, settings)
    return outcome, stale
