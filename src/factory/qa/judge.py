"""Juge MQM multi-pass (invariant 5, étage 2) : grille localisée + agrégation.

Le rôle `judge` est d'une famille de modèles différente du traducteur (biais
d'auto-préférence). Il localise les défauts sans traduire ni réécrire.

C2.1 : N passes indépendantes (défaut 3, mode renforcé 10) avec amorces
distinctes (angle d'inspection tournant), agrégées par **majorité des issues**
(clé de vote : `segment_id`, `category`, `severity` — **un vote par clé et par
passe**, les doublons d'une même passe ne votent qu'une fois ; la description
retenue est celle de la première passe qui signale) et **score médian**
(confiance).

Idempotent : une clé par passe (`context_hash` + empreinte de la traduction +
modèle juge + index de passe + **nombre total de passes** + **empreinte de la
table d'amorces**). Les messages portent « (passe i/N) » et l'amorce de la
passe : changer le décompte de passes ou éditer les amorces change le prompt →
change la clé (invariant 6, plus de rejeu en cache sous un autre prompt).
Modèles épinglés dans la provenance : chaque passe porte le spec effectif du
juge (`JudgePass.judge_model`), persisté avec le résultat — la dérive de version
fournisseur d'un nom de modèle reste traçable (invariant 9).

Amorces : au moins une par passe du mode renforcé (`JUDGE_PASSES_REINFORCED`),
sans modulo redondant (des passes jumelles gonfleraient la majorité). Le
décompte de passes est défini une seule fois — `qa.judge` — et importé par
`config.Settings` (source unique).

Garde-fou anti-boucle : la sortie d'une passe est bornée
(`sanitize_judge_result`) — une génération dégénérée qui répète la même issue
des dizaines de fois est un artefact, pas un signal ; sans ce garde-fou, une
sortie tronquée est « salvage » par l'adaptateur et produit un **verdict
faux** silencieusement accepté.
"""

from __future__ import annotations

import hashlib
import json
import statistics
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from pathlib import Path

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from factory.context.assembler import AssembledContext, slice_context
from factory.languages import get_profile
from factory.llm.client import LlmGateway, idempotency_key
from factory.llm.parallel import DEFAULT_PHASE_CONCURRENCY, fan_out, unit_limit, unit_session
from factory.models.qa import JudgeResult, QaCategory, QaIssue, QaSeverity

JUDGE_PROMPT_FILE = "judge.md"
# Source unique des décomptes de passes (importés par `config.Settings`).
JUDGE_PASSES_DEFAULT = 3
JUDGE_PASSES_REINFORCED = 10

# Amorces distinctes par passe : angle d'inspection tournant (déterministe).
# L'index de passe entre dans les messages et dans la clé — chaque passe est une
# évaluation indépendante, reproductible, proprement mise en cache. Une amorce
# par passe du mode renforcé au minimum : `judge_window` refuse un `passes`
# supérieur au nombre d'amorces plutôt que de recycler un angle.
_JUDGE_SEEDS = (
    "Angle d'abord l'exactitude du sens (omissions, ajouts, contresens), puis les autres axes.",
    "Angle d'abord la terminologie (respect strict des décisions de la bible), puis les autres axes.",
    "Angle d'abord la fluidité et la lisibilité en langue cible, puis les autres axes.",
    "Angle d'abord le style et le registre (voix, ton, dialogues), puis les autres axes.",
    "Angle d'abord la complétude (segments tronqués, phrases abandonnées), puis les autres axes.",
    "Angle d'abord la cohérence des noms propres et des titres, puis les autres axes.",
    "Angle d'abord la cohérence inter-segments (enchaînements, chronologie), puis les autres axes.",
    "Angle d'abord la ponctuation et la typographie des dialogues, puis les autres axes.",
    "Angle d'abord les marques de politesse et d'adresse, puis les autres axes.",
    "Angle d'abord les nombres, unités et références culturelles, puis les autres axes.",
    "Angle d'abord la structure des phrases (calques syntaxiques de la source), puis les autres axes.",
    "Angle d'abord les résidus de la langue source (mots non traduits, faux amis), puis les autres axes.",
)

#: Plafond de passes = amorces **distinctes** : `judge_window` refuse d'aller
#: au-delà (jamais deux passes jumelles). Source unique des bornes acceptées
#: par `config.Settings` et le registre `SETTING_SCHEMAS` — deux bornes
#: divergentes laisseraient poser une valeur que l'exécution refuserait.
JUDGE_PASSES_MAX = len(_JUDGE_SEEDS)


def load_judge_prompt(prompts_dir: str | Path, version: str) -> str:
    path = Path(prompts_dir) / version / JUDGE_PROMPT_FILE
    return path.read_text(encoding="utf-8")


def _translations_digest(translations: dict[str, str]) -> str:
    payload = json.dumps(sorted(translations.items()), ensure_ascii=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _seeds_digest() -> str:
    """Empreinte de la table d'amorces : toute édition des angles re-juge."""
    payload = json.dumps(_JUDGE_SEEDS, ensure_ascii=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def judge_key(
    context: AssembledContext,
    translations: dict[str, str],
    judge_model: str,
    pass_index: int = 0,
    *,
    passes: int = 1,
) -> str:
    """Clé d'idempotence d'une passe de juge.

    `context_hash` + empreinte de la traduction + spec effectif du juge + index
    de passe (C2.1 : une clé par passe) + nombre total de passes + empreinte des
    amorces. Le spec du juge entre dans la clé : changer de modèle ou de réglage
    de raisonnement re-juge (invariant 6) ; changer `passes` ou les amorces
    aussi, puisque « (passe i/N) » et l'amorce figurent dans le prompt.
    """
    return idempotency_key(
        "judge",
        context.context_hash,
        _translations_digest(translations),
        judge_model,
        str(pass_index),
        str(passes),
        _seeds_digest(),
    )


def build_judge_messages(
    context: AssembledContext,
    translations: dict[str, str],
    judge_prompt: str,
    *,
    pass_index: int = 0,
    passes: int = 1,
    target_language: str = "fr",
) -> list[dict[str, str]]:
    """Messages du juge pour une passe ; la langue de sortie est déclarée (v3).

    Le juge reçoit le **guide de style** : il note l'axe `style` de la grille
    MQM (« registre inadapté, voix incohérente, ton décalé ») et ne peut
    constater un écart de registre que par rapport à un référentiel — sans lui,
    cet axe n'était pas évaluable. Il reçoit aussi le **résumé de l'œuvre**
    (quand la bible en porte un) : sans la diégèse globale, il ne peut noter la
    cohérence d'un segment qu'avec la fenêtre sous les yeux. Série littéraire :
    le **résumé de l'œuvre précédente** lui parvient de même, pour noter la
    cohérence de suite (continuité du lexique et de la diégèse d'un tome à
    l'autre).
    """
    window_block = context.blocks[4]
    entities_block = context.blocks[2]
    style_block = context.style_guide
    head_blocks = [style_block]
    if context.prior_work_summary:
        head_blocks.append(f"== SÉRIE (ŒUVRE PRÉCÉDENTE) ==\n{context.prior_work_summary}")
    if context.work_summary:
        head_blocks.append(f"== RÉSUMÉ DE L'ŒUVRE ==\n{context.work_summary}")
    head_blocks.append(entities_block)
    head_blocks.append(window_block)
    target_name = get_profile(target_language).name
    translations_block = "\n".join(
        f"[{seg_id}] {fr}" for seg_id, fr in translations.items()
    )
    amorce = _JUDGE_SEEDS[pass_index % len(_JUDGE_SEEDS)]
    user = (
        "\n\n".join(head_blocks) + "\n\n"
        f"== TRADUCTION CANDIDATE ==\n{translations_block}\n\n"
        f"{amorce} (passe {pass_index + 1}/{passes})\n\n"
        f"Langue de sortie : {target_name}.\n\n"
        "Évalue la traduction candidate avec la grille MQM et réponds en JSON."
    )
    return [{"role": "system", "content": judge_prompt}, {"role": "user", "content": user}]


def aggregate_judge_results(results: Sequence[JudgeResult]) -> JudgeResult:
    """Agrège N jugements indépendants (C2.1) : majorité des issues, score médian.

    Une issue survit si une **majorité stricte** des passes la signale. La clé de
    vote est `(segment_id, category, severity)` et **chaque passe ne vote
    qu'une fois par clé** : une passe qui émet la même issue en double ne pèse
    pas plus qu'une passe qui la signale une fois. Deux passes qui décrivent le
    même défaut avec des mots différents votent pour la même issue, et la
    description retenue est celle de la première passe signante (déterministe).
    La confiance agrégée est la médiane des confidences ; `notes` conserve les
    notes uniques des passes, dans l'ordre.
    """
    if not results:
        return JudgeResult()
    votes: dict[tuple[str, QaCategory, QaSeverity], int] = {}
    first: dict[tuple[str, QaCategory, QaSeverity], QaIssue] = {}
    order: list[tuple[str, QaCategory, QaSeverity]] = []
    for res in results:
        seen_in_pass: set[tuple[str, QaCategory, QaSeverity]] = set()
        for issue in res.issues:
            key = (issue.segment_id, issue.category, issue.severity)
            if key not in votes:
                votes[key] = 0
                first[key] = issue
                order.append(key)
            if key not in seen_in_pass:
                votes[key] += 1
                seen_in_pass.add(key)
    majority = len(results) / 2
    kept = [first[key] for key in order if votes[key] > majority]
    notes = "; ".join(dict.fromkeys(r.notes for r in results if r.notes))
    return JudgeResult(
        issues=kept,
        confidence=float(statistics.median(r.confidence for r in results)),
        notes=notes or None,
    )


def merge_judge_results(results: Sequence[JudgeResult]) -> JudgeResult:
    """Fusionne les résultats (déjà agrégés) de chaque lot d'une fenêtre lotie.

    Chaque lot a été jugé indépendamment (mêmes amorces, même majorité) et
    agrégé pour lui-même par `aggregate_judge_results` : ici on **concatène**
    les issues survivantes (dédoublonnées par clé de vote — un segment
    n'appartient qu'à un lot, mais on reste prudent) et on recombine la
    confiance (médiane des confiances de lot) et les notes, dans l'ordre des
    lots. Une fenêtre d'un seul lot donne donc un résultat identique à
    l'agrégation historique.
    """
    if not results:
        return JudgeResult()
    seen: set[tuple[str, QaCategory, QaSeverity]] = set()
    issues: list[QaIssue] = []
    for res in results:
        for issue in res.issues:
            key = (issue.segment_id, issue.category, issue.severity)
            if key in seen:
                continue
            seen.add(key)
            issues.append(issue)
    notes = "; ".join(dict.fromkeys(r.notes for r in results if r.notes))
    return JudgeResult(
        issues=issues,
        confidence=float(statistics.median(r.confidence for r in results)),
        notes=notes or None,
    )


#: Garde-fou anti-boucle sur la sortie d'une passe de juge (invariant 5).
#:
#: Une passe qui répète la même issue des dizaines de fois est un artefact de
#: génération, pas un signal de QA : mesuré sur le rôle `judge`, une génération
#: dégénérée émet le même bloc JSON en boucle jusqu'à saturer le contexte du
#: backend. Sans garde-fou, la sortie tronquée est « salvage » par
#: `adapter.extract_json` et le pipeline accepte un **verdict faux** (0 défaut,
#: confiance 1.0) — plus coûteux qu'un plantage, car invisible.
#:
#: La déduplication est sans perte pour l'agrégation : la clé de vote est
#: `(segment_id, category, severity)` et une répétition dans une passe ne compte
#: déjà qu'un vote (`aggregate_judge_results`).
MAX_ISSUES_PER_PASS = 200


def sanitize_judge_result(result: JudgeResult) -> tuple[JudgeResult, int]:
    """Borne la sortie d'une passe de juge (garde-fou anti-boucle).

    Dédoublonne les issues par clé de vote `(segment_id, category, severity)` —
    la première description est conservée, comme le fait l'agrégation — puis
    plafonne le nombre d'issues. Retourne `(résultat borné, issues retirées)` ;
    un nombre retiré > 0 signale une passe dégénérée.
    """
    seen: set[tuple[str, QaCategory, QaSeverity]] = set()
    kept: list[QaIssue] = []
    for issue in result.issues:
        key = (issue.segment_id, issue.category, issue.severity)
        if key in seen:
            continue
        seen.add(key)
        kept.append(issue)
        if len(kept) >= MAX_ISSUES_PER_PASS:
            break
    dropped = len(result.issues) - len(kept)
    if dropped == 0:
        return result, 0
    return result.model_copy(update={"issues": kept}), dropped


@dataclass(frozen=True)
class JudgePass:
    """Provenance d'une passe de juge : spec épinglé, clé, confiance, issues."""

    index: int
    judge_model: str
    idempotency_key: str
    confidence: float
    issue_count: int
    #: Issues retirées par le garde-fou anti-boucle (> 0 = passe dégénérée).
    dropped_issues: int = 0
    #: Index du lot de segments jugé (0 = fenêtre entière, sans lotissement).
    batch_index: int = 0

    def to_dict(self) -> dict[str, object]:
        return asdict(self)


@dataclass(frozen=True)
class JudgeOutcome:
    """Résultat agrégé + provenance des passes (invariant 9)."""

    result: JudgeResult
    passes: list[JudgePass]


#: Taille d'un lot de segments jugé par passe.
#:
#: La sortie du juge croît **linéairement** avec la fenêtre : mesuré sur le
#: chapitre 2 (88 segments), une passe produit jusqu'à **39 000 tokens** de
#: sortie et 645 issues (une description de 9 551 caractères) — 293 s par passe.
#: Le décodeur du backend **ignore** `maxItems` et `maxLength` : la seule borne
#: possible est la taille de la fenêtre. Un lot de 25 segments rend la sortie
#: prévisible (≈ 11 000 tokens) et borne le travail de réparation (les segments
#: signalés, donc re-traduits, sont ceux du lot).
#:
#: Le lotissement ne change pas le verdict : chaque lot est jugé indépendamment
#: (mêmes amorces, même majorité) et les résultats sont concaténés. La clé
#: d'idempotence d'une passe inclut l'empreinte des traductions du lot : un
#: découpage différent ⇒ des clés différentes ⇒ re-jugement (invariant 6).
JUDGE_BATCH_SIZE = 25


def judge_batches(segment_ids: Sequence[str], batch_size: int = JUDGE_BATCH_SIZE) -> list[list[str]]:
    """Découpe les segments d'une fenêtre en lots de `batch_size` (ordre conservé).

    Une fenêtre plus courte qu'un lot donne un seul lot : le comportement est
    identique à celui d'avant le lotissement.
    """
    if batch_size < 1:
        raise ValueError("batch_size doit être >= 1")
    ids = list(segment_ids)
    return [ids[i : i + batch_size] for i in range(0, len(ids), batch_size)] or [[]]


async def judge_window(
    gateway: LlmGateway,
    session: AsyncSession,
    context: AssembledContext,
    translations: dict[str, str],
    *,
    judge_prompt: str,
    prompt_version: str,
    judge_model: str,
    passes: int = JUDGE_PASSES_DEFAULT,
    target_language: str = "fr",
    bible_version: int | None = None,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
    concurrency: int = DEFAULT_PHASE_CONCURRENCY,
    batch_size: int = JUDGE_BATCH_SIZE,
) -> JudgeOutcome:
    """Juge la fenêtre en N passes indépendantes agrégées (C2.1).

    `passes` : défaut `JUDGE_PASSES_DEFAULT` (3), mode renforcé
    `JUDGE_PASSES_REINFORCED` (10) pour les fenêtres à enjeu — voir la sélection
    dans `translation/pipeline.py`. Chaque passe reçoit une amorce distincte :
    `passes` ne peut pas dépasser le nombre d'amorces (`ValueError` explicite,
    jamais deux passes jumelles).

    Les passes sont indépendantes (clé par passe) : elles tournent en
    parallèle, les résultats sont agrégés dans l'ordre des passes (jamais à
    l'arrivée) — votes majoritaires et score médian inchangés.

    La fenêtre est **lotie** (`batch_size` segments par lot) : la sortie du juge
    croît linéairement avec la fenêtre (39 000 tokens mesurés sur 88 segments) et
    le backend n'applique ni `maxItems` ni `maxLength` — la seule borne est la
    taille de la fenêtre. Chaque lot est jugé indépendamment (mêmes amorces,
    même majorité), puis les résultats sont concaténés.
    """
    if passes < 1:
        raise ValueError("passes doit être >= 1")
    if passes > JUDGE_PASSES_MAX:
        raise ValueError(
            f"passes={passes} > {JUDGE_PASSES_MAX} amorces : chaque passe exige un angle distinct"
        )

    async def _one(pass_index: int, batch_index: int, batch: Sequence[str]) -> tuple[JudgeResult, JudgePass]:
        # Contexte et traductions restreints au lot : le juge ne voit que les
        # segments du lot (source + candidat), comme avant pour la fenêtre
        # entière quand elle tient dans un lot.
        batch_context = slice_context(context, batch)
        batch_translations = {sid: translations[sid] for sid in batch if sid in translations}
        key = judge_key(batch_context, batch_translations, judge_model, pass_index, passes=passes)
        async with unit_session(session_factory, session) as s:
            result, _call = await gateway.complete(
                session=s,
                role="judge",
                messages=build_judge_messages(
                    batch_context,
                    batch_translations,
                    judge_prompt,
                    pass_index=pass_index,
                    passes=passes,
                    target_language=target_language,
                ),
                schema=JudgeResult,
                idempotency_key=key,
                prompt_version=prompt_version,
                temperature=0.0,
                bible_version=bible_version,
            )
            # Au fil de l'eau : la passe (et son cache idempotent) survit à un arrêt.
            await s.commit()
        # Garde-fou anti-boucle : une passe dégénérée (même issue répétée) est
        # bornée avant d'entrer dans l'agrégation et la réparation.
        bounded, dropped = sanitize_judge_result(result)
        return bounded, JudgePass(
            index=pass_index,
            judge_model=judge_model,
            idempotency_key=key,
            confidence=bounded.confidence,
            issue_count=len(bounded.issues),
            dropped_issues=dropped,
            batch_index=batch_index,
        )

    batches = judge_batches(context.window.segment_ids, batch_size)
    tasks = [
        (pass_index, batch_index, batch)
        for batch_index, batch in enumerate(batches)
        for pass_index in range(passes)
    ]
    outcomes = await fan_out(
        tasks, lambda task: _one(*task), limit=unit_limit(session_factory, concurrency)
    )
    provenance = [p for _result, p in outcomes]
    # Agrégation **par lot** (C2.1) : la majorité d'une issue se décide sur les
    # P passes du lot qui contient son segment. Aplatir les B×P résultats avant
    # d'agréger gonflerait la majorité à (B×P)/2 et, dès B≥2, aucune issue ne
    # pourrait plus l'atteindre (une issue n'est émise que par les passes de son
    # propre lot) : le juge se tairait sur tous les chapitres > 25 segments et
    # un segment défectueux serait accepté faute d'issue.
    by_batch: dict[int, list[JudgeResult]] = {}
    for result, p in outcomes:
        by_batch.setdefault(p.batch_index, []).append(result)
    aggregated = [aggregate_judge_results(by_batch[i]) for i in range(len(batches))]
    return JudgeOutcome(result=merge_judge_results(aggregated), passes=provenance)
