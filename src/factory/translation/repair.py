"""Réparation ciblée (rôle `translator`) : segments fautifs uniquement, max 2 tentatives.

Ne modifie que les segments signalés (invariant 5 : réparation ciblée, pas de
réécriture systématique). Les termes de la bible restent obligatoires. Idempotent :
clé sur le `context_hash` + segments fautifs + défauts + tentative + modèle.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from sqlalchemy.ext.asyncio import AsyncSession

from factory.context.assembler import AssembledContext, Window
from factory.llm.gateway import LlmGateway, idempotency_key
from factory.models.qa import DeterministicCheck, QaIssue
from factory.models.translation import TranslationOutput

REPAIR_PROMPT_FILE = "repair.md"

MAX_REPAIR_ATTEMPTS = 2


def load_repair_prompt(prompts_dir: str | Path, version: str) -> str:
    path = Path(prompts_dir) / version / REPAIR_PROMPT_FILE
    return path.read_text(encoding="utf-8")


def _issues_digest(failed_ids: list[str], issues: list[QaIssue], failures: list[DeterministicCheck]) -> str:
    payload = json.dumps(
        {
            "segments": sorted(failed_ids),
            "issues": [
                {"id": i.segment_id, "c": i.category.value, "s": i.severity.value, "d": i.description}
                for i in issues
            ],
            "failures": [c.name for c in failures if not c.passed],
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
    """Clé d'idempotence d'une ligne de réparation (par segment, UNIQUE en base)."""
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
) -> list[dict[str, str]]:
    segment_by_id = {s.id: s for s in window.segments}
    failed_set = set(failed_ids)
    issue_by_segment: dict[str, list[str]] = {}
    for issue in issues:
        if issue.segment_id in failed_set:
            issue_by_segment.setdefault(issue.segment_id, []).append(
                f"{issue.category.value}/{issue.severity.value} : {issue.description}"
            )
    failure_names = [c.name for c in failures if not c.passed]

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
    if failure_names:
        parts.append(f"Contrôles déterministes en échec : {', '.join(failure_names)}")
    parts.append("")
    parts.append(
        "Corrige UNIQUEMENT les segments listés. Réponds UNIQUEMENT en JSON de la forme :\n"
        '{ "translations": [ { "id": "<segment_id>", "target": "<traduction corrigée>" } ] }'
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
) -> dict[str, str]:
    """Répare les segments fautifs ; retourne {segment_id: texte corrigé}.

    `reasoning_effort` porte l'escalade d'effort (C2.2) : fenêtre difficile
    et/ou `scene.risk_segments` — déjà reflétée par `translator_model` (spec
    effectif) dans `repair_key`.
    """
    output, _call = await gateway.complete(
        session=session,
        role="translator",
        messages=build_repair_messages(
            context, window, failed_ids, translations, issues, failures, repair_prompt
        ),
        schema=TranslationOutput,
        idempotency_key=repair_key(context, failed_ids, issues, failures, attempt, translator_model),
        prompt_version=prompt_version,
        temperature=0.2,
        reasoning_effort=reasoning_effort,
    )
    return {item.id: item.target for item in output.translations}
