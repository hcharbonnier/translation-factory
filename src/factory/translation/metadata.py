"""Metadata step (E-4): title and author of the work in the target language.

The chapter title is a `title` segment translated by the normal pipeline;
the **work** title and the author line go through this dedicated step
(a structured LLM call, `translator` role) whose output feeds the
DC metadata of the export. Prompt in code, versioned (`METADATA_PROMPT_VERSION`);
the idempotency key includes the hash of the sources and the fingerprint of the prompt
(invariant 6) - an edit of the prompt replays exactly the step, a re-run
without change does not call the model again.

The export is **outside the LLM** (invariant 7): it prefers the bible decision of the
work title when it exists, then reads the persisted target form
(`db.persist.latest_work_metadata`), with fallback on the source.
"""

from __future__ import annotations

import logging

from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from factory.db import persist
from factory.llm.client import CallPlan, LlmGateway, idempotency_key, prompt_fingerprint
from factory.llm.roles import ModelsConfig
from factory.models.bible import TermDecision
from factory.models.ir import source_hash
from factory.qa.metadata_checks import (
    check_metadata_numbers,
    repair_metadata_numbers,
    title_decision,
)

logger = logging.getLogger(__name__)

#: Prompt version in code - any edit of the text below changes it.
METADATA_PROMPT_VERSION = "e4-2"

METADATA_PROMPT = """\
You are a translator of editorial metadata for a web novel.

You are given the work title and the author line in the source language.
Produce:
- `title`: the work title in {target_language}, editorially adapted
  (not a mechanical transliteration if an established form exists);
- `author`: the author line in {target_language} (usual transliteration
  of the name, without adding any honorific title).

Binding rules on numbers and quantities:
- preserve numbers and quantities exactly: no rounding, no
  unit conversion, no rescaling;
- an ideographic numeral is rendered with its exact value: 万 = 10,000 and
  亿 = 100,000,000. "四万" is 40,000, never 4,000; "十万" is 100,000;
- if the source title carries a quantity, the target form must carry the same
  quantity (in digits or in equivalent words);
- if a bible decision is provided for the work title, reuse it
  exactly, without reformulating or correcting it.

Respond only with the requested JSON object. Do not comment.
"""


class WorkMetadataResult(BaseModel):
    """Structured output of the metadata step."""

    title: str = Field(min_length=1, max_length=512)
    author: str = Field(default="", max_length=512)


def metadata_key(
    work_id: str,
    title: str,
    author: str,
    model: str,
    prompt: str,
    *,
    bible_title: str = "",
) -> str:
    """Idempotency key: hash of the sources (never the raw text), model, prompt.

    The target form decided by the bible enters the fingerprint: a title
    decision that appears or changes replays the step (invariant 6).
    """
    return idempotency_key(
        "metadata",
        work_id,
        source_hash(f"{title}\u0000{author}\u0000{bible_title}"),
        model,
        prompt_fingerprint(prompt),
    )


def _bible_title_block(decision: TermDecision | None) -> str:
    """Prompt block carrying the bible decision of the title, if there is one."""
    if decision is None:
        return ""
    return (
        "\nBible decision for the work title (form to reuse "
        f"exactly): {decision.target_form}\n"
    )


async def translate_work_metadata(
    session: AsyncSession,
    gateway: LlmGateway,
    models: ModelsConfig,
    *,
    work_id: str,
    title: str,
    author: str,
    source_language: str,
    target_language: str,
) -> WorkMetadataResult:
    """Translate the title and author of the work into the target language (`translator` role).

    Idempotent: the key depends on the hash of the sources, the bible decision of the
    title (if it exists), the model and the prompt fingerprint - replaying without
    change produces no new call. Persists two
    `work_metadata` rows (append-only, last row per field governs).

    The title follows the bible when it decides the work title (invariant 2):
    the decision is announced to the model and carried as-is in the output.
    Without a decision, the model translates, then the deterministic number
    check (`qa.metadata_checks`) verifies the conservation of quantities. A wrong
    but localizable quantity is **repaired** by deterministic substitution of the
    faulty expression (万 = 10,000: "four thousand" -> "40,000"), the rest
    of the title being kept; if no expression is localizable, the source title
    is kept rather than persisting an erroneous conversion.
    """
    translator_model = models.get("translator").spec
    bible = await persist.load_bible_terms(session, work_id)
    decision = title_decision(bible, title)
    prompt = METADATA_PROMPT.format(target_language=target_language)
    messages = [
        {"role": "system", "content": prompt},
        {
            "role": "user",
            "content": (
                f"Source language: {source_language}\n"
                f"Target language: {target_language}\n"
                f"{_bible_title_block(decision)}\n"
                f"Source title: {title}\n"
                f"Source author: {author or '(unknown)'}\n"
            ),
        },
    ]
    result, _call = await gateway.complete_resilient(
        session=session,
        plan=CallPlan(
            role="translator",
            messages=messages,
            key=metadata_key(
                work_id,
                title,
                author or "",
                translator_model,
                prompt,
                bible_title=decision.target_form if decision is not None else "",
            ),
        ),
        schema=WorkMetadataResult,
        prompt_version=METADATA_PROMPT_VERSION,
    )
    if decision is not None:
        result.title = decision.target_form
        check = check_metadata_numbers(
            title, result.title, source_language, target_language
        )
        if not check.passed:
            logger.warning(
                "métadonnées : la décision de bible du titre ne conserve pas les "
                "quantités source (%s) ; la bible fait foi",
                check.details,
            )
    else:
        check = check_metadata_numbers(
            title, result.title, source_language, target_language
        )
        if not check.passed:
            repair = repair_metadata_numbers(
                title, result.title, source_language, target_language
            )
            if repair.repaired:
                logger.warning(
                    "métadonnées : titre cible réparé (%s) ; le reste de la "
                    "traduction est conservé",
                    repair.details,
                )
                result.title = repair.text
            else:
                logger.warning(
                    "métadonnées : titre cible rejeté par le contrôle des nombres "
                    "(%s) et non réparable ; repli sur le titre source",
                    check.details,
                )
                result.title = title
    await persist.save_work_metadata(
        session,
        work_id,
        title=(title, result.title),
        author=(author or "", result.author),
        model=translator_model,
        prompt_version=METADATA_PROMPT_VERSION,
    )
    await session.commit()
    return result
