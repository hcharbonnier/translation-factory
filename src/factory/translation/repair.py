"""Réparation ciblée (rôle `translator`) : segments fautifs uniquement.

Ne modifie que les segments signalés (invariant 5 : réparation ciblée, pas de
réécriture systématique). Les termes de la bible restent obligatoires. Jusqu'à
`MAX_REPAIR_ATTEMPTS` **rondes de réparation** (tentatives numérotées
1..`MAX_REPAIR_ATTEMPTS`) : si la première ne corrige pas le défaut, une
seconde ronde relance, jamais une troisième.

Idempotent : clé sur le `context_hash` + segments fautifs + défauts + tentative
+ modèle. Le digest des défauts ne porte que des **IDs et catégories**
(segment, catégorie, gravité, noms des contrôles en échec) — jamais la
description libre du juge (texte LLM, non déterministe d'une passe à l'autre) ;
la clé de ligne de persistance dérive du **même matériel pré-réparation** que la
clé d'appel, plus l'ID du segment (invariant 1 et invariant 6).
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from sqlalchemy.ext.asyncio import AsyncSession

from factory.context.assembler import AssembledContext, Window
from factory.languages import get_profile
from factory.llm.gateway import LlmGateway, idempotency_key
from factory.models.qa import DeterministicCheck, QaIssue
from factory.models.translation import TranslationOutput
from factory.translation.translator import expand_constraints

REPAIR_PROMPT_FILE = "repair.md"

# Nombre maximal de rondes de réparation (tentatives numérotées 1..N).
MAX_REPAIR_ATTEMPTS = 2


def load_repair_prompt(prompts_dir: str | Path, version: str) -> str:
    """Prompt de réparation, fragment de contraintes inclus (F2, R7).

    Le fragment `__TRANSLATE_CONSTRAINTS__` est partagé avec `translate.md` : la
    réparation porte les **mêmes** contraintes (balisage inline, guillemets
    droits, rythme) que la passe de traduction — sans elles, elle réintroduisait
    des défauts qu'une seconde ronde devait ensuite corriger.
    """
    path = Path(prompts_dir) / version / REPAIR_PROMPT_FILE
    return expand_constraints(path.read_text(encoding="utf-8"), prompts_dir, version)


def _issues_digest(failed_ids: list[str], issues: list[QaIssue], failures: list[DeterministicCheck]) -> str:
    """Digest déterministe des défauts : IDs stables + catégories, jamais de texte libre.

    `QaIssue.description` est exclue (invariant 1) : c'est la formulation de la
    première passe signante, fonction de la rotation des amorces — deux séries de
    défauts identiques (mêmes segments, catégories, gravités, contrôles) doivent
    partager la même clé.
    """
    payload = json.dumps(
        {
            "segments": sorted(failed_ids),
            "issues": [
                {"id": seg_id, "c": category, "s": severity}
                for seg_id, category, severity in sorted(
                    {(i.segment_id, i.category.value, i.severity.value) for i in issues}
                )
            ],
            "failures": sorted(c.name for c in failures if not c.passed),
        },
        ensure_ascii=False,
        sort_keys=True,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def repair_key(
    context: AssembledContext,
    failed_ids: list[str],
    issues: list[QaIssue],
    failures: list[DeterministicCheck],
    attempt: int,
    translator_model: str,
) -> str:
    """Clé d'idempotence d'une ronde de réparation (appel LLM, par fenêtre).

    `failed_ids`, `issues` et `failures` sont le matériel **pré-réparation** de
    la ronde : la clé de ligne (`repair_row_key`) en dérive, plus l'ID du
    segment — jamais le QA post-réparation.
    """
    return idempotency_key(
        "repair",
        context.context_hash,
        _issues_digest(failed_ids, issues, failures),
        str(attempt),
        translator_model,
    )


def repair_row_key(
    context: AssembledContext,
    failed_ids: list[str],
    issues: list[QaIssue],
    failures: list[DeterministicCheck],
    attempt: int,
    translator_model: str,
    segment_id: str,
) -> str:
    """Clé d'idempotence d'une ligne de réparation (par segment, UNIQUE en base).

    Matériel de la clé d'appel (`repair_key`) + `segment_id` : la ligne et
    l'appel partagent les mêmes entrées pré-réparation, un rejeu divergent
    persiste donc le texte issu de l'appel mis en cache.
    """
    return idempotency_key(
        "repair",
        context.context_hash,
        _issues_digest(failed_ids, issues, failures),
        str(attempt),
        translator_model,
        segment_id,
    )


def build_repair_messages(
    context: AssembledContext,
    window: Window,
    failed_ids: list[str],
    translations: dict[str, str],
    issues: list[QaIssue],
    failures: list[DeterministicCheck],
    repair_prompt: str,
    *,
    target_language: str = "fr",
) -> list[dict[str, str]]:
    """Messages de réparation ; la langue de sortie est déclarée (v3) et les
    segments suspects des contrôles déterministes sont nommés."""
    segment_by_id = {s.id: s for s in window.segments}
    failed_set = set(failed_ids)
    issue_by_segment: dict[str, list[str]] = {}
    for issue in issues:
        if issue.segment_id in failed_set:
            issue_by_segment.setdefault(issue.segment_id, []).append(
                f"{issue.category.value}/{issue.severity.value} : {issue.description}"
            )
    failure_labels = [
        f"{c.name} (segments suspects : {', '.join(c.segment_ids)})" if c.segment_ids else c.name
        for c in failures
        if not c.passed
    ]
    target_name = get_profile(target_language).name

    parts = [context.blocks[2], ""]  # bloc entités (décisions + matrice d'appel)
    parts.append("== SEGMENTS À CORRIGER ==")
    for seg_id in failed_ids:
        seg = segment_by_id.get(seg_id)
        if seg is None:
            continue
        parts.append(f"[{seg_id}] source : {seg.source_text}")
        parts.append(f"[{seg_id}] traduction actuelle : {translations.get(seg_id, '')}")
        for desc in issue_by_segment.get(seg_id, []):
            parts.append(f"[{seg_id}] défaut : {desc}")
    if failure_labels:
        parts.append(f"Contrôles déterministes en échec : {', '.join(failure_labels)}")
    parts.append("")
    parts.append(
        f"Langue de sortie : {target_name}.\n"
        "Corrige UNIQUEMENT les segments listés. Réponds UNIQUEMENT avec le JSON."
    )
    return [{"role": "system", "content": repair_prompt}, {"role": "user", "content": "\n".join(parts)}]


async def repair_window(
    gateway: LlmGateway,
    session: AsyncSession,
    context: AssembledContext,
    window: Window,
    failed_ids: list[str],
    translations: dict[str, str],
    issues: list[QaIssue],
    failures: list[DeterministicCheck],
    *,
    repair_prompt: str,
    prompt_version: str,
    translator_model: str,
    attempt: int,
    reasoning_effort: str | None = None,
    target_language: str = "fr",
    bible_version: int | None = None,
) -> dict[str, str]:
    """Répare les segments fautifs ; retourne {segment_id: texte corrigé}.

    `attempt` : numéro de la ronde de réparation (1..`MAX_REPAIR_ATTEMPTS`).
    `reasoning_effort` porte l'escalade d'effort (C2.2) : fenêtre difficile
    et/ou `scene.risk_segments` — déjà reflétée par `translator_model` (spec
    effectif) dans `repair_key`.
    """
    output, _call = await gateway.complete(
        session=session,
        role="translator",
        messages=build_repair_messages(
            context,
            window,
            failed_ids,
            translations,
            issues,
            failures,
            repair_prompt,
            target_language=target_language,
        ),
        schema=TranslationOutput,
        idempotency_key=repair_key(context, failed_ids, issues, failures, attempt, translator_model),
        prompt_version=prompt_version,
        temperature=0.2,
        reasoning_effort=reasoning_effort,
        bible_version=bible_version,
    )
    return {item.id: item.target for item in output.translations}
