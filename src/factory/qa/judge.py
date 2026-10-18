"""Juge MQM multi-pass (invariant 5, étage 2) : grille localisée + agrégation.

Le rôle `judge` est d'une famille de modèles différente du traducteur (biais
d'auto-préférence). Il localise les défauts sans traduire ni réécrire.

C2.1 : N passes indépendantes (défaut 3, mode renforcé 10) avec amorces
distinctes (angle d'inspection tournant), agrégées par **majorité des issues**
(clé de vote : `segment_id`, `category`, `severity` — la description retenue est
celle de la première passe qui signale) et **score médian** (confiance).

Idempotent : une clé par passe (`context_hash` + empreinte de la traduction +
modèle juge + index de passe). Modèles épinglés dans la provenance : chaque
passe porte le spec effectif du juge (`JudgePass.judge_model`), persisté avec le
résultat — la dérive de version fournisseur d'un nom de modèle reste traçable
(invariant 9).
"""

from __future__ import annotations

import hashlib
import json
import statistics
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from pathlib import Path

from sqlalchemy.ext.asyncio import AsyncSession

from factory.context.assembler import AssembledContext
from factory.llm.gateway import LlmGateway, idempotency_key
from factory.models.qa import JudgeResult, QaCategory, QaIssue, QaSeverity

JUDGE_PROMPT_FILE = "judge.md"
JUDGE_PASSES_DEFAULT = 3
JUDGE_PASSES_REINFORCED = 10

# Amorces distinctes par passe : angle d'inspection tournant (déterministe).
# L'index de passe entre dans les messages et dans la clé — chaque passe est une
# évaluation indépendante, reproductible, proprement mise en cache.
_JUDGE_SEEDS = (
    "Angle d'abord l'exactitude du sens (omissions, ajouts, contresens), puis les autres axes.",
    "Angle d'abord la terminologie (respect strict des décisions de la bible), puis les autres axes.",
    "Angle d'abord la fluidité et la lisibilité en langue cible, puis les autres axes.",
    "Angle d'abord le style et le registre (voix, ton, dialogues), puis les autres axes.",
)


def load_judge_prompt(prompts_dir: str | Path, version: str) -> str:
    path = Path(prompts_dir) / version / JUDGE_PROMPT_FILE
    return path.read_text(encoding="utf-8")


def _translations_digest(translations: dict[str, str]) -> str:
    payload = json.dumps(sorted(translations.items()), ensure_ascii=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def judge_key(
    context: AssembledContext, translations: dict[str, str], judge_model: str, pass_index: int = 0
) -> str:
    """Clé d'idempotence d'une passe de juge.

    `context_hash` + empreinte de la traduction + spec effectif du juge + index
    de passe (C2.1 : une clé par passe). Le spec du juge entre dans la clé :
    changer de modèle ou de réglage de raisonnement re-juge (invariant 6).
    """
    return idempotency_key(
        "judge",
        context.context_hash,
        _translations_digest(translations),
        judge_model,
        str(pass_index),
    )


def build_judge_messages(
    context: AssembledContext,
    translations: dict[str, str],
    judge_prompt: str,
    *,
    pass_index: int = 0,
    passes: int = 1,
) -> list[dict[str, str]]:
    window_block = context.blocks[4]
    entities_block = context.blocks[2]
    translations_block = "\n".join(
        f"[{seg_id}] {fr}" for seg_id, fr in translations.items()
    )
    amorce = _JUDGE_SEEDS[pass_index % len(_JUDGE_SEEDS)]
    user = (
        f"{entities_block}\n\n{window_block}\n\n"
        f"== TRADUCTION CANDIDATE ==\n{translations_block}\n\n"
        f"{amorce} (passe {pass_index + 1}/{passes})\n\n"
        "Évalue la traduction candidate avec la grille MQM et réponds en JSON."
    )
    return [{"role": "system", "content": judge_prompt}, {"role": "user", "content": user}]


def aggregate_judge_results(results: Sequence[JudgeResult]) -> JudgeResult:
    """Agrège N jugements indépendants (C2.1) : majorité des issues, score médian.

    Une issue survit si une **majorité stricte** des passes la signale. La clé de
    vote est `(segment_id, category, severity)` : deux passes qui décrivent le
    même défaut avec des mots différents votent pour la même issue, et la
    description retenue est celle de la première passe signante (déterministe).
    La confiance agrégée est la médiane des confiances ; `notes` conserve les
    notes uniques des passes, dans l'ordre.
    """
    if not results:
        return JudgeResult()
    votes: dict[tuple[str, QaCategory, QaSeverity], int] = {}
    first: dict[tuple[str, QaCategory, QaSeverity], QaIssue] = {}
    order: list[tuple[str, QaCategory, QaSeverity]] = []
    for res in results:
        for issue in res.issues:
            key = (issue.segment_id, issue.category, issue.severity)
            if key not in votes:
                votes[key] = 0
                first[key] = issue
                order.append(key)
            votes[key] += 1
    majority = len(results) / 2
    kept = [first[key] for key in order if votes[key] > majority]
    notes = "; ".join(dict.fromkeys(r.notes for r in results if r.notes))
    return JudgeResult(
        issues=kept,
        confidence=float(statistics.median(r.confidence for r in results)),
        notes=notes or None,
    )


@dataclass(frozen=True)
class JudgePass:
    """Provenance d'une passe de juge : spec épinglé, clé, confiance, issues."""

    index: int
    judge_model: str
    idempotency_key: str
    confidence: float
    issue_count: int

    def to_dict(self) -> dict[str, object]:
        return asdict(self)


@dataclass(frozen=True)
class JudgeOutcome:
    """Résultat agrégé + provenance des passes (invariant 9)."""

    result: JudgeResult
    passes: list[JudgePass]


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
) -> JudgeOutcome:
    """Juge la fenêtre en N passes indépendantes agrégées (C2.1).

    `passes` : défaut 3 (`JUDGE_PASSES_DEFAULT`), mode renforcé 10
    (`JUDGE_PASSES_REINFORCED`) pour les fenêtres à enjeu — voir la sélection
    dans `translation/pipeline.py`.
    """
    if passes < 1:
        raise ValueError("passes doit être >= 1")
    results: list[JudgeResult] = []
    provenance: list[JudgePass] = []
    for pass_index in range(passes):
        key = judge_key(context, translations, judge_model, pass_index)
        result, _call = await gateway.complete(
            session=session,
            role="judge",
            messages=build_judge_messages(
                context, translations, judge_prompt, pass_index=pass_index, passes=passes
            ),
            schema=JudgeResult,
            idempotency_key=key,
            prompt_version=prompt_version,
            temperature=0.0,
        )
        results.append(result)
        provenance.append(
            JudgePass(
                index=pass_index,
                judge_model=judge_model,
                idempotency_key=key,
                confidence=result.confidence,
                issue_count=len(result.issues),
            )
        )
    return JudgeOutcome(result=aggregate_judge_results(results), passes=provenance)
