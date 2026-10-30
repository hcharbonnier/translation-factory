"""Stage 1 — évaluation « réparation ciblée » vs « re-traduction » (opérateur, 29/10).

Projet d'évaluation, **pas un patch pipeline** : mesurer objectivement la route
« réparation ciblée » (lot 5.18+ / audit M3) et en tirer un arbitrage chiffré
contre la « re-traduction depuis le début ». Les constantes de routage
(`qa/routing.py`) ne sont pas touchées (E.17.4 bis).

Périmètre (opérateur, 29/10) : **50 segments** publiés en traduction française.
Sélection : passages **denses en culture** (notes de risque du pré-passe —
chengyu, formules de politesse, appels de personnages) et passages jugés **les
plus difficiles par le juge** ; les passages triviaux (dialogues simples,
descriptions factuelles sans risque ni défaut) sont exclus. Le découpage
dev/test suit la règle établie (`sha256(chapter_id) mod 2`, jamais de
re-découpage), chaque moitié ≥ 3 segments (garde vérifiée).

Score : **`anthropic/claude-sonnet-5.5` seul, comme juge de référence**
(E.17.4 quater), sur la grille MQM de `prompts/v5/judge.md` — les seuils
d'acceptation vivent dans `judge.md` et n'évoluent que par **décision
d'opérateur** (E.17.4 ter), jamais dans le code. La sortie du juge est calibrée
par les **tests d'hypothèses minimales** (E.17.4 bis), dérivés
**mécaniquement** par catégorie :

- H1 `accuracy` : le sens est préservé (pas d'omission ni d'ajout) ;
- H2 `terminology` : la terminologie est conforme à la bible ;
- H3 `fluency` : la fluidité est acceptable (pas de répétition ni de syntaxe
  cassée) ;
- H4 `locale_convention` : la ponctuation des dialogues est correcte.

Un test échoue dès qu'un défaut de sa catégorie est signalé en gravité `major`
ou pire (`minor` est signalé mais non rejectant — la barre `minor+` initiale
reste une mesure comparative ; `cosmetic` est « négligeable » au sens de
`judge.md`). **Toute sortie qui échoue à un seul test est rejetée.** Les axes
`style` / `audience` sont consignés mais ne portent aucun test minimal ; leur
gravité départage les ex aequo de l'arbitrage. Barre révisée par l'opérateur le
29/10 (second tour, E.17.4 bis) : alignée sur la sémantique E.6 de `judge.md`.

Trace : chaque appel passe par la gateway (`run_id=repair-eval-<œuvre>`), avec
rôle, modèle, version de prompt et clés d'idempotence portant les IDs et
empreintes de contenu (invariant 6 et 9) ; la section « jets LLM » du rapport
reprend la table `llm_calls` du run.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from factory.config import Settings
from factory.context.alias_index import AliasIndex
from factory.context.assembler import CONTEXT_RENDER_VERSION, Window
from factory.db import persist
from factory.db.orm import LlmCall, QaResult, Translation
from factory.evaluation.annotation import split_for
from factory.llm.client import LlmGateway, idempotency_key, prompt_fingerprint
from factory.llm.roles import ModelsConfig, RoleConfig
from factory.models.bible import Bible
from factory.models.ir import Chapter as ChapterIR
from factory.models.ir import Segment as SegmentIR
from factory.models.ir import Work as WorkIR
from factory.models.qa import (
    DeterministicCheck,
    JudgeResult,
    QaIssue,
    QaSeverity,
)
from factory.qa import judge as judge_mod
from factory.translation import repair as repair_mod
from factory.translation import scene as scene_mod
from factory.translation import translator as translator_mod
from factory.translation.pipeline import _build_window_context, _format_prompts

#: Taille par défaut de l'échantillon (périmètre opérateur, 29/10).
DEFAULT_SAMPLE_SIZE = 50

#: Juge de référence — seule référence publique pour le score (E.17.4 quater).
DEFAULT_JUDGE_MODEL = "anthropic/claude-sonnet-5.5"

#: Gravités par hypothèse minimale. Barre de rupture **`major`** (E.17.4 bis,
#: révisée par l'opérateur le 29/10) : seul `major`/`critical` rompt un test —
#: aligné sur la sémantique E.6 de `judge.md` (`minor` = défaut réel mais local,
#: publié avec flag ; `cosmetic` = négligeable). La barre stricte initiale
#: (`minor+`) reste calculée en **colonne comparative** (« barre stricte »).
_SEVERITY_WEIGHT: dict[str, int] = {
    "critical": 3,
    "major": 2,
    "minor": 1,
    "cosmetic": 0,
}

#: Poids de gravité rompant un test H : `major` (2) pour la barre opérationnelle,
#: `minor` (1) pour la barre stricte comparative.
_H_FAILURE_WEIGHT = 2
_H_STRICT_FAILURE_WEIGHT = 1

_CATEGORY_TO_HYPOTHESIS: dict[str, str] = {
    "accuracy": "h1_sens",
    "terminology": "h2_terminologie",
    "fluency": "h3_fluidite",
    "locale_convention": "h4_ponctuation",
}


def severity_weight(severity: QaSeverity | str) -> int:
    """Poids de gravité (judge.md) — `cosmetic` pèse zéro."""
    value = severity.value if isinstance(severity, QaSeverity) else str(severity)
    return _SEVERITY_WEIGHT.get(value, 1)


class HypothesisVerdicts(BaseModel):
    """Tests d'hypothèses minimales (E.17.4 bis) — vrais par défaut, dérivés mécaniquement."""

    h1_sens: bool = True
    h2_terminologie: bool = True
    h3_fluidite: bool = True
    h4_ponctuation: bool = True

    @property
    def all_passed(self) -> bool:
        return self.h1_sens and self.h2_terminologie and self.h3_fluidite and self.h4_ponctuation


def _verdicts(issues: Sequence[QaIssue], failure_weight: int) -> HypothesisVerdicts:
    verdicts = HypothesisVerdicts()
    for issue in issues:
        if severity_weight(issue.severity) < failure_weight:
            continue
        hypothesis = _CATEGORY_TO_HYPOTHESIS.get(
            issue.category.value if hasattr(issue.category, "value") else str(issue.category)
        )
        if hypothesis is not None:
            setattr(verdicts, hypothesis, False)
    return verdicts


def hypothesis_verdicts(issues: Sequence[QaIssue]) -> HypothesisVerdicts:
    """Dérive H1-H4 des issues du juge — jamais laissée au modèle.

    Barre opérationnelle `major` (E.17.4 bis révisé) : seul un défaut `major` ou
    `critical` de la catégorie rompt le test. Seules les catégories portées par
    une hypothèse minimale entrent en jeu ; `style` / `audience` ne rompent aucun
    test (consignés, pas rejectants).
    """
    return _verdicts(issues, _H_FAILURE_WEIGHT)


def hypothesis_verdicts_strict(issues: Sequence[QaIssue]) -> HypothesisVerdicts:
    """Barre stricte comparative (`minor+`) — mesure secondaire, jamais opérationnelle."""
    return _verdicts(issues, _H_STRICT_FAILURE_WEIGHT)


def e6_verdict(issues: Sequence[QaIssue]) -> Literal["accepted", "flagged", "repair"]:
    """Verdict de la grille E.6 (judge.md) : ≥ 1 major/critical → repair, sinon ≥ 1 minor."""
    weights = [severity_weight(issue.severity) for issue in issues]
    if any(w >= 2 for w in weights):
        return "repair"
    if any(w == 1 for w in weights):
        return "flagged"
    return "accepted"


def _decode_payload(payload: str | None) -> Any:
    """Décodage `qa_results.checks` : encodage double historique toléré."""
    if not payload:
        return None
    data = json.loads(payload)
    return json.loads(data) if isinstance(data, str) else data


@dataclass(frozen=True)
class SampledSegment:
    """Segment sélectionné pour le Stage 1, avec ses signaux de sélection."""

    segment_id: str
    chapter_index: int
    segment_type: str
    source: str
    current_text: str
    split: str
    pool: Literal["culture", "hard"]
    risk_notes: tuple[str, ...]
    prior_issues: tuple[QaIssue, ...]
    failing_checks: tuple[DeterministicCheck, ...]
    prior_confidence: float | None


class CandidateScore(BaseModel):
    """Score d'une sortie (publiée, réparée ou re-traduite) par le juge de référence."""

    candidate: Literal["current", "repair", "retranslation"]
    text: str | None = None
    produced: bool = True
    issues: list[QaIssue] = Field(default_factory=list)
    confidence: float | None = None
    notes: str | None = None
    hypotheses: HypothesisVerdicts = Field(default_factory=HypothesisVerdicts)
    rejected: bool = False
    strict_rejected: bool = False
    verdict: Literal["accepted", "flagged", "repair"] = "accepted"
    severity_score: int = 0


class SegmentEval(BaseModel):
    """Évaluation complète d'un segment de l'échantillon."""

    segment_id: str
    chapter_index: int
    split: str
    segment_type: str
    pool: str
    source: str
    risk_notes: list[str] = Field(default_factory=list)
    prior_issue_count: int = 0
    prior_max_severity: str | None = None
    prior_confidence: float | None = None
    candidates: dict[str, CandidateScore] = Field(default_factory=dict)


class Stage1Report(BaseModel):
    """Rapport Stage 1 : échantillon, scores, hypothèses rejetées, arbitrage, trace."""

    work_id: str
    generated_at: str
    provenance: dict[str, str] = Field(default_factory=dict)
    sample: list[SegmentEval] = Field(default_factory=list)
    arbitration: dict[str, Any] = Field(default_factory=dict)
    llm_trace: list[dict[str, Any]] = Field(default_factory=list)


def compute_arbitration(sample: Sequence[SegmentEval]) -> dict[str, Any]:
    """Agrégats et arbitrage chiffré « réparation ciblée » vs « re-traduction ».

    Paire par segment : la sortie non rejetée l'emporte ; ex aequo sur le
    rejet, le score de gravité (critical=3, major=2, minor=1) départage.
    """
    routes = ("current", "repair", "retranslation")
    per_route: dict[str, Any] = {}
    for route in routes:
        scores = [seg.candidates[route] for seg in sample if route in seg.candidates]
        produced = [s for s in scores if s.produced]
        rejected = [s for s in scores if s.rejected]
        strict_rejected = [s for s in scores if s.strict_rejected]
        per_route[route] = {
            "n": len(scores),
            "produced": len(produced),
            "rejected": len(rejected),
            "rejection_rate": round(len(rejected) / len(scores), 4) if scores else 0.0,
            "strict_rejected": len(strict_rejected),
            "strict_rejection_rate": round(len(strict_rejected) / len(scores), 4)
            if scores
            else 0.0,
            "h_failures": {
                "h1_sens": sum(1 for s in scores if not s.hypotheses.h1_sens),
                "h2_terminologie": sum(1 for s in scores if not s.hypotheses.h2_terminologie),
                "h3_fluidite": sum(1 for s in scores if not s.hypotheses.h3_fluidite),
                "h4_ponctuation": sum(1 for s in scores if not s.hypotheses.h4_ponctuation),
            },
            "verdicts": {
                "accepted": sum(1 for s in scores if s.verdict == "accepted"),
                "flagged": sum(1 for s in scores if s.verdict == "flagged"),
                "repair": sum(1 for s in scores if s.verdict == "repair"),
            },
            "mean_severity": round(
                sum(s.severity_score for s in scores) / len(scores), 3
            )
            if scores
            else 0.0,
        }
    paired = {"repair_wins": 0, "retranslation_wins": 0, "ties": 0}
    for seg in sample:
        repair = seg.candidates.get("repair")
        retranslated = seg.candidates.get("retranslation")
        if repair is None or retranslated is None:
            continue
        repair_key = (repair.rejected, repair.severity_score)
        retranslated_key = (retranslated.rejected, retranslated.severity_score)
        if repair_key < retranslated_key:
            paired["repair_wins"] += 1
        elif retranslated_key < repair_key:
            paired["retranslation_wins"] += 1
        else:
            paired["ties"] += 1
    repair_rate = per_route["repair"]["rejection_rate"]
    retranslation_rate = per_route["retranslation"]["rejection_rate"]
    if repair_rate < retranslation_rate:
        recommendation = "réparation ciblée"
    elif retranslation_rate < repair_rate:
        recommendation = "re-traduction depuis le début"
    elif per_route["repair"]["mean_severity"] < per_route["retranslation"]["mean_severity"]:
        recommendation = "réparation ciblée (à égalité des rejets, meilleur score de gravité)"
    elif per_route["retranslation"]["mean_severity"] < per_route["repair"]["mean_severity"]:
        recommendation = "re-traduction depuis le début (à égalité des rejets, meilleur score de gravité)"
    else:
        recommendation = "équivalence stricte — arbitrage impossible sur cet échantillon"
    note = None
    if repair_rate > 0.5 and retranslation_rate > 0.5:
        note = (
            "les deux routes rejettent plus de la moitié de l'échantillon : "
            "revoir les seuils d'acceptation dans judge.md (E.17.4 ter, décision "
            "d'opérateur) avant toute mise en production"
        )
    return {
        "per_route": per_route,
        "paired_repair_vs_retranslation": paired,
        "recommendation": recommendation,
        "note": note,
    }


def _candidate_score(
    candidate: Literal["current", "repair", "retranslation"],
    text: str | None,
    judged: JudgeResult | None,
) -> CandidateScore:
    if text is None or judged is None:
        return CandidateScore(
            candidate=candidate,
            text=text,
            produced=False,
            hypotheses=HypothesisVerdicts(
                h1_sens=False, h2_terminologie=False, h3_fluidite=False, h4_ponctuation=False
            ),
            rejected=True,
            strict_rejected=True,
            verdict="repair",
        )
    issues = list(judged.issues)
    hypotheses = hypothesis_verdicts(issues)
    strict = hypothesis_verdicts_strict(issues)
    return CandidateScore(
        candidate=candidate,
        text=text,
        issues=issues,
        confidence=judged.confidence,
        notes=judged.notes,
        hypotheses=hypotheses,
        rejected=not hypotheses.all_passed,
        strict_rejected=not strict.all_passed,
        verdict=e6_verdict(issues),
        severity_score=sum(severity_weight(issue.severity) for issue in issues),
    )


async def select_sample(
    session: AsyncSession,
    work: WorkIR,
    bible: Bible,
    *,
    size: int = DEFAULT_SAMPLE_SIZE,
) -> list[SampledSegment]:
    """Échantillon déterministe : pools « culture » et « hard », triviaux exclus.

    Pool `culture` : segments portant une note de risque du pré-passe
    (`bible.risks`). Pool `hard` : segments avec défaut du juge (gravité minor ou
    pire) ou confiance du juge < 0.7. Ordre déterministe (gravité/risques
    décroissants puis ID), aller-retour culture/hard jusqu'à `size`.
    """
    rows = (
        (
            await session.execute(
                select(Translation, QaResult)
                .join(
                    QaResult,
                    (QaResult.translation_id == Translation.id) & (QaResult.kind == "judge"),
                )
                .where(Translation.status.in_(persist.FINAL_STATUSES))
                .order_by(Translation.segment_id, Translation.attempt.desc(), Translation.id.desc())
            )
        )
        .all()
    )
    judge_by_segment: dict[str, tuple[list[QaIssue], float | None]] = {}
    for tr, qa in rows:
        if tr.segment_id in judge_by_segment:
            continue
        payload = _decode_payload(qa.checks) or {}
        issues = [QaIssue.model_validate(i) for i in payload.get("issues", [])]
        confidence = payload.get("confidence")
        judge_by_segment[tr.segment_id] = (
            issues,
            float(confidence) if confidence is not None else None,
        )
    checks_rows = (
        (
            await session.execute(
                select(Translation, QaResult)
                .join(
                    QaResult,
                    (QaResult.translation_id == Translation.id)
                    & (QaResult.kind == "deterministic"),
                )
                .where(Translation.status.in_(persist.FINAL_STATUSES))
                .order_by(Translation.segment_id, Translation.attempt.desc(), Translation.id.desc())
            )
        )
        .all()
    )
    checks_by_segment: dict[str, list[DeterministicCheck]] = {}
    for tr, qa in checks_rows:
        if tr.segment_id in checks_by_segment:
            continue
        payload = _decode_payload(qa.checks) or []
        checks_by_segment[tr.segment_id] = [
            DeterministicCheck.model_validate(c) for c in payload
        ]
    current_text: dict[str, str] = {}
    text_rows = (
        (
            await session.execute(
                select(Translation)
                .where(Translation.status.in_(persist.FINAL_STATUSES))
                .order_by(Translation.segment_id, Translation.attempt.desc(), Translation.id.desc())
            )
        )
        .scalars()
        .all()
    )
    for tr in text_rows:
        current_text.setdefault(tr.segment_id, tr.texte)

    risks_by_segment: dict[str, list[str]] = {}
    for risk in bible.risks:
        risks_by_segment.setdefault(risk.segment_id, []).append(risk.note)

    segment_by_id: dict[str, tuple[SegmentIR, ChapterIR]] = {}
    for chapter in work.chapters:
        for segment in chapter.segments:
            segment_by_id[segment.id] = (segment, chapter)

    culture: list[SampledSegment] = []
    hard: list[SampledSegment] = []
    for segment_id in sorted(segment_by_id):
        if segment_id not in current_text:
            continue
        segment, chapter = segment_by_id[segment_id]
        issues, confidence = judge_by_segment.get(segment_id, ([], None))
        risk_notes = tuple(risks_by_segment.get(segment_id, []))
        max_severity = max(
            (severity_weight(issue.severity) for issue in issues), default=0
        )
        is_hard = max_severity >= 1 or (confidence is not None and confidence < 0.7)
        if not risk_notes and not is_hard:
            continue
        failing = tuple(
            check
            for check in checks_by_segment.get(segment_id, [])
            if not check.passed and segment_id in check.segment_ids
        )
        entry = SampledSegment(
            segment_id=segment_id,
            chapter_index=chapter.index,
            segment_type=segment.type.value
            if hasattr(segment.type, "value")
            else str(segment.type),
            source=segment.source_text,
            current_text=current_text[segment_id],
            split=split_for(f"{work.id}.c{chapter.index:04d}"),
            pool="culture" if risk_notes else "hard",
            risk_notes=risk_notes,
            prior_issues=tuple(issues),
            failing_checks=failing,
            prior_confidence=confidence,
        )
        if risk_notes:
            culture.append(entry)
        if is_hard:
            hard.append(entry)

    culture.sort(key=lambda s: (-len(s.risk_notes), s.segment_id))
    hard.sort(
        key=lambda s: (
            -max((severity_weight(i.severity) for i in s.prior_issues), default=0),
            s.segment_id,
        )
    )
    picked: list[SampledSegment] = []
    seen: set[str] = set()
    culture_idx = hard_idx = 0
    take_culture = True
    while len(picked) < size and (culture_idx < len(culture) or hard_idx < len(hard)):
        pool = culture if take_culture else hard
        idx = culture_idx if take_culture else hard_idx
        while idx < len(pool) and pool[idx].segment_id in seen:
            idx += 1
        # Le curseur avance même sans prélèvement (entrées déjà vues dans l'autre
        # pool) : sans cela, un pool dont tout est vu ne s'épuise jamais.
        if take_culture:
            culture_idx = idx
        else:
            hard_idx = idx
        if idx < len(pool):
            entry = pool[idx]
            seen.add(entry.segment_id)
            picked.append(entry)
            if take_culture:
                culture_idx = idx + 1
            else:
                hard_idx = idx + 1
        take_culture = not take_culture
    splits = {"dev": 0, "test": 0}
    for entry in picked:
        splits[entry.split] += 1
    if splits["dev"] < 3 or splits["test"] < 3:
        raise ValueError(
            f"échantillon déséquilibré ({splits}) : chaque moitié doit porter ≥ 3 segments"
        )
    return picked


async def _evaluate_segment(
    gateway: LlmGateway,
    session_factory: async_sessionmaker[AsyncSession],
    work: WorkIR,
    bible: Bible,
    alias_index: AliasIndex,
    translator_cfg: RoleConfig,
    analyst_cfg: RoleConfig,
    prompts: tuple[str, str, str, str, str | None],
    prompt_version: str,
    judge_model: str,
    entry: SampledSegment,
) -> SegmentEval:
    scene_prompt, translate_prompt, judge_prompt, repair_prompt, _confirm = prompts
    chapter = next(c for c in work.chapters if c.index == entry.chapter_index)
    segment = next(s for s in chapter.segments if s.id == entry.segment_id)
    window = Window(work_id=work.id, chapter_index=chapter.index, segments=(segment,))
    effort_window = Window(
        work_id=work.id, chapter_index=chapter.index, segments=tuple(chapter.segments)
    )
    async with session_factory() as session:
        context, eff_cfg, effort = await _build_window_context(
            session,
            work,
            bible,
            alias_index,
            window,
            translator_cfg=translator_cfg,
            prompt_version=prompt_version,
            effort_window=effort_window,
        )
        repaired = await repair_mod.repair_window(
            gateway,
            session,
            context,
            window,
            [entry.segment_id],
            {entry.segment_id: entry.current_text},
            list(entry.prior_issues),
            list(entry.failing_checks),
            repair_prompt=repair_prompt,
            prompt_version=prompt_version,
            translator_model=eff_cfg.spec,
            attempt=1,
            reasoning_effort=effort,
            target_language=work.target_language,
            bible_version=bible.version,
        )
        await session.commit()
        scene = await scene_mod.analyze_scene(
            gateway,
            session,
            context,
            scene_prompt=scene_prompt,
            prompt_version=prompt_version,
            analyst_model=analyst_cfg.spec,
            bible_version=bible.version,
        )
        await session.commit()
        retranslated = await translator_mod.translate_window(
            gateway,
            session,
            context,
            scene,
            translate_prompt=translate_prompt,
            prompt_version=prompt_version,
            analyst_model=analyst_cfg.spec,
            translator_model=eff_cfg.spec,
            reasoning_effort=effort,
            target_language=work.target_language,
            bible_version=bible.version,
        )
        await session.commit()

        candidates: dict[str, CandidateScore] = {}
        candidate_texts: list[
            tuple[Literal["current", "repair", "retranslation"], str | None]
        ] = [
            ("current", entry.current_text),
            ("repair", repaired.get(entry.segment_id)),
            ("retranslation", retranslated.get(entry.segment_id)),
        ]
        for candidate, text in candidate_texts:
            judged: JudgeResult | None = None
            if text is not None:
                messages = judge_mod.build_judge_messages(
                    context,
                    {entry.segment_id: text},
                    judge_prompt,
                    pass_index=0,
                    passes=1,
                    target_language=work.target_language,
                )
                judged, _call = await gateway.complete(
                    session=session,
                    role="annotator",
                    messages=messages,
                    schema=JudgeResult,
                    idempotency_key=idempotency_key(
                        "repair-eval-score",
                        entry.segment_id,
                        candidate,
                        judge_model,
                        prompt_fingerprint(judge_prompt, text),
                    ),
                    prompt_version=prompt_version,
                    temperature=0.0,
                )
                await session.commit()
            candidates[candidate] = _candidate_score(candidate, text, judged)

    max_severity = max(
        (severity_weight(issue.severity) for issue in entry.prior_issues), default=0
    )
    return SegmentEval(
        segment_id=entry.segment_id,
        chapter_index=entry.chapter_index,
        split=entry.split,
        segment_type=entry.segment_type,
        pool=entry.pool,
        source=entry.source,
        risk_notes=list(entry.risk_notes),
        prior_issue_count=len(entry.prior_issues),
        prior_max_severity={v: k for k, v in _SEVERITY_WEIGHT.items()}.get(max_severity),
        prior_confidence=entry.prior_confidence,
        candidates=candidates,
    )


async def run_stage1(
    gateway: LlmGateway,
    session_factory: async_sessionmaker[AsyncSession],
    *,
    work_id: str,
    settings: Settings,
    models: ModelsConfig,
    judge_model: str = DEFAULT_JUDGE_MODEL,
    sample_size: int = DEFAULT_SAMPLE_SIZE,
    concurrency: int = 4,
) -> Stage1Report:
    """Exécute le Stage 1 complet : sélection, routes, scores, arbitrage, trace."""
    async with session_factory() as session:
        work = await persist.load_work(session, work_id)
        if work is None:
            raise ValueError(f"œuvre introuvable : {work_id}")
        bible = await persist.load_bible(session, work_id)
        if bible is None:
            raise ValueError(f"bible introuvable : {work_id} (pré-passe requis)")
        alias_index = AliasIndex([(a.alias_form, a.entity_id) for a in bible.aliases])
        sample = await select_sample(session, work, bible, size=sample_size)
    translator_cfg = models.get("translator")
    analyst_cfg = models.get("analyst")
    prompts = _format_prompts(
        scene_mod.load_scene_prompt(settings.prompts_dir, settings.prompts_version),
        translator_mod.load_translate_prompt(settings.prompts_dir, settings.prompts_version),
        judge_mod.load_judge_prompt(settings.prompts_dir, settings.prompts_version),
        repair_mod.load_repair_prompt(settings.prompts_dir, settings.prompts_version),
        None,
        work.source_language,
        work.target_language,
    )
    sem = asyncio.Semaphore(max(1, concurrency))

    async def _one(entry: SampledSegment) -> SegmentEval:
        async with sem:
            return await _evaluate_segment(
                gateway,
                session_factory,
                work,
                bible,
                alias_index,
                translator_cfg,
                analyst_cfg,
                prompts,
                settings.prompts_version,
                judge_model,
                entry,
            )

    evaluated = list(await asyncio.gather(*(_one(entry) for entry in sample)))
    arbitration = compute_arbitration(evaluated)
    async with session_factory() as session:
        trace_rows = (
            (
                await session.execute(
                    select(LlmCall)
                    .where(LlmCall.run_id == gateway.run_id)
                    .order_by(LlmCall.id)
                )
            )
            .scalars()
            .all()
        )
    trace = [
        {
            "id": row.id,
            "role": row.role,
            "model": row.model,
            "prompt_version": row.prompt_version,
            "status": row.status,
            "latency_ms": row.latency_ms,
            "idempotency_key": row.idempotency_key,
        }
        for row in trace_rows
    ]
    return Stage1Report(
        work_id=work_id,
        generated_at=datetime.now(UTC).isoformat(),
        provenance={
            "prompts_version": settings.prompts_version,
            "context_render": str(CONTEXT_RENDER_VERSION),
            "translator_model": translator_cfg.spec,
            "analyst_model": analyst_cfg.spec,
            "reference_judge_model": judge_model,
            "score_grid": "prompts/v5/judge.md — seuils d'acceptation (E.17.4 ter : décision opérateur)",
            "hypotheses": (
                "E.17.4 bis — H1 accuracy, H2 terminology, H3 fluency, "
                "H4 locale_convention ; échec dès major (minor+ en colonne comparative)"
            ),
            "split_rule": "sha256(chapter_id) mod 2",
            "sample_size": str(len(evaluated)),
            "run_id": gateway.run_id,
        },
        sample=evaluated,
        arbitration=arbitration,
        llm_trace=trace,
    )


def render_markdown(report: Stage1Report) -> str:
    """Rapport markdown : échantillon, scores par sortie, hypothèses rejetées, arbitrage."""
    lines: list[str] = []
    lines.append(f"# Stage 1 — réparation ciblée vs re-traduction ({report.work_id})")
    lines.append("")
    lines.append(f"Généré le {report.generated_at} — run `{report.provenance.get('run_id', '')}`.")
    lines.append("")
    lines.append("## Provenance")
    lines.append("")
    for key, value in report.provenance.items():
        lines.append(f"- **{key}** : {value}")
    lines.append("")
    lines.append("## Échantillon")
    lines.append("")
    lines.append("| segment | pli | pool | type | gravité du juge (pilote) | risques |")
    lines.append("|---|---|---|---|---|---|")
    for seg in report.sample:
        lines.append(
            f"| {seg.segment_id} | {seg.split} | {seg.pool} | {seg.segment_type} | "
            f"{seg.prior_max_severity or '—'} | {len(seg.risk_notes)} |"
        )
    lines.append("")
    lines.append("## Scores par segment (juge de référence)")
    lines.append("")
    for seg in report.sample:
        lines.append(f"### {seg.segment_id} — {seg.split}, {seg.segment_type}")
        lines.append("")
        lines.append(f"Source : {seg.source}")
        lines.append("")
        for candidate in ("current", "repair", "retranslation"):
            score = seg.candidates.get(candidate)
            if score is None:
                continue
            if not score.produced:
                lines.append(f"- **{candidate}** : aucune sortie produite → rejetée")
                continue
            flags = "".join(
                "✓" if ok else "✗"
                for ok in (
                    score.hypotheses.h1_sens,
                    score.hypotheses.h2_terminologie,
                    score.hypotheses.h3_fluidite,
                    score.hypotheses.h4_ponctuation,
                )
            )
            lines.append(
                f"- **{candidate}** : verdict `{score.verdict}`, H1–H4 {flags}, "
                f"gravité {score.severity_score}, "
                f"{'REJETÉE' if score.rejected else 'retenue'}"
                + (
                    " — rejetée aussi en barre stricte"
                    if score.strict_rejected and not score.rejected
                    else ""
                )
            )
            for issue in score.issues:
                lines.append(
                    f"    - [{issue.category.value}/{issue.severity.value}] {issue.description}"
                )
        lines.append("")
    lines.append("## Arbitrage")
    lines.append("")
    per_route = report.arbitration.get("per_route", {})
    lines.append(
        "Barre de rupture des tests H : `major` (E.17.4 bis révisé le 29/10) — la colonne "
        "« stricte » est la mesure comparative `minor+`."
    )
    lines.append("")
    lines.append("| route | rejets | taux | stricte | H1✗ | H2✗ | H3✗ | H4✗ | gravité moy. |")
    lines.append("|---|---|---|---|---|---|---|---|---|")
    for route, stats in per_route.items():
        h = stats.get("h_failures", {})
        lines.append(
            f"| {route} | {stats['rejected']}/{stats['n']} | {stats['rejection_rate']} | "
            f"{stats.get('strict_rejected', 0)}/{stats['n']} | "
            f"{h.get('h1_sens', 0)} | {h.get('h2_terminologie', 0)} | "
            f"{h.get('h3_fluidite', 0)} | {h.get('h4_ponctuation', 0)} | "
            f"{stats['mean_severity']} |"
        )
    lines.append("")
    paired = report.arbitration.get("paired_repair_vs_retranslation", {})
    lines.append(
        "Apparié (réparation vs re-traduction) : "
        f"{paired.get('repair_wins', 0)} victoires réparation, "
        f"{paired.get('retranslation_wins', 0)} victoires re-traduction, "
        f"{paired.get('ties', 0)} égalités."
    )
    lines.append("")
    lines.append(f"**Arbitrage final** : {report.arbitration.get('recommendation', '')}.")
    if report.arbitration.get("note"):
        lines.append("")
        lines.append(f"Note : {report.arbitration['note']}.")
    lines.append("")
    lines.append("## Trace (jets LLM du run)")
    lines.append("")
    run_id = report.provenance.get("run_id", "")
    lines.append(
        f"{len(report.llm_trace)} appels journalisés — voir `llm_calls` (run `{run_id}`)."
    )
    by_role: dict[str, int] = {}
    for row in report.llm_trace:
        by_role[f"{row['role']} · {row['model']}"] = by_role.get(f"{row['role']} · {row['model']}", 0) + 1
    for key in sorted(by_role):
        lines.append(f"- {key} : {by_role[key]} appel(s)")
    lines.append("")
    return "\n".join(lines)


def write_report(report: Stage1Report, out_dir: Path) -> tuple[Path, Path]:
    """Écrit le rapport JSON (données complètes) et markdown (lecture)."""
    out_dir.mkdir(parents=True, exist_ok=True)
    json_path = out_dir / f"repair-eval-{report.work_id}.json"
    md_path = out_dir / f"repair-eval-{report.work_id}.md"
    json_path.write_text(
        json.dumps(report.model_dump(), ensure_ascii=False, indent=2), encoding="utf-8"
    )
    md_path.write_text(render_markdown(report), encoding="utf-8")
    return json_path, md_path


__all__ = [
    "DEFAULT_JUDGE_MODEL",
    "DEFAULT_SAMPLE_SIZE",
    "CandidateScore",
    "HypothesisVerdicts",
    "SampledSegment",
    "SegmentEval",
    "Stage1Report",
    "compute_arbitration",
    "e6_verdict",
    "hypothesis_verdicts",
    "hypothesis_verdicts_strict",
    "render_markdown",
    "run_stage1",
    "select_sample",
    "severity_weight",
    "write_report",
]
