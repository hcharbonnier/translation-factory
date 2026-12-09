"""V-16 - proxy filling of the blind sheet (operator delegation of 29/10).

The doctrine wants **human** annotation (AGENTS.md: "blind review, identical
MQM grid for human and machine"; CHECKLIST section 5/10: "human-annotated game
to be assembled by the operator"). By operator decision (29/10), the filling of
the `human` column is delegated to a **proxy model** -
`anthropic/claude-sonnet-5.5`, reasoning `low` - from a **different family** than
the pilot translator (xiaomi), on the same guard principle as the judge
(D-M9: never self-preference on its own outputs).

Methodological gap **assumed and to be recorded**: the `human` columns are then
**machine** labels; the kappa of `calibrate` measures an inter-model agreement,
not a judge/human agreement. A human review of the game remains desirable before
any published result.

Reuse of the judge's MQM grid (`models.qa`, plan section 7 / E.6): same
categories and severities, **mechanical** decision, never left to the model -
`>= 1 critical/major defect -> repair`, otherwise `>= 1 minor -> flagged`,
otherwise `accepted`. The sheet stays blind: the model sees only source and
translation, no machine signal (issues, confidence, checks).
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import replace
from typing import Literal

from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from factory.db import persist
from factory.db.orm import Translation
from factory.evaluation.annotation import SheetRow
from factory.languages import get_profile
from factory.llm.client import LlmGateway, idempotency_key, prompt_fingerprint
from factory.llm.parallel import optional_semaphore
from factory.models.qa import QaCategory, QaSeverity

#: Version label of the annotation prompt (`llm_calls` log, invariant 9).
PROXY_ANNOTATION_VERSION = "annotate-proxy-v1"

#: Default proxy model (operator delegation of 29/10) - different family than
#: the pilot translator (xiaomi): the D-M9 guard applies to the annotator.
DEFAULT_PROXY_MODEL = "anthropic/claude-sonnet-5.5"

#: Reasoning effort requested from the proxy ("thinking low") - on OpenRouter
#: only `reasoning_effort` acts (the `thinking` field is ignored, handover).
DEFAULT_PROXY_EFFORT = "low"

SYSTEM_PROMPT = """Tu es annotateur pour un pipeline de traduction, en relecture \
AVEUGLE (grille MQM). On te donne un segment SOURCE et sa TRADUCTION publiée, \
pour la paire de langues indiquée. Aucun verdict automatique ne t'est fourni et \
tu ne dois en présumer aucun : juge uniquement ce que tu lis.

Signale les défauts de traduction sur la grille MQM :
- `accuracy` : sens altéré, omission, ajout, inversion de contenu ;
- `terminology` : terme clé incohérent ou impropre ;
- `fluency` : maladresse, syntaxe, répétition, faute de langue ;
- `style` : registre, ton, voix, ponctuation des dialogues ;
- `locale_convention` : conventions typographiques ou culturelles de la langue \
cible ;
- `audience` : inadéquation au public visé.

Pour chaque défaut : `category`, `severity` (`critical` = sens détruit ;
`major` = le sens ou la lisibilité en patit ; `minor` = défaut réel mais local ;
`cosmetic` = polish seul), `quote` (extrait fautif de la TRADUCTION, court),
`description` (français, précis). Aucun défaut → liste vide (ne force pas de
défaut). `notes` : remarque globale en français, ou null.

Réponds UNIQUEMENT avec le JSON du schéma demandé, sans commentaire.
"""


class ProxyAnnotationError(RuntimeError):
    """Partial filling failure: `partial` holds the already annotated rows."""

    def __init__(self, message: str, *, partial: list[SheetRow]) -> None:
        super().__init__(message)
        self.partial = partial


class ProxyIssue(BaseModel):
    """MQM defect seen by the proxy (judge grid, `models.qa`)."""

    category: QaCategory
    severity: QaSeverity
    description: str
    quote: str | None = None


class ProxyAnnotation(BaseModel):
    """Structured output of the proxy annotation per segment."""

    issues: list[ProxyIssue] = Field(default_factory=list)
    notes: str | None = None


def human_decision(
    issues: list[ProxyIssue],
) -> Literal["accepted", "flagged", "repair"]:
    """Mechanical decision of the E.6 grid - never left to the model."""
    severities = {issue.severity for issue in issues}
    if severities & {QaSeverity.CRITICAL, QaSeverity.MAJOR}:
        return "repair"
    if QaSeverity.MINOR in severities:
        return "flagged"
    return "accepted"


def human_decision_major(
    issues: list[ProxyIssue],
) -> Literal["accepted", "repair"]:
    """Mechanical decision of the **major bar** (D-J8, 30/10).

    >= 1 `critical`/`major` defect -> `repair`; otherwise `accepted` - minors
    stay **informative** (notes), never decisive. Motivated by the A/B bench
    (30/10): the E.6 rule ("any minor -> flagged") saturates at 90%+ rejection
    whatever the translator - it measures the density of remarks, not quality.
    The major bar is the one that makes kappa measurable and the capacity guard
    reachable.
    """
    severities = {issue.severity for issue in issues}
    if severities & {QaSeverity.CRITICAL, QaSeverity.MAJOR}:
        return "repair"
    return "accepted"


#: Mechanical decision rules of the proxy, by name (D-J8: the bar is a choice,
#: never a hidden behavior).
DECISION_RULES: dict[str, Callable[[list[ProxyIssue]], str]] = {
    "e6": human_decision,
    "major": human_decision_major,
}


def build_annotation_messages(
    source: str,
    target: str,
    source_language: str,
    target_language: str,
) -> list[dict[str, str]]:
    """Proxy messages: the language pair, source and translation - nothing else.

    No machine signal (judge issues, confidence, checks, status): the sheet
    stays blind, and so does the proxy.
    """
    src = get_profile(source_language).name
    tgt = get_profile(target_language).name
    system = f"Langue source : {src}. Langue cible : {tgt}.\n\n{SYSTEM_PROMPT}"
    user = f"== SOURCE ==\n{source}\n\n== TRANSLATION ==\n{target}"
    return [{"role": "system", "content": system}, {"role": "user", "content": user}]


def _render_notes(result: ProxyAnnotation) -> str | None:
    """Working aid in the sheet: compact defects + proxy remark."""
    parts = [
        f"{issue.category.value}:{issue.severity.value} — {issue.description}"
        for issue in result.issues
    ]
    if result.notes:
        parts.append(result.notes)
    return " | ".join(parts) if parts else None


async def fill_sheet_proxy(
    gateway: LlmGateway,
    session_factory: async_sessionmaker[AsyncSession],
    rows: list[SheetRow],
    *,
    source_language: str,
    target_language: str,
    model: str = DEFAULT_PROXY_MODEL,
    concurrency: int = 4,
    rule: str = "e6",
) -> list[SheetRow]:
    """Fill `human` (and `notes`) of the unannotated rows - idempotent.

    An already annotated row is kept as is. The idempotency keys carry the
    segment ID, the **published** translation row ID, the model and the prompt
    fingerprint (IDs and versions, never raw text): a republication between two
    passes never repaints the old decision. Each call has its own session and is
    committed as it goes (like the contamination probes): attempts survive a
    mid-way failure and the idempotency cache resumes the already annotated rows.

    `rule` (D-J8): the **mechanical decision** rule applied to the issues
    (`e6` = full grid, `major` = major bar) - it does not enter the key: the
    same issue analysis serves both bars, with no new call.
    """
    decision = DECISION_RULES[rule]
    todo = [row for row in rows if not row.human]
    filled: dict[str, SheetRow] = {}
    if todo:
        async with session_factory() as lookup:
            translations: dict[str, tuple[int, str]] = {}
            for tr in (
                (
                    await lookup.execute(
                        select(Translation)
                        .where(Translation.segment_id.in_([r.segment_id for r in todo]))
                        .where(Translation.status.in_(persist.FINAL_STATUSES))
                        .order_by(Translation.segment_id, Translation.id)
                    )
                )
                .scalars()
                .all()
            ):
                translations[tr.segment_id] = (tr.id, tr.texte)
        fingerprint = prompt_fingerprint(SYSTEM_PROMPT)
        sem = optional_semaphore(concurrency)

        async def _one(row: SheetRow) -> tuple[str, SheetRow]:
            found = translations.get(row.segment_id)
            if found is None:
                raise ValueError(
                    f"{row.segment_id} : aucune ligne publiée (accepted/flagged) — non annotable"
                )
            translation_id, published_text = found
            if published_text != row.target:
                raise ValueError(
                    f"{row.segment_id} : republié depuis l'export (texte différent de la "
                    "feuille) — ré-exporter la feuille"
                )
            async with sem, session_factory() as call_session:
                result, _call = await gateway.complete(
                    session=call_session,
                    role="annotator",
                    messages=build_annotation_messages(
                        row.source, row.target, source_language, target_language
                    ),
                    schema=ProxyAnnotation,
                    idempotency_key=idempotency_key(
                        "annotate-fill",
                        row.segment_id,
                        str(translation_id),
                        model,
                        source_language,
                        target_language,
                        fingerprint,
                    ),
                    prompt_version=PROXY_ANNOTATION_VERSION,
                    temperature=0.0,
                )
                await call_session.commit()
            return row.segment_id, replace(
                row,
                human=decision(result.issues),
                notes=_render_notes(result),
            )

        outcomes = await asyncio.gather(*(_one(r) for r in todo), return_exceptions=True)
        errors: list[str] = []
        for outcome in outcomes:
            if isinstance(outcome, BaseException):
                if not isinstance(outcome, Exception):
                    raise outcome
                errors.append(str(outcome))
            else:
                filled[outcome[0]] = outcome[1]
        if errors:
            raise ProxyAnnotationError(
                f"{len(errors)} segment(s) non annotés sur {len(todo)} "
                f"({len(filled)} annotés ; les appels réussis sont repris par le cache "
                "d'idempotence au prochain passage) : " + " ; ".join(errors[:5]),
                partial=[filled.get(row.segment_id, row) for row in rows],
            )
    return [filled.get(row.segment_id, row) for row in rows]


async def fill_candidates_proxy(
    gateway: LlmGateway,
    session_factory: async_sessionmaker[AsyncSession],
    rows: list[SheetRow],
    *,
    source_language: str,
    target_language: str,
    model: str = DEFAULT_PROXY_MODEL,
    concurrency: int = 4,
    rule: str = "e6",
) -> list[SheetRow]:
    """Label the **candidates** (A/B bench) - same grid as `fill_sheet_proxy`.

    Assumed differences: no published-text requirement (the candidate is not in
    the database) and the idempotency key carries the **candidate text
    fingerprint** (digest, never raw text) instead of the published row ID - a
    candidate labelled twice keeps its label, two different candidates never
    share it. Same model, same prompt, same mechanical E.6 decision: the
    comparison with the game stays paired and honest.
    `rule` (D-J8): mechanical decision rule (`e6`/`major`), outside the key.
    """
    decision = DECISION_RULES[rule]
    todo = [row for row in rows if not row.human]
    filled: dict[str, SheetRow] = {}
    if todo:
        fingerprint = prompt_fingerprint(SYSTEM_PROMPT)
        sem = optional_semaphore(concurrency)

        async def _one(row: SheetRow) -> tuple[str, SheetRow]:
            async with sem, session_factory() as call_session:
                result, _call = await gateway.complete(
                    session=call_session,
                    role="annotator",
                    messages=build_annotation_messages(
                        row.source, row.target, source_language, target_language
                    ),
                    schema=ProxyAnnotation,
                    idempotency_key=idempotency_key(
                        "annotate-candidate",
                        row.segment_id,
                        prompt_fingerprint(row.target),
                        model,
                        source_language,
                        target_language,
                        fingerprint,
                    ),
                    prompt_version=PROXY_ANNOTATION_VERSION,
                    temperature=0.0,
                )
                await call_session.commit()
            return row.segment_id, replace(
                row,
                human=decision(result.issues),
                notes=_render_notes(result),
            )

        outcomes = await asyncio.gather(*(_one(r) for r in todo), return_exceptions=True)
        errors: list[str] = []
        for outcome in outcomes:
            if isinstance(outcome, BaseException):
                if not isinstance(outcome, Exception):
                    raise outcome
                errors.append(str(outcome))
            else:
                filled[outcome[0]] = outcome[1]
        if errors:
            raise ProxyAnnotationError(
                f"{len(errors)} candidat(s) non annotés sur {len(todo)} "
                f"({len(filled)} annotés ; les appels réussis sont repris par le cache "
                "d'idempotence au prochain passage) : " + " ; ".join(errors[:5]),
                partial=[filled.get(row.segment_id, row) for row in rows],
            )
    return [filled.get(row.segment_id, row) for row in rows]


__all__ = [
    "DEFAULT_PROXY_EFFORT",
    "DEFAULT_PROXY_MODEL",
    "PROXY_ANNOTATION_VERSION",
    "ProxyAnnotation",
    "ProxyAnnotationError",
    "ProxyIssue",
    "SYSTEM_PROMPT",
    "build_annotation_messages",
    "fill_candidates_proxy",
    "fill_sheet_proxy",
    "human_decision",
]
