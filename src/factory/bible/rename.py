"""Migration des bibles « identité » : re-nommage des non-décisions (N7).

Les bibles gelées avant N1 portent des replis `auteur="nomenclature"`,
stratégie « identité » — des **non-décisions** persistées puis appliquées comme
terminologie obligatoire (invariant 2). Cette migration les corrige à la
demande, idempotente et append-only :

1. `rename_preview` : sélection des décisions identité **courantes** et
   aperçu d'impact **sans écriture** (même mécanique que
   `bible.edit.impact_preview`, invariants 2/6) ;
2. `run_rename` : le namer re-tranche chaque entité en **v+1**
   (`rename_entities`, l'historique reste, D-N8), la revue ciblée
   (relecteur → conseil, routage par risque N3) relit **ces décisions
   seules**, puis `invalidate_stale` marque les chapitres dépendants.

Sécurité de la sélection : `load_bible` ne relit qu'une décision par entité —
la **dernière version**. Une entité déjà re-tranchée (`namer`, `council`,
`human` ou `inherited`) n'est jamais re-sélectionnée (D-N8) : la commande est
idempotente par construction, un re-jeu ne re-paie que ce qui reste.

Périmètres (N6) : `identity` migre les replis historiques ci-dessus ;
`undecided` nomme les entités **sans décision courante** — l'action en masse
« relancer le nommage sur les non décidées » de l'écran Bible. Même chaîne
(namer → revue ciblée → invalidation), même idempotence : une entité nommée
sort du périmètre au re-jeu, une entité `human`/`inherited` (décidée) n'y
entre jamais (D-N8).
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from factory.audit.invalidation import find_stale_chapters, invalidate_stale
from factory.bible.edit import alias_index_of
from factory.config import Settings
from factory.db import persist
from factory.db.orm import Segment
from factory.llm.client import LlmGateway
from factory.llm.config_store import effective_models
from factory.llm.roles import ModelsConfig
from factory.models.bible import Bible
from factory.models.bible import Entity as BibleEntity
from factory.models.bible import TermDecision as TermDecisionModel
from factory.models.ir import Work
from factory.orchestration.errors import NamingIncomplete
from factory.prepass import naming as naming_mod
from factory.prepass import nomenclature as nomenclature_mod
from factory.prepass import review as review_mod
from factory.prepass.reduce import ResolvedEntity

#: Périmètres du re-nommage (N6) : `identity` = replis « identité » courants
#: (N7) ; `undecided` = entités sans décision courante. Le paramètre vit dans
#: les options du job (`params.scope`) et l'aperçu web (`?scope=`).
RENAME_SCOPES: tuple[str, ...] = ("identity", "undecided")

#: Couple sélection : la décision courante (`identity`) ou `None` (`undecided`
#: — l'entité n'a aucune décision, c'est ce que le run vient combler).
ScopePair = tuple[TermDecisionModel | None, BibleEntity]


def _validate_scope(scope: str) -> None:
    """Un périmètre inconnu ne retombe jamais silencieusement sur `identity`."""
    if scope not in RENAME_SCOPES:
        raise ValueError(f"périmètre de re-nommage inconnu : {scope}")


@dataclass(frozen=True)
class RenamePreview:
    """Aperçu du re-nommage : sélection + impact, **sans écriture** (N7.4)."""

    work_id: str
    #: Entités « identité » courantes (décision de repli à re-trancher)
    selected: int
    #: `{entity_id, canonical_form, target_form, version}` par entité sélectionnée
    entities: list[dict[str, Any]] = field(default_factory=list)
    #: Chapitres traduits dont l'empreinte changerait (borne haute, N7.4)
    chapter_count: int = 0
    segment_count: int = 0
    stale_chapters: list[int] = field(default_factory=list)


@dataclass
class RenameResult:
    """Bilan du re-nommage (jobs `rename`, CLI, webui)."""

    work_id: str
    #: Entités « identité » sélectionnées avant le run
    selected: int
    #: Version de bible agrégée **après** le run (max des versions vivantes)
    bible_version: int = 0
    #: Entités re-tranchées par le namer (v+1 écrites)
    renamed: int = 0
    #: Entités du périmètre laissées en l'état : namer muet ou forme écartée
    not_renamed: int = 0
    #: Corrections du conseil sur la revue ciblée
    corrections: int = 0
    remaining_collisions: int = 0
    remaining_composite_issues: int = 0
    #: Chapitres marqués `stale` (file de re-traduction, invariant 6)
    stale_chapters: list[int] = field(default_factory=list)
    segment_count: int = 0
    #: Dégradations visibles (A-8/D-Q9) : rien ne se dégrade en silence
    degradations: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        """Bilan sérialisable (`jobs.result`, identique CLI/webui)."""
        return {
            "work_id": self.work_id,
            "selected": self.selected,
            "bible_version": self.bible_version,
            "renamed": self.renamed,
            "not_renamed": self.not_renamed,
            "corrections": self.corrections,
            "remaining_collisions": self.remaining_collisions,
            "remaining_composite_issues": self.remaining_composite_issues,
            "stale_chapters": len(self.stale_chapters),
            "stale_sample": self.stale_chapters[:10],
            "segment_count": self.segment_count,
            "degradations": self.degradations,
        }


def identity_selection(bible: Bible) -> list[tuple[TermDecisionModel, BibleEntity]]:
    """Décisions « identité » de repli **courantes** (N7.1, D-N1/D-N8).

    `load_bible` ne relit par entité que la décision de plus haute version : le
    critère « dernière version » est porté par le chargeur, pas par une requête
    dédiée — une décision `human`, `inherited`, `namer` ou `council` plus
    récente exclut l'entité du re-nommage (jamais re-tranchée). Tri stable par
    ID d'entité (invariant 1).
    """
    entities = {e.id: e for e in bible.entities}
    out: list[tuple[TermDecisionModel, BibleEntity]] = []
    for d in bible.decisions:
        if d.auteur != "nomenclature" or d.strategie != nomenclature_mod.IDENTITY_STRATEGY:
            continue
        entity = entities.get(d.entity_id)
        if entity is not None:
            out.append((d, entity))
    return sorted(out, key=lambda pair: pair[0].entity_id)


def undecided_selection(bible: Bible) -> list[BibleEntity]:
    """Entités **sans décision courante** (N6, « relancer le nommage »).

    `load_bible` n'expose qu'une décision par entité (la dernière version) :
    les absentes de `bible.decisions` sont les non décidées — une entité
    `human`, `inherited`, `namer`, `council` ou mécanique est décidée et
    n'entre jamais dans ce périmètre (D-N8). Tri stable par ID (invariant 1).
    """
    decided = {d.entity_id for d in bible.decisions}
    return sorted(
        (e for e in bible.entities if e.id not in decided),
        key=lambda e: e.id,
    )


def scope_selection(
    bible: Bible,
    scope: str,
    *,
    entity_ids: set[str] | None = None,
) -> list[ScopePair]:
    """Sélection courante du périmètre demandé (source de vérité : `load_bible`).

    `entity_ids` borne la sélection à un sous-ensemble (routage automatique des
    entités delta en fin de traduction) sans changer les périmètres publics :
    `None` conserve le comportement historique des jobs manuels.
    """
    _validate_scope(scope)
    if scope == "identity":
        selection: list[ScopePair] = list(identity_selection(bible))
    else:
        selection = [(None, e) for e in undecided_selection(bible)]
    if entity_ids is not None:
        selection = [(d, e) for d, e in selection if e.id in entity_ids]
    return selection


def _simulated_bible(bible: Bible, selection: list[ScopePair]) -> Bible:
    """Bible simulée au pire cas (aperçu, N7.4/N6) — sans écriture.

    `identity` : les formes cibles ne sont pas encore connues (le namer
    décide) — les entités du périmètre deviennent « non décidées » au rendu
    (« (non décidé) », `assembler._block_entities`), et le pré-bump de version
    (même mécanique que `edit._with_decision`) fait bifurquer l'empreinte
    pour tout chapitre mentionnant une entité sélectionnée : la borne est
    conservatrice, l'invalidation réelle (après écriture) reste exacte.

    `undecided` : la v1 à venir est simulée par une décision **de placeholder**
    (forme canonique, seule matière neutre disponible sans le namer) — le
    rendu quitte « (non décidé) » et la ref d'entité passe `v: 0 → 1`
    (`assembler`), donc tout chapitre mentionnant une entité sélectionnée est
    compté ; les autres ne le sont pas (la version de bible ne bouge pas tant
    qu'une décision existe déjà ailleurs ; une bible vierge passe 0 → 1).
    """
    modified = bible.model_copy(deep=True)
    if any(d is None for d, _ in selection):
        # `undecided` : v1 de placeholder (forme canonique, matière neutre
        # sans le namer) — l'ID de simulation ne quitte jamais ce calcul.
        placeholders = [
            TermDecisionModel(
                id=f"sim:{entity.id}",
                entity_id=entity.id,
                target_form=entity.canonical_form,
                strategie="keep",
                justification="",
                version=1,
                auteur="namer",
            )
            for _d, entity in selection
        ]
        modified.decisions = list(modified.decisions) + placeholders
        modified.version = max(bible.version, 1)
        return modified
    selected_ids = {d.entity_id for d, _ in selection if d is not None}
    modified.decisions = [
        d for d in modified.decisions if d.entity_id not in selected_ids
    ]
    modified.version = max(
        bible.version, max((d.version for d, _ in selection if d is not None), default=0) + 1
    )
    return modified


async def _segment_count(session: AsyncSession, work_id: str, chapters: list[int]) -> int:
    """Nombre de segments des chapitres listés (même requête que `edit.py`)."""
    if not chapters:
        return 0
    chapter_ids = [f"{work_id}.c{index:04d}" for index in chapters]
    count = (
        await session.execute(select(func.count(Segment.id)).where(Segment.chapter_id.in_(chapter_ids)))
    ).scalar_one()
    return int(count)


def _resolved_scope(
    bible: Bible, selection: list[ScopePair]
) -> list[ResolvedEntity]:
    """Reconstruit les `ResolvedEntity` du périmètre depuis la bible agrégée.

    Le nommage habituel part d'entités fraîchement réduites ; la migration doit
    repartir de la base. `frequency` vaut la fréquence de l'alias le plus
    fréquent de l'entité — proxy observable de la fréquence de chapitres (la
    valeur exacte n'est pas persistée par entité) : elle n'ordonne que les
    lots, de façon déterministe (invariant 1). Les plages de chapitres par
    forme ne sont pas conservées en base : chaque alias est daté de son
    `from_chapter`, la table d'alias est le Matching exact (invariant 3) et les
    occurrences réelles sont recalculées par le namer.
    """
    by_entity: dict[str, list[str]] = {}
    frequency: dict[str, int] = {}
    for a in bible.aliases:
        forms = by_entity.setdefault(a.entity_id, [])
        if a.alias_form not in forms:
            forms.append(a.alias_form)
        frequency[a.entity_id] = max(frequency.get(a.entity_id, 0), a.frequency)
    out: list[ResolvedEntity] = []
    for _d, entity in selection:
        first = entity.first_chapter or 1
        forms = by_entity.get(entity.id) or [entity.canonical_form]
        out.append(
            ResolvedEntity(
                canonical_form=entity.canonical_form,
                type=entity.type,
                first_chapter=first,
                revealed_at_chapter=entity.revealed_at_chapter or first,
                frequency=frequency.get(entity.id, 1),
                chapters=[first],
                aliases={form: [first] for form in forms},
            )
        )
    return sorted(out, key=lambda e: (-e.frequency, e.canonical_form))


def _retained_forms(bible: Bible, selected_ids: set[str]) -> dict[str, str]:
    """Formes cibles déjà prises par les entités **hors périmètre** (N7.2).

    Ces formes bornent la cohérence du namer (en-tête « décisions déjà
    arrêtées ») et excluent les collisions ; les formes du périmètre sont
    remplacées, elles ne comptent pas comme prises. La justification de repli
    « identité » n'est jamais présentée au namer (biais d'acquiescence, D-N5).
    """
    return {
        d.target_form: d.strategie or ""
        for d in bible.decisions
        if d.entity_id not in selected_ids
    }


async def rename_preview(
    session: AsyncSession, work_id: str, settings: Settings, *, scope: str = "identity"
) -> RenamePreview | None:
    """Aperçu du re-nommage : sélection + impact, **sans écriture** (N7.4/N6).

    Retourne `None` si l'œuvre est introuvable. L'impact est la **borne haute**
    des chapitres/segments qui passeraient `stale` : les nouvelles formes sont
    inconnues avant le namer, la simulation (`_simulated_bible`) retire les
    décisions identité (`identity`) ou ajoute les v1 de placeholder
    (`undecided`) et pré-bump la version de bible.
    """
    _validate_scope(scope)
    bible = await persist.load_bible(session, work_id)
    if bible is None:
        return None
    selection = scope_selection(bible, scope)
    if not selection:
        return RenamePreview(work_id=work_id, selected=0)
    translator_cfg = (await effective_models(session)).get("translator")
    modified = _simulated_bible(bible, selection)
    stale = await find_stale_chapters(
        session, work_id, modified, alias_index_of(bible), translator_cfg, settings.prompts_version
    )
    return RenamePreview(
        work_id=work_id,
        selected=len(selection),
        entities=[
            {
                "entity_id": entity.id,
                "canonical_form": entity.canonical_form,
                "target_form": d.target_form if d is not None else None,
                "version": d.version if d is not None else 0,
            }
            for d, entity in selection
        ],
        chapter_count=len(stale),
        segment_count=await _segment_count(session, work_id, stale),
        stale_chapters=stale,
    )


async def run_rename(
    session: AsyncSession,
    session_factory: async_sessionmaker[AsyncSession] | None,
    work: Work,
    gateway: LlmGateway,
    settings: Settings,
    models: ModelsConfig,
    *,
    invalidate: bool = True,
    scope: str = "identity",
    entity_ids: set[str] | None = None,
    checkpoint: Callable[[], Awaitable[None]] | None = None,
    progress: Callable[[dict[str, Any]], Awaitable[None]] | None = None,
    concurrency: int | None = None,
    resolve_collisions: bool = False,
) -> RenameResult:
    """Re-nommage complet (N7.2–N7.5, N6) : sélection → namer v+1 → revue ciblée → invalidation.

    L'historique n'est jamais supprimé (append-only, invariant 9) ; une entité
    déjà re-tranchée est sautée par la sélection (idempotent, N7.5) ; la revue
    ciblée relit les nouvelles décisions **seules** avec le même routage par
    risque que la pré-passe (N3) ; l'invalidation recalcule les empreintes sur
    la bible réécrite (invariant 6). Écarts assumés : les collisions et
    incohérences composées sont évaluées dans le périmètre relu (le run de
    pré-passe suivant retrouve la couverture complète).

    `scope` : `identity` (replis « identité » courants, N7) ou `undecided`
    (entités sans décision courante, N6 — le namer écrit leur v1).
    `entity_ids` : borne interne à un sous-ensemble du périmètre (routage delta
    automatique) ; jamais exposé comme option de job.
    `resolve_collisions` : routage automatique des entités `delta` (w003) —
    une collision de forme cible n'écarte plus la décision, elle est conservée
    et marquée en justification (rang déterministe) puis soumise au conseil ;
    le namer termine toujours sur son périmètre. Jamais activé pour les jobs
    manuels (comportement historique conservé).
    """
    _validate_scope(scope)
    if concurrency is None:
        concurrency = settings.llm_phase_concurrency
    prompt_version = settings.prompts_version
    if scope == "undecided":
        empty_message = "aucune entité non décidée à nommer"
        miss_message = "{n} entité(s) non décidée(s) à nommer"
        not_renamed_message = (
            "{n} entité(s) restée(s) non décidée(s) "
            "(namer muet, forme vide ou collision) — re-sélectionnées au run suivant"
        )
        naming_message = "nommage des entités non décidées"
    else:
        empty_message = "aucune décision « identité » de repli à re-trancher"
        miss_message = "{n} entité(s) « identité » à re-trancher"
        not_renamed_message = (
            "{n} entité(s) laissée(s) « identité » "
            "(namer muet, forme vide ou collision) — re-sélectionnées au run suivant"
        )
        naming_message = "re-nommage des décisions identité héritées"

    async def _report(phase: str, current: int, total: int, message: str = "") -> None:
        if progress is not None:
            payload: dict[str, Any] = {"phase": phase, "current": current, "total": total}
            if message:
                payload["message"] = message
            await progress(payload)

    bible = await persist.load_bible(session, work.id)
    if bible is None:
        raise ValueError(f"bible introuvable : {work.id}")
    selection = scope_selection(bible, scope, entity_ids=entity_ids)
    result = RenameResult(work_id=work.id, selected=len(selection), bible_version=bible.version)

    async def _invalidate() -> None:
        """Invalidation (N7.4) sur la bible **relue** : idempotente, ne marque
        que les chapitres dont l'empreinte a réellement changé (invariant 6)."""
        updated = await persist.load_bible(session, work.id)
        if updated is None:
            updated = bible
        result.bible_version = updated.version
        await _report("invalidation", 0, 1, "recherche des segments dépendants")
        stale = await invalidate_stale(
            session,
            work.id,
            updated,
            alias_index_of(updated),
            models.get("translator"),
            prompt_version,
        )
        result.stale_chapters = stale
        result.segment_count = await _segment_count(session, work.id, stale)
        await _report(
            "invalidation",
            1,
            1,
            f"{len(stale)} chapitre(s) stale, {result.segment_count} segment(s)",
        )
        await session.commit()

    if not selection:
        await _report("sélection", 1, 1, empty_message)
        # Reprise : un run précédent interrompu après l'écriture des v+1 (revue en
        # échec, arrêt) n'a pas invalidé ; la sélection est alors vide (entités
        # déjà re-tranchées). L'invalidation idempotente rattrape ce retard.
        if invalidate:
            await _invalidate()
        return result
    await _report("sélection", 1, 1, miss_message.format(n=len(selection)))

    # Rôle `namer` optionnel (repli `analyst`, D-N9) ; la revue ciblée suit la
    # même résolution que la pré-passe (`reviewer`, repli `judge`).
    namer_role = "namer" if "namer" in models.roles else "analyst"
    reviewer_role = "reviewer" if "reviewer" in models.roles else "judge"
    # Tous les rôles sont résolus **avant** la moindre écriture : un rôle non
    # assigné échoue ici, jamais entre l'écriture des v+1 et l'invalidation.
    namer_model = models.get(namer_role).spec
    reviewer_model = models.get(reviewer_role).spec
    council_model = models.get("council").spec
    models.get("translator")
    namer_prompt = naming_mod.namer_system_prompt(
        settings.prompts_dir, prompt_version, work.source_language, work.target_language
    )
    if namer_prompt is None:
        # Dégradation visible (D-Q9) : la version de prompts n'embarque pas
        # `namer.md` — rien n'est re-tranché, la décision identité reste.
        result.degradations.append(
            f"prompt namer absent de prompts/{prompt_version} : "
            "aucune entité re-tranchée"
        )
        await _report("nommage", 0, 0, result.degradations[-1])
        return result

    # 1. Namer : v+1 append-only par entité re-tranchée (N7.2 — v1 pour les
    # non décidées, `_persist_rename_decisions` écrit max+1).
    selected_ids = {e.id for _, e in selection}
    resolved = _resolved_scope(bible, selection)
    renamed: list[Any] = []
    failed = False
    try:
        renamed = await naming_mod.rename_entities(
            gateway,
            session,
            work,
            resolved,
            system_prompt=namer_prompt,
            prompt_version=prompt_version,
            model=namer_model,
            role=namer_role,
            taken_forms=_retained_forms(bible, selected_ids),
            checkpoint=checkpoint,
            progress=progress,
            session_factory=session_factory,
            concurrency=concurrency,
            progress_message=naming_message,
            resolve_collisions=resolve_collisions,
        )
        await session.commit()
        result.renamed = len(renamed)
        result.not_renamed = len(selection) - len(renamed)
        if result.not_renamed:
            result.degradations.append(not_renamed_message.format(n=result.not_renamed))

        # 2. Revue ciblée sur **ces entités uniquement** (N7.3) : relecteur puis
        # conseil avec le routage par risque de la pré-passe (keep non confirmé,
        # confiance basse, collision, entité composée) — couverture bornée au
        # périmètre re-tranché.
        if renamed:
            outcome = await review_mod.review_decisions(
                gateway,
                session,
                work,
                renamed,
                prompt_version=prompt_version,
                reviewer_model=reviewer_model,
                reviewer_role=reviewer_role,
                council_model=council_model,
                confidence_threshold=settings.naming_confidence_threshold,
                progress=progress,
                session_factory=session_factory,
                concurrency=concurrency,
            )
            result.corrections = len(outcome.corrections)
            result.remaining_collisions = len(outcome.remaining_collisions)
            result.remaining_composite_issues = len(outcome.remaining_composite_issues)
            await session.commit()
    except BaseException:
        failed = True
        raise
    finally:
        # 3. Invalidation (N7.4) : recalcule les empreintes sur la bible
        # réécrite — seuls les chapitres réellement impactés passent `stale`
        # (l'aperçu était une borne haute). Exécutée aussi quand la revue
        # échoue ou est arrêtée après l'écriture des v+1 : une entité
        # re-tranchée n'est jamais re-sélectionnée, l'invalidation manquée
        # ne se rattraperait pas sinon (invariant 6). Les v+1 déjà commitées
        # sont conservées ; l'erreur d'origine reste propagée.
        if invalidate and (renamed or failed):
            if failed:
                await session.rollback()
            await _invalidate()
    if not invalidate:
        updated = await persist.load_bible(session, work.id)
        result.bible_version = (updated or bible).version
    return result


@dataclass
class DeltaNamingResult:
    """Bilan du routage automatique des entités découvertes par le delta."""

    selected: int = 0
    renamed: int = 0
    not_renamed: int = 0
    bible_version: int = 0


async def name_delta_entities(
    session: AsyncSession,
    session_factory: async_sessionmaker[AsyncSession] | None,
    work: Work,
    gateway: LlmGateway,
    settings: Settings,
    models: ModelsConfig,
    *,
    checkpoint: Callable[[], Awaitable[None]] | None = None,
    progress: Callable[[dict[str, Any]], Awaitable[None]] | None = None,
) -> DeltaNamingResult:
    """Tranche automatiquement les entités `delta` encore non décidées.

    Appelé **après la phase delta et avant l'audit** : les entités créées pendant
    la traduction ne doivent pas rester non décidées jusqu'à un job manuel
    `rename scope=undecided` (constat w002 : 109 entités). Le namer écrit leur
    v1 (ou v+1), la revue ciblée suit la même chaîne que le re-nommage manuel ;
    aucune décision existante n'est re-tranchée (sélection `undecided` seule).

    Idempotence : un re-jeu retrouve zéro entité delta non décidée et
    n'appelle **aucun** modèle. L'invalidation est portée par la boucle d'audit
    (segments `blocking` ciblés) : on ne marque pas ici des chapitres `stale`
    que l'audit ne re-traduirait pas. Une collision de forme cible (w003) ne
    laisse plus l'entité non décidée : elle est conservée, marquée en
    justification (rang déterministe) et routée au conseil — le namer termine
    **toujours** sur le périmètre delta. Échec explicite (`NamingIncomplete`)
    seulement si une entité reste réellement sans décision (forme vide ou
    réponse muette).
    """
    from factory.prepass.delta import delta_undecided_entity_ids

    pending = await delta_undecided_entity_ids(session, work.id)
    if not pending:
        return DeltaNamingResult()
    result = await run_rename(
        session,
        session_factory,
        work,
        gateway,
        settings,
        models,
        invalidate=False,
        scope="undecided",
        entity_ids=set(pending),
        checkpoint=checkpoint,
        progress=progress,
        resolve_collisions=True,
    )
    remaining = await delta_undecided_entity_ids(session, work.id)
    if remaining:
        raise NamingIncomplete(
            f"{len(remaining)} entité(s) delta restée(s) non décidée(s) après "
            f"le namer (forme vide, collision ou réponse muette) — "
            f"périmètre : {', '.join(remaining[:10])}"
        )
    await session.commit()
    return DeltaNamingResult(
        selected=result.selected,
        renamed=result.renamed,
        not_renamed=result.not_renamed,
        bible_version=result.bible_version,
    )
