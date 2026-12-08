"""Pré-passe, orchestration : map → reduce → candidats mécaniques → style → nommage → revue → gel.

Gel de la bible v0 : version + manifeste de run (modèles, prompts, config, commit Git)
pour la reproductibilité et les ablations (invariant 9).
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from factory.config import Settings
from factory.db.orm import CharacterFact, Entity, Run, StyleGuide, TermDecision, utcnow
from factory.db.orm import Work as WorkRow
from factory.languages import fallback_language_codes
from factory.llm.client import LlmGateway, litellm_version, prompt_fingerprint
from factory.llm.roles import ModelsConfig, ModelWindowLimits, without_thinking
from factory.models.ir import Work
from factory.models.prepass import ChapterExtraction
from factory.orchestration.progress import counter, enrich, progress_event
from factory.prepass import map as map_mod
from factory.prepass import naming as naming_mod
from factory.prepass import nomenclature
from factory.prepass import reduce as reduce_mod
from factory.prepass import review as review_mod
from factory.prepass import style_guide as style_mod
from factory.prepass import summaries as summaries_mod
from factory.provenance import git_commit as _git_commit
from factory.translation_policy import name_policy_fingerprint


@dataclass
class PrepassResult:
    work_id: str
    bible_version: int
    entity_count: int
    decision_count: int
    collision_count: int
    #: Incohérences d'entités composées laissées en l'état après le conseil
    #: (N4) : visibles dans le bilan, re-soumises au run suivant.
    composite_issue_count: int
    run_id: str
    #: Résumés de synthèse bornés mécaniquement (sortie hors budget) : la
    #: dégradation est visible dans le bilan du job (invariant 9).
    degraded_folds: int = 0
    #: Caractères amputés par la borne de repli des pliages (D-7/A-8) : le
    #: repli mécanique est mesuré, pas seulement signalé.
    summary_chars_dropped: int = 0
    #: Dégradations visibles (D-Q9, A-8) : paires de variantes **sans verdict**
    #: (reliquat du traitement par lots, D-3 — jamais fusionnées), formes
    #: extraites introuvables dans le texte, et langues servies par le profil de
    #: repli `other`.
    variant_pairs_dropped: int = 0
    unfound_forms: list[str] = field(default_factory=list)
    profile_fallbacks: dict[str, str] = field(default_factory=dict)


def _run_id(work: Work) -> str:
    return f"prepass-{work.id}"


async def _persist_reduction(
    session: AsyncSession,
    work: Work,
    entities: list[reduce_mod.ResolvedEntity],
    extractions: dict[int, ChapterExtraction],
) -> None:
    """Persiste la reduction, **une transaction par famille**.

    Les familles sont idempotentes (reconstruction de la projection ou
    append-only) et ne dependent pas d'un ordre transactionnel strict : chaque
    famille est commitee avant la suivante. Une panne laisse les familles deja
    terminees acquises (progression partielle assumee) et la famille fautive est
    annulee par le rollback de session : jamais de famille a moitie ecrite. La
    reprise rejoue sans doublon depuis les donnees persistees.

    Ce decoupage borne aussi la duree du verrou d'ecriture SQLite : une seule
    famille en cours a la fois, jamais l'ensemble des ecritures de la reduction.
    """
    await reduce_mod.persist_entities(session, work, entities)
    await session.commit()
    await reduce_mod.persist_facts(session, work, extractions, entities)
    await session.commit()
    await reduce_mod.persist_person_markers(session, work, extractions, entities)
    await session.commit()
    await reduce_mod.persist_address_rules(session, work, extractions, entities)
    await session.commit()
    await reduce_mod.persist_relations(session, work, extractions, entities)
    await session.commit()
    await reduce_mod.persist_risks(session, work, extractions)
    await session.commit()


async def run_prepass(
    session: AsyncSession,
    session_factory: async_sessionmaker[AsyncSession],
    work: Work,
    gateway: LlmGateway,
    settings: Settings,
    models: ModelsConfig,
    *,
    concurrency: int | None = None,
    checkpoint: Callable[[], Awaitable[None]] | None = None,
    progress: Callable[[dict[str, Any]], Awaitable[None]] | None = None,
    inherit: bool = True,
) -> PrepassResult:
    """Pré-passe complète. `checkpoint` (D-W3) : pause coopérative entre unités
    (chaque chapitre du map, puis chaque phase) — jamais en plein milieu d'une unité.
    `progress` (W6) : progression `{phase, current, total, message}` **par phase** :
    chaque type de requête repart à zéro, palier par chapitre sur le map, par
    appel de pliage sur les résumés, par appel de validation sur la réduction,
    une unité par phase simple. Chaque unité terminée est persistée au fil de
    l'eau (commit) : un arrêt puis une reprise rejoue depuis le cache `llm_calls`
    sans re-générer (invariant 6).
    `concurrency` : parallélisme de phase (unités indépendantes en parallèle :
    chapitres du map, pliages d'arcs, validations, lots de relecture, désaccords)
    — défaut `settings.llm_phase_concurrency`, 0 = illimité ; le plafond global
    de requêtes en vol reste `FACTORY_LLM_MAX_CONCURRENCY` et le débit
    `llm_rate_limit_per_second`.
    """
    if concurrency is None:
        concurrency = settings.llm_phase_concurrency

    async def _tick() -> None:
        if checkpoint is not None:
            await checkpoint()

    # Progression par phase : `current`/`total` restent a l'echelle de la phase
    # courante (compatibilite des clients historiques). Les compteurs structures
    # ajoutent une jauge globale (chapitres extraits / total) et une jauge de
    # tache (sous-phase courante).
    chapters_total = len(work.chapters)
    chapters_done = 0

    def _overall() -> dict[str, Any]:
        return counter(chapters_done, chapters_total, "chapters", "prepass")

    async def _report(
        phase: str,
        current: int,
        total: int,
        message: str = "",
        *,
        task_label: str | None = None,
        task_unit: str | None = None,
    ) -> None:
        if progress is not None:
            task = counter(current, total, task_unit, task_label) if task_label else None
            await progress(
                progress_event(phase, current, total, message, overall=_overall(), task=task)
            )

    async def _map_progress(event: dict[str, Any]) -> None:
        nonlocal chapters_done
        # Evenements du map deja a l'echelle de la phase (chapitres traites).
        chapters_done = max(chapters_done, int(event.get("current") or 0))
        if progress is not None:
            await progress(
                enrich(
                    event,
                    overall=_overall(),
                    task=counter(
                        int(event.get("current") or 0),
                        int(event.get("total") or chapters_total),
                        "chapters",
                        "map",
                    ),
                )
            )

    async def _child_progress(event: dict[str, Any]) -> None:
        if progress is not None:
            await progress(enrich(event, overall=_overall()))

    prompt_version = settings.prompts_version
    # Identifiants effectifs (modèle + raisonnement) : entrent dans les clés
    # d'idempotence — changer `thinking`/`reasoning_effort` re-traite le rôle
    # (invariant 6).
    extractor_model = models.get("extractor").spec
    analyst_model = models.get("analyst").spec
    # Variante **sans trace de raisonnement** du rôle `analyst` : repli d'un
    # appel tronqué (la trace peut boucler en répétition : w009, 21/10). C'est
    # un appel différent, il porte donc sa propre clé d'idempotence (invariant 6).
    analyst_model_plain = without_thinking(models.get("analyst")).spec
    council_model = models.get("council").spec
    # Relecture de la nomenclature : rôle distinct du `judge` (petit modèle dédié
    # à la traduction, volume élevé). La relecture de la bible porte sur des
    # décisions de terminologie et revient au modèle le plus capable ; sans ce
    # rôle, elle retomberait sur le `judge` — un 4B sur l'étape qui « mérite le
    # plus gros investissement de QA » (AGENTS.md). Repli `judge` pour les
    # configurations antérieures, qui ne définissent pas ce rôle.
    reviewer_role = "reviewer" if "reviewer" in models.roles else "judge"
    reviewer_model = models.get(reviewer_role).spec
    # Rôle de **pliage** (résumés hiérarchiques) : la synthèse n'a pas besoin
    # d'une trace de raisonnement longue, et cette trace est le vecteur mesuré
    # des boucles de génération (w009, 21/10 : 80 840 caractères de trace en
    # répétition, sortie tronquée à 16 384 tokens, pré-passe en échec). Rôle
    # distinct de l'`analyst`, qui garde la pensée pour l'analyse de scène.
    # Repli `analyst` pour les configurations antérieures.
    summarizer_role = "summarizer" if "summarizer" in models.roles else "analyst"
    summarizer_model = models.get(summarizer_role).spec
    # Rôle de **nommage éditorial** (plan nommage N2/D-N2) : tranche les entités
    # sans règle mécanique. Optionnel — il n'entre pas dans les rôles requis
    # (« prête ») : sans affectation, le nommage retombe sur l'`analyst`.
    namer_role = "namer" if "namer" in models.roles else "analyst"
    namer_model = models.get(namer_role).spec
    run_id = _run_id(work)

    # 0. Héritage inter-œuvres (série littéraire) : copie idempotente du lexique
    # de l'œuvre de référence (alias, décisions, faits, matrice, guide) avant
    # extraction — `reduce` préserve les entités héritées de l'élagage et
    # `persist_decisions` ne re-tranche pas une décision déjà héritée : la
    # continuité du lexique entre tomes est garantie (D2/D3, invariant 2).
    if inherit:
        from factory.bible.inherit import refresh_inheritance

        inheritance = await refresh_inheritance(session, work.id)
        if inheritance.reports:
            await session.commit()
            await _report(
                "héritage",
                1,
                1,
                ", ".join(
                    f"{r.kind.value} de {r.related_work_id} "
                    f"({r.entities} entités, {r.decisions} décisions)"
                    for r in inheritance.reports
                ),
                task_label="heritage",
                task_unit="steps",
            )
        # La politique de noms peut avoir ete heritee dans la meme transaction :
        # le `work` en memoire (charge avant l'heritage) doit la voir pour le
        # nommage de ce run, sans quoi le premier tome heritier nommerait sous
        # `auto`.
        work_row = await session.get(WorkRow, work.id)
        if work_row is not None:
            work.translation_policy = work_row.translation_policy

    # 0bis. Dégradation visible (A-8, D-Q9) : langues servies par le profil de
    # repli `other` — typographie identité, aucune règle T-V, aucune frontière
    # de mots. Annoncée avec le lancement du map : elle conditionne tous les
    # prompts, puis portée par le bilan du job.
    profile_fallbacks = fallback_language_codes(
        source=work.source_language, target=work.target_language
    )
    map_message = "extraction par chapitre"
    if profile_fallbacks:
        detail = ", ".join(
            f"{role} ({code})" for role, code in sorted(profile_fallbacks.items())
        )
        map_message += f" · repli de profil other actif : {detail}"

    # 1. Map : extraction structurée par chapitre (parallélisée, ou par lot si batch).
    # Contexte de série (S12.1) : le résumé de l'œuvre de référence est **lu à
    # travers** (jamais copié) et entre dans l'entrée d'extraction — prompt
    # dédié `prompts/v6/extract.md` et clé d'idempotence. Hors série, la version
    # globale et le prompt restent inchangés (invalidation ciblée, invariant 6).
    series_state = await map_mod.load_series_context(session, work.id)
    series = series_state.context
    if series_state.missing_related_work_id is not None:
        reason = "résumé vide" if series_state.degradation == "empty" else "résumé absent"
        map_message += (
            f" · contexte série indisponible ({reason} pour "
            f"{series_state.missing_related_work_id})"
        )
    if series is not None:
        map_message += f" · contexte série {series.ref_id}@v{series.version} ({series.kind.value})"
    extract_prompt_version = (
        map_mod.EXTRACT_PROMPT_VERSION if series is not None else prompt_version
    )
    # Prompt système versionné (`prompts/{version}/extract.md`) : un changement de
    # texte porte une version de prompt différente (clés d'idempotence).
    system_prompt = map_mod.system_prompt_for(
        settings.prompts_dir,
        extract_prompt_version,
        work.source_language,
        work.target_language,
        series_context=series,
    )
    extract_prompt_fingerprint = prompt_fingerprint(system_prompt)
    await _report(
        "map", 0, len(work.chapters), map_message, task_label="map", task_unit="chapters"
    )
    # Chemin unitaire uniquement : le client batch maison est supprimé (annexe 1e).
    extractions = await map_mod.map_work(
        gateway,
        session_factory,
        work,
        prompt_version=extract_prompt_version,
        model=extractor_model,
        concurrency=concurrency,
        system_prompt=system_prompt,
        series=series,
        checkpoint=checkpoint,
        progress=_map_progress if progress is not None else None,
    )
    # Le map a couvert tous les chapitres (y compris servis par le cache) :
    # la jauge globale ne reste jamais bloquee sous le total.
    chapters_done = max(chapters_done, chapters_total)
    # A-8 (D-Q9) : dégradations de la réduction visibles au bilan — formes
    # extraites introuvables dans le texte (hallucinations d'extraction) ; le
    # reliquat de variantes (D-3) est mesuré après la réduction elle-même.
    unfound = reduce_mod.unfound_forms(work, extractions)

    # 2. Résumés hiérarchiques : réduction chapitre → arc → œuvre (invariant 3).
    await _tick()
    total_folds = await summaries_mod.summary_fold_plan(session, work)
    await _report(
        "résumés",
        0,
        total_folds,
        "réduction chapitre → arc → œuvre",
        task_label="summaries",
        task_unit="calls",
    )
    done_folds = 0

    async def _fold_progress(message: str) -> None:
        nonlocal done_folds
        done_folds += 1
        await _report(
            "résumés",
            done_folds,
            total_folds,
            message,
            task_label="summaries",
            task_unit="calls",
        )

    arc_outcome = await summaries_mod.build_arc_summaries(
        gateway,
        session,
        work,
        prompt_version=prompt_version,
        model=summarizer_model,
        role=summarizer_role,
        progress=_fold_progress,
        session_factory=session_factory,
        concurrency=concurrency,
    )
    work_outcome = await summaries_mod.build_work_summary(
        gateway,
        session,
        work,
        prompt_version=prompt_version,
        model=summarizer_model,
        role=summarizer_role,
        progress=_fold_progress,
        session_factory=session_factory,
        concurrency=concurrency,
    )
    degraded_folds = arc_outcome.degraded + work_outcome.degraded
    summary_chars_dropped = arc_outcome.dropped_chars + work_outcome.dropped_chars
    await session.commit()
    if degraded_folds:
        await _report(
            "résumés",
            done_folds,
            total_folds,
            f"{degraded_folds} résumé(s) borné(s) (sortie hors budget, "
            f"{summary_chars_dropped} caractères retirés)",
            task_label="summaries",
            task_unit="calls",
        )

    # 3. Reduce : résolution d'entités, fréquences, 1re apparition.
    # Segments « validation des variantes » / « validation des types » émis par
    # `resolve_entities` : un palier par appel LLM, remise à zéro par type de
    # requête (comme le map et les résumés).
    await _tick()
    entities = await reduce_mod.resolve_entities(
        gateway,
        session,
        work,
        extractions,
        prompt_version=prompt_version,
        model=analyst_model,
        model_plain=analyst_model_plain,
        progress=_child_progress,
        session_factory=session_factory,
        concurrency=concurrency,
    )
    await _report(
        "réduction",
        0,
        1,
        "persistance des entités et faits",
        task_label="reduction",
        task_unit="steps",
    )
    await _persist_reduction(session, work, entities, extractions)
    reduce_message = "persistance des entités et faits"
    variant_pairs_dropped = entities.reliquat
    if variant_pairs_dropped or unfound:
        parts: list[str] = []
        if variant_pairs_dropped:
            parts.append(
                f"{variant_pairs_dropped} paire(s) de variantes "
                "sans verdict (reliquat, jamais fusionnées)"
            )
        if unfound:
            parts.append(f"{len(unfound)} forme(s) extraite(s) introuvable(s) dans le texte")
        reduce_message += " · dégradations : " + " ; ".join(parts)
    # Commit **avant** tout report de progression : `jobs.progress` s'écrit sur
    # une autre connexion — pendant la transaction, SQLite la bloquerait
    # (verrou partagé = deadlock sur timeout).
    await session.commit()
    await _report(
        "réduction", 1, 1, reduce_message, task_label="reduction", task_unit="steps"
    )

    # 3b. Fold des fiches de faits (D-5) : plafond K, contradictions supersedées.
    folded_facts = await reduce_mod.fold_facts(
        gateway,
        session,
        work,
        entities,
        prompt_version=prompt_version,
        model=analyst_model,
        model_plain=analyst_model_plain,
        progress=_child_progress,
        session_factory=session_factory,
        concurrency=concurrency,
    )
    if folded_facts:
        await session.commit()
        await _report(
            "réduction",
            1,
            1,
            f"{folded_facts} fait(s) replié(s) (fiches bornées)",
            task_label="reduction",
            task_unit="steps",
        )

    # 4. Nomenclature : candidats mécaniques par ordre de fréquence. Depuis
    # D-N2, la forme mécanique est un **candidat** (forme indicative et variantes)
    # et le chemin normal ne la persiste pas comme décision : le `namer` tranche
    # à l'étape 5bis. Si le prompt du namer est absent, le repli dégradé persiste
    # explicitement les propositions mécaniques (charge visible, étape 5bis).
    await _tick()
    await _report(
        "nomenclature",
        0,
        1,
        "candidats mécaniques (non décidés)",
        task_label="nomenclature",
        task_unit="steps",
    )
    proposals = nomenclature.build_decisions(entities, work.source_language)
    namer_prompt = naming_mod.namer_system_prompt(
        settings.prompts_dir, prompt_version, work.source_language, work.target_language
    )
    decisions: list[nomenclature.NomenclatureDecision]
    if namer_prompt is None:
        await nomenclature.persist_decisions(session, work, proposals)
        decisions = nomenclature.decided_decisions(proposals)
    else:
        # Aucune décision mécanique n'est écrite : une entité non tranchée par le
        # namer reste non décidée, jamais un « keep » implicite (D-N1).
        decisions = []
    # Une décision déjà **héritée** d'une œuvre de série ou **humaine** n'est
    # jamais re-lue : la relecture (review → council) ne révise que le local —
    # le lexique du tome précédent décide (invariant 2), l'édition humaine
    # gagne toujours (D-N6/D-N8) ; la divergence locale reste un acte humain.
    final_eids = set(
        (
            await session.execute(
                select(TermDecision.entity_id)
                .join(Entity, TermDecision.entity_id == Entity.id)
                .where(
                    Entity.work_id == work.id,
                    TermDecision.auteur.in_(("human", "inherited")),
                )
            )
        ).scalars()
    )
    if final_eids:
        decisions = [
            d
            for d in decisions
            if reduce_mod.entity_id(work.id, d.entity.canonical_form) not in final_eids
        ]
    await session.commit()
    await _report("nomenclature", 1, 1, task_label="nomenclature", task_unit="steps")

    # 5. Guide de style (rôle analyst).
    await _tick()
    await _report(
        "guide de style", 0, 1, "rédaction du guide", task_label="style", task_unit="steps"
    )
    await style_mod.build_style_guide(
        gateway,
        session,
        work,
        extractions,
        prompt_version=prompt_version,
        model=analyst_model,
        model_plain=analyst_model_plain,
    )
    await session.commit()
    await _report("guide de style", 1, 1, task_label="style", task_unit="steps")

    # 5bis. Nommage éditorial (rôle `namer`, plan nommage N2/D-N2) : toutes les
    # entités encore non décidées sont tranchées par le namer, pas seulement
    # celles qu'aucune règle mécanique n'a tranchées (la forme mécanique n'est
    # qu'un candidat, D-N2). Les décisions humaines/héritées restent hors
    # périmètre (D-N8). Le nommage vient **après** le guide de style (l'en-tête
    # du lot l'embarque) et **avant** la revue : la revue, à couverture complète
    # depuis N3, relit les décisions du namer et route par risque.
    await _tick()
    if namer_prompt is None:
        # Dégradation visible (D-Q9) : la version de prompts n'embarque pas
        # `namer.md`. Le repli persiste les candidats mécaniques de l'étape 4 et
        # les soumet à la revue ; l'état dégradé est annoncé sans ambiguïté.
        await _report(
            "nommage",
            0,
            0,
            f"prompt namer absent de prompts/{prompt_version} : décisions "
            "mécaniques persistées (repli dégradé, non éditorial)",
            task_label="naming",
            task_unit="calls",
        )
    else:
        naming_decisions = await naming_mod.name_entities(
            gateway,
            session,
            work,
            entities,
            system_prompt=namer_prompt,
            prompt_version=prompt_version,
            model=namer_model,
            role=namer_role,
            checkpoint=checkpoint,
            progress=_child_progress,
            session_factory=session_factory,
            concurrency=concurrency,
        )
        await session.commit()
        # La revue reçoit les décisions du namer ; une entité qu'il omet reste
        # explicitement non décidée (D-N1), jamais un repli mécanique silencieux.
        decisions = decisions + naming_decisions

    # 6. Revue croisée (2e famille) à couverture complète + conseil : routage
    # par risque (N3/D-N6) — désaccords, conservations non confirmées, confiance
    # basse, collisions. Segments « relecture » (par lot de décisions) /
    # « arbitrage » / « persistance » émis par `review_decisions` (chaque unité
    # commitée au fil de l'eau).
    await _tick()
    outcome = await review_mod.review_decisions(
        gateway,
        session,
        work,
        decisions,
        prompt_version=prompt_version,
        reviewer_model=reviewer_model,
        reviewer_role=reviewer_role,
        council_model=council_model,
        max_decisions=settings.review_max_decisions,
        confidence_threshold=settings.naming_confidence_threshold,
        progress=_child_progress,
        session_factory=session_factory,
        concurrency=concurrency,
    )
    await session.commit()

    # 7. Gel de la bible v0 + manifeste.
    await _tick()
    await _report("gel", 0, 1, "gel de la bible v0", task_label="freeze", task_unit="steps")
    bible_version, run_entry_id = await _freeze(
        session,
        work,
        settings,
        models,
        run_id,
        extract_prompt_version,
        series_state=series_state,
        extract_prompt_fingerprint=extract_prompt_fingerprint,
    )
    run_id = run_entry_id
    await session.commit()
    await _report("gel", 1, 1, task_label="freeze", task_unit="steps")

    entity_count = len(entities)
    decision_count = (
        (
            await session.execute(
                select(func.count(TermDecision.id))
                .join(Entity, TermDecision.entity_id == Entity.id)
                .where(Entity.work_id == work.id)
            )
        )
        .scalar_one()
    )
    return PrepassResult(
        work_id=work.id,
        bible_version=bible_version,
        entity_count=entity_count,
        decision_count=decision_count,
        collision_count=len(outcome.remaining_collisions),
        composite_issue_count=len(outcome.remaining_composite_issues),
        run_id=run_id,
        degraded_folds=degraded_folds,
        summary_chars_dropped=summary_chars_dropped,
        variant_pairs_dropped=variant_pairs_dropped,
        unfound_forms=unfound,
        profile_fallbacks=profile_fallbacks,
    )


async def _freeze(
    session: AsyncSession,
    work: Work,
    settings: Settings,
    models: ModelsConfig,
    run_id: str,
    extract_prompt_version: str,
    *,
    series_state: map_mod.SeriesContextState | None = None,
    extract_prompt_fingerprint: str | None = None,
) -> tuple[int, str]:
    """Gèle la bible : journal **append-only** des manifests de run (invariant 9).

    Une ligne par manifeste distinct (modèles, prompts, config, commit, version de
    bible) : un re-jeu à manifeste identique est idempotent (aucun doublon), un
    manifeste différent est **ajouté** — jamais d'écrasement. L'historique des runs
    est conservé pour les ablations. La `bible_version` du manifeste est celle qui
    alimente réellement le `context_hash` (max des versions de décisions et du
    guide de style, même notion que `persist.load_bible`) — plus de valeur codée
    en dur.

    Retourne `(bible_version, id de l'entrée du journal)`.
    """
    bible_version = await _bible_version(session, work.id)
    fields = _manifest_fields(
        models,
        settings,
        bible_version,
        work,
        extract_prompt_version,
        series_state=series_state,
        extract_prompt_fingerprint=extract_prompt_fingerprint,
    )
    prefix = f"{run_id}#"
    rows = (
        (await session.execute(select(Run).where(or_(Run.id == run_id, Run.id.like(f"{prefix}%")))))
        .scalars()
        .all()
    )
    # Lignée du run : `run_id`, puis `run_id#n` pour les manifests suivants.
    journal = [r for r in rows if r.id == run_id or r.id.startswith(prefix)]
    for row in journal:
        if _same_manifest(row, fields):
            return bible_version, row.id
    # Suffixe max + 1 : jamais de réutilisation d'un numéro (PK), même après un
    # trou dans la numérotation.
    next_n = 1
    for row in journal:
        suffix = row.id[len(prefix) :] if row.id.startswith(prefix) else None
        if suffix is not None and suffix.isdigit():
            next_n = max(next_n, int(suffix) + 1)
    entry_id = f"{run_id}#{next_n}"
    session.add(Run(id=entry_id, finished_at=utcnow(), **fields))
    await session.flush()
    return bible_version, entry_id


async def _bible_version(session: AsyncSession, work_id: str) -> int:
    """Version effective de bible : max des versions de décisions, guide et faits.

    Même notion que `persist.load_bible` — la version du manifeste est celle qui
    entre dans le `context_hash` (invariant 6) : un fait ajouté ou révisé doit
    la faire bouger.
    """
    max_decision = (
        await session.execute(
            select(func.max(TermDecision.version))
            .join(Entity, TermDecision.entity_id == Entity.id)
            .where(Entity.work_id == work_id)
        )
    ).scalar_one_or_none()
    max_style = (
        await session.execute(
            select(func.max(StyleGuide.version)).where(StyleGuide.work_id == work_id)
        )
    ).scalar_one_or_none()
    max_fact = (
        await session.execute(
            select(func.max(CharacterFact.version))
            .join(Entity, CharacterFact.entity_id == Entity.id)
            .where(Entity.work_id == work_id)
        )
    ).scalar_one_or_none()
    return max(int(max_decision or 0), int(max_style or 0), int(max_fact or 0))


def _manifest_fields(
    models: ModelsConfig,
    settings: Settings,
    bible_version: int,
    work: Work,
    extract_prompt_version: str,
    *,
    series_state: map_mod.SeriesContextState | None = None,
    extract_prompt_fingerprint: str | None = None,
) -> dict[str, object]:
    # Manifeste enrichi (§3.2) : `backend_id` (id stable, D-M8) et réglages de
    # requête complets ; **sans** `fallback` (annexe 1a — le modèle de repli est
    # supprimé). Les anciens manifestes (avec `fallback`) restent lisibles.
    # Résolution du namer **identique** au run (`run_prepass`) : le manifeste
    # porte le spec effectif, y compris pour le repli `analyst`.
    namer_role = "namer" if "namer" in models.roles else "analyst"
    namer_model = models.get(namer_role).spec
    config: dict[str, object] = {
        "budget_usd": settings.budget_usd,
        "arc_concurrency": settings.arc_concurrency,
        # Version du SDK épinglée : la dérive d'une montée de version devient
        # visible en provenance (§5.5, garde-fou 3).
        "litellm": litellm_version(),
        # Nommage éditorial (N5/D-N2) : le spec effectif du namer — le rôle
        # `namer` configuré ou le repli `analyst` — et sa version de prompt
        # (déjà portée par `prompts_version`) engagent les décisions.
        # `mode="namer_all"` : toutes les entités non décidées passent au
        # namer, les candidats mécaniques ne sont jamais persistés seuls.
        "naming": {
            "role": namer_role,
            "model": namer_model,
            "input_version": naming_mod.NAMING_INPUT_VERSION,
            "mode": "namer_all",
            "candidate_version": nomenclature.MECHANICAL_CANDIDATE_VERSION,
            # Politique de traduction des noms : une empreinte dans le
            # manifeste force une nouvelle pre-passe quand elle change. Les
            # entites deja decidees restent hors du perimetre du namer
            # (invariant 2) : seules les decisions non prises sont rejouees.
            "policy": name_policy_fingerprint(work.translation_policy),
        },
    }
    # Contexte de série (S12.1) : la version de prompt d'extraction, la référence
    # et la version du résumé lu à travers, ainsi que l'empreinte du prompt
    # effectif sont portées au manifeste (provenance, invariant 9). Une nouvelle
    # version de résumé ou une édition du prompt force ainsi une nouvelle entrée
    # de journal. Une relation de série sans contexte exploitable (résumé absent
    # ou vide) est aussi tracée : la dégradation devient durable, pas seulement
    # un message de progression. Hors série, le manifeste reste identique.
    if series_state is not None and series_state.context is not None:
        series = series_state.context
        config["extract_prompt_version"] = extract_prompt_version
        config["series_context"] = {
            "ref_id": series.ref_id,
            "version": series.version,
            "kind": series.kind.value,
        }
        if extract_prompt_fingerprint is not None:
            config["extract_prompt_fingerprint"] = extract_prompt_fingerprint
    elif series_state is not None and series_state.degradation is not None:
        config["series_degradation"] = {
            "related_work_id": series_state.missing_related_work_id,
            "reason": series_state.degradation,
        }
    return {
        "models": {
            role: {
                "backend_id": cfg.backend_id,
                "model": cfg.model,
                "thinking": cfg.thinking,
                "reasoning_effort": cfg.reasoning_effort,
                "reasoning_budget": cfg.reasoning_budget,
                "max_token": cfg.max_token,
                "output_mode": cfg.output_mode,
                "window_limits": models.window_limits.get(role, ModelWindowLimits()).to_dict(),
            }
            for role, cfg in models.roles.items()
        },
        "prompts_version": settings.prompts_version,
        "bible_version": bible_version,
        "config": config,
        "config_version": models.version,
        "git_commit": _git_commit(),
        "status": "frozen",
        # Couverture réelle du gel (BF-03) : index des chapitres échantillonnés
        # par cette pré-passe. Un manifeste **sans** couverture (antérieur à ce
        # champ) n'est jamais pris pour une pré-passe complète — son étendue est
        # inconnue. Le critère « déjà fait » compare cette couverture au run
        # demandé (`_prepass_frozen_after`).
        "coverage": sorted(c.index for c in work.chapters),
    }


def _same_models_manifest(stored: object, current: object) -> bool:
    """Tolère l'ajout de `window_limits` aux manifestes antérieurs au 26/10.

    La métadonnée est additive : son absence dans une ligne historique ne doit
    pas créer un doublon lors d'un re-jeu à configuration inchangée. Dès qu'une
    ligne porte le champ, celui-ci est comparé normalement.
    """
    if not isinstance(stored, dict) or not isinstance(current, dict):
        return stored == current
    if stored.keys() != current.keys():
        return False
    for role, current_cfg in current.items():
        stored_cfg = stored[role]
        if (
            isinstance(stored_cfg, dict)
            and isinstance(current_cfg, dict)
            and "window_limits" not in stored_cfg
        ):
            current_cfg = {key: value for key, value in current_cfg.items() if key != "window_limits"}
        if stored_cfg != current_cfg:
            return False
    return True


def _same_manifest(row: Run, fields: dict[str, object]) -> bool:
    stored_config = row.config
    current_config = fields["config"]
    # Tolerance additive : les manifestes anterieurs a la politique de noms
    # n'ont pas `naming.policy`. Les oeuvres existantes (NULL = auto) ne doivent
    # pas rejouer leur pre-passe uniquement a cause de ce champ.
    if (
        isinstance(stored_config, dict)
        and isinstance(current_config, dict)
        and isinstance(stored_config.get("naming"), dict)
        and isinstance(current_config.get("naming"), dict)
        and "policy" not in stored_config["naming"]
    ):
        stored_config = {
            **stored_config,
            "naming": {
                **stored_config["naming"],
                "policy": current_config["naming"].get("policy"),
            },
        }
    return bool(
        _same_models_manifest(row.models, fields["models"])
        and row.prompts_version == fields["prompts_version"]
        and row.bible_version == fields["bible_version"]
        and stored_config == current_config
        and row.config_version == fields["config_version"]
        and row.git_commit == fields["git_commit"]
        and row.status == fields["status"]
        and row.coverage == fields["coverage"]
    )
