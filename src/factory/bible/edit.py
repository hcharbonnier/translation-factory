"""Édition humaine de la bible (invariants 2/6/9).

- Append-only : chaque édition insère une nouvelle ligne (décision de terminologie
  ou famille `alias` / `fact` / `address-rules` / `relations` / `style`) — jamais
  d'écrasement. `auteur="human"` porte la provenance ;
- Verrou optimiste : `expected_version` doit valoir la version courante de la
  ligne/famille éditée, sinon `VersionConflict` (deux éditeurs simultanés) ;
- Invalidation : `invalidate_stale` (M4) après la nouvelle version, ou aperçu
  d'impact **sans écriture** (`impact_preview`) avant validation.

Régime par famille (W6, rapport de parité §4.3) :

- **alias** : versionné par (entité, forme) ; édition = nouvelle ligne pour la
  même forme (bornes de chapitres) ; une forme nouvelle s'ajoute, une forme
  retirée borne sa validité (`to_chapter`). Les lignes `human` survivent à la
  re-dérivation du pré-passe ;
- **faits** : versionné par entité (compteur 1..n) ; édition = nouvelle ligne
  qui **remplace** l'ancienne (`supersedes_id`) ;
- **matrice d'appel** : versionnée par couple (plages disjointes) ; édition =
  nouvelle ligne du couple (`version = max + 1`) qui prévaut sur la plage
  chevauchante ;
- **relations** : versionnée par (sujet, objet, libellé) ; l'édition révise les
  preuves et la datation ; un libellé nouveau est une évolution (POST), jamais
  une réécriture de l'historique ;
- **genre** (C-5) : append-only par marqueur de personne `auteur="human"` (le
  régime à date en dérive) ; la colonne de régime courant suit ; une
  re-dérivation du pré-passe ne l'écrase jamais ;
- **guide de style** : versionné par œuvre ; édition = nouvelle version.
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

# La confiance déclarée (N5, migration 0020) fait partie du diff : une version
# héritée/éditée ne la perd jamais de vue.
DIFF_FIELDS = (
    "target_form",
    "strategie",
    "justification",
    "valid_from_chapter",
    "valid_to_chapter",
    "confidence",
)


class VersionConflict(Exception):
    """Verrou optimiste : la version attendue n'est pas la version courante."""


class EntityNotFound(Exception):
    pass


class RowNotFound(Exception):
    """Ligne de famille introuvable (alias, fait, règle d'appel, relation)."""


class InvalidEdit(Exception):
    """Édition refusée (champ immuable, famille incohérente)."""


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


# ------------------------------------------------------------ propositions (N6)
#
# Ratification en masse des propositions du namer (écran Bible). Le namer
# propose et justifie (D-N3) : ses décisions courantes (`auteur="namer"`) sont
# les propositions de l'œuvre. Les « appliquer » écrit une version v+1
# `auteur="human"` **à l'identique** (forme, stratégie, justification,
# bornes) — la confiance n'est pas copiée (NULL pour une édition humaine, N5).
# Une décision ratifiée n'est jamais re-tranchée (D-N8) et ne peut plus être
# corrigée par la revue : c'est le sens de l'action.


def proposal_snapshot(bible: Bible, entity_ids: list[str] | None = None) -> list[TermDecision]:
    """Propositions namer **courantes** (D-N3), tri stable par ID d'entité.

    `entity_ids` restreint le périmètre (sinon : toutes les propositions de
    l'œuvre) ; une entité absente de la bible ou dont la décision courante
    n'est pas une proposition namer est ignorée — le périmètre réel est
    exactement ce qui sera ratifiable, l'appelant l'affiche.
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
    """Aperçu de la ratification : périmètre + impact, **sans écriture**.

    La ratification ne change ni la forme ni le texte rendu — seule la
    version de chaque décision avance (v+1, `auteur="human"`) : l'empreinte
    change pour tout chapitre mentionnant une entité ratifiée, comme pour une
    édition (invariant 6). Aucun bump global au-delà du max des v+1.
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
    """Ratifie les propositions courantes : v+1 `auteur="human"` par entité.

    Verrou optimiste **par entité**, ancré sur ce que l'utilisateur a
    **prévisualisé** : `expected_versions` porte les versions renvoyées par
    l'aperçu (`proposals_preview`) — une proposition absente de l'aperçu ou
    dont la version a bougé depuis (édition concurrente, correction du
    conseil, job de nommage en cours) est écartée (`skipped`), jamais un
    échec global et jamais ratifiée à l'insu du relecteur. Sans
    `expected_versions` (appel programmatique), le verrou retombe sur le
    snapshot courant ; une carte **vide** (`{}`) ratifie rien — tout ce
    qui existe sans avoir été prévisualisé est écarté. Retour
    `(appliquées, écartées, impact)` ; l'invalidation suit le chemin partagé
    `_apply_edit` (invariant 6).
    """
    selection = proposal_snapshot(bible, entity_ids)
    expected = expected_versions
    applied = 0
    skipped = 0
    if expected is not None:
        # Prévisualisée mais plus proposition namer : écartée sans écriture.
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
    """Fin d'édition partagée : rechargement + invalidation (invariant 6)."""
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
    """Ajoute une forme d'alias (append-only, `version = max + 1` pour la forme)."""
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
    """Édition d'un alias : nouvelle ligne pour la même forme (append-only).

    Verrou optimiste sur la **dernière version de la forme** : rééditer une ligne
    obsolète (une version plus récente existe) est refusé (409). La forme est
    immuable : une forme nouvelle s'ajoute (`add_alias`), une forme retirée borne
    sa validité (`to_chapter`).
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
    """Édition humaine du genre (C-5) : **décision**, jamais re-tranchée.

    Append-only : un marqueur de personne `auteur="human"` porte la décision —
    le régime à date en dérive (`models.bible.gender_at_date`) — et la colonne
    de régime courant de l'entité est alignée pour l'affichage. Une re-dérivation
    du pré-passe ne l'écrase pas (garde des marqueurs humains,
    `prepass.reduce.persist_entities`). `gender=None` (ou `unknown`) efface le
    régime : non décidé, jamais deviné.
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
    """Ajoute un fait (append-only, versionné par entité comme le pré-passe)."""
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
    """Édition d'un fait : nouvelle ligne qui **remplace** l'ancienne (append-only)."""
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
    """Ajoute une règle d'appel (couple `entity_a` → `entity_b`, append-only)."""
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
    """Édition d'une plage d'appel : nouvelle ligne du couple (append-only).

    La nouvelle version prévaut sur la plage chevauchante (assemblage : une
    seule règle par couple et par chapitre).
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
    """Ajoute une relation (append-only, versionnée par (sujet, objet, libellé)).

    Un libellé nouveau coexiste avec les libellés antérieurs (évolution datée),
    jamais une réécriture de l'historique (invariant 9).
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
    """Révision d'une relation (preuves, datation) : nouvelle version du libellé.

    Le libellé est immuable sur une révision : un libellé nouveau est une
    évolution (`add_relation`), datée — deux libellés successifs coexistent.
    Verrou optimiste sur la **dernière version du libellé**.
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
    """Nouvelle version du guide de style (append-only, versionnée par œuvre)."""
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
