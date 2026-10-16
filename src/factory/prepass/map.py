"""Pré-passe, phase map : extraction structurée par chapitre (rôle `extractor`).

Indépendant par chapitre → parallélisé (concurrency bornée, une session par
chapitre). Éligible API Batch (drapeau `FACTORY_BATCH`, branché en M2/M3).
Idempotent : clé d'idempotence par (œuvre, chapitre, hash du chapitre, version de
prompt, modèle) — jamais de texte brut (invariant 1).
"""

from __future__ import annotations

import asyncio
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from factory.db.orm import Summary
from factory.llm.gateway import LlmGateway, idempotency_key
from factory.models.ir import Chapter, Work, chapter_hash
from factory.models.prepass import ChapterExtraction

EXTRACT_SCHEMA_FILE = "extract.json"

SYSTEM_PROMPT = (
    "Tu es un extracteur pour un pipeline de traduction de web-novel chinois vers le "
    "français. Du chapitre fourni, extrais : les entités (personnages, lieux, factions, "
    "objets, techniques, titres) avec leur rôle ; les relations entre entités ; les faits "
    "sur les personnages ; le registre dominant ; un résumé de 5 à 10 lignes ; et les "
    "segments à risque (poésie, chengyu, références culturelles). Réponds UNIQUEMENT en "
    "JSON strictement conforme au schéma fourni."
)


def load_extract_schema(prompts_dir: str | Path, version: str) -> str:
    path = Path(prompts_dir) / version / EXTRACT_SCHEMA_FILE
    return path.read_text(encoding="utf-8")


def _chapter_text(chapter: Chapter) -> str:
    return "\n".join(seg.source_text for seg in chapter.segments)


def build_map_messages(chapter: Chapter, schema_text: str) -> list[dict[str, str]]:
    user = (
        f"Schéma JSON attendu :\n{schema_text}\n\n"
        f"Chapitre {chapter.index} :\n{_chapter_text(chapter)}"
    )
    return [{"role": "system", "content": SYSTEM_PROMPT}, {"role": "user", "content": user}]


async def map_chapter(
    gateway: LlmGateway,
    session: AsyncSession,
    work: Work,
    chapter: Chapter,
    *,
    schema_text: str,
    prompt_version: str,
    model: str,
) -> ChapterExtraction:
    key = idempotency_key(
        "map", work.id, f"c{chapter.index:04d}", chapter_hash(chapter), prompt_version, model
    )
    extraction, _call = await gateway.complete(
        session=session,
        role="extractor",
        messages=build_map_messages(chapter, schema_text),
        schema=ChapterExtraction,
        idempotency_key=key,
        prompt_version=prompt_version,
        temperature=0.0,
    )
    await _store_chapter_summary(session, work.id, chapter, extraction)
    return extraction


async def map_work(
    gateway: LlmGateway,
    session_factory: async_sessionmaker[AsyncSession],
    work: Work,
    *,
    schema_text: str,
    prompt_version: str,
    model: str,
    concurrency: int = 4,
) -> dict[int, ChapterExtraction]:
    """Extraction de tous les chapitres, parallélisée (concurrency bornée)."""
    sem = asyncio.Semaphore(concurrency)

    async def _one(chapter: Chapter) -> tuple[int, ChapterExtraction]:
        async with sem, session_factory() as session:
            extraction = await map_chapter(
                gateway,
                session,
                work,
                chapter,
                schema_text=schema_text,
                prompt_version=prompt_version,
                model=model,
            )
            await session.commit()
            return chapter.index, extraction

    results = await asyncio.gather(*(_one(c) for c in work.chapters))
    return dict(results)


async def _store_chapter_summary(
    session: AsyncSession, work_id: str, chapter: Chapter, extraction: ChapterExtraction
) -> None:
    """Stocke le résumé du chapitre (append-only : nouvelle version si le texte change)."""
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
