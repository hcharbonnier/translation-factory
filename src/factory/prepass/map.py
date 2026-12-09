"""Pre-pass, map phase: structured extraction per chapter (role `extractor`).

Independent per chapter -> parallelized (bounded concurrency, one session per
chapter). Batch mode is removed (appendix 1e): native SDK batch where the
provider supports it, otherwise unit calls.
Idempotent: idempotency key per (work, chapter, chapter hash, prompt version,
model) -- never raw text (invariant 1).
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from factory.db.orm import Summary
from factory.languages import get_profile, truncate_head
from factory.llm.client import CallPlan, LlmError, LlmGateway, idempotency_key, prompt_fingerprint
from factory.llm.parallel import optional_semaphore
from factory.models.ir import Chapter, Work, chapter_hash
from factory.models.prepass import ChapterExtraction
from factory.models.relations import RelationKind
from factory.orchestration.errors import JobCanceled

Checkpoint = Callable[[], Awaitable[None]]
# Standard progress (W6): `{phase, current, total, message}`.
ProgressFn = Callable[[dict[str, Any]], Awaitable[None]]

EXTRACT_PROMPT_FILE = "extract.md"

#: Version of the map input format.
#:
#: `2` = each segment is prefixed by its identifier (`[segment_id] text`).
#: The version enters the idempotency key: changing the **form** of the input
#: replays the extraction (invariant 1 -- keys carry IDs and versions, never
#: raw text; here, the format version).
MAP_INPUT_VERSION = 2

#: Version of the extraction prompt **with series context** (read-only).
#:
#: Version dedicated to extraction: `prompts/v6/extract.md`. It is only used
#: when a work declares a series relation whose work summary is available
#: (read-through, never copied). Works outside a series keep the global version
#: (`settings.prompts_version`, v5): their prompt and their idempotency key
#: remain identical, no free re-extraction (invariant 6).
#: The **translation** prompt is not affected: `settings.prompts_version`
#: remains the version of the other roles.
EXTRACT_PROMPT_VERSION = "v6"

#: Budget of the series summary injected into the extraction prompt (characters).
#: Parity with `context.assembler.PRIOR_SUMMARY_CHARS`: same truncation from the
#: head (D-7), the end of the summary (entry point of the volume) is kept.
PRIOR_SUMMARY_CHARS = 2000


@dataclass(frozen=True)
class SeriesContext:
    """Summary of the reference work, read through (never copied)."""

    ref_id: str
    version: int
    kind: RelationKind
    text: str


@dataclass(frozen=True)
class SeriesContextState:
    """State of a work's series context at map time.

    `context` is set when a `sequel`/`same_universe` relation carries a
    **non-empty** work summary. `missing_related_work_id` and `degradation`
    signal a series relation without usable context: `absent` (no work summary)
    or `empty` (summary present but empty/blank). Extraction continues without
    context (degradation **visible**, never a run failure).
    """

    context: SeriesContext | None = None
    missing_related_work_id: str | None = None
    degradation: Literal["absent", "empty"] | None = None


def load_extract_prompt(prompts_dir: str | Path, version: str) -> str | None:
    """System extraction prompt from `prompts/{version}/extract.md` (None if absent).

    The prompt is **versioned** with the schema: a text change carries a new
    prompt version (idempotency keys carry the version label, which must denote
    frozen content -- same convention as for v2).
    """
    path = Path(prompts_dir) / version / EXTRACT_PROMPT_FILE
    return path.read_text(encoding="utf-8") if path.is_file() else None


def _series_context_block(series: SeriesContext | None) -> str:
    """Series context block of the extraction prompt (read-only).

    The summary is **read through** from the reference work, never copied; it is
    truncated from the head (D-7) and always presented as an aid to entity
    recognition, never as an extraction source: no fact not revealed in the
    chapter must leak (invariant 3).
    """
    if series is None or not series.text.strip():
        return ""
    text = truncate_head(series.text.strip(), PRIOR_SUMMARY_CHARS)[0]
    if series.kind is RelationKind.SEQUEL:
        title = "PREVIOUS WORK SUMMARY"
        nature = "l'oeuvre precedente de la serie (suite directe)"
    else:
        title = "SAME-UNIVERSE CONTEXT"
        nature = "une autre oeuvre du meme univers (pas une suite)"
    return "\n".join(
        [
            f"## Series context - {title}",
            "",
            f"Le resume ci-dessous decrit {nature}. Il est fourni en lecture seule "
            "pour reconnaitre les entites, les formes de noms et les relations deja "
            "etablies. N'extrais que ce que CE chapitre revele, a sa date : ne "
            "recopie aucun fait, aucune relation ni aucun resume de ce bloc dans "
            "la sortie, et n'invente rien a partir de lui.",
            "",
            text,
            "",
        ]
    )


async def load_series_context(session: AsyncSession, work_id: str) -> SeriesContextState:
    """Read through the reference work's summary (never copied).

    The selection is that of `db.persist.load_bible`: latest summary version
    (`version.desc()`), `sequel` first, then `same_universe`; a prequel serves no
    summary (anachronistic, D3 profile). A series relation without a work
    summary, or with an empty/blank summary, is not an error: it is signaled
    (`missing_related_work_id` + `degradation`) and extraction continues without
    context (visible degradation, invariant 9).
    """
    from factory.db import persist

    bible = await persist.load_bible(session, work_id)
    if bible is not None and bible.prior_summary is not None and bible.prior_kind is not None:
        text = bible.prior_summary.text.strip()
        if text:
            return SeriesContextState(
                context=SeriesContext(
                    ref_id=bible.prior_summary.ref_id,
                    version=bible.prior_summary.version,
                    kind=bible.prior_kind,
                    text=text,
                )
            )
        return SeriesContextState(
            missing_related_work_id=bible.prior_summary.ref_id,
            degradation="empty",
        )
    relations = await persist.list_work_relations(session, work_id)
    missing = next(
        (rel.related_work_id for rel in relations if rel.kind is not RelationKind.PREQUEL),
        None,
    )
    return SeriesContextState(
        missing_related_work_id=missing,
        degradation="absent" if missing is not None else None,
    )


def format_extract_prompt(
    prompt_text: str,
    source_language: str = "zh-s",
    target_language: str = "fr",
    *,
    series_context: SeriesContext | None = None,
) -> str:
    """Format the extraction prompt: languages, T-V labels and gender flags.

    `__T_V_LABELS__` receives the canonical labels of the profile (`tu`/`vous`
    for French); without a T-V distinction on the target side, the prompt asks
    to extract `address_forms` only if the **source** carries one (canonical
    schema). C-1 (D-Q1): `__GENDERED_SOURCE__` and `__HAS_GRAMMATICAL_GENDER__`
    are driven by the profile flags -- never by the language pair.
    `__PRIOR_SERIES_CONTEXT__` receives the read-through block of the reference
    work's summary (empty without a series); it is never copied.
    """
    src_profile = get_profile(source_language)
    tgt_profile = get_profile(target_language)
    src = src_profile.name
    tgt = tgt_profile.name
    politeness = tgt_profile.politeness
    labels = politeness.labels if politeness is not None else ()
    if labels:
        t_v = (
            "Distinction T-V (informel/formel) : étiquettes canoniques "
            + ", ".join(f"« {lab} »" for lab in labels)
            + " — renseigner `address_forms` avec ces étiquettes ; si la langue "
            "source n'a aucune distinction T-V, renvoyer une liste vide."
        )
    else:
        t_v = (
            "Distinction T-V : le profil cible n'en a pas ; ne renseigner "
            "`address_forms` que si la langue source oppose informel/formel "
            "(étiquettes canoniques `tu` = informel, `vous` = formel), sinon "
            "liste vide."
        )
    if src_profile.gendered_source:
        gendered_source = (
            "La langue source marque le genre (pronom écrit, désinence) : relever "
            "`gender` avec `gender_evidence` = fragment source exact qui le prouve. "
            "Sans preuve dans le chapitre : `unknown` — ne jamais deviner."
        )
    else:
        gendered_source = (
            "La langue source ne marque pas le genre de façon fiable : ne renseigner "
            "`gender` que sur une preuve textuelle explicite (`gender_evidence`), "
            "sinon `unknown` — ne jamais deviner."
        )
    if tgt_profile.has_grammatical_gender:
        gendered_target = (
            "La cible accorde le genre (déterminants, participes) : le genre des "
            "personnages est une donnée de traduction critique — extraire chaque "
            "observation avec sa preuve."
        )
    else:
        gendered_target = (
            "La cible n'accorde pas le genre grammatical ; les pronoms restent à "
            "choisir — extraire le genre observé avec sa preuve, sans inventer."
        )
    block = _series_context_block(series_context)
    formatted = (
        prompt_text.replace("__SOURCE_LANGUAGE__", src)
        .replace("__TARGET_LANGUAGE__", tgt)
        .replace("__T_V_LABELS__", t_v)
        .replace("__GENDERED_SOURCE__", gendered_source)
        .replace("__HAS_GRAMMATICAL_GENDER__", gendered_target)
    )
    if "__PRIOR_SERIES_CONTEXT__" in prompt_text:
        return formatted.replace("__PRIOR_SERIES_CONTEXT__", block)
    # Earlier prompt without the placeholder: the block is appended at the end
    # of the prompt rather than lost (never a silently ignored series).
    return f"{formatted}\n\n{block}" if block else formatted


def system_prompt_for(
    prompts_dir: str | Path,
    version: str,
    source_language: str = "zh-s",
    target_language: str = "fr",
    *,
    series_context: SeriesContext | None = None,
) -> str:
    """System extraction prompt: versioned file, fallback to the v1/v2 text."""
    prompt_text = load_extract_prompt(prompts_dir, version)
    if prompt_text is None:
        fallback = build_system_prompt(source_language, target_language)
        block = _series_context_block(series_context)
        return f"{fallback}\n\n{block}" if block else fallback
    return format_extract_prompt(
        prompt_text,
        source_language,
        target_language,
        series_context=series_context,
    )


def build_system_prompt(source_language: str = "zh-s", target_language: str = "fr") -> str:
    """Historical system prompt (v1/v2, without an `extract.md` file)."""
    src = get_profile(source_language).name
    tgt = get_profile(target_language).name
    return (
        f"You are an extractor for a translation pipeline of a work from {src} to {tgt}. "
        "From the provided chapter, extract: entities (characters, places, factions, objects, "
        "techniques, titles) with their role; relations between entities; facts about "
        "characters; address forms between characters (T-V distinction: who addresses "
        "whom, familiar or formal) ; the dominant register; a summary of 5 to 10 "
        "lines; and the segments at "
        "risk (poetry, idioms, cultural references). Answer ONLY "
        "in JSON strictly conforming to the provided schema. "
        f"Output language: the textual labels (fact, evidence, summary, note) are in "
        f"the source language ({src}); the schema enumerations remain unchanged."
    )


def _chapter_text(chapter: Chapter) -> str:
    """Chapter text, each segment prefixed by its identifier.

    The identifiers are **necessary**: the output schema requires
    `risks[].segment_id`, and since v3 the prompt announces "a chapter
    (normalized text, segments with IDs)". Without them, the model invented
    identifiers (`seg-1`, `seg-001`) and `persist_risks` rejected **all** risk
    notes: the "risks" channel was dead, so the C2.2 effort escalation and the
    strengthened judge never triggered.
    """
    return "\n".join(f"[{seg.id}] {seg.source_text}" for seg in chapter.segments)


def build_map_messages(
    chapter: Chapter,
    source_language: str = "zh-s",
    target_language: str = "fr",
    *,
    system_prompt: str | None = None,
) -> list[dict[str, str]]:
    """Map messages: the output schema is carried by the `extractor_output` tool
    (function calling), never inlined in the prompt. Duplicating it cost ~1k
    prefix tokens per chapter and caused JSON drift (schema echoed into the
    output fields)."""
    user = f"Chapter {chapter.index}:\n{_chapter_text(chapter)}"
    return [
        {
            "role": "system",
            "content": system_prompt
            if system_prompt is not None
            else build_system_prompt(source_language, target_language),
        },
        {"role": "user", "content": user},
    ]


def _map_key(
    work: Work,
    chapter: Chapter,
    prompt_version: str,
    model: str,
    *,
    system_prompt: str,
    series: SeriesContext | None = None,
) -> str:
    """Idempotency key of a chapter extraction, on IDs/versions (invariant 1).

    The input format (`MAP_INPUT_VERSION`) appears there: an ID prefix added to
    the segments changes the request sent to the model, so its extraction must
    be replayed, not served from cache. The **content** fingerprint of the
    effective system prompt (`system_prompt`, formatted `extract.md` file or code
    fallback) appears there as well: an in-place edit of
    `prompts/{version}/extract.md` replays the extraction (invariant 6, section 6.1).

    The series context enters by its **IDs and versions** (`ref_id`, `version`,
    nature of the relation): a revised summary of the reference work replays the
    extraction, never raw text in clear (invariant 1).
    """
    parts = [
        "map",
        work.id,
        f"c{chapter.index:04d}",
        chapter_hash(chapter),
        f"in{MAP_INPUT_VERSION}",
        prompt_version,
        model,
        prompt_fingerprint(system_prompt),
    ]
    if series is not None:
        parts.append(f"series:{series.ref_id}@v{series.version}:{series.kind.value}")
    return idempotency_key(*parts)


def _failure_details(failed: list[tuple[str, str]]) -> str:
    """Detail of a failure consolidation: `labels -- cause(s): ...`.

    The label alone ("500 chapter(s) failed") is undebuggable: the root cause
    (model missing from the backend, budget, schema...) must appear in the
    error. Distinct causes with count and witness label, bounded to 3; labels
    bounded to 50.
    """
    labels = ", ".join(label for label, _ in failed[:50])
    if len(failed) > 50:
        labels += f", … (+{len(failed) - 50} autres)"
    counts: dict[str, int] = {}
    witness: dict[str, str] = {}
    for label, message in failed:
        counts[message] = counts.get(message, 0) + 1
        witness.setdefault(message, label)
    causes = " ; ".join(
        f"« {message} » ×{count} ({witness[message]})"
        for message, count in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))[:3]
    )
    if len(counts) > 3:
        causes += f" ; … (+{len(counts) - 3} autre(s) cause(s))"
    return f"{labels} — cause(s) : {causes}"


async def map_chapter(
    gateway: LlmGateway,
    session: AsyncSession,
    work: Work,
    chapter: Chapter,
    *,
    prompt_version: str,
    model: str,
    system_prompt: str | None = None,
    series: SeriesContext | None = None,
) -> ChapterExtraction:
    if system_prompt is not None:
        effective_prompt = system_prompt
    else:
        effective_prompt = build_system_prompt(work.source_language, work.target_language)
        block = _series_context_block(series)
        if block:
            effective_prompt = f"{effective_prompt}\n\n{block}"
    key = _map_key(
        work,
        chapter,
        prompt_version,
        model,
        system_prompt=effective_prompt,
        series=series,
    )
    messages = build_map_messages(
        chapter,
        work.source_language,
        work.target_language,
        system_prompt=effective_prompt,
    )
    plan = CallPlan(role="extractor", messages=messages, key=key)
    # Repair of an unusable structured response (missing or malformed JSON --
    # section 6: bounded retry, 2 attempts): different call, own key.
    repair_messages = [dict(message) for message in messages]
    repair_messages[-1]["content"] += (
        "\n\nTa réponse précédente était inutilisable (JSON absent ou mal formé). "
        "Réponds UNIQUEMENT avec le JSON du schéma demandé, sans commentaire. "
        "Les champs d'énumération prennent leurs valeurs exactement comme elles "
        "figurent dans le schéma (en anglais) — ne les traduis jamais."
    )
    repair = CallPlan(
        role="extractor",
        messages=repair_messages,
        key=idempotency_key(key, "repair"),
    )
    extraction, _call = await gateway.complete_resilient(
        session=session,
        plan=plan,
        schema=ChapterExtraction,
        prompt_version=prompt_version,
        replays=[repair],
    )
    await _store_chapter_summary(session, work.id, chapter, extraction)
    return extraction


async def map_work(
    gateway: LlmGateway,
    session_factory: async_sessionmaker[AsyncSession],
    work: Work,
    *,
    prompt_version: str,
    model: str,
    concurrency: int = 4,
    system_prompt: str | None = None,
    series: SeriesContext | None = None,
    checkpoint: Checkpoint | None = None,
    progress: ProgressFn | None = None,
) -> dict[int, ChapterExtraction]:
    """Extraction of all chapters, parallelized (bounded concurrency).

    `concurrency <= 0` = unlimited: all chapters start, bounded by the number of
    chapters, `llm_max_concurrency` and the rate.

    `checkpoint` (cooperative pause, D-W3) is consulted before each chapter: no
    unit is cut mid-way, resume restarts at the next one and per-chapter
    idempotency guarantees zero duplicates. `progress` is called after each
    chapter (`phase="map"`, `current`/`total`). `series` (S12.1) carries the
    read-through summary of the reference work: it enters the effective prompt
    and the idempotency key, never a persisted copy.
    """
    sem = optional_semaphore(concurrency)
    total = len(work.chapters)
    done = 0

    async def _one(chapter: Chapter) -> tuple[int, ChapterExtraction]:
        nonlocal done
        async with sem, session_factory() as session:
            try:
                if checkpoint is not None:
                    await checkpoint()
                extraction = await map_chapter(
                    gateway,
                    session,
                    work,
                    chapter,
                    prompt_version=prompt_version,
                    model=model,
                    system_prompt=system_prompt,
                    series=series,
                )
                await session.commit()
            except Exception:
                # The `llm_calls` rows of failed attempts (invariant 9: every
                # call logged) must survive the chapter rollback -- the session
                # is dedicated, commit it before propagating. These `error` rows
                # are never a cache (`find_llm_call` only resumes `ok` keys).
                try:
                    await session.commit()
                except Exception:
                    await session.rollback()
                raise
            done += 1
            if progress is not None:
                await progress(
                    {
                        "phase": "map",
                        "current": done,
                        "total": total,
                        "message": f"chapitre {chapter.index}",
                    }
                )
            return chapter.index, extraction

    results = await asyncio.gather(*(_one(c) for c in work.chapters), return_exceptions=True)
    # Consolidation (parity with the map Batch): a failed chapter does not
    # interrupt its neighbors, their extractions are kept (each `_one` commits);
    # the final error lists the faulty chapters and the root cause -- relaunching
    # the job only resumes those (idempotency keys). A cancellation is never a
    # chapter failure: it is re-raised as-is.
    extractions: dict[int, ChapterExtraction] = {}
    failed: list[tuple[str, str]] = []
    for chapter, item in zip(work.chapters, results, strict=True):
        if isinstance(item, (JobCanceled, asyncio.CancelledError)):
            raise item
        if isinstance(item, BaseException):
            failed.append((f"c{chapter.index:04d}", str(item) or item.__class__.__name__))
            continue
        extractions[item[0]] = item[1]
    if failed:
        raise LlmError(
            f"map d'extraction : {len(failed)} chapitre(s) en échec "
            f"({_failure_details(failed)}) "
            "— les chapitres réussis sont conservés, relancer le job reprend les échecs"
        )
    return extractions


async def _store_chapter_summary(
    session: AsyncSession, work_id: str, chapter: Chapter, extraction: ChapterExtraction
) -> None:
    """Store the chapter summary (append-only: new version if the text changes)."""
    if not extraction.summary:
        return
    chapter_id = f"{work_id}.c{chapter.index:04d}"
    rows = (
        (
            await session.execute(
                select(Summary)
                .where(
                    Summary.work_id == work_id,
                    Summary.scope == "chapter",
                    Summary.ref_id == chapter_id,
                )
                .order_by(Summary.version.desc())
            )
        )
        .scalars()
        .all()
    )
    latest = rows[0] if rows else None
    if latest is not None and latest.text == extraction.summary:
        return
    version = (latest.version if latest is not None else 0) + 1
    session.add(
        Summary(
            work_id=work_id,
            scope="chapter",
            ref_id=chapter_id,
            text=extraction.summary,
            version=version,
        )
    )
    await session.flush()
