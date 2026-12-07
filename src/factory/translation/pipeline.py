"""Pipeline de traduction (M2) : contexte → scène → traduction → QA → réparation.

Orchestration par chapitre (fenêtre = chapitre), séquentielle pour la continuité.
Idempotente : un chapitre déjà finalisé avec le même `context_hash` est sauté.
Chaque appel LLM passe par la passerelle (journalisé) ; la clé d'idempotence est
consultée avant tout appel (invariant 6 : invalidation comme dans un build).
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from contextlib import AsyncExitStack
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, cast

from sqlalchemy import CursorResult, delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from factory.audit.invalidation import mark_segments_stale, rebuild_window_context
from factory.config import Settings
from factory.context.alias_index import AliasIndex
from factory.context.assembler import (
    AssembledContext,
    Window,
    effective_translator,
    is_hard_window,
)
from factory.context.continuity import (
    current_final_rows,
    latest_final_by_segment,
    window_form_candidates,
    window_groups,
)
from factory.db import persist
from factory.db.orm import Chapter as ChapterRow
from factory.db.orm import QaResult, Segment, SegmentTerm, Translation
from factory.db.qa_payload import decode_qa_payload, encode_qa_payload
from factory.languages import fallback_language_codes, get_profile, translate_rule_blocks
from factory.llm.budget import BudgetExceeded
from factory.llm.client import (
    CallContext,
    LlmGateway,
    find_llm_call,
    idempotency_key,
    prompt_fingerprint,
)
from factory.llm.parallel import fan_out
from factory.llm.roles import (
    SECOND_CHANCE_ROLE,
    ModelsConfig,
    ModelWindowLimits,
    RoleConfig,
    escalate_effort,
    without_thinking,
)
from factory.models.bible import Bible, TermDecision
from factory.models.ir import Arc, Chapter, Work
from factory.models.ir import Segment as IrSegment
from factory.models.qa import DeterministicCheck, JudgeResult, QaIssue, RoutingDecision
from factory.models.translation import SceneAnalysis
from factory.orchestration.errors import JobCanceled
from factory.orchestration.progress import counter, enrich, progress_event
from factory.prepass.delta import (
    DeltaObservation,
    run_delta_phase,
    speaker_observations,
)
from factory.qa import deterministic, routing, term_check
from factory.qa import judge as judge_mod
from factory.qa.generic import GenericThresholds
from factory.qa.thresholds import build_threshold_set
from factory.translation import repair as repair_mod
from factory.translation import scene as scene_mod
from factory.translation import translator as translator_mod

#: Statuts ouverts/finaux : ensemble unique défini par la persistance
#: (`persist.OPEN_STATUSES`) — jamais réécrit ici (invariant 9).
FINAL_STATUSES = persist.FINAL_STATUSES
OPEN_STATUSES = persist.OPEN_STATUSES
#: Index de tentative du **second appel ciblé** des segments à risque de scène
#: (F-9) : c'est le premier texte publié pour ces segments (la passe initiale
#: n'a pas persisté de ligne), donc tentative 1 — son namespace de clé le
#: distingue de la passe basse et des rondes de réparation.
SCENE_RISK_ATTEMPT = 1

# Sous-evenements de progression intra-chapitre (W6 fine) : `(phase, message,
# task)`. L'echelle `current`/`total` reste celle de l'etape appelante
# (chapitres) ; `task` decrit la fenetre courante.
ChapterSubProgress = Callable[[str, str, dict[str, Any] | None], Awaitable[None]]


async def _sub_emit(
    sub: ChapterSubProgress | None,
    phase: str,
    message: str,
    task: dict[str, Any] | None = None,
) -> None:
    if sub is not None:
        await sub(phase, message, task)


def _window_id(window: Window) -> str:
    """Identifiant stable d'une fenetre pour la provenance (`llm_calls`).

    Construit sur l'ID de chapitre et les index de segment couverts : aucun
    texte brut, deterministe et lisible dans un journal. Une fenetre vide reste
    identifiee par son chapitre.
    """
    chapter_id = f"{window.work_id}.c{window.chapter_index:04d}"
    segments = window.segments
    if not segments:
        return chapter_id
    return f"{chapter_id}.w{segments[0].index:05d}-{segments[-1].index:05d}"


def _call_context(
    window: Window,
    *,
    job_id: int | None = None,
    hard_window_reason: str | None = None,
) -> CallContext:
    """Contexte de provenance immuable d'une fenetre (job, chapitre, fenetre)."""
    return CallContext(
        job_id=job_id,
        chapter_id=f"{window.work_id}.c{window.chapter_index:04d}",
        window_id=_window_id(window),
        hard_window_reason=hard_window_reason,
    )


def _hard_window_reason(
    window: Window, bible: Bible, scene: SceneAnalysis | None
) -> str | None:
    """Raison du mode renforce, sans changer la decision de passes.

    Reproduit exactement la condition historique (`is_hard_window` ou risque de
    scene) ; la chaine n'est qu'une trace de provenance.
    """
    reasons: list[str] = []
    if is_hard_window(window, bible):
        reasons.append("hard_window")
    if scene is not None and scene.risk_segments:
        reasons.append("scene_risk")
    return "+".join(reasons) if reasons else None


def _generic_thresholds(settings: Settings) -> GenericThresholds:
    """Seuils des contrôles génériques (B-5) depuis `Settings` — fixés avant mesure."""
    return GenericThresholds(
        copy_of_source_ratio=settings.generic_copy_of_source_ratio,
        ngram_min_repeats=settings.generic_ngram_min_repeats,
        lingua_enabled=settings.generic_lingua_enabled,
        lingua_min_confidence=settings.generic_lingua_min_confidence,
    )


def _politeness_rules_block(target_language: str) -> str:
    """Bloc « MATRICE D'APPEL » du prompt traducteur, selon le profil cible.

    Injecté seulement si le profil de langue cible définit une distinction T-V
    (`PolitenessRules`) ; chaîne vide sinon (le placeholder est supprimé). Les
    rôles et les formes affichées sont lus du profil — aucune paire de formes
    n'est codée en dur ici. Quand la forme affichée diffère de l'étiquette
    canonique (`de` : ``du`` / ``Sie``), l'étiquette est rappelée entre
    parenthèses pour que le traducteur la relie à la matrice fournie.
    """
    profile = get_profile(target_language)
    if profile.politeness is None:
        return ""
    rules = profile.politeness
    forms = " ou ".join(
        f"« {rules.forms.get(role, role)} »"
        + ("" if rules.forms.get(role, role) == role else f" ({role})")
        for role in sorted(rules.markers)
    )
    return (
        f"# - MATRICE D'APPEL ({profile.name}) : appliquer strictement la forme de "
        f"chaque couple de personnages — {forms} ; ne jamais mélanger les formes "
        "à l'intérieur d'un même couple."
    )


def _format_prompt_text(prompt: str, source_language: str, target_language: str) -> str:
    """Remplace les placeholders de langue et de règles d'un template de prompt.

    F-1 : les blocs de règles (`__…_RULES__`, `__NARRATIVE_TENSE__`) sont
    renseignés par le profil **cible** (`translate_rule_blocks`) — dialogues et
    genre dérivés du profil, sujets écrits portés par `TranslateRules`.
    """
    src = get_profile(source_language).name
    target = get_profile(target_language)
    out = (
        prompt.replace("__SOURCE_LANGUAGE__", src)
        .replace("__TARGET_LANGUAGE__", target.name)
        .replace("__POLITENESS_RULES__", _politeness_rules_block(target_language))
    )
    for token, block in translate_rule_blocks(target).items():
        out = out.replace(token, block)
    return out


def production_prompt_fingerprints(
    prompts_dir: str | Path,
    prompt_version: str,
    *,
    source_language: str,
    target_language: str,
) -> set[str]:
    """Empreintes des prompts **effectifs** qui produisent les lignes de traduction.

    Une ligne est produite par le prompt de traduction ou par celui de réparation
    (réparation ciblée, seconde chance) ; son empreinte stockée compare à cet
    ensemble — un écart signale « produit par une version antérieure du prompt »
    (écran de relecture, plan §2.3, J4). Un prompt absent de la version ne
    contribue pas (prompts antérieurs à son fichier).
    """
    from factory.translation.repair import load_repair_prompt
    from factory.translation.translator import load_translate_prompt

    out: set[str] = set()
    for loader in (load_translate_prompt, load_repair_prompt):
        try:
            raw = loader(prompts_dir, prompt_version)
        except FileNotFoundError:
            continue
        out.add(prompt_fingerprint(_format_prompt_text(raw, source_language, target_language)))
    return out


def _format_prompts(
    scene_prompt: str,
    translate_prompt: str,
    judge_prompt: str,
    repair_prompt: str,
    judge_confirm_prompt: str | None,
    source_language: str,
    target_language: str,
) -> tuple[str, str, str, str, str | None]:
    """Remplace les placeholders de langue dans les templates de prompt.

    `judge_confirm_prompt` est optionnel (prompts antérieurs à `judge_confirm.md`) :
    `None` traverse tel quel — aucune confirmation sans prompt (jamais d'appel
    avec un template vide).
    """

    def _fmt(p: str) -> str:
        return _format_prompt_text(p, source_language, target_language)

    return (
        _fmt(scene_prompt),
        _fmt(translate_prompt),
        _fmt(judge_prompt),
        _fmt(repair_prompt),
        _fmt(judge_confirm_prompt) if judge_confirm_prompt is not None else None,
    )


@dataclass
class ChapterResult:
    chapter_index: int
    segment_count: int
    accepted: int = 0
    flagged: int = 0
    repair_attempts: int = 0
    # Seconde chance (segments flaggés) : `second_chance_used` = segments dont le
    # texte publié vient de la tentative de seconde chance ; `second_chance_attempts`
    # = nombre de tentatives exécutées (bornage : 0 ou 1 par fenêtre).
    second_chance_used: int = 0
    second_chance_attempts: int = 0
    context_hash: str = ""
    skipped: bool = False
    # D-9 : formes de locuteurs de l'analyse de scène non triviales (hors
    # « unknown »), collectées pour la découverte delta en frontière de lot.
    # Le diff contre les formes connues est fait par `prepass.delta`.
    delta_speakers: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class _AttemptRecord:
    """Provenance d'une tentative guidée : clé de ligne, tentative, spec, texte produit.

    Couvre la réparation ciblée et la seconde chance. La clé est calculée sur le
    matériel **pré-réparation** de la ronde (comme la clé d'appel `repair_key` /
    `second_chance_key`, plus l'ID du segment — invariant 6) et le modèle est
    celui qui a réellement produit le texte (invariant 9).
    """

    idempotency_key: str
    attempt: int
    model: str
    texte: str
    #: Empreinte de contenu du prompt de production (J4, invariant 6) — portée
    #: jusqu'à la ligne persistée pour l'indicateur de relecture.
    prompt_fingerprint: str = ""


@dataclass
class _SecondChanceCandidate:
    """Candidat de seconde chance différée, collecté en fin de `_translate_chapter`.

    Matériel figé au moment de la traduction (contexte, fenêtre, QA pré-réparation)
    pour être rejoué tel quel par `_run_second_chance_phase` en fin de run :
    une tentative par fenêtre, clés `second_chance_key` / `second_chance_row_key`
    calculées sur ce matériel (invariant 6). `initial_rows` couvre tous les
    segments de la fenêtre (lignes publiées par l'étape 5) et `published_row_ids`
    épingle leurs IDs de ligne — le garde anti-écrasement de la phase les
    re-vérifie avant toute écriture (invariant 9).
    """

    chapter_result: ChapterResult
    chapter_index: int
    context: AssembledContext
    window: Window
    scene: SceneAnalysis
    sc_targets: list[str]
    issues: list[QaIssue]
    checks: list[DeterministicCheck]
    translations: dict[str, str]
    initial_rows: dict[str, _AttemptRecord]
    published_row_ids: dict[str, int]
    #: Statuts **épinglés** au moment de la collecte (B-3 : le statut est par
    #: segment) : le garde anti-écrasement n'accepte qu'une ligne dont le statut
    #: est **inchangé** — un marquage humain (`accepted` ↔ `flagged`) rend le
    #: segment inéligible, même sans nouvelle ligne.
    published_statuses: dict[str, str]
    baseline_decision: RoutingDecision
    #: `None` = juge indisponible à la collecte : aucun score fabriqué.
    baseline_score: float | None
    # Segments `accepted` de la référence (B-3 §6, constat T8) : départage
    # deux candidats de même verdict avant les scores.
    baseline_accepted: int
    judge_passes: int
    repair_round: int
    sc_model: str
    sc_reasoning_effort: str | None
    #: Job d'origine (provenance `llm_calls`) ; `None` hors orchestration.
    job_id: int | None = None


@dataclass
class TranslationResult:
    work_id: str
    chapters: list[ChapterResult] = field(default_factory=list)
    # Dégradations visibles (D-Q9, A-8) : la passe de couture (stabilisation
    # M4) ne s'exécute que sur les œuvres multi-arcs — le saut est porté par le
    # bilan du job, jamais silencieux ; `profile_fallbacks` signale les langues
    # servies par le profil de repli `other` (typographie identité, QA dégradée).
    seam_skipped: bool = False
    profile_fallbacks: dict[str, str] = field(default_factory=dict)
    # D-9 : entités découvertes par la phase delta de fin de run (append-only,
    # non décidées jusqu'au namer) — annoncées dans le bilan, jamais silencieux.
    delta_new_entities: list[str] = field(default_factory=list)
    #: Échecs du balayage delta par chapitre (`(index, cause)`) et canal 2
    #: inactif (prompt absent ou opt-out) : dégradation visible (A-8).
    delta_sweep_failures: list[tuple[int, str]] = field(default_factory=list)
    delta_sweep_skipped: bool = False
    delta_invalidated_chapters: list[int] = field(default_factory=list)
    #: Chapitres du run re-traduits **une fois** apres l'invalidation delta, dans
    #: l'ordre canonique, et nombre de segments couverts par cette passe. Les
    #: totaux `total_accepted` / `total_flagged` portent les lignes finales
    #: (premiere passe comprise pour les chapitres non re-traduits), jamais le
    #: cumul des deux passes.
    delta_retranslated_chapters: list[int] = field(default_factory=list)
    delta_retranslation_segments: int = 0

    @property
    def total_segments(self) -> int:
        return sum(c.segment_count for c in self.chapters)

    @property
    def total_accepted(self) -> int:
        return sum(c.accepted for c in self.chapters)

    @property
    def total_flagged(self) -> int:
        return sum(c.flagged for c in self.chapters)

    @property
    def total_repairs(self) -> int:
        return sum(c.repair_attempts for c in self.chapters)

    @property
    def total_second_chance(self) -> int:
        """Segments dont le texte publié vient de la seconde chance."""
        return sum(c.second_chance_used for c in self.chapters)

    @property
    def total_second_chance_attempts(self) -> int:
        """Tentatives de seconde chance exécutées (au plus une par fenêtre)."""
        return sum(c.second_chance_attempts for c in self.chapters)


def _arc_for(work: Work, chapter_index: int) -> Arc | None:
    for arc in work.arcs:
        if arc.chapter_start <= chapter_index <= arc.chapter_end:
            return arc
    return None


def _arc_groups(work: Work, chapters: list[Chapter]) -> list[list[Chapter]]:
    """Groupes de chapitres par arc : séquentiels à l'intérieur, parallèles entre.

    Contrainte de continuité (invariant 3) : le chapitre N dépend des
    traductions de N-1 — la chaîne reste séquentielle PAR ARC. Entre arcs,
    l'indépendance est celle de l'invariant 8 (chacun part de ses résumés de
    pré-passe). Les chapitres de couture (premier chapitre d'un arc, dont le
    prédécesseur est le dernier chapitre de l'arc précédent) sont **exclus** du
    fan-out parallèle : ils ne sont traduits que dans la passe séquentielle
    ordonnée (M4 local, `_seam_arc`/stabilisation Temporal). La dépendance
    inter-arcs n'est donc jamais exécutée dans le bloc concurrent.
    """
    groups: dict[str, list[Chapter]] = {}
    order: list[str] = []
    for chapter in chapters:
        arc = _arc_for(work, chapter.index)
        key = f"a{arc.index:02d}" if arc is not None else "-"
        if key not in groups:
            groups[key] = []
            order.append(key)
        groups[key].append(chapter)
    return [groups[key] for key in order]


def _seam_chapter_indices(
    groups: Sequence[Sequence[Chapter]],
) -> set[int]:
    """Indices des chapitres de couture : premier chapitre d'un arc non initial
    dont le prédécesseur appartient à un groupe précédent (dépendance réelle).

    Fonction pure et déterministe ; partagée par le run local et par les tests.
    Un groupe vide (arc sans chapitre restant) est ignoré proprement.
    """
    seams: set[int] = set()
    seen: set[int] = set()
    for position, group in enumerate(groups):
        ordered = sorted(group, key=lambda chapter: chapter.index)
        if position > 0 and ordered and ordered[0].index - 1 in seen:
            seams.add(ordered[0].index)
        seen.update(chapter.index for chapter in ordered)
    return seams


def _parallel_arc_groups(
    groups: Sequence[Sequence[Chapter]], seams: set[int]
) -> list[list[Chapter]]:
    """Groupes du fan-out parallèle : coutures retirées, groupes vides ignorés."""
    parallel: list[list[Chapter]] = []
    for group in groups:
        remaining = [chapter for chapter in group if chapter.index not in seams]
        if remaining:
            parallel.append(remaining)
    return parallel


def resume_stabilization_order(chapter_indices: Iterable[int]) -> list[int]:
    """Plan de stabilisation de reprise, partage par le CLI et Temporal.

    Un segment `stale` peut se trouver hors des coutures, et une couture
    re-traduite change le `context_hash` du chapitre suivant (cascade N-1 -> N,
    invariant 6). La regle commune est donc la vue complete des chapitres dans
    l'ordre de dependance : `_is_finalized` saute sans appel LLM tout chapitre
    a jour, donc le plan ne coute rien en regime stable et ne laisse jamais un
    texte stale hors du perimetre. Idempotent : meme entree, meme plan.
    """
    return sorted({int(index) for index in chapter_indices})


async def _is_finalized(session: AsyncSession, context_hash: str, segment_count: int) -> bool:
    """Vrai si tous les segments ont une traduction finale pour ce `context_hash`."""
    count = (
        (
            await session.execute(
                select(func.count(Translation.id)).where(
                    Translation.context_hash == context_hash,
                    Translation.status.in_(FINAL_STATUSES),
                )
            )
        )
        .scalar_one()
    )
    return count >= segment_count


async def _persist_translation(
    session: AsyncSession,
    *,
    segment_id: str,
    attempt: int,
    texte: str,
    context_hash: str,
    idempotency_key: str,
    model: str,
    prompt_version: str,
    bible_version: int,
    status: str,
    prompt_fingerprint: str | None = None,
) -> Translation:
    existing = (
        (
            await session.execute(
                select(Translation).where(Translation.idempotency_key == idempotency_key)
            )
        )
        .scalars()
        .first()
    )
    if existing is not None:
        existing.status = status
        await session.flush()
        return existing
    row = Translation(
        segment_id=segment_id,
        attempt=attempt,
        texte=texte,
        context_hash=context_hash,
        idempotency_key=idempotency_key,
        model=model,
        prompt_version=prompt_version,
        bible_version=bible_version,
        status=status,
        prompt_fingerprint=prompt_fingerprint or None,
    )
    session.add(row)
    await session.flush()
    return row


async def _build_window_context(
    session: AsyncSession,
    work: Work,
    bible: Bible,
    alias_index: AliasIndex,
    window: Window,
    *,
    translator_cfg: RoleConfig,
    prompt_version: str,
    effort_window: Window | None = None,
) -> tuple[AssembledContext, RoleConfig, str | None]:
    """Assemble le contexte d'une fenêtre (continuité, arc, modèle effectif).

    Assemblage unique partagé par la traduction et l'évaluation d'une
    proposition manuelle — délégué à `rebuild_window_context` (production et
    replay d'invalidation : même implémentation, sinon les hash deviennent
    irreproductibles, invariant 6). `effort_window` porte le calcul de
    difficulté (C2.2) quand la fenêtre jugée diffère de la fenêtre réellement
    traduite : la difficulté se décide sur le chapitre entier, jamais sur le seul
    segment candidat (le spec effectif entre dans `context_hash`, invariant 6).
    """
    chapter = next(c for c in work.chapters if c.index == window.chapter_index)
    return await rebuild_window_context(
        session,
        work,
        bible,
        alias_index,
        chapter,
        window.segments,
        translator_cfg,
        prompt_version,
        effort_window=effort_window,
    )


def _window_source_units(window: Window, source_language: str) -> int:
    """Volume source de la fenêtre pour le score MQM normalisé (lot B-2).

    Unité par profil (`LanguageProfile.is_cjk`) : mots en alphabétique,
    caractères en CJK — aucune règle par paire de langues.
    """
    return routing.count_source_units(
        "\n".join(seg.source_text for seg in window.segments),
        is_cjk=get_profile(source_language).is_cjk,
    )


async def evaluate_candidate(
    session: AsyncSession,
    session_factory: async_sessionmaker[AsyncSession],
    work: Work,
    gateway: LlmGateway,
    settings: Settings,
    models: ModelsConfig,
    *,
    segment_id: str,
    texte: str,
    translation_id: int,
) -> tuple[list[DeterministicCheck], JudgeResult | None, RoutingDecision]:
    """Évalue une proposition de traduction (relecture humaine) **sans la finaliser** (W9).

    QA complet sur le seul segment proposé : contrôles déterministes + juge
    multi-pass (rôle `judge`, famille différente du traducteur — invariant 5).
    Le contexte est celui de la fenêtre réelle du chapitre (continuité, arc,
    bible) ; les résultats sont journalisés sur la ligne `translations`
    concernée (`qa_results`, issues du juge incluses). Le verdict est
    consultatif : c'est l'humain qui accepte ou signale ensuite. Le score est
    normalisé sur le **segment** (B-3, `routing.SEGMENT_SCORE_VERSION`) : il ne
    se compare jamais à un score de fenêtre (§6.1).
    """
    bible = await persist.load_bible(session, work.id)
    if bible is None:
        raise ValueError(f"bible introuvable pour l'œuvre {work.id} (pré-passe requis)")
    alias_index = AliasIndex([(a.alias_form, a.entity_id) for a in bible.aliases])

    chapter = next(
        (c for c in work.chapters if any(s.id == segment_id for s in c.segments)), None
    )
    if chapter is None:
        raise ValueError(f"segment introuvable : {segment_id}")
    seg = next(s for s in chapter.segments if s.id == segment_id)

    window = Window(work_id=work.id, chapter_index=chapter.index, segments=(seg,))
    chapter_window = Window(
        work_id=work.id, chapter_index=chapter.index, segments=tuple(chapter.segments)
    )
    # Contexte de la fenêtre réelle du chapitre : continuité et arc partagés ;
    # la difficulté (et l'escalade de modèle) se décide sur le chapitre entier.
    context, _eff_cfg, _effort = await _build_window_context(
        session,
        work,
        bible,
        alias_index,
        window,
        translator_cfg=models.get("translator"),
        prompt_version=settings.prompts_version,
        effort_window=chapter_window,
    )

    translations = {seg.id: texte}
    checks = deterministic.run_deterministic_checks(
        window,
        translations,
        bible,
        alias_index,
        source_language=work.source_language,
        target_language=work.target_language,
        generic=_generic_thresholds(settings),
    )
    _, _, _, judge_prompt, judge_confirm_prompt = _format_prompts(
        "",
        "",
        judge_mod.load_judge_prompt(settings.prompts_dir, settings.prompts_version),
        "",
        judge_mod.load_judge_confirm_prompt(settings.prompts_dir, settings.prompts_version),
        work.source_language,
        work.target_language,
    )
    judge_model = models.get("judge").spec
    judge_outcome: judge_mod.JudgeOutcome | None = None
    judge_unavailable: str | None = None
    try:
        judge_outcome = await judge_mod.judge_window(
            gateway,
            session,
            context,
            translations,
            judge_prompt=judge_prompt,
            confirm_prompt=judge_confirm_prompt,
            prompt_version=settings.prompts_version,
            judge_model=judge_model,
            passes=settings.judge_passes,
            target_language=work.target_language,
            bible_version=bible.version,
            session_factory=session_factory,
            concurrency=settings.llm_phase_concurrency,
            call_context=_call_context(window),
        )
    except judge_mod.JudgeUnavailableError as exc:
        # Avis consultatif (D-J30/D-J33) : le juge indisponible ne bloque pas
        # l'évaluation déterministe ni la proposition.
        judge_unavailable = exc.reason
    judge_result = judge_outcome.result if judge_outcome is not None else None
    decision = routing.route(checks, judge_result, settings=settings)

    threshold_set_id = build_threshold_set(settings).id
    await _persist_qa(
        session,
        translation_id=translation_id,
        kind="deterministic",
        checks=checks,
        score=None,
        verdict=decision.value,
        judge_model=None,
        threshold_set=threshold_set_id,
    )
    await _persist_qa(
        session,
        translation_id=translation_id,
        kind="judge",
        checks=None,
        score=(
            None
            if judge_result is None
            else routing.score(
                judge_result,
                source_units=_window_source_units(window, work.source_language),
                settings=settings,
            )
        ),
        verdict=decision.value,
        judge_model=judge_model,
        judge_passes=(
            [p.to_dict() for p in judge_outcome.passes] if judge_outcome is not None else None
        ),
        judge_result=judge_result,
        judge_unavailable=judge_unavailable,
        score_version=routing.SEGMENT_SCORE_VERSION,
        threshold_set=threshold_set_id,
    )
    return checks, judge_result, decision


@dataclass(frozen=True)
class SegmentProposal:
    """Proposition IA d'un segment : texte et provenance de l'appel, non persistée.

    `cached` est vrai quand la clé d'idempotence était déjà servie (aucune
    nouvelle requête LLM). `reasoning_fallback` est vrai quand un levier de
    raisonnement du rôle traducteur n'était pas compatible avec le profil publié
    du modèle choisi : l'appel est alors parti **sans** raisonnement, jamais avec
    un levier incompatible (les paramètres stockés du rôle ne sont pas modifiés).
    """

    text: str
    model: str
    model_label: str
    latency_ms: int
    cost_usd: float
    thinking: bool | None
    cached: bool
    reasoning_fallback: bool
    reasoning_note: str | None


def proposal_idempotency_key(
    context: AssembledContext,
    *,
    segment_id: str,
    model_id: int,
    translator_model: str,
    prompt_version: str,
    translate_prompt: str,
    bible_version: int | None,
    analyst_model: str,
    reasoning_effort: str | None,
) -> str:
    """Clé stable d'une proposition IA (invariant 1/4/6/9).

    Elle porte uniquement des IDs, versions et empreintes de contenu : segment,
    `context_hash` (source + continuité + bible + prompt + modèle), version de
    bible, version de prompt, ID du modèle choisi, modèle analyste, spec effectif
    du traducteur (modèle + leviers) et empreinte du prompt de traduction. Jamais
    de texte brut et jamais de clé aléatoire : une demande répétée repart du cache.
    """
    return (
        "ai-proposal:"
        + idempotency_key(
            "ai-proposal",
            segment_id,
            context.context_hash,
            str(bible_version),
            prompt_version,
            str(model_id),
            translator_model,
            analyst_model,
            reasoning_effort or "",
            prompt_fingerprint(translate_prompt),
        )
    )


async def propose_segment(
    session: AsyncSession,
    work: Work,
    bible: Bible,
    alias_index: AliasIndex,
    chapter: Chapter,
    segment: IrSegment,
    *,
    gateway: LlmGateway,
    settings: Settings,
    translator_cfg: RoleConfig,
    model_id: int,
    model_label: str,
    prompt_version: str,
    reasoning_fallback: bool = False,
    reasoning_note: str | None = None,
) -> SegmentProposal:
    """Traduit **un** segment avec le contexte de production, sans rien persister.

    Même assemblage que la traduction réelle (`_build_window_context` : bible,
    résumés, continuité intra-chapitre, arc, analyse de scène), même prompt de
    traduction, même gateway/journalisation. Seuls le modèle et le backend du
    rôle traducteur sont remplacés, en mémoire, pour cet appel : la config
    stockée n'est jamais modifiée. Aucune ligne `translations`, aucun brouillon,
    aucun statut de segment, aucun appel au juge.
    """
    window = Window(work_id=work.id, chapter_index=chapter.index, segments=(segment,))
    # Difficulté (C2.2) évaluée sur le chapitre entier, comme la production.
    effort_window = Window(
        work_id=work.id, chapter_index=chapter.index, segments=tuple(chapter.segments)
    )
    context, eff_cfg, translator_effort = await _build_window_context(
        session,
        work,
        bible,
        alias_index,
        window,
        translator_cfg=translator_cfg,
        prompt_version=prompt_version,
        effort_window=effort_window,
    )
    scene_prompt, translate_prompt, _, _, _ = _format_prompts(
        scene_mod.load_scene_prompt(settings.prompts_dir, prompt_version),
        translator_mod.load_translate_prompt(settings.prompts_dir, prompt_version),
        "",
        "",
        None,
        work.source_language,
        work.target_language,
    )
    analyst_cfg = gateway.models.get("analyst")
    analyst_model = analyst_cfg.spec
    analyst_model_plain = without_thinking(analyst_cfg).spec
    # Frontière de transaction : l'analyse de scène et la traduction sont des
    # appels hors requête ; aucune écriture du endpoint ne reste ouverte.
    await session.commit()
    scene = await scene_mod.analyze_scene(
        gateway,
        session,
        context,
        scene_prompt=scene_prompt,
        prompt_version=prompt_version,
        analyst_model=analyst_model,
        analyst_model_plain=analyst_model_plain,
        bible_version=bible.version,
    )
    await session.commit()

    # Le gateway résout le rôle à chaque appel : on lui donne la variante
    # effective (modèle choisi + leviers compatibles), en mémoire seulement.
    gateway.models = replace(
        gateway.models,
        roles={**gateway.models.roles, "translator": eff_cfg},
    )
    key = proposal_idempotency_key(
        context,
        segment_id=segment.id,
        model_id=model_id,
        translator_model=eff_cfg.spec,
        prompt_version=prompt_version,
        translate_prompt=translate_prompt,
        bible_version=bible.version,
        analyst_model=analyst_model,
        reasoning_effort=translator_effort,
    )
    existing = await find_llm_call(session, key)
    cached = (
        existing is not None
        and existing.status == "ok"
        and existing.payload_ref is not None
    )
    text, call = await translator_mod.translate_segment_proposal(
        gateway,
        session,
        context,
        scene,
        key=key,
        translate_prompt=translate_prompt,
        prompt_version=prompt_version,
        analyst_model=analyst_model,
        translator_model=eff_cfg.spec,
        reasoning_effort=translator_effort,
        target_language=work.target_language,
        bible_version=bible.version,
        call_context=_call_context(window),
    )
    thinking = (
        False
        if eff_cfg.thinking is False
        else (
            True
            if (
                eff_cfg.thinking is True
                or eff_cfg.reasoning_effort is not None
                or eff_cfg.reasoning_budget is not None
            )
            else None
        )
    )
    return SegmentProposal(
        text=text,
        model=call.model,
        model_label=model_label,
        latency_ms=call.latency_ms,
        cost_usd=call.cost_usd,
        thinking=thinking,
        cached=cached,
        reasoning_fallback=reasoning_fallback,
        reasoning_note=reasoning_note,
    )


async def rejudge_windows(
    session: AsyncSession,
    session_factory: async_sessionmaker[AsyncSession],
    work: Work,
    gateway: LlmGateway,
    settings: Settings,
    models: ModelsConfig,
    *,
    chapter_indices: set[int] | None = None,
) -> dict[str, int]:
    """Re-juge les fenêtres publiées avec le rôle `judge` courant — sans réparation (D-J1).

    Remplace la paire QA de chaque fenêtre : les lignes `qa_results`
    (`deterministic` + `judge`) des lignes **publiées machine** du chapitre
    sont supprimées, puis chaque paire est ré-écrite sur la première ligne
    publiée machine de sa fenêtre — les fenêtres sont les groupes de
    `context_hash` réellement produits (F-7) : la convention « une paire par
    fenêtre » (29/10) tient, jamais deux verdicts coexistants. Les traductions
    publiées ne sont **jamais**
    touchées (pas de réparation, pas de re-traduction) : le verdict reste
    consultatif (W9). Les textes jugés sont ceux **publiés** (éditions humaines
    comprises) ; la scène (B-7) passe par `analyze_scene` — rejouée du cache
    d'idempotence quand la fenêtre l'a déjà produite. Retourne les compteurs :
    `windows`, `skipped`, `judge_calls` (0 en intégralité cache).
    """
    bible = await persist.load_bible(session, work.id)
    if bible is None:
        raise ValueError(f"bible introuvable pour l'œuvre {work.id} (pré-passe requis)")
    alias_index = AliasIndex([(a.alias_form, a.entity_id) for a in bible.aliases])
    prompt_version = settings.prompts_version
    scene_prompt, _translate_prompt, judge_prompt, _repair_prompt, judge_confirm_prompt = _format_prompts(
        scene_mod.load_scene_prompt(settings.prompts_dir, prompt_version),
        "",
        judge_mod.load_judge_prompt(settings.prompts_dir, prompt_version),
        "",
        judge_mod.load_judge_confirm_prompt(settings.prompts_dir, prompt_version),
        work.source_language,
        work.target_language,
    )
    analyst_model = models.get("analyst").spec
    analyst_model_plain = without_thinking(models.get("analyst")).spec
    translator_cfg = models.get("translator")
    judge_model = models.get("judge").spec
    threshold_set_id = build_threshold_set(settings).id
    counts = {"windows": 0, "skipped": 0, "judge_calls": 0}
    for chapter in work.chapters:
        if chapter_indices is not None and chapter.index not in chapter_indices:
            continue
        rows = (
            (
                await session.execute(
                    select(Translation)
                    .where(
                        Translation.segment_id.in_([s.id for s in chapter.segments]),
                        Translation.status.in_(FINAL_STATUSES),
                    )
                )
            )
            .scalars()
            .all()
        )
        published = latest_final_by_segment(rows)
        if not published:
            counts["skipped"] += 1
            continue
        # Fenêtres F-7 : les groupes de `context_hash` des lignes courantes —
        # chaque fenêtre de traduction réellement produite est re-jugée pour
        # elle-même.
        groups = window_groups(chapter.segments, published)
        # Une paire par fenetre : l'ancienne paire est remplacee dans la meme
        # transaction que la nouvelle, apres les appels de juge. Un echec laisse
        # donc les paires precedentes intactes (atomicite du chapitre) ; seules
        # les lignes machine portent une paire (BF-10).
        machine_row_ids = [
            row.id for row in rows if not persist.is_human_model(row.model)
        ]
        pending: list[
            tuple[
                int,
                list[DeterministicCheck],
                str,
                judge_mod.JudgeOutcome | None,
                str | None,
                int,
            ]
        ] = []
        for group_segments in groups.values():
            # Le groupe `None` (sans provenance) reste jugeable : la clé ne
            # sert qu'à délimiter la fenêtre. Les segments sans ligne finale
            # n'ont pas de texte publié — hors fenêtre.
            group_segments = [seg for seg in group_segments if seg.id in published]
            if not group_segments:
                continue
            window = Window(
                work_id=work.id,
                chapter_index=chapter.index,
                segments=tuple(group_segments),
            )
            effort_window = Window(
                work_id=work.id,
                chapter_index=chapter.index,
                segments=tuple(chapter.segments),
            )
            context, _eff_cfg, _effort = await _build_window_context(
                session,
                work,
                bible,
                alias_index,
                window,
                translator_cfg=translator_cfg,
                prompt_version=prompt_version,
                effort_window=effort_window,
            )
            translations = {seg.id: published[seg.id].texte for seg in group_segments}
            scene: SceneAnalysis = await scene_mod.analyze_scene(
                gateway, session, context,
                scene_prompt=scene_prompt, prompt_version=prompt_version, analyst_model=analyst_model,
                analyst_model_plain=analyst_model_plain,
                bible_version=bible.version,
            )
            # La scene peut ecrire sa ligne `llm_calls` dans cette session ; la
            # valider avant le juge libere le verrou SQLite (les paires ne sont
            # remplacees qu'apres tous les appels du chapitre).
            await session.commit()
            checks = deterministic.run_deterministic_checks(
                window,
                translations,
                bible,
                alias_index,
                source_language=work.source_language,
                target_language=work.target_language,
                generic=_generic_thresholds(settings),
            )
            judge_outcome: judge_mod.JudgeOutcome | None = None
            judge_unavailable: str | None = None
            try:
                judge_outcome = await judge_mod.judge_window(
                    gateway, session, context, translations,
                    judge_prompt=judge_prompt, confirm_prompt=judge_confirm_prompt,
                    prompt_version=prompt_version, judge_model=judge_model,
                    passes=settings.judge_passes, target_language=work.target_language,
                    scene=scene,
                    bible_version=bible.version,
                    session_factory=session_factory,
                    concurrency=settings.llm_phase_concurrency,
                    call_context=_call_context(window),
                )
            except judge_mod.JudgeUnavailableError as exc:
                judge_unavailable = exc.reason
            judge_result = judge_outcome.result if judge_outcome is not None else None
            decision = routing.route(checks, judge_result, settings=settings)
            # Ancre : première ligne publiée **machine** (les lignes humaines gardent
            # leur propre QA — convention BF-10) ; une fenêtre entièrement humaine
            # n'a pas de paire machine à remplacer.
            anchor = next(
                (
                    published[seg.id]
                    for seg in window.segments
                    if not persist.is_human_model(published[seg.id].model)
                ),
                None,
            )
            if anchor is None:
                counts["skipped"] += 1
                continue
            pending.append(
                (
                    anchor.id,
                    checks,
                    decision.value,
                    judge_outcome,
                    judge_unavailable,
                    _window_source_units(window, work.source_language),
                )
            )
            counts["windows"] += 1
            counts["judge_calls"] += len(judge_outcome.passes) if judge_outcome else 0
        if pending:
            # Remplacement atomique des paires du chapitre : les lignes
            # `llm_calls` des appels ci-dessus sont deja validees (session du
            # juge), la transaction locale ne porte que les `qa_results`.
            for translation_id in machine_row_ids:
                for qa in (
                    await session.execute(
                        select(QaResult).where(
                            QaResult.translation_id == translation_id,
                            QaResult.kind.in_(("deterministic", "judge")),
                        )
                    )
                ).scalars():
                    await session.delete(qa)
            for (
                anchor_id,
                checks,
                verdict,
                judge_outcome,
                judge_unavailable,
                source_units,
            ) in pending:
                judge_result = judge_outcome.result if judge_outcome is not None else None
                await _persist_qa(
                    session, translation_id=anchor_id, kind="deterministic",
                    checks=checks, score=None, verdict=verdict, judge_model=None,
                    threshold_set=threshold_set_id,
                )
                await _persist_qa(
                    session, translation_id=anchor_id, kind="judge",
                    checks=None,
                    score=(
                        None
                        if judge_result is None
                        else routing.score(
                            judge_result,
                            source_units=source_units,
                            settings=settings,
                        )
                    ),
                    verdict=verdict, judge_model=judge_model,
                    judge_passes=(
                        [p.to_dict() for p in judge_outcome.passes]
                        if judge_outcome is not None
                        else None
                    ),
                    judge_result=judge_result,
                    judge_unavailable=judge_unavailable,
                    score_version=routing.SCORE_VERSION,
                    threshold_set=threshold_set_id,
                )
            await session.commit()
    return counts


async def _persist_qa(
    session: AsyncSession,
    *,
    translation_id: int,
    kind: str,
    checks: list[DeterministicCheck] | None,
    score: float | None,
    verdict: str | None,
    judge_model: str | None,
    judge_passes: list[dict[str, object]] | None = None,
    judge_result: JudgeResult | None = None,
    judge_unavailable: str | None = None,
    score_version: str | None = None,
    threshold_set: str | None = None,
) -> None:
    """Journalise le résultat QA ; côté juge, `judge_passes` épingle la provenance
    de chaque passe (spec du modèle + clé + confiance — invariant 9).

    `judge_result` (relecture) enrichit la charge avec les issues agrégées du
    juge : sans elles, l'humain ne peut pas évaluer la qualité d'une proposition.
    `judge_unavailable` (code borné `truncated`/`schema`/`response`/`empty`)
    marque une évaluation **indisponible** — distincte d'un verdict propre : le
    score reste `None`, jamais un `1.0` fabriqué. `empty` = passe vide (aucune
    issue, confiance 0.0), écartée de l'agrégation.
    `score_version` (`qa/routing.SCORE_VERSION`, migration `0021`) marque le
    protocole du `score` : jamais de comparaison entre deux versions.
    `threshold_set` (`qa/thresholds.ThresholdSet.id`, migration `0022`) marque
    le jeu de seuils appliqué : jamais de comparaison entre deux jeux (§2.1).
    """
    if checks is not None:
        payload: Any = [c.model_dump() for c in checks]
    elif judge_passes is not None or judge_result is not None or judge_unavailable is not None:
        # Enveloppe unique pour le juge : passes + issues agrégées + confiance —
        # un seul schéma pour les lecteurs de provenance et l'écran de relecture.
        # `unavailable` est un code borné, jamais le texte brut du modèle.
        payload = {
            "passes": judge_passes or [],
            "issues": [i.model_dump() for i in judge_result.issues] if judge_result else [],
            "confidence": judge_result.confidence if judge_result else None,
            "notes": judge_result.notes if judge_result else None,
        }
        if judge_unavailable is not None:
            payload["unavailable"] = judge_unavailable
    else:
        payload = None
    session.add(
        QaResult(
            translation_id=translation_id,
            kind=kind,
            checks=encode_qa_payload(payload),
            score=score,
            score_version=score_version,
            threshold_set=threshold_set,
            verdict=verdict,
            judge_model=judge_model,
        )
    )
    await session.flush()


async def sync_chapter_status(session: AsyncSession, work_id: str, chapter_index: int) -> str:
    """Refixe `chapters.status` sur l'état réel des traductions du chapitre (W6).

    Valeurs : `ingested` (aucune traduction finale) → `translated` / `flagged`
    (verdict QA de la fenêtre) → `stale` (invalidation bible, à re-traduire).
    Idempotent : appelé en fin de chapitre et sur les chapitres sautés.
    """
    chapter_id = f"{work_id}.c{chapter_index:04d}"
    statuses = (
        (
            await session.execute(
                select(Translation.status)
                .join(Segment, Segment.id == Translation.segment_id)
                .where(Segment.chapter_id == chapter_id)
            )
        )
        .scalars()
        .all()
    )
    if any(s == "flagged" for s in statuses):
        status = "flagged"
    elif any(s == "accepted" for s in statuses):
        status = "translated"
    elif any(s == "stale" for s in statuses):
        status = "stale"
    else:
        status = "ingested"
    await session.execute(
        update(ChapterRow).where(ChapterRow.id == chapter_id).values(status=status)
    )
    return status


async def _persist_segment_terms(
    session: AsyncSession,
    segments: list[IrSegment],
    alias_index: AliasIndex,
    decisions: dict[str, TermDecision],
) -> None:
    """Persiste les dépendances segment↔entité (invariant 6 : alimente l'invalidation)."""
    for seg in segments:
        counts = alias_index.counts_by_entity(seg.source_text)
        for entity_id, count in counts.items():
            decision = decisions.get(entity_id)
            version = decision.version if decision is not None else 0
            existing = (
                (
                    await session.execute(
                        select(SegmentTerm).where(
                            SegmentTerm.segment_id == seg.id,
                            SegmentTerm.entity_id == entity_id,
                        )
                    )
                )
                .scalars()
                .first()
            )
            if existing is not None:
                existing.decision_version = version
                existing.occurrence_count = count
            else:
                session.add(
                    SegmentTerm(
                        segment_id=seg.id,
                        entity_id=entity_id,
                        decision_version=version,
                        occurrence_count=count,
                    )
                )
    await session.flush()


def _second_chance_cfg(models: ModelsConfig, settings: Settings) -> RoleConfig | None:
    """Rôle de seconde chance, ou `None` si le gate est fermé (pas de défaut).

    Le mécanisme ne s'active que si le réglage `settings.second_chance` est posé
    (`FACTORY_SECOND_CHANCE=1`) **et** que le rôle `SECOND_CHANCE_ROLE` est
    configuré dans la webui — gate, jamais un défaut : objectif A/B mesurable
    (ablation) avant toute activation par défaut.
    """
    if not settings.second_chance:
        return None
    return models.roles.get(SECOND_CHANCE_ROLE)


async def _translate_chapter(
    session: AsyncSession,
    work: Work,
    bible: Bible,
    alias_index: AliasIndex,
    chapter: Chapter,
    *,
    gateway: LlmGateway,
    settings: Settings,
    prompt_version: str,
    analyst_model: str,
    analyst_model_plain: str | None = None,
    translator_cfg: RoleConfig,
    judge_model: str,
    scene_prompt: str,
    translate_prompt: str,
    judge_prompt: str,
    judge_confirm_prompt: str | None,
    repair_prompt: str,
    second_chance_cfg: RoleConfig | None = None,
    sc_queue: list[_SecondChanceCandidate] | None = None,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
    sub: ChapterSubProgress | None = None,
    translator_limits: ModelWindowLimits | None = None,
    job_id: int | None = None,
) -> ChapterResult:
    """Traduit un chapitre par sous-fenêtres adaptatives (F-7).

    Découpage a priori (`plan_translation_windows`) au-delà du seuil estimé de
    tokens de sortie, repli par division sur `LlmTruncatedError` (dans
    `translate_window`), chevauchement de continuité intra-chapitre
    (`window_tail`), `context_hash` par sous-fenêtre. Un chapitre long ne
    échoue plus entièrement : la plus petite unité non traduite porte la seule
    défaillance. La difficulté (C2.2) se décide sur le chapitre entier — même
    spec effectif pour toutes les sous-fenêtres (replay d'invalidation).

    `translator_limits` est résolu une seule fois par run (avant le fan-out des
    arcs) et passé en valeur immuable : aucun chapitre concurrent n'écrit dans
    l'état partagé de la passerelle (`gateway.models.window_limits`).
    """
    chapter_window = Window(
        work_id=work.id,
        chapter_index=chapter.index,
        segments=tuple(chapter.segments),
    )
    if translator_limits is None:
        translator_limits = await _translator_window_limits(
            session, gateway, translator_cfg
        )
    limits = translator_limits
    eff_cfg, _effort = effective_translator(translator_cfg, chapter_window, bible)
    units = translator_mod.plan_translation_windows(chapter.segments, role=eff_cfg, limits=limits)
    result = ChapterResult(chapter_index=chapter.index, segment_count=len(chapter.segments))
    skipped = 0
    total_units = len(units)
    for unit_index, unit_segments in enumerate(units, start=1):
        unit_sub = sub
        if sub is not None:

            async def unit_sub(
                phase: str,
                message: str,
                task: dict[str, Any] | None = None,
                *,
                _index: int = unit_index,
                _total: int = total_units,
            ) -> None:
                await sub(
                    phase,
                    message,
                    task
                    or counter(
                        _index,
                        _total,
                        "windows",
                        "qa" if phase == "qa" else "translation",
                    ),
                )

        unit_skipped = await _translate_window_unit(
            session,
            work,
            bible,
            alias_index,
            chapter,
            unit_segments,
            gateway=gateway,
            settings=settings,
            prompt_version=prompt_version,
            analyst_model=analyst_model,
            analyst_model_plain=analyst_model_plain,
            translator_cfg=translator_cfg,
            judge_model=judge_model,
            scene_prompt=scene_prompt,
            translate_prompt=translate_prompt,
            judge_prompt=judge_prompt,
            judge_confirm_prompt=judge_confirm_prompt,
            repair_prompt=repair_prompt,
            second_chance_cfg=second_chance_cfg,
            sc_queue=sc_queue,
            session_factory=session_factory,
            sub=unit_sub,
            chapter_result=result,
            job_id=job_id,
        )
        skipped += 1 if unit_skipped else 0
    result.skipped = bool(units) and skipped == len(units)
    return result


async def _translator_window_limits(
    session: AsyncSession, gateway: LlmGateway, translator_cfg: RoleConfig
) -> ModelWindowLimits:
    """Limites de fenêtre du modèle traducteur (épinglées, jamais « illimitées »).

    Lecture seule : la valeur deja epinglee par la configuration est preferee ;
    sinon elle est resolue sans etre ecrite dans l'etat partage de la passerelle.
    L'appelant resout une fois par run et passe la valeur immuable aux chapitres.
    """
    limits = gateway.models.window_limits.get("translator")
    if limits is None:
        from factory.llm.config_store import resolve_model_window_limits

        limits = await resolve_model_window_limits(session, translator_cfg)
    return limits


async def _translate_window_unit(
    session: AsyncSession,
    work: Work,
    bible: Bible,
    alias_index: AliasIndex,
    chapter: Chapter,
    unit_segments: Sequence[IrSegment],
    *,
    gateway: LlmGateway,
    settings: Settings,
    prompt_version: str,
    analyst_model: str,
    analyst_model_plain: str | None = None,
    translator_cfg: RoleConfig,
    judge_model: str,
    scene_prompt: str,
    translate_prompt: str,
    judge_prompt: str,
    judge_confirm_prompt: str | None,
    repair_prompt: str,
    second_chance_cfg: RoleConfig | None = None,
    sc_queue: list[_SecondChanceCandidate] | None = None,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
    sub: ChapterSubProgress | None = None,
    chapter_result: ChapterResult,
    job_id: int | None = None,
) -> bool:
    """Traduit une sous-fenêtre ; accumule dans `chapter_result` (F-7).

    Retourne True si la fenêtre était déjà finalisée (saut, zéro appel LLM).
    """
    window = Window(
        work_id=work.id,
        chapter_index=chapter.index,
        segments=tuple(unit_segments),
    )
    # Provenance commune aux appels de cette fenetre (job, chapitre, fenetre).
    base_context = _call_context(window, job_id=job_id)
    # C2.2 : difficulté sur le chapitre entier, jamais sur la seule sous-fenêtre.
    effort_window = Window(
        work_id=work.id,
        chapter_index=chapter.index,
        segments=tuple(chapter.segments),
    )
    context, eff_cfg, translator_effort = await _build_window_context(
        session,
        work,
        bible,
        alias_index,
        window,
        translator_cfg=translator_cfg,
        prompt_version=prompt_version,
        effort_window=effort_window,
    )
    translator_model = eff_cfg.spec

    # M4 : persiste les dépendances segment↔entité (invariant 6 : invalidation).
    decisions_map: dict[str, TermDecision] = {d.entity_id: d for d in bible.decisions}
    await _persist_segment_terms(session, list(window.segments), alias_index, decisions_map)
    # Commit aux frontières d'étape : aucune transaction d'écriture ne reste
    # ouverte pendant les appels LLM ni pendant les fan-out parallèles (passes du
    # juge, sessions dédiées) — sinon verrou SQLite partagé = deadlock.
    await session.commit()

    if not chapter_result.context_hash:
        chapter_result.context_hash = context.context_hash
    if await _is_finalized(session, context.context_hash, len(window.segments)):
        await _sub_emit(sub, "traduction", "déjà finalisé (saut)")
        await sync_chapter_status(session, work.id, chapter.index)
        # Reprise : la fenêtre finalisée `flagged` sans tentative persistée reste
        # due (la file d'un run interrompu est perdue avec lui) — re-collecte si
        # le gate est ouvert (invariant 6 : une tentative par fenêtre, jamais deux).
        if sc_queue is not None and second_chance_cfg is not None:
            await _recover_sc_candidate(
                session, window, context,
                gateway=gateway,
                scene_prompt=scene_prompt,
                prompt_version=prompt_version,
                analyst_model=analyst_model,
                analyst_model_plain=analyst_model_plain,
                bible_version=bible.version,
                source_language=work.source_language,
                second_chance_cfg=second_chance_cfg,
                sc_queue=sc_queue,
                chapter_result=chapter_result,
                settings=settings,
                job_id=job_id,
            )
        return True

    # 1. Analyse de scène.
    await _sub_emit(sub, "traduction", "analyse de scène")
    scene: SceneAnalysis = await scene_mod.analyze_scene(
        gateway, session, context,
        scene_prompt=scene_prompt, prompt_version=prompt_version, analyst_model=analyst_model,
        analyst_model_plain=analyst_model_plain,
        bible_version=bible.version,
    )
    await session.commit()

    # D-9 : canal « locuteurs de la scène » — les formes non triviales voyagent
    # avec le résultat du chapitre jusqu'à la phase delta (frontière de lot).
    # Garde source : seules les surfaces verbatim du chapitre sont retenues.
    chapter_source = "\n".join(seg.source_text for seg in chapter.segments)
    chapter_result.delta_speakers.extend(
        obs.form
        for obs in speaker_observations(
            scene,
            chapter.index,
            source_text=chapter_source,
            source_language=work.source_language,
        )
    )

    # C2.2 : `scene.risk_segments` arrive après l'assemblage — ses risques ne
    # peuvent escalader que la réparation (le spec effectif entre dans
    # `repair_key`).
    repair_cfg, repair_effort = (
        escalate_effort(eff_cfg) if scene.risk_segments else (eff_cfg, translator_effort)
    )
    repair_model = repair_cfg.spec

    # 2. Passe de traduction.
    await _sub_emit(sub, "traduction", "passe de traduction")
    translations = await translator_mod.translate_window(
        gateway, session, context, scene,
        translate_prompt=translate_prompt, prompt_version=prompt_version,
        analyst_model=analyst_model, translator_model=translator_model,
        reasoning_effort=translator_effort, target_language=work.target_language,
        bible_version=bible.version,
        call_context=base_context,
    )
    await session.commit()

    # 2 bis. F-9 : `scene.risk_segments` escalade la passe initiale par un
    # **second appel ciblé**. L'analyse de scène arrive après l'assemblage du
    # contexte : le spec escaladé ne peut pas entrer dans son `context_hash`,
    # donc l'escalade est un appel distinct (namespace `scene_risk`,
    # `goal="reformulate"`), uniquement sur les segments à risque de la fenêtre.
    # `repaired_rows` porte la provenance des textes ainsi produits.
    repaired_rows: dict[str, _AttemptRecord] = {}
    risk_targets = [
        seg_id for seg_id in window.segment_ids if seg_id in set(scene.risk_segments)
    ]
    if risk_targets:
        await _sub_emit(
            sub,
            "traduction",
            f"second appel ciblé (scène) : {len(risk_targets)} segment(s) à risque",
        )
        risk_translations = dict(translations)
        risk_texts = await repair_mod.repair_window(
            gateway, session, context, window, risk_targets, translations, [], [],
            repair_prompt=repair_prompt, prompt_version=prompt_version,
            translator_model=repair_model, attempt=SCENE_RISK_ATTEMPT,
            reasoning_effort=repair_effort or repair_cfg.reasoning_effort,
            target_language=work.target_language,
            bible_version=bible.version,
            key_namespace="scene_risk", scene=scene, goal="reformulate",
            call_context=base_context,
        )
        for seg_id in risk_targets:
            if seg_id not in risk_texts:
                continue
            translations[seg_id] = risk_texts[seg_id]
            repaired_rows[seg_id] = _AttemptRecord(
                idempotency_key=repair_mod.scene_risk_row_key(
                    context, risk_targets, [], [], SCENE_RISK_ATTEMPT,
                    repair_model, seg_id,
                    repair_prompt=repair_prompt, scene=scene, goal="reformulate",
                    window=window, translations=risk_translations,
                ),
                attempt=SCENE_RISK_ATTEMPT,
                model=repair_model,
                prompt_fingerprint=prompt_fingerprint(repair_prompt),
                texte=risk_texts[seg_id],
            )
        await session.commit()

    # 3. QA déterministe + juge multi-pass, boucle de réparation (max
    # `MAX_REPAIR_ATTEMPTS` rondes de réparation).
    # C2.1 : mode renforcé sur les fenêtres à enjeu (difficulté C2.2 ou risques
    # de scène) — les passes du juge sont agrégées (majorité, médiane).
    judge_reason = _hard_window_reason(window, bible, scene)
    judge_passes = (
        settings.judge_passes_reinforced if judge_reason else settings.judge_passes
    )
    judge_context = replace(base_context, hard_window_reason=judge_reason)
    checks: list[DeterministicCheck] = []
    judge_result: JudgeResult | None = None
    judge_outcome: judge_mod.JudgeOutcome | None = None
    judge_unavailable: str | None = None
    decision = RoutingDecision.ACCEPTED
    repair_round = 0
    # Segments réellement réparés : clé + spec de la **dernière ronde** qui les
    # a touchés, calculés sur son QA pré-réparation (invariant 6 et 9).
    while True:
        await _sub_emit(sub, "qa", f"vérifications déterministes + juge ({judge_passes} passe(s))")
        checks = deterministic.run_deterministic_checks(
            window, translations, bible, alias_index,
            source_language=work.source_language, target_language=work.target_language,
            scene=scene, generic=_generic_thresholds(settings),
        )
        judge_outcome = None
        judge_unavailable = None
        try:
            judge_outcome = await judge_mod.judge_window(
                gateway, session, context, translations,
                judge_prompt=judge_prompt, confirm_prompt=judge_confirm_prompt,
                prompt_version=prompt_version, judge_model=judge_model,
                passes=judge_passes, target_language=work.target_language,
                scene=scene,
                bible_version=bible.version,
                session_factory=session_factory,
                concurrency=settings.llm_phase_concurrency,
                call_context=judge_context,
            )
        except judge_mod.JudgeUnavailableError as exc:
            # Avis consultatif (D-J30/D-J33) : juge indisponible -> le pipeline
            # continue sur les seuls contrôles déterministes, sans score fabriqué.
            judge_unavailable = exc.reason
            await _sub_emit(sub, "qa", f"juge indisponible ({exc.reason}) : verdict omis")
        judge_result = judge_outcome.result if judge_outcome is not None else None
        decision = routing.route(checks, judge_result, settings=settings)
        # B-6 : re-juge renforcé **avant** publication `flagged`, déclenché par le
        # désaccord inter-passes sur la présence d'un défaut `major+` (jamais la
        # confiance auto-déclarée tant que H9 n'est pas tranchée) ; seuil
        # `judge_disagreement_rejudge` fixé avant mesure. Une seule bascule :
        # après re-juge, `judge_passes` est déjà au mode renforcé. Le verdict
        # `repair` (puis ses rondes, qui re-jugent) n'est pas concerné — « avant
        # flagged » porte sur le verdict `flagged`.
        if (
            judge_outcome is not None
            and decision == RoutingDecision.FLAGGED
            and judge_passes < settings.judge_passes_reinforced
        ):
            disagreement = judge_mod.interpass_disagreement(judge_outcome.passes)
            if disagreement >= settings.judge_disagreement_rejudge:
                judge_passes = settings.judge_passes_reinforced
                await _sub_emit(
                    sub,
                    "qa",
                    f"re-juge renforcé ({judge_passes} passe(s)) : désaccord inter-passes "
                    f"{disagreement:.2f} ≥ {settings.judge_disagreement_rejudge:.2f}",
                )
                continue
        if decision != RoutingDecision.REPAIR or repair_round >= repair_mod.MAX_REPAIR_ATTEMPTS:
            break
        # Reparation ciblee : seuls les **suspects des controles deterministes
        # en echec** (`segment_ids`) peuvent cibler une reparation (D-J30) ; le
        # juge est consultatif et ne declenche jamais de reparation.
        # F-6 : reparation **locale** - un echec deterministe sans segment
        # n'entraine plus la reparation de la fenetre entiere (T6) : il
        # s'attribue aux locus probables (segments a risque de la scene) ou
        # degrade en `warning` (`repair_targets`).
        judge_issues = list(judge_result.issues) if judge_result is not None else []
        failed_ids = routing.repair_targets(
            window.segment_ids, judge_issues, checks,
            risk_segments=scene.risk_segments,
        )
        if not failed_ids:
            await _sub_emit(sub, "qa", "défauts non localisés : warning (aucune réparation)")
            break
        failed_set = set(failed_ids)
        repair_round += 1
        chapter_result.repair_attempts += 1
        await _sub_emit(sub, "qa", f"réparation ronde {repair_round} · {len(failed_ids)} segment(s)")
        repaired = await repair_mod.repair_window(
            gateway, session, context, window, failed_ids, translations, judge_issues, checks,
            repair_prompt=repair_prompt, prompt_version=prompt_version,
            translator_model=repair_model, attempt=repair_round,
            reasoning_effort=repair_effort or repair_cfg.reasoning_effort,
            target_language=work.target_language,
            bible_version=bible.version,
            scene=scene,
            call_context=base_context,
        )
        for seg_id, texte in repaired.items():
            if seg_id not in failed_set:
                continue  # la réparation ne touche que les segments signalés
            repaired_rows[seg_id] = _AttemptRecord(
                idempotency_key=repair_mod.repair_row_key(
                    context, failed_ids, judge_issues, checks, repair_round, repair_model, seg_id,
                    repair_prompt=repair_prompt, scene=scene,
                    window=window, translations=translations,
                ),
                attempt=repair_round,
                model=repair_model,
                prompt_fingerprint=prompt_fingerprint(repair_prompt),
                texte=texte,
            )
        translations = {
            **translations,
            **{seg_id: rec.texte for seg_id, rec in repaired_rows.items()},
        }
        # Frontière d'étape : libère les écritures avant la ronde de QA suivante
        # (les passes du juge tournent sur leurs propres sessions).
        await session.commit()

    # 4. Seconde chance : mécanisme différé — le candidat éligible (sortie de
    # boucle « flagged », gate ouvert) est collecté en fin de fonction et traité
    # en fin de run par `_run_second_chance_phase` (lot continu du modèle dédié,
    # invariant 8). Ici, le candidat initial **est** l'état publié.

    # 5. Finalisation : statut accepté / flaggé, persistance des traductions + QA.
    # Invariant 9 : chaque ligne porte le spec qui l'a réellement produite — les
    # segments ni réparés gardent leur ligne initiale (`translation_row_key`,
    # modèle traducteur, tentative 1, écrite si absente) ; les segments réparés
    # sont persistés sous la clé de la ronde qui a produit leur texte final
    # (modèle de réparation, tentative de la ronde). Les lignes de seconde
    # chance (retenues ou écartées) sont persistées par la phase différée.
    final_status = "accepted" if decision == RoutingDecision.ACCEPTED else "flagged"
    # Juge indisponible : aucun score fabriqué (jamais le `1.0` de `score(None)`).
    final_score = (
        None
        if judge_result is None
        else routing.score(
            judge_result,
            source_units=_window_source_units(window, work.source_language),
            settings=settings,
        )
    )
    # Verdict **par segment** (B-3) : chaque ligne publiée porte le statut de
    # **ses** issues localisées + suspects déterministes — le verdict de fenêtre
    # (`final_status`, agrégat) reste celui de la QA partagée et du routage de
    # réparation (B-3 §4).
    seg_statuses = routing.segment_statuses(
        window.segment_ids, checks, judge_result, settings=settings
    )
    await _sub_emit(
        sub, "qa", f"verdict {final_status} · {len(window.segments)} segment(s)"
    )
    await _sub_emit(sub, "traduction", "finalisation")
    # Une seule ligne courante par segment (invariant 9) : finales **et**
    # brouillons d'un contexte précédent (couture M4, invalidation, reprise,
    # proposition humaine en attente) sont conservés mais supplantés. Leurs
    # verdicts disparaissent avec le texte qu'ils décrivaient (règle unique).
    await persist.supersede_open_translations_for_segments(session, window.segment_ids)
    published: dict[str, _AttemptRecord] = dict(repaired_rows)
    # Provenance complète pour la phase de seconde chance différée : l'équivalent
    # `_AttemptRecord` de chaque ligne persistée (clé, modèle, tentative, texte)
    # et son ID de ligne (matériel du garde anti-écrasement).
    initial_rows: dict[str, _AttemptRecord] = {}
    published_row_ids: dict[str, int] = {}
    final_row_id = 0
    for seg_id in window.segment_ids:
        record = published.get(seg_id)
        if record is None:
            record = _AttemptRecord(
                idempotency_key=translator_mod.translation_row_key(
                    context, analyst_model, translator_model, seg_id,
                    translate_prompt=translate_prompt,
                ),
                attempt=1,
                model=translator_model,
                prompt_fingerprint=prompt_fingerprint(translate_prompt),
                texte=translations.get(seg_id, ""),
            )
        row = await _persist_translation(
            session,
            segment_id=seg_id,
            attempt=record.attempt,
            texte=record.texte,
            context_hash=context.context_hash,
            idempotency_key=record.idempotency_key,
            model=record.model,
            prompt_version=prompt_version,
            bible_version=bible.version,
            status=seg_statuses[seg_id].value,
            prompt_fingerprint=record.prompt_fingerprint or None,
        )
        initial_rows[seg_id] = record
        published_row_ids[seg_id] = row.id
        if seg_id == window.segment_ids[0]:
            final_row_id = row.id

    threshold_set_id = build_threshold_set(settings).id
    await _persist_qa(
        session, translation_id=final_row_id, kind="deterministic",
        checks=checks, score=None, verdict=final_status, judge_model=None,
        threshold_set=threshold_set_id,
    )
    await _persist_qa(
        session, translation_id=final_row_id, kind="judge",
        checks=None, score=final_score, verdict=final_status, judge_model=judge_model,
        judge_passes=[p.to_dict() for p in judge_outcome.passes] if judge_outcome else None,
        judge_result=judge_result,
        judge_unavailable=judge_unavailable,
        score_version=routing.SCORE_VERSION,
        threshold_set=threshold_set_id,
    )

    # Comptage par **segment** (B-3 §1) : plus un bloc `len(window.segment_ids)`.
    # Accumulation dans l'agrégat du chapitre (F-7 : une fenêtre par sous-fenêtre).
    chapter_result.accepted += sum(
        1 for st in seg_statuses.values() if st == RoutingDecision.ACCEPTED
    )
    chapter_result.flagged += sum(
        1 for st in seg_statuses.values() if st == RoutingDecision.FLAGGED
    )
    await sync_chapter_status(session, work.id, chapter.index)

    flagged_segments = [sid for sid in window.segment_ids if seg_statuses[sid] == RoutingDecision.FLAGGED]
    # B-3 §3 : la seconde chance se déclenche sur la présence d'au moins un
    # segment douteux (`flagged` ou signalé) — le verdict de fenêtre en est
    # l'agrégat (`final_status`) — et `sc_targets` focalise les segments
    # douteux (jamais les segments propres).
    if sc_queue is not None and second_chance_cfg is not None and (
        final_status == "flagged" or flagged_segments
    ):
        # Collecte du candidat de seconde chance (B-3 §3) : cibles **limitées
        # aux segments douteux** (`flagged` ou signalés) — jamais les segments
        # propres (coût et risque de dégradation). Le reste du matériel est
        # figé ici pour la phase différée (clés calculées sur ce QA
        # pré-réparation).
        sc_targets = _sc_targets(
            window,
            list(judge_result.issues) if judge_result else [],
            list(checks),
            settings=settings,
        )
        sc_queue.append(
            _SecondChanceCandidate(
                chapter_result=chapter_result,
                chapter_index=chapter.index,
                context=context,
                window=window,
                scene=scene,
                sc_targets=sc_targets,
                issues=list(judge_result.issues) if judge_result else [],
                checks=list(checks),
                translations=dict(translations),
                initial_rows=dict(initial_rows),
                published_row_ids=dict(published_row_ids),
                published_statuses={seg: st.value for seg, st in seg_statuses.items()},
                # La référence est le statut **publié** : après épuisement des
                # réparations, une décision REPAIR est publiée comme FLAGGED.
                baseline_decision=(
                    decision
                    if decision == RoutingDecision.ACCEPTED
                    else RoutingDecision.FLAGGED
                ),
                baseline_score=(
                    None
                    if judge_result is None
                    else routing.score(
                        judge_result,
                        source_units=_window_source_units(window, work.source_language),
                        settings=settings,
                    )
                ),
                baseline_accepted=sum(
                    1 for st in seg_statuses.values() if st == RoutingDecision.ACCEPTED
                ),
                judge_passes=judge_passes,
                repair_round=repair_round,
                sc_model=second_chance_cfg.spec,
                sc_reasoning_effort=second_chance_cfg.reasoning_effort,
                job_id=job_id,
            )
        )
    return False


def _sc_targets(
    window: Window,
    issues: list[QaIssue],
    checks: list[DeterministicCheck],
    *,
    settings: Settings,
) -> list[str]:
    """Cibles d'une tentative de seconde chance : les segments **douteux** (B-3 §3).

    Mecanisme distinct de la reparation (D-J30) : les issues du juge peuvent
    participer au ciblage de cette re-traduction differee, mais jamais a une
    reparation ; le routage de reparation ne lit que le deterministe.

    Segments signalés (issues localisées du juge ∪ suspects des contrôles
    déterministes) ou `flagged` par leur verdict de segment — la fenêtre
    entière seulement quand aucun signal ne se localise (doute non
    localisable). Jamais les segments propres : la seconde chance ne dégrade
    pas les segments `accepted`.
    """
    window_ids = set(window.segment_ids)
    signaled = {
        i.segment_id for i in issues if i.segment_id in window_ids
    } | {
        sid for c in checks if not c.passed for sid in c.segment_ids if sid in window_ids
    }
    statuses = routing.segment_statuses(
        window.segment_ids, checks, JudgeResult(issues=issues), settings=settings
    )
    flagged = {sid for sid, st in statuses.items() if st == RoutingDecision.FLAGGED}
    targets = sorted(signaled | flagged)
    return targets if targets else list(window.segment_ids)


async def _writable_segments(
    sc_session: AsyncSession, candidate: _SecondChanceCandidate
) -> list[str]:
    """Garde anti-écrasement : segments dont la ligne publiée est **toujours** la
    ligne épinglée, au **statut inchangé** depuis la collecte (B-3 : le statut
    est par segment), sans aucune autre ligne ouverte (brouillon humain compris).

    La ligne courante se vérifie par son **ID épinglé** (`published_row_ids`) et
    son **statut épinglé** (`published_statuses`), jamais par la tentative la
    plus haute : l'historique supplanté peut porter des tentatives plus hautes
    (réparations, anciennes secondes chances) que la ligne publiée courante
    (invariant 9), et un marquage humain (`accepted` ↔ `flagged`, sans nouvelle
    ligne) change le statut — décision humaine, jamais écrasée.
    """
    writable: list[str] = []
    for seg_id in candidate.window.segment_ids:
        pinned_id = candidate.published_row_ids.get(seg_id)
        expected_status = candidate.published_statuses.get(seg_id)
        if pinned_id is None or expected_status is None:
            continue
        pinned = (
            (await sc_session.execute(select(Translation).where(Translation.id == pinned_id)))
            .scalars()
            .first()
        )
        if pinned is None or pinned.status != expected_status:
            continue
        other = (
            await sc_session.execute(
                select(Translation.id)
                .where(
                    Translation.segment_id == seg_id,
                    Translation.status.in_(OPEN_STATUSES),
                    Translation.id != pinned_id,
                )
                .limit(1)
            )
        ).first()
        if other is not None:
            continue  # édition ou proposition humaine en attente
        writable.append(seg_id)
    return writable


async def _recover_sc_candidate(
    session: AsyncSession,
    window: Window,
    context: AssembledContext,
    *,
    gateway: LlmGateway,
    scene_prompt: str,
    prompt_version: str,
    analyst_model: str,
    analyst_model_plain: str | None,
    bible_version: int | None,
    source_language: str,
    second_chance_cfg: RoleConfig,
    sc_queue: list[_SecondChanceCandidate],
    chapter_result: ChapterResult,
    settings: Settings,
    job_id: int | None = None,
) -> bool:
    """Re-collecte un candidat de seconde chance pour une fenêtre finalisée.

    Reprise après pause ou panne : la file en mémoire meurt avec le run, mais
    une fenêtre `flagged` reste **due** tant qu'aucune tentative n'a été
    persistée (ligne du modèle dédié) — une tentative par fenêtre, jamais deux
    (invariant 9). Le matériel figé est relu depuis la base : lignes publiées
    courantes, QA rattaché à la ligne d'ancrage (contrôles + issues du juge) ;
    le contexte est celui assemblé pour le chapitre (identique à la passe de
    traduction, invariant 6). Une édition ou un brouillon humain rend la
    fenêtre inéligible (jamais contre une décision humaine).

    F-5 : l'analyse de scène est reconstruite ici (rejouée du cache
    `scene_key` quand la fenêtre a déjà été traduite — zéro appel LLM). Sans
    elle, la tentative de seconde chance reprise divergerait du flux normal
    (bloc scène vide, clé d'idempotence différente → jamais rejouée).
    """
    if any(c.chapter_index == window.chapter_index for c in sc_queue):
        return False  # déjà collecté par ce run (la couture re-voit les chapitres)
    rows = (
        (
            await session.execute(
                select(Translation).where(Translation.segment_id.in_(window.segment_ids))
            )
        )
        .scalars()
        .all()
    )
    current: dict[str, Translation] = {}
    for row in rows:
        if row.model == second_chance_cfg.spec:
            return False  # tentative déjà persistée pour cette fenêtre
        if row.status in OPEN_STATUSES:
            if row.segment_id in current or row.status != "flagged":
                return False  # ligne non flaggée ou édition/brouillon en attente
            current[row.segment_id] = row
    if set(current) != set(window.segment_ids):
        return False

    # Matériel QA figé relu depuis la paire rattachée à la ligne d'ancrage
    # (`_persist_qa` : un paire par nature par fenêtre).
    anchor_id = current[window.segment_ids[0]].id
    qa_rows = (
        (
            await session.execute(
                select(QaResult)
                .where(QaResult.translation_id == anchor_id)
                .order_by(QaResult.id)
            )
        )
        .scalars()
        .all()
    )
    checks: list[DeterministicCheck] = []
    judge = JudgeResult()
    judge_available = True
    judge_passes = judge_mod.JUDGE_PASSES_DEFAULT
    for qa in qa_rows:
        payload = decode_qa_payload(qa.checks)
        if qa.kind == "deterministic" and payload:
            checks = [DeterministicCheck.model_validate(c) for c in payload]
        elif qa.kind == "judge" and payload:
            if isinstance(payload, dict) and payload.get("unavailable"):
                # Juge indisponible à la publication : aucun score fabriqué.
                judge_available = False
                continue
            judge = JudgeResult(
                issues=[QaIssue.model_validate(i) for i in payload.get("issues", [])],
                confidence=float(payload.get("confidence") or 0.0),
                notes=payload.get("notes"),
            )
            passes = len(payload.get("passes") or [])
            if passes >= 1:
                judge_passes = passes
    scene = await scene_mod.analyze_scene(
        gateway, session, context,
        scene_prompt=scene_prompt, prompt_version=prompt_version,
        analyst_model=analyst_model, analyst_model_plain=analyst_model_plain,
        bible_version=bible_version,
    )
    await session.commit()
    sc_targets = _sc_targets(window, list(judge.issues), checks, settings=settings)
    sc_queue.append(
        _SecondChanceCandidate(
            chapter_result=chapter_result,
            chapter_index=window.chapter_index,
            context=context,
            window=window,
            scene=scene,
            sc_targets=sc_targets,
            issues=list(judge.issues),
            checks=checks,
            translations={seg: current[seg].texte for seg in window.segment_ids},
            initial_rows={
                seg: _AttemptRecord(
                    idempotency_key=current[seg].idempotency_key,
                    attempt=current[seg].attempt,
                    model=current[seg].model or "",
                    texte=current[seg].texte,
                    prompt_fingerprint=current[seg].prompt_fingerprint or "",
                )
                for seg in window.segment_ids
            },
            published_row_ids={seg: current[seg].id for seg in window.segment_ids},
            published_statuses={seg: current[seg].status for seg in window.segment_ids},
            baseline_decision=RoutingDecision.FLAGGED,
            baseline_score=(
                routing.score(
                    judge,
                    source_units=_window_source_units(window, source_language),
                    settings=settings,
                )
                if judge_available
                else None
            ),
            baseline_accepted=sum(
                1 for seg in window.segment_ids if current[seg].status == "accepted"
            ),
            judge_passes=judge_passes,
            repair_round=0,
            sc_model=second_chance_cfg.spec,
            sc_reasoning_effort=second_chance_cfg.reasoning_effort,
            job_id=job_id,
        )
    )
    return True


async def _run_second_chance_phase(
    candidates: list[_SecondChanceCandidate],
    *,
    session_factory: async_sessionmaker[AsyncSession] | None,
    work: Work,
    bible: Bible,
    alias_index: AliasIndex,
    gateway: LlmGateway,
    settings: Settings,
    judge_model: str,
    judge_prompt: str,
    judge_confirm_prompt: str | None,
    repair_prompt: str,
    prompt_version: str,
    session: AsyncSession | None = None,
    checkpoint: Callable[[], Awaitable[None]] | None = None,
    progress: Callable[[dict[str, Any]], Awaitable[None]] | None = None,
    overall: dict[str, Any] | None = None,
) -> None:
    """Phase de seconde chance différée et groupée (invariant 8 : après la
    traduction, avant l'audit de cohérence par arc).

    Un seul lot continu du modèle dédié (évite le ping-pong traducteur ↔
    seconde chance) ; une — et une seule — tentative par fenêtre et par run ;
    garde anti-écrasement : un segment n'est rééligible que si la ligne publiée
    est toujours sa ligne courante `flagged`, sans brouillon en attente
    (décision humaine ou nouvelle tentative = abandon silencieux) ; le contexte
    est celui de la traduction (figé à la collecte). Sélection du meilleur
    candidat par `routing.is_better`, jamais contre le verdict du juge — le
    candidat de seconde chance écarté reste conservé `superseded` avec son
    re-QA (provenance pour l'ablation, invariant 9).

    `session_factory` ouvre une session de travail par candidat ; sans factory,
    la session d'appel `session` est reprise (repli mono-chapitre).
    """
    threshold_set_id = build_threshold_set(settings).id
    ordered = sorted(candidates, key=lambda c: c.chapter_index)
    total = len(ordered)
    for i, candidate in enumerate(ordered, start=1):
        if checkpoint is not None:
            await checkpoint()
        async with AsyncExitStack() as stack:
            sc_session: AsyncSession | None
            if session_factory is not None:
                sc_session = await stack.enter_async_context(session_factory())
            else:
                sc_session = session
            if sc_session is None:
                raise ValueError("session_factory ou session requis pour la seconde chance")

            # Garde anti-écrasement : la ligne publiée doit être toujours la
            # ligne courante `flagged`, sans proposition humaine en attente —
            # vérifiée avant **toute** écriture de la phase (invariant 9) : un
            # segment édité (humain ou brouillon) est abandonné silencieusement.
            # Re-vérifiée à l'écriture (voir plus bas) : les appels LLM sont
            # longs, une édition peut survenir entre les deux.
            writable = await _writable_segments(sc_session, candidate)
            writable_set = set(writable)
            # Cibles éligibles : `sc_targets` ∩ segments réécrivables (dans
            # l'ordre de `sc_targets`) — le même matériel filtré alimente la clé
            # d'appel et les clés de ligne.
            eligible = [seg_id for seg_id in candidate.sc_targets if seg_id in writable_set]

            if eligible:
                # Matériel de clé filtré aux segments éligibles : `failed_ids`
                # et issues entrent dans `second_chance_key` (via le digest) ;
                # les contrôles sont filtrés par `segment_ids`, leur digest
                # n'utilisant que les noms des contrôles en échec.
                eligible_set = set(eligible)
                issues_f = [iss for iss in candidate.issues if iss.segment_id in eligible_set]
                checks_f = [
                    c for c in candidate.checks if not c.segment_ids or set(c.segment_ids) & eligible_set
                ]
                # `attempt = max + 1` (règle `persist.next_attempt`, toutes
                # lignes comprises) en intégrant les tentatives en vol de ce run.
                sc_attempt = max(
                    await persist.next_attempt(sc_session, eligible),
                    max(1, candidate.repair_round) + 1,
                )
                base_context = _call_context(
                    candidate.window, job_id=candidate.job_id
                )
                # La raison n'est portee que si les passes ont effectivement ete
                # renforcees : un appel a passes par defaut ne doit pas laisser
                # croire a un surcout de passes.
                judge_context = replace(
                    base_context,
                    hard_window_reason=(
                        _hard_window_reason(candidate.window, bible, candidate.scene)
                        if candidate.judge_passes > settings.judge_passes
                        else None
                    ),
                )
                sc_texts = await repair_mod.repair_window(
                    gateway, sc_session, candidate.context, candidate.window,
                    eligible, candidate.translations, issues_f, checks_f,
                    repair_prompt=repair_prompt, prompt_version=prompt_version,
                    translator_model=candidate.sc_model, attempt=sc_attempt,
                    reasoning_effort=candidate.sc_reasoning_effort,
                    target_language=work.target_language,
                    bible_version=bible.version,
                    role=SECOND_CHANCE_ROLE,
                    key_namespace="second_chance",
                    scene=candidate.scene,
                    call_context=base_context,
                )
                sc_records: dict[str, _AttemptRecord] = {}
                for seg_id, texte in sc_texts.items():
                    if seg_id not in eligible_set:
                        continue  # la seconde chance ne touche que les segments concernés
                    sc_records[seg_id] = _AttemptRecord(
                        idempotency_key=repair_mod.second_chance_row_key(
                            candidate.context, eligible, issues_f, checks_f,
                            sc_attempt, candidate.sc_model, seg_id,
                            repair_prompt=repair_prompt, scene=candidate.scene,
                            window=candidate.window, translations=candidate.translations,
                        ),
                        attempt=sc_attempt,
                        prompt_fingerprint=prompt_fingerprint(repair_prompt),
                        model=candidate.sc_model,
                        texte=texte,
                    )
                # Frontière d'étape : libère les écritures de la tentative avant
                # le re-QA (les passes du juge tournent sur leurs sessions).
                await sc_session.commit()
                sc_translations = {
                    **candidate.translations,
                    **{s: r.texte for s, r in sc_records.items()},
                }
                sc_checks = deterministic.run_deterministic_checks(
                    candidate.window, sc_translations, bible, alias_index,
                    source_language=work.source_language, target_language=work.target_language,
                    scene=candidate.scene, generic=_generic_thresholds(settings),
                )
                sc_outcome: judge_mod.JudgeOutcome | None = None
                sc_unavailable: str | None = None
                try:
                    sc_outcome = await judge_mod.judge_window(
                        gateway, sc_session, candidate.context, sc_translations,
                        judge_prompt=judge_prompt, confirm_prompt=judge_confirm_prompt,
                        prompt_version=prompt_version,
                        judge_model=judge_model,
                        passes=candidate.judge_passes, target_language=work.target_language,
                        scene=candidate.scene,
                        bible_version=bible.version,
                        session_factory=session_factory,
                        concurrency=settings.llm_phase_concurrency,
                        call_context=judge_context,
                    )
                except judge_mod.JudgeUnavailableError as exc:
                    sc_unavailable = exc.reason
                sc_judge = sc_outcome.result if sc_outcome is not None else None
                sc_decision = routing.route(sc_checks, sc_judge, settings=settings)
                # B-6 : même porte de re-juge que la boucle QA principale — le
                # verdict `flagged` qui va être comparé (et parfois publié) ici
                # n'est pas laissé à un jugement en désaccord inter-passes.
                # Une seule bascule (garde `candidate.judge_passes <
                # judge_passes_reinforced`), jamais de boucle ; le verdict
                # `repair` reste hors porte (règle du plan §5).
                if (
                    sc_outcome is not None
                    and sc_decision == RoutingDecision.FLAGGED
                    and candidate.judge_passes < settings.judge_passes_reinforced
                ):
                    disagreement = judge_mod.interpass_disagreement(sc_outcome.passes)
                    if disagreement >= settings.judge_disagreement_rejudge:
                        try:
                            sc_outcome = await judge_mod.judge_window(
                                gateway, sc_session, candidate.context, sc_translations,
                                judge_prompt=judge_prompt, confirm_prompt=judge_confirm_prompt,
                                prompt_version=prompt_version,
                                judge_model=judge_model,
                                passes=settings.judge_passes_reinforced,
                                target_language=work.target_language,
                                scene=candidate.scene,
                                bible_version=bible.version,
                                session_factory=session_factory,
                                concurrency=settings.llm_phase_concurrency,
                                call_context=judge_context,
                            )
                        except judge_mod.JudgeUnavailableError as exc:
                            sc_outcome = None
                            sc_unavailable = exc.reason
                        sc_judge = sc_outcome.result if sc_outcome is not None else None
                        sc_decision = routing.route(sc_checks, sc_judge, settings=settings)
                sc_score = (
                    None
                    if sc_judge is None
                    else routing.score(
                        sc_judge,
                        source_units=_window_source_units(
                            candidate.window, work.source_language
                        ),
                        settings=settings,
                    )
                )
                sc_statuses = routing.segment_statuses(
                    candidate.window.segment_ids, sc_checks, sc_judge, settings=settings
                )
                sc_selected = routing.is_better(
                    sc_decision,
                    sc_score,
                    candidate.baseline_decision,
                    candidate.baseline_score,
                    candidate_accepted=sum(
                        1 for st in sc_statuses.values() if st == RoutingDecision.ACCEPTED
                    ),
                    baseline_accepted=candidate.baseline_accepted,
                    min_gain=settings.second_chance_min_gain,
                )
                # Tentative exécutée, quelle que soit la sélection.
                candidate.chapter_result.second_chance_attempts += 1

                # Garde anti-écrasement **re-vérifiée à l'écriture** : depuis la
                # première vérification, deux appels LLM longs se sont écoulés —
                # une édition ou un brouillon humain survenu pendant l'appel
                # exclut le segment de toute écriture (TOCTOU).
                writable = await _writable_segments(sc_session, candidate)
                writable_set = set(writable)

                if sc_selected:
                    # Le candidat de seconde chance l'emporte : il devient le
                    # candidat publié (statut, QA persistée, lignes de traduction).
                    # La garde s'applique à toute écriture : un segment édité
                    # n'est jamais supplanté ni réécrit (invariant 9) — et seule
                    # la ligne **épinglée** est supplantée, jamais une ligne
                    # humaine qui aurait été publiée entre-temps.
                    published = dict(candidate.initial_rows)
                    published.update(sc_records)
                    final_status = (
                        "accepted" if sc_decision == RoutingDecision.ACCEPTED else "flagged"
                    )
                    final_row_id = 0
                    for seg_id in candidate.window.segment_ids:
                        if seg_id not in writable_set:
                            continue  # garde : segment édité, jamais réécrit
                        superseded = cast(
                            "CursorResult[Any]",
                            await sc_session.execute(
                                update(Translation)
                                .where(
                                    Translation.id == candidate.published_row_ids[seg_id],
                                    Translation.status
                                    == candidate.published_statuses.get(seg_id, "flagged"),
                                )
                                .values(status="superseded")
                            ),
                        )
                        if superseded.rowcount != 1:
                            continue  # édition concurrente pendant la phase : abandon
                        # La ligne épinglée est remplacée : son verdict ne décrit
                        # plus le texte publié (règle unique de cycle de vie).
                        await persist.delete_qa_for_translations(
                            sc_session, [candidate.published_row_ids[seg_id]]
                        )
                        record = published[seg_id]
                        row = await _persist_translation(
                            sc_session,
                            segment_id=seg_id,
                            attempt=record.attempt,
                            texte=record.texte,
                            context_hash=candidate.context.context_hash,
                            idempotency_key=record.idempotency_key,
                            model=record.model,
                            prompt_version=prompt_version,
                            bible_version=bible.version,
                            status=sc_statuses[seg_id].value,
                            prompt_fingerprint=record.prompt_fingerprint or None,
                        )
                        if final_row_id == 0:
                            final_row_id = row.id
                    if final_row_id:
                        # Une seule paire QA par ligne et par nature : la ligne
                        # re-publiée à l'identique portait déjà la paire pré-SC
                        # (verdict contradictoire sur un même texte) — elle est
                        # remplacée, le verdict décrit le texte courant.
                        await sc_session.execute(
                            delete(QaResult).where(
                                QaResult.translation_id == final_row_id,
                                QaResult.kind.in_(("deterministic", "judge")),
                            )
                        )
                        await _persist_qa(
                            sc_session, translation_id=final_row_id, kind="deterministic",
                            checks=sc_checks, score=None, verdict=final_status, judge_model=None,
                            threshold_set=threshold_set_id,
                        )
                        await _persist_qa(
                            sc_session, translation_id=final_row_id, kind="judge",
                            checks=None, score=sc_score, verdict=final_status, judge_model=judge_model,
                            judge_passes=(
                                [p.to_dict() for p in sc_outcome.passes]
                                if sc_outcome is not None
                                else None
                            ),
                            judge_result=sc_judge,
                            judge_unavailable=sc_unavailable,
                            score_version=routing.SCORE_VERSION,
                            threshold_set=threshold_set_id,
                        )
                    candidate.chapter_result.second_chance_used += sum(
                        1 for s in sc_records if s in writable_set
                    )
                elif sc_records:
                    # Tentative de seconde chance écartée : la ligne est conservée
                    # (jamais publiée, `superseded`) et son re-QA lui est rattaché —
                    # provenance complète pour l'ablation (invariant 9).
                    sc_row_id = 0
                    for seg_id in sorted(sc_records):
                        if seg_id not in writable_set:
                            continue  # garde : segment édité, aucune écriture
                        rec = sc_records[seg_id]
                        row = await _persist_translation(
                            sc_session,
                            segment_id=seg_id,
                            attempt=rec.attempt,
                            texte=rec.texte,
                            context_hash=candidate.context.context_hash,
                            idempotency_key=rec.idempotency_key,
                            model=rec.model,
                            prompt_version=prompt_version,
                            bible_version=bible.version,
                            status="superseded",
                            prompt_fingerprint=rec.prompt_fingerprint or None,
                        )
                        if sc_row_id == 0:
                            sc_row_id = row.id
                    if sc_row_id:
                        await _persist_qa(
                            sc_session, translation_id=sc_row_id, kind="deterministic",
                            checks=sc_checks, score=None, verdict=sc_decision.value,
                            judge_model=None,
                            threshold_set=threshold_set_id,
                        )
                        await _persist_qa(
                            sc_session, translation_id=sc_row_id, kind="judge",
                            checks=None, score=sc_score, verdict=sc_decision.value,
                            judge_model=judge_model,
                            judge_passes=(
                                [p.to_dict() for p in sc_outcome.passes]
                                if sc_outcome is not None
                                else None
                            ),
                            judge_result=sc_judge,
                            judge_unavailable=sc_unavailable,
                            score_version=routing.SCORE_VERSION,
                            threshold_set=threshold_set_id,
                        )
                # Recomptage par segment de l'état final réellement laissé en
                # base — sur **tout le chapitre** (F-7 : les sous-fenêtres
                # partagent un agrégat) : verdict publié pour les lignes écrites
                # par la phase, statut courant inchangé pour les segments gardés
                # par la garde (jamais contre une édition humaine).
                chapter_segments = [
                    seg.id
                    for ch in work.chapters
                    if ch.index == candidate.chapter_index
                    for seg in ch.segments
                ]
                final_rows = (
                    (
                        await sc_session.execute(
                            select(Translation).where(
                                Translation.segment_id.in_(chapter_segments),
                                Translation.status.in_(FINAL_STATUSES),
                            )
                        )
                    )
                    .scalars()
                    .all()
                )
                latest_final: dict[str, tuple[int, int, str]] = {}
                for row in final_rows:
                    key = (row.attempt, row.id)
                    if row.segment_id not in latest_final or key > latest_final[row.segment_id][:2]:
                        latest_final[row.segment_id] = (row.attempt, row.id, row.status)
                chapter_result = candidate.chapter_result
                chapter_result.accepted = 0
                chapter_result.flagged = 0
                for seg_id in chapter_segments:
                    state = latest_final.get(seg_id, (0, 0, "flagged"))[2]
                    if state == "accepted":
                        chapter_result.accepted += 1
                    else:
                        chapter_result.flagged += 1
                await sync_chapter_status(sc_session, work.id, candidate.chapter_index)
                await sc_session.commit()

        if progress is not None:
            await progress(
                progress_event(
                    "qa",
                    i,
                    total,
                    f"seconde chance · chapitre {candidate.chapter_index}",
                    overall=overall,
                    task=counter(i, total, "chapters", "second_chance"),
                )
            )


async def _retranslate_delta_chapters(
    session_factory: async_sessionmaker[AsyncSession],
    work: Work,
    chapters: Sequence[Chapter],
    chapter_indices: Sequence[int],
    *,
    gateway: LlmGateway,
    settings: Settings,
    prompt_version: str,
    analyst_model: str,
    analyst_model_plain: str | None,
    translator_cfg: RoleConfig,
    judge_model: str,
    scene_prompt: str,
    translate_prompt: str,
    judge_prompt: str,
    judge_confirm_prompt: str | None,
    repair_prompt: str,
    translator_limits: ModelWindowLimits,
    job_id: int | None,
    progress: Callable[[dict[str, Any]], Awaitable[None]] | None,
    overall: Callable[[], dict[str, Any]],
    checkpoint: Callable[[], Awaitable[None]] | None,
) -> list[ChapterResult]:
    """Re-traduit une seule fois les chapitres invalides par la phase delta.

    Passe **bornee** (aucune recursion, aucun nouveau delta, aucune nouvelle
    invalidation) sur les seuls chapitres du run effectivement invalides, dans
    l'ordre canonique. Le chemin est celui de la passe initiale
    (`_translate_chapter` : memes modeles, prompts, budget et debit). La bible
    est rechargee apres le delta : les entites et alias decouverts doivent
    entrer dans le contexte, sinon la re-traduction rejouerait l'ancien hash et
    n'appliquerait pas la decouverte.

    La seconde chance differee reste une phase pre-delta : cette passe ne
    collecte aucun candidat (une seule passe, pas de ping-pong). Les lignes
    `stale` restent dans l'historique (append-only) ; `sync_chapter_status`
    refixe le chapitre sur ses lignes finales. Un echec de re-traduction
    propage une erreur claire : le job ne doit jamais se terminer en succes
    avec des chapitres `stale`. Budget et annulation sont re-leves tels quels.

    Cascade de continuite : re-traduire un chapitre change son verbatim final,
    donc le `context_hash` du chapitre suivant peut ne plus etre reproductible.
    Cette passe **bornee** ne poursuit pas cette cascade : un chapitre non
    invalide par le delta n'est pas re-traduit ici (il reste `translated` /
    `flagged`, donc visible de l'audit). Une invalidation ulterieure le
    signalera ; c'est le compromis explicite entre correction immediate et
    absence de boucle delta -> re-traduction -> delta.
    """
    by_index = {chapter.index: chapter for chapter in chapters}
    targets = sorted({int(index) for index in chapter_indices if int(index) in by_index})
    if not targets:
        return []
    async with session_factory() as load_session:
        bible = await persist.load_bible(load_session, work.id)
    if bible is None:
        raise RuntimeError(
            f"re-traduction apres delta impossible : bible introuvable pour {work.id}"
        )
    alias_index = AliasIndex([(a.alias_form, a.entity_id) for a in bible.aliases])
    results: list[ChapterResult] = []
    total = len(targets)
    for position, chapter_index in enumerate(targets, start=1):
        if checkpoint is not None:
            await checkpoint()
        chapter = by_index[chapter_index]

        async def _sub(
            phase: str,
            message: str,
            task: dict[str, Any] | None = None,
            *,
            _position: int = position,
            _chapter_index: int = chapter_index,
        ) -> None:
            if progress is None:
                return
            await progress(
                progress_event(
                    "re_translation",
                    _position,
                    total,
                    f"chapitre {_chapter_index} - {message}",
                    overall=overall(),
                    task=task
                    or counter(_position, total, "chapters", "re_translation"),
                )
            )

        async with session_factory() as chapter_session:
            try:
                chapter_result = await _translate_chapter(
                    chapter_session,
                    work,
                    bible,
                    alias_index,
                    chapter,
                    gateway=gateway,
                    settings=settings,
                    prompt_version=prompt_version,
                    analyst_model=analyst_model,
                    analyst_model_plain=analyst_model_plain,
                    translator_cfg=translator_cfg,
                    judge_model=judge_model,
                    scene_prompt=scene_prompt,
                    translate_prompt=translate_prompt,
                    judge_prompt=judge_prompt,
                    judge_confirm_prompt=judge_confirm_prompt,
                    repair_prompt=repair_prompt,
                    second_chance_cfg=None,
                    sc_queue=None,
                    session_factory=session_factory,
                    sub=_sub,
                    translator_limits=translator_limits,
                    job_id=job_id,
                )
            except (BudgetExceeded, JobCanceled):
                raise
            except Exception as exc:
                await chapter_session.rollback()
                raise RuntimeError(
                    "re-traduction apres delta echouee pour le chapitre "
                    f"{chapter_index}: {exc}"
                ) from exc
            await chapter_session.commit()
            status = await sync_chapter_status(chapter_session, work.id, chapter_index)
            await chapter_session.commit()
        if status not in ("translated", "flagged"):
            raise RuntimeError(
                "re-traduction apres delta : chapitre "
                f"{chapter_index} non final (statut {status})"
            )
        results.append(chapter_result)
    return results


async def run_translation(
    session: AsyncSession,
    session_factory: async_sessionmaker[AsyncSession],
    work: Work,
    gateway: LlmGateway,
    settings: Settings,
    models: ModelsConfig,
    *,
    checkpoint: Callable[[], Awaitable[None]] | None = None,
    progress: Callable[[dict[str, Any]], Awaitable[None]] | None = None,
    delta_work: Work | None = None,
    delta_sweep: bool = True,
    job_id: int | None = None,
) -> TranslationResult:
    """Traduit l'œuvre chapitre par chapitre (M2).

    `checkpoint` (pause coopérative, D-W3) est consulté avant chaque chapitre :
    une pause n'interrompt jamais une fenêtre en cours, la reprise repart au
    chapitre suivant non finalisé (idempotence par `context_hash` : zéro doublon).
    `progress` (W6) : `{phase, current, total, message}` après chaque chapitre —
    phases émises : `traduction` (un palier par chapitre traduit), puis
    `couture` (stabilisation M4, un palier par chapitre vérifié, œuvres
    multi-arcs uniquement), puis `qa` (seconde chance différée, un palier par
    candidat traité), puis `delta` (D-9, un palier par chapitre balayé), puis
    `re_translation` (une seule passe sur les chapitres invalides par le delta,
    si le delta en a signalé).
    Progression fine intra-chapitre : `traduction`
    (scène, passe, finalisation) et `qa` (juge, réparation, verdict) — le
    message porte le chapitre et la sous-étape, l'échelle reste les chapitres.

    Arcs en parallèle (invariant 8) ; avec plusieurs arcs, une **stabilisation
    M4** séquentielle clôt le run sur un point fixe (voir ci-dessous). La
    **seconde chance** est groupée en fin de run : un seul lot continu du modèle
    dédié (pas de ping-pong traducteur ↔ seconde chance), une tentative par
    fenêtre, contexte figé au moment de la traduction (le traducteur voit l'état
    pré-seconde-chance du chapitre précédent — dérive assumée).
    """
    bible = await persist.load_bible(session, work.id)
    if bible is None:
        raise ValueError(f"bible introuvable pour l'œuvre {work.id} (pré-passe requis)")

    alias_index = AliasIndex([(a.alias_form, a.entity_id) for a in bible.aliases])
    prompt_version = settings.prompts_version
    scene_prompt, translate_prompt, judge_prompt, repair_prompt, judge_confirm_prompt = (
        _format_prompts(
            scene_mod.load_scene_prompt(settings.prompts_dir, prompt_version),
            translator_mod.load_translate_prompt(settings.prompts_dir, prompt_version),
            judge_mod.load_judge_prompt(settings.prompts_dir, prompt_version),
            repair_mod.load_repair_prompt(settings.prompts_dir, prompt_version),
            judge_mod.load_judge_confirm_prompt(settings.prompts_dir, prompt_version),
            work.source_language,
            work.target_language,
        )
    )
    # Identifiants effectifs (modèle + raisonnement) : entrent dans `context_hash`
    # et les clés d'idempotence — changer `thinking`/`reasoning_effort` re-traduit
    # (invariant 6). Le rôle traducteur est passé en config : le spec effectif est
    # escaladé par fenêtre (C2.2, `effective_translator`).
    analyst_model = models.get("analyst").spec
    analyst_model_plain = without_thinking(models.get("analyst")).spec
    translator_cfg = models.get("translator")
    judge_model = models.get("judge").spec
    second_chance_cfg = _second_chance_cfg(models, settings)

    chapters = sorted(work.chapters, key=lambda c: c.index)
    groups = _arc_groups(work, chapters)
    seams = _seam_chapter_indices(groups)
    parallel_groups = _parallel_arc_groups(groups, seams)
    # F2 : limites de fenetre resolues une seule fois, avant tout fan-out.
    # Elles sont passees en valeur immuable a `_translate_chapter` ; aucun
    # chapitre concurrent ne mute `gateway.models.window_limits`.
    translator_limits = await _translator_window_limits(session, gateway, translator_cfg)
    result = TranslationResult(work_id=work.id)
    result.profile_fallbacks = fallback_language_codes(
        source=work.source_language, target=work.target_language
    )
    by_index: dict[int, ChapterResult] = {}
    done = 0
    total_segments = sum(len(chapter.segments) for chapter in chapters)
    done_segments = 0
    # Chapitres deja comptes dans la jauge (les coutures ne passent que par M4).
    counted_chapters: set[int] = set()
    # Les arcs traduisent en parallele : la jauge globale ne recule jamais,
    # meme si un evenement d'un arc demarre avant l'increment du precedent.
    reported_segments = 0
    # Candidats de seconde chance collectés par les chapitres, traités en fin de
    # run par `_run_second_chance_phase` (lot continu du modèle dédié).
    sc_queue: list[_SecondChanceCandidate] = []

    def _overall() -> dict[str, Any]:
        nonlocal reported_segments
        reported_segments = max(reported_segments, done_segments)
        return counter(reported_segments, total_segments, "segments", "translate")

    def _chapter_sub(
        chapter: Chapter, *, position: int | None = None, prefix: str = ""
    ) -> ChapterSubProgress:
        """Sous-événements d'un chapitre : échelle globale (chapitres) + détail."""

        async def _sub(
            phase: str, message: str, task: dict[str, Any] | None = None
        ) -> None:
            if progress is None:
                return
            current = done if position is None else position
            label = f"{prefix}chapitre {chapter.index} · {message}"
            await progress(
                progress_event(
                    phase,
                    current,
                    len(chapters),
                    label,
                    overall=_overall(),
                    task=task
                    or counter(current, len(chapters), "chapters", "translation"),
                )
            )

        return _sub

    async def _one(group: list[Chapter]) -> list[ChapterResult]:
        nonlocal done, done_segments
        group_results: list[ChapterResult] = []
        async with session_factory() as session:
            for chapter in group:
                if checkpoint is not None:
                    await checkpoint()
                chapter_result = await _translate_chapter(
                    session, work, bible, alias_index, chapter,
                    gateway=gateway, settings=settings, prompt_version=prompt_version,
                    analyst_model=analyst_model, analyst_model_plain=analyst_model_plain,
                    translator_cfg=translator_cfg, judge_model=judge_model,
                    scene_prompt=scene_prompt, translate_prompt=translate_prompt,
                    judge_prompt=judge_prompt, judge_confirm_prompt=judge_confirm_prompt,
                    repair_prompt=repair_prompt,
                    second_chance_cfg=second_chance_cfg,
                    sc_queue=sc_queue,
                    session_factory=session_factory,
                    sub=_chapter_sub(chapter),
                    translator_limits=translator_limits,
                    job_id=job_id,
                )
                await session.commit()
                done += 1
                done_segments += chapter_result.segment_count
                counted_chapters.add(chapter.index)
                if progress is not None:
                    await progress(
                        progress_event(
                            "traduction",
                            done,
                            len(chapters),
                            f"chapitre {chapter.index}",
                            overall=_overall(),
                            task=counter(done, len(chapters), "chapters", "translation"),
                        )
                    )
                group_results.append(chapter_result)
        return group_results

    # Arcs en parallele (invariant 8, comme `BookWorkflow`) : la continuite
    # N-1 -> N reste sequentielle a l'interieur d'un arc. Les chapitres de
    # couture (premier chapitre d'un arc non initial, dependant du dernier
    # chapitre de l'arc precedent) sont **exclus** de ce fan-out : ils ne sont
    # traduits que par la passe M4 ordonnee ci-dessous. Un groupe devenu vide
    # (arc reduit a sa seule couture) est ignore proprement. La dependance
    # inter-arcs n'est donc jamais executee dans le bloc concurrent.
    for group_results in await fan_out(
        parallel_groups, _one, limit=max(1, settings.arc_concurrency)
    ):
        for chapter_result in group_results:
            by_index[chapter_result.chapter_index] = chapter_result

    # M4 : stabilisation sequentielle sur un point fixe (oeuvres multi-arcs).
    # Les coutures exclues du fan-out sont traduites ici, dans l'ordre de
    # dependance N-1 -> N ; un chapitre non-couture deja finalise est saute
    # sans appel LLM (`_is_finalized`). Toute re-traduction d'un chapitre rend
    # le suivant perime (cascade, `context_hash` inclut la continuite verbatim) :
    # le balayage complet converge vers un point fixe deterministe, identique a
    # un run sequentiel, quel que soit l'ordonnancement des arcs (invariant 6).
    if len(groups) > 1:
        chapters_by_index = {chapter.index: chapter for chapter in chapters}
        for stab_done, chapter_index in enumerate(
            resume_stabilization_order(chapters_by_index), start=1
        ):
            chapter = chapters_by_index[chapter_index]
            if checkpoint is not None:
                await checkpoint()
            async with session_factory() as session:
                chapter_result = await _translate_chapter(
                    session, work, bible, alias_index, chapter,
                    gateway=gateway, settings=settings, prompt_version=prompt_version,
                    analyst_model=analyst_model, analyst_model_plain=analyst_model_plain,
                    translator_cfg=translator_cfg, judge_model=judge_model,
                    scene_prompt=scene_prompt, translate_prompt=translate_prompt,
                    judge_prompt=judge_prompt, judge_confirm_prompt=judge_confirm_prompt,
                    repair_prompt=repair_prompt,
                    second_chance_cfg=second_chance_cfg,
                    sc_queue=sc_queue,
                    session_factory=session_factory,
                    sub=_chapter_sub(chapter, position=stab_done - 1, prefix="couture · "),
                    translator_limits=translator_limits,
                    job_id=job_id,
                )
                await session.commit()
            if chapter.index not in counted_chapters:
                # Couture traduite uniquement ici : elle alimente la jauge
                # globale une seule fois, comme un chapitre de la passe arc.
                done_segments += chapter_result.segment_count
                counted_chapters.add(chapter.index)
            if not chapter_result.skipped:
                previous = by_index.get(chapter_result.chapter_index)
                if previous is not None:
                    # La couture re-traduit le chapitre : `used` décrit la
                    # publication finale (d'où le remplacement), mais les
                    # tentatives de seconde chance déjà exécutées par la passe
                    # arc restent dues pour l'ablation (et leur coût est dans
                    # `llm_calls`).
                    chapter_result.second_chance_attempts += previous.second_chance_attempts
                    # D-9 : les locuteurs vus par la passe de couture s'ajoutent
                    # à ceux de la passe arc (fenêtres sautées = non re-vues).
                    chapter_result.delta_speakers = list(
                        dict.fromkeys([*chapter_result.delta_speakers, *previous.delta_speakers])
                    )
                by_index[chapter_result.chapter_index] = chapter_result
            if progress is not None:
                await progress(
                    progress_event(
                        "couture",
                        stab_done,
                        len(chapters),
                        f"chapitre {chapter.index}",
                        overall=_overall(),
                        task=counter(stab_done, len(chapters), "chapters", "seam"),
                    )
                )
    else:
        # A-8 (D-Q9) : œuvre à arc unique — la continuité séquentielle
        # intra-arc suffit, la passe de couture est inutile. Le saut est
        # porté par le bilan du job, jamais silencieux.
        result.seam_skipped = True

    # Seconde chance différée : un seul lot continu du modèle dédié, en fin de
    # run (invariant 8 : après la traduction, avant l'audit de cohérence par
    # arc). Les candidats portent leur propre `ChapterResult` : un candidat
    # périmé par la couture ne mute jamais le résultat remplacé, et le garde
    # anti-écrasement le saute (ses `published_row_ids` ne correspondent plus).
    await _run_second_chance_phase(
        sc_queue,
        session_factory=session_factory,
        work=work,
        bible=bible,
        alias_index=alias_index,
        gateway=gateway,
        settings=settings,
        judge_model=judge_model,
        judge_prompt=judge_prompt,
        judge_confirm_prompt=judge_confirm_prompt,
        repair_prompt=repair_prompt,
        prompt_version=prompt_version,
        checkpoint=checkpoint,
        progress=progress,
        overall=_overall(),
    )

    # D-9 : phase delta en fin de run — le run local est un **seul** lot d'arcs
    # (`fan_out` parallèle, tous les arcs partent de la même version de bible) ;
    # le chemin Temporal, découpé en lots (`arc_concurrency`), exécute la même
    # phase à chaque frontière de lot. Le balayage couvre les chapitres du run
    # (idempotent, cache par clé) et les locuteurs collectés par les passes
    # arc et couture ; les découvertes sont append-only et non décidées.
    # `delta_work` est l'œuvre **complète** : un run borné (`only_chapters`,
    # échantillon pilote) daterait sinon les alias de la seule fenêtre traduite,
    # dates permanentes qui masqueraient l'entité hors fenêtre.
    delta_observations = [
        DeltaObservation(form=form, chapter=by_index[index].chapter_index)
        for index in sorted(by_index)
        for form in by_index[index].delta_speakers
    ]
    if delta_sweep:
        async def _delta_progress(event: dict[str, Any]) -> None:
            if progress is None:
                return
            await progress(
                enrich(
                    event,
                    overall=_overall(),
                    task=counter(
                        int(event.get("current") or 0),
                        int(event.get("total") or len(chapters)),
                        "chapters",
                        "delta",
                    ),
                )
            )

        delta_result = await run_delta_phase(
            session,
            session_factory,
            delta_work if delta_work is not None else work,
            chapters,
            speaker_observations=delta_observations,
            gateway=gateway,
            settings=settings,
            models=models,
            progress=_delta_progress if progress is not None else None,
        )
        result.delta_new_entities = delta_result.new_entity_ids
        result.delta_sweep_failures = delta_result.sweep_failures
        result.delta_sweep_skipped = delta_result.sweep_skipped
        result.delta_invalidated_chapters = delta_result.invalidated_chapters
    else:
        result.delta_sweep_skipped = True

    # D-9 : une invalidation delta laisse des chapitres `stale` alors que la
    # passe initiale les avait finalises. Le job doit se terminer sur des lignes
    # finales (`accepted` / `flagged`), sinon l'audit n'a aucune entree. Une
    # seule passe bornee, sur les chapitres du run invalides, dans l'ordre
    # canonique ; la phase delta n'est jamais rejouee. Un echec echoue le job
    # (jamais un succes silencieux avec des chapitres `stale`).
    if result.delta_invalidated_chapters:
        retranslated = await _retranslate_delta_chapters(
            session_factory,
            work,
            chapters,
            result.delta_invalidated_chapters,
            gateway=gateway,
            settings=settings,
            prompt_version=prompt_version,
            analyst_model=analyst_model,
            analyst_model_plain=analyst_model_plain,
            translator_cfg=translator_cfg,
            judge_model=judge_model,
            scene_prompt=scene_prompt,
            translate_prompt=translate_prompt,
            judge_prompt=judge_prompt,
            judge_confirm_prompt=judge_confirm_prompt,
            repair_prompt=repair_prompt,
            translator_limits=translator_limits,
            job_id=job_id,
            progress=progress,
            overall=_overall,
            checkpoint=checkpoint,
        )
        for chapter_result in retranslated:
            previous = by_index.get(chapter_result.chapter_index)
            # Reprise idempotente : une fenetre deja finalisee sous le nouveau
            # contexte (saut, zero appel) ne remplace pas les compteurs de la
            # passe initiale (elle ne doit pas les remettre a zero).
            if previous is not None and chapter_result.skipped:
                continue
            if previous is not None:
                # Les tentatives de seconde chance de la passe pre-delta restent
                # comptees pour l'ablation ; `second_chance_used` decrit le texte
                # publie, qui vient desormais de cette re-traduction.
                chapter_result.second_chance_attempts += previous.second_chance_attempts
            by_index[chapter_result.chapter_index] = chapter_result
            result.delta_retranslated_chapters.append(chapter_result.chapter_index)
            result.delta_retranslation_segments += chapter_result.segment_count

    result.chapters.extend(by_index[index] for index in sorted(by_index))
    return result


async def _repair_window_context(
    session: AsyncSession,
    work: Work,
    bible: Bible,
    alias_index: AliasIndex,
    chapter: Chapter,
    group_segments: Sequence[IrSegment],
    stored_hash: str | None,
    translator_cfg: RoleConfig,
    prompt_version: str,
) -> tuple[AssembledContext, RoleConfig, str | None]:
    """Contexte de réparation d'un groupe ciblé : la forme de fenêtre **rejouable**.

    (F-7) Même jeu de formes que le replay d'invalidation
    (`window_form_candidates`) : la première forme qui reproduit le hash stocké
    est utilisée — la ligne publiée porte le hash de la fenêtre réellement
    traduite, comme ses lignes sœurs (jamais de stale fantôme). Sans provenance
    (`stored_hash is None`), repli chapitre entier (ancien comportement) ; si
    aucune forme ne reproduit le hash stocké (contexte réellement changé), le
    formulaire du groupe : le chapitre est légitimement périmé.
    """
    built: list[tuple[AssembledContext, RoleConfig, str | None]] = []
    for window_segments in window_form_candidates(chapter, group_segments):
        item = await rebuild_window_context(
            session, work, bible, alias_index, chapter, window_segments,
            translator_cfg, prompt_version,
        )
        built.append(item)
        if stored_hash is not None and item[0].context_hash == stored_hash:
            return item
    return built[-1] if stored_hash is None else built[0]


def _term_constraints_satisfied(
    text: str,
    constraints: Sequence[repair_mod.TermConstraint],
    target_language: str,
) -> bool:
    """Toutes les formes cibles décidées sont présentes (même matcher que l'audit)."""
    return all(
        term_check.term_present(
            constraint.target_form,
            text,
            term_check.MatchMode(constraint.mode),
            target_language=target_language,
        )
        for constraint in constraints
    )


async def retranslate_segments(
    session: AsyncSession,
    session_factory: async_sessionmaker[AsyncSession],
    work: Work,
    gateway: LlmGateway,
    settings: Settings,
    models: ModelsConfig,
    segment_ids: list[str],
    *,
    checkpoint: Callable[[], Awaitable[None]] | None = None,
    progress: Callable[[dict[str, Any]], Awaitable[None]] | None = None,
    invalidate: bool = False,
    job_id: int | None = None,
    issues_by_segment: Mapping[str, Sequence[QaIssue]] | None = None,
    term_constraints_by_segment: (
        Mapping[str, Sequence[repair_mod.TermConstraint]] | None
    ) = None,
) -> dict[str, Any]:
    """Re-traduction ciblée (webui W4) : **nouvelles tentatives** pour les segments donnés.

    Réutilise la mécanique de réparation ciblée (`repair_window`) en but
    `reformulate` (F-5 : « autre formulation, même fidélité » — pas de défaut à
    corriger, une reformulation à demander) : une clé d'idempotence par
    tentative → nouvelle ligne `translations` (`attempt = max + 1`), les lignes
    précédentes restent consultables (provenance intacte, invariant 9). Groupé
    par chapitre pour ne reconstruire le contexte qu'une fois par fenêtre.
    `progress` (W6) : un événement par chapitre traité.
    `invalidate` (G-1) : marque `stale` les lignes finales **des seuls segments
    ciblés** juste avant leur remplacement. L'invalidation intervient après la
    reconstruction de la fenêtre (`F-7`) : le groupe garde son hash et ses
    lignes sœurs restent intactes — une invalidation préalable ferait tomber le
    chapitre entier dans le repli « chapitre » et élargirait la re-traduction.

    `issues_by_segment` (boucle d'audit, G-1) : défauts déterministes connus par
    segment. Le but devient `repair` et le prompt nomme chaque défaut, au lieu
    d'une reformulation aveugle qui ne corrige pas un terme imposé (constat
    w002 : 95 re-traductions pour 1 écart fermé).

    `term_constraints_by_segment` (constat w005) : décisions exactes des écarts
    de terme. Chaque tentative les rend (`source -> cible`, forme littérale
    obligatoire), puis vérifie leur présence dans le texte produit. Une reprise
    **stricte unique** (index de tentative suivant, clé distincte) est lancée si
    le terme manque ; si elle échoue encore, le texte est publié et le
    `blocking` est conservé par l'audit suivant — jamais de boucle.
    """
    bible = await persist.load_bible(session, work.id)
    if bible is None:
        raise ValueError(f"bible introuvable pour l'œuvre {work.id} (pré-passe requis)")

    alias_index = AliasIndex([(a.alias_form, a.entity_id) for a in bible.aliases])
    prompt_version = settings.prompts_version
    scene_prompt, _, judge_prompt, repair_prompt, judge_confirm_prompt = _format_prompts(
        scene_mod.load_scene_prompt(settings.prompts_dir, prompt_version),
        translator_mod.load_translate_prompt(settings.prompts_dir, prompt_version),
        judge_mod.load_judge_prompt(settings.prompts_dir, prompt_version),
        repair_mod.load_repair_prompt(settings.prompts_dir, prompt_version),
        judge_mod.load_judge_confirm_prompt(settings.prompts_dir, prompt_version),
        work.source_language,
        work.target_language,
    )
    analyst_model = models.get("analyst").spec
    analyst_model_plain = without_thinking(models.get("analyst")).spec
    translator_cfg = models.get("translator")
    judge_model = models.get("judge").spec
    threshold_set_id = build_threshold_set(settings).id

    targets = set(segment_ids)
    chapters = sorted(work.chapters, key=lambda c: c.index)
    target_chapters = [c for c in chapters if any(s.id in targets for s in c.segments)]
    # Continuité N-1 → N : deux chapitres cibles adjacents ne peuvent pas être
    # réparés en parallèle (le second lit les traductions du premier, invariant 3).
    # Vagues de chaînes disjointes : une vague ne contient jamais deux chapitres
    # consécutifs, les chaînes parallèles sont indépendantes.
    waves: list[list[Chapter]] = []
    wave_of: dict[int, int] = {}
    for chapter in target_chapters:
        wave = wave_of.get(chapter.index - 1, -1) + 1
        if wave == len(waves):
            waves.append([])
        waves[wave].append(chapter)
        wave_of[chapter.index] = wave
    done: dict[str, str] = {}
    completed_chapters = 0
    accepted_count = 0
    flagged_count = 0

    async def _one(chapter: Chapter) -> None:
        nonlocal completed_chapters
        async with session_factory() as session:
            # Fenêtres = groupes de `context_hash` des lignes publiées (F-7) :
            # la re-traduction ciblée publie sous le hash de sa fenêtre, comme
            # ses lignes sœurs — jamais de mélange qui rendrait le chapitre
            # périmé (invalidation par groupes). Le groupe `None` (sans
            # provenance : ligne finale absente ou hash vide) retombe sur le
            # chapitre entier (ancien comportement).
            current = await current_final_rows(session, chapter.segments)
            groups = window_groups(chapter.segments, current)
        for stored_hash, group_segments in groups.items():
            if any(seg.id in targets for seg in group_segments):
                await _one_group(chapter, group_segments, stored_hash)
        completed_chapters += 1
        if progress is not None:
            await progress(
                progress_event(
                    "re-traduction",
                    completed_chapters,
                    len(target_chapters),
                    f"chapitre {chapter.index}",
                    overall=counter(
                        completed_chapters, len(target_chapters), "chapters", "translate"
                    ),
                    task=counter(
                        completed_chapters, len(target_chapters), "chapters", "re_translation"
                    ),
                )
            )

    async def _one_group(
        chapter: Chapter, group_segments: list[IrSegment], stored_hash: str | None
    ) -> None:
        nonlocal completed_chapters, accepted_count, flagged_count
        chapter_targets = sorted(s.id for s in group_segments if s.id in targets)
        if not chapter_targets:
            return
        # Défauts connus (audit fermé) : la re-traduction doit les corriger,
        # pas reformuler à l'aveugle. Sans défaut fourni (W4, delta), le but
        # reste `reformulate` — comportement historique.
        group_issues = [
            issue
            for seg_id in chapter_targets
            for issue in (issues_by_segment or {}).get(seg_id, ())
        ]
        group_constraints = {
            seg_id: list((term_constraints_by_segment or {}).get(seg_id, ()))
            for seg_id in chapter_targets
            if (term_constraints_by_segment or {}).get(seg_id)
        }
        group_failures = (
            [
                DeterministicCheck(
                    name="audit",
                    passed=False,
                    segment_ids=list(chapter_targets),
                )
            ]
            if group_issues
            else []
        )
        repair_goal: repair_mod.RepairGoal = (
            "repair" if (group_issues or group_constraints) else "reformulate"
        )
        if checkpoint is not None:
            await checkpoint()
        async with session_factory() as session:
            # Fenêtre = la forme rejouable (F-7) : le groupe de `context_hash`
            # tel qu'il est arrivé en base, sinon le chapitre entier (anciennes
            # lignes d'un seul bloc, cibles sans provenance). La ligne publiée
            # porte le hash de la fenêtre **réellement traduite**, comme ses
            # lignes sœurs : après re-traduction partielle, le groupe reformé
            # rejoue exactement son hash (jamais de stale fantôme).
            context, eff_cfg, translator_effort = await _repair_window_context(
                session,
                work,
                bible,
                alias_index,
                chapter,
                group_segments,
                stored_hash,
                translator_cfg,
                prompt_version,
            )
            window = context.window
            translator_model = eff_cfg.spec
            base_context = _call_context(window, job_id=job_id)
            current = await current_final_rows(session, window.segments)
            translations: dict[str, str] = {}
            for seg in window.segments:
                row = current.get(seg.id)
                translations[seg.id] = row.texte if row is not None else seg.source_text
            # Numérotation sur **toutes** les lignes (brouillons compris) : règle
            # unique partagée avec l'édition humaine (`persist.next_attempt`).
            attempt = await persist.next_attempt(session, chapter_targets)

            if progress is not None:
                await progress(
                    progress_event(
                        "re-traduction",
                        completed_chapters,
                        len(target_chapters),
                        (
                            f"chapitre {chapter.index} · réparation de "
                            f"{len(chapter_targets)} segment(s)"
                        ),
                        overall=counter(
                            completed_chapters, len(target_chapters), "chapters", "translate"
                        ),
                        task=counter(
                            completed_chapters,
                            len(target_chapters),
                            "chapters",
                            "re_translation",
                        ),
                    )
                )
            # F-5 : l'analyse de scène alimente le cadre de la tentative (le
            # même bloc que la passe de traduction) — rejouée du cache
            # d'idempotence quand la fenêtre l'a déjà produite (zéro appel LLM).
            scene = await scene_mod.analyze_scene(
                gateway,
                session,
                context,
                scene_prompt=scene_prompt,
                prompt_version=prompt_version,
                analyst_model=analyst_model,
                analyst_model_plain=analyst_model_plain,
                bible_version=bible.version,
            )
            # Frontiere d'etape : l'appel de scene a flushe sa ligne
            # `llm_calls`. On la commit avant que `repair_window` ne lance son
            # propre appel LLM, sinon le verrou d'ecriture SQLite est tenu
            # pendant cet appel. Seule la provenance du journal est commitee
            # ici ; l'unite de re-traduction (lignes publiees + QA) reste
            # persistee et commitee d'un bloc plus bas, donc un echec ulterieur
            # ne laisse jamais d'unite a moitie ecrite. L'appel de scene est
            # idempotent : un commit precoce est favorable a la reprise.
            await session.commit()
            # C2.2 : mêmes leviers que la passe normale — un risque de scène
            # escalade la reformulation (spec effectif dans la clé) ; le QA de
            # publication reprend aussi le mode renforcé (voir plus bas).
            repair_cfg, repair_effort = (
                escalate_effort(eff_cfg) if scene.risk_segments else (eff_cfg, translator_effort)
            )
            repair_model = repair_cfg.spec
            repaired = await repair_mod.repair_window(
                gateway,
                session,
                context,
                window,
                chapter_targets,
                translations,
                group_issues,
                group_failures,
                repair_prompt=repair_prompt,
                prompt_version=prompt_version,
                translator_model=repair_model,
                attempt=attempt,
                reasoning_effort=repair_effort or repair_cfg.reasoning_effort,
                target_language=work.target_language,
                bible_version=bible.version,
                scene=scene,
                goal=repair_goal,
                call_context=base_context,
                term_constraints_by_segment=group_constraints or None,
            )
            # Frontière d'étape : libère les écritures avant une éventuelle
            # reprise stricte ou la ronde de QA (les passes du juge tournent sur
            # leurs propres sessions).
            await session.commit()
            # Enforcement des termes (constat w005) : la réparation doit insérer
            # la forme cible **exacte**. Vérification après coup ; une seule
            # reprise plus stricte, jamais de boucle. Si le terme reste absent,
            # le texte est publié tel quel et l'audit suivant conserve le
            # `blocking` (échec explicite).
            strict_attempts: dict[str, int] = {}
            strict_failed_ids: dict[str, list[str]] = {}
            strict_issues: dict[str, list[QaIssue]] = {}
            strict_failures: dict[str, list[DeterministicCheck]] = {}
            strict_constraints_for: dict[str, Mapping[str, Sequence[repair_mod.TermConstraint]]] = {}
            missing_terms = [
                seg_id
                for seg_id in chapter_targets
                if group_constraints.get(seg_id)
                and not _term_constraints_satisfied(
                    repaired.get(seg_id, translations.get(seg_id, "")),
                    group_constraints[seg_id],
                    work.target_language,
                )
            ]
            if missing_terms:
                strict_ids = sorted(missing_terms)
                strict_id_set = set(strict_ids)
                strict_attempt = attempt + 1
                strict_issue_set = [
                    issue for issue in group_issues if issue.segment_id in strict_id_set
                ]
                strict_failure_set = [
                    DeterministicCheck(
                        name="audit", passed=False, segment_ids=strict_ids
                    )
                ]
                strict_constraints = {
                    seg_id: group_constraints[seg_id] for seg_id in strict_ids
                }
                strict_repaired = await repair_mod.repair_window(
                    gateway,
                    session,
                    context,
                    window,
                    strict_ids,
                    translations,
                    strict_issue_set,
                    strict_failure_set,
                    repair_prompt=repair_prompt,
                    prompt_version=prompt_version,
                    translator_model=repair_model,
                    attempt=strict_attempt,
                    reasoning_effort=repair_effort or repair_cfg.reasoning_effort,
                    target_language=work.target_language,
                    bible_version=bible.version,
                    scene=scene,
                    goal="repair",
                    call_context=base_context,
                    term_constraints_by_segment=strict_constraints,
                    strict=True,
                )
                await session.commit()
                for seg_id, texte in strict_repaired.items():
                    if seg_id not in strict_id_set:
                        continue
                    repaired[seg_id] = texte
                    strict_attempts[seg_id] = strict_attempt
                    strict_failed_ids[seg_id] = strict_ids
                    strict_issues[seg_id] = strict_issue_set
                    strict_failures[seg_id] = strict_failure_set
                    strict_constraints_for[seg_id] = strict_constraints
            # QA de publication (BF-04) : **toute** nouvelle traduction machine
            # traverse les contrôles déterministes et le juge de la passe normale,
            # avec le même routage — jamais un `accepted` automatique. La
            # fenêtre entière est évaluée (les segments non ciblés portent leur
            # texte courant) ; verdict `REPAIR` publié `flagged` : la reprise
            # ciblée est déjà une réparation, la retouche revient à l'humain.
            window_texts = dict(translations)
            for seg_id in chapter_targets:
                window_texts[seg_id] = repaired.get(seg_id, translations[seg_id])
            checks = deterministic.run_deterministic_checks(
                window, window_texts, bible, alias_index,
                source_language=work.source_language, target_language=work.target_language,
                scene=scene, generic=_generic_thresholds(settings),
            )
            judge_passes = (
                settings.judge_passes_reinforced
                if is_hard_window(window, bible) or scene.risk_segments
                else settings.judge_passes
            )
            judge_outcome: judge_mod.JudgeOutcome | None = None
            judge_unavailable: str | None = None
            try:
                judge_outcome = await judge_mod.judge_window(
                    gateway, session, context, window_texts,
                    judge_prompt=judge_prompt, confirm_prompt=judge_confirm_prompt,
                    prompt_version=prompt_version, judge_model=judge_model,
                    passes=judge_passes, target_language=work.target_language,
                    scene=scene,
                    bible_version=bible.version,
                    session_factory=session_factory,
                    concurrency=settings.llm_phase_concurrency,
                    call_context=base_context,
                )
            except judge_mod.JudgeUnavailableError as exc:
                judge_unavailable = exc.reason
            judge_result = judge_outcome.result if judge_outcome is not None else None
            decision = routing.route(checks, judge_result, settings=settings)
            # B-6 : même porte de re-juge que la boucle QA principale — un
            # verdict `flagged` n'est publié qu'après re-juge renforcé si le
            # désaccord inter-passes atteint le seuil. Une seule bascule, jamais
            # de boucle ; le verdict `repair` (publié `flagged` ici) reste hors
            # porte (règle du plan §5).
            if (
                judge_outcome is not None
                and decision == RoutingDecision.FLAGGED
                and judge_passes < settings.judge_passes_reinforced
            ):
                disagreement = judge_mod.interpass_disagreement(judge_outcome.passes)
                if disagreement >= settings.judge_disagreement_rejudge:
                    try:
                        judge_outcome = await judge_mod.judge_window(
                            gateway, session, context, window_texts,
                            judge_prompt=judge_prompt, confirm_prompt=judge_confirm_prompt,
                            prompt_version=prompt_version, judge_model=judge_model,
                            passes=settings.judge_passes_reinforced,
                            target_language=work.target_language,
                            scene=scene,
                            bible_version=bible.version,
                            session_factory=session_factory,
                            concurrency=settings.llm_phase_concurrency,
                            call_context=base_context,
                        )
                    except judge_mod.JudgeUnavailableError as exc:
                        judge_outcome = None
                        judge_unavailable = exc.reason
                    judge_result = judge_outcome.result if judge_outcome is not None else None
                    decision = routing.route(checks, judge_result, settings=settings)
            publish_status = "accepted" if decision == RoutingDecision.ACCEPTED else "flagged"
            final_score = (
                None
                if judge_result is None
                else routing.score(
                    judge_result,
                    source_units=_window_source_units(window, work.source_language),
                    settings=settings,
                )
            )
            published_rows: list[int] = []
            # G-1 : invalidation ciblée, au moment de la publication (la
            # fenêtre est déjà reconstruite, son hash ne bouge pas). Une
            # tentative qui échoue avant ce point ne laisse donc jamais un
            # segment `stale` sans texte final : l'ancienne ligne reste
            # courante et sera ré-auditée.
            if invalidate:
                await mark_segments_stale(
                    session, work.id, chapter.index, chapter_targets
                )
            # La fenêtre republiée remplace sa publication précédente : les QA
            # de l'ancienne ancre et de ses lignes sœurs (même contexte) ne
            # décrivent plus le texte final. Les cibles invalidées ont déjà
            # perdu les leurs ; on purge aussi les lignes sœurs non re-traduites
            # pour qu'aucune lecture n'agrège un verdict périmé (constat w007).
            # Sans provenance (`stored_hash is None`), il n'existe pas d'ancienne
            # publication à purger : les cibles restent couvertes par
            # `mark_segments_stale` / `supersede_open_translations`.
            old_window_ids = (
                (
                    await session.execute(
                        select(Translation.id).where(
                            Translation.segment_id.in_(
                                [segment.id for segment in window.segments]
                            ),
                            Translation.status.in_(FINAL_STATUSES),
                            Translation.context_hash == stored_hash,
                        )
                    )
                )
                .scalars()
                .all()
                if stored_hash is not None
                else []
            )
            await persist.delete_qa_for_translations(session, old_window_ids)
            for seg_id in chapter_targets:
                texte = window_texts[seg_id]
                row_model = repair_model if seg_id in repaired else translator_model
                # Provenance exacte de l'appel qui a produit le texte publié :
                # une reprise stricte a son propre index de tentative, son
                # sous-ensemble de défauts et sa marque `strict` (invariant 6/9).
                row_attempt = strict_attempts.get(seg_id, attempt)
                row_failed_ids = strict_failed_ids.get(seg_id, chapter_targets)
                row_issues = strict_issues.get(seg_id, group_issues)
                row_failures = strict_failures.get(seg_id, group_failures)
                row_constraints = strict_constraints_for.get(
                    seg_id, group_constraints or None
                )
                key = repair_mod.repair_row_key(
                    context, row_failed_ids, row_issues, row_failures, row_attempt,
                    row_model, seg_id,
                    repair_prompt=repair_prompt, scene=scene, goal=repair_goal,
                    window=window, translations=translations,
                    term_constraints_by_segment=row_constraints,
                    strict=seg_id in strict_attempts,
                )
                # Une seule ligne courante par segment : finales **et** brouillons
                # précédents restent consultables mais sont supplantés (invariant 9).
                await persist.supersede_open_translations(session, seg_id)
                if seg_id in repaired:
                    seg_fingerprint: str | None = prompt_fingerprint(repair_prompt)
                else:
                    prev_row = current.get(seg_id)
                    seg_fingerprint = prev_row.prompt_fingerprint if prev_row is not None else None
                row = await _persist_translation(
                    session,
                    segment_id=seg_id,
                    attempt=row_attempt,
                    texte=texte,
                    context_hash=context.context_hash,
                    idempotency_key=key,
                    model=row_model,
                    prompt_version=prompt_version,
                    bible_version=bible.version,
                    status=publish_status,
                    prompt_fingerprint=seg_fingerprint,
                )
                published_rows.append(row.id)
                done[seg_id] = texte
                if publish_status == "accepted":
                    accepted_count += 1
                else:
                    flagged_count += 1
            # QA ancrée sur la première ligne publiée (même convention que la
            # passe normale : une paire par nature et par publication de fenêtre ;
            # la relecture résout la QA partagée par hash de contexte).
            if published_rows:
                await _persist_qa(
                    session, translation_id=published_rows[0], kind="deterministic",
                    checks=checks, score=None, verdict=publish_status, judge_model=None,
                    threshold_set=threshold_set_id,
                )
                await _persist_qa(
                    session, translation_id=published_rows[0], kind="judge",
                    checks=None, score=final_score, verdict=publish_status,
                    judge_model=judge_model,
                    judge_passes=(
                        [p.to_dict() for p in judge_outcome.passes]
                        if judge_outcome is not None
                        else None
                    ),
                    judge_result=judge_result,
                    judge_unavailable=judge_unavailable,
                    score_version=routing.SCORE_VERSION,
                    threshold_set=threshold_set_id,
                )
            await sync_chapter_status(session, work.id, chapter.index)
            await session.commit()

    for wave_chapters in waves:
        await fan_out(wave_chapters, _one, limit=settings.llm_phase_concurrency)
    missing = sorted(targets - set(done))
    return {
        "work_id": work.id,
        "segments": len(done),
        "accepted": accepted_count,
        "flagged": flagged_count,
        "missing": missing,
    }


async def translate_chapter(
    session: AsyncSession,
    work_id: str,
    chapter_index: int,
    *,
    gateway: LlmGateway,
    settings: Settings,
    models: ModelsConfig,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
) -> ChapterResult:
    """Traduit un chapitre (M3, unité d'activité Temporal).

    Idempotent : un chapitre déjà finalisé avec le même `context_hash` est sauté,
    et chaque appel LLM est dédupliqué par clé d'idempotence (invariant 6).
    Charge l'œuvre et la bible par appel (activité sans état) ; commit « au fil
    de l'eau » aux frontières d'étape (termes de segment, scène, traduction,
    réparation, finalisation) — aucune transaction d'écriture ne reste ouverte
    pendant un appel LLM ni un fan-out parallèle (verrous SQLite).
    `session_factory` (optionnel) ouvre les sessions parallèles des passes du
    juge. La seconde
    chance est différée puis traitée juste après le chapitre (≤ 1 candidat) :
    équivalent temporel de l'ancien comportement en ligne pour un appel
    mono-chapitre — la finalisation est **engagée** avant la phase différée,
    dont les sessions ne voient pas les écritures non committées (garde
    anti-écrasement comprise).
    """
    work = await persist.load_work(session, work_id)
    if work is None:
        raise ValueError(f"œuvre introuvable : {work_id}")
    bible = await persist.load_bible(session, work_id)
    if bible is None:
        raise ValueError(f"bible introuvable pour l'œuvre {work_id} (pré-passe requis)")
    chapter = next((c for c in work.chapters if c.index == chapter_index), None)
    if chapter is None:
        raise ValueError(f"chapitre {chapter_index} introuvable dans {work_id}")

    alias_index = AliasIndex([(a.alias_form, a.entity_id) for a in bible.aliases])
    prompt_version = settings.prompts_version
    scene_prompt, translate_prompt, judge_prompt, repair_prompt, judge_confirm_prompt = (
        _format_prompts(
            scene_mod.load_scene_prompt(settings.prompts_dir, prompt_version),
            translator_mod.load_translate_prompt(settings.prompts_dir, prompt_version),
            judge_mod.load_judge_prompt(settings.prompts_dir, prompt_version),
            repair_mod.load_repair_prompt(settings.prompts_dir, prompt_version),
            judge_mod.load_judge_confirm_prompt(settings.prompts_dir, prompt_version),
            work.source_language,
            work.target_language,
        )
    )
    judge_model = models.get("judge").spec
    translator_cfg = models.get("translator")
    translator_limits = await _translator_window_limits(session, gateway, translator_cfg)
    sc_queue: list[_SecondChanceCandidate] = []
    result = await _translate_chapter(
        session, work, bible, alias_index, chapter,
        gateway=gateway, settings=settings, prompt_version=prompt_version,
        analyst_model=models.get("analyst").spec,
        analyst_model_plain=without_thinking(models.get("analyst")).spec,
        translator_cfg=translator_cfg,
        judge_model=judge_model,
        scene_prompt=scene_prompt, translate_prompt=translate_prompt,
        judge_prompt=judge_prompt, judge_confirm_prompt=judge_confirm_prompt,
        repair_prompt=repair_prompt,
        second_chance_cfg=_second_chance_cfg(models, settings),
        sc_queue=sc_queue,
        session_factory=session_factory,
        translator_limits=translator_limits,
    )
    # Frontière d'étape : la finalisation doit être engagée avant la phase
    # différée — ses sessions ne voient pas les écritures non committées de la
    # session appelante (la garde anti-écrasement lirait un état périmé et
    # abandonnerait tout), et un verrou SQLite ouvert pendant ses appels LLM
    # est un deadlock (cf. la discipline de commit plus haut).
    await session.commit()
    await _run_second_chance_phase(
        sc_queue,
        session_factory=session_factory,
        session=session,
        work=work,
        bible=bible,
        alias_index=alias_index,
        gateway=gateway,
        settings=settings,
        judge_model=judge_model,
        judge_prompt=judge_prompt,
        judge_confirm_prompt=judge_confirm_prompt,
        repair_prompt=repair_prompt,
        prompt_version=prompt_version,
    )
    return result
