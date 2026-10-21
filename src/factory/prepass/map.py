"""Pré-passe, phase map : extraction structurée par chapitre (rôle `extractor`).

Indépendant par chapitre → parallélisé (concurrency bornée, une session par
chapitre). Éligible API Batch (drapeau `FACTORY_BATCH`, branché en M2/M3).
Idempotent : clé d'idempotence par (œuvre, chapitre, hash du chapitre, version de
prompt, modèle) — jamais de texte brut (invariant 1).
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any, cast

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from factory.db.orm import Summary
from factory.languages import get_profile
from factory.llm.batch import BatchError, BatchRequest
from factory.llm.gateway import LlmError, LlmGateway, idempotency_key
from factory.models.ir import Chapter, Work, chapter_hash
from factory.models.prepass import ChapterExtraction
from factory.orchestration.errors import JobCanceled

Checkpoint = Callable[[], Awaitable[None]]
# Progression standard (W6) : `{phase, current, total, message}`.
ProgressFn = Callable[[dict[str, Any]], Awaitable[None]]

EXTRACT_PROMPT_FILE = "extract.md"

#: Version du format d'entrée du map.
#:
#: `2` = chaque segment est préfixé par son identifiant (`[segment_id] texte`).
#: La version entre dans la clé d'idempotence : changer la **forme** de l'entrée
#: rejoue l'extraction (invariant 1 — les clés portent des IDs et des versions,
#: jamais du texte brut ; ici, la version du format).
MAP_INPUT_VERSION = 2


def load_extract_prompt(prompts_dir: str | Path, version: str) -> str | None:
    """Prompt système d'extraction depuis `prompts/{version}/extract.md` (None si absent).

    Le prompt est **versionné** avec le schéma : un changement de texte porte une
    nouvelle version de prompt (les clés d'idempotence portent le label de
    version, qui doit dénoter un contenu figé — même convention que pour v2).
    """
    path = Path(prompts_dir) / version / EXTRACT_PROMPT_FILE
    return path.read_text(encoding="utf-8") if path.is_file() else None


def format_extract_prompt(
    prompt_text: str, source_language: str = "zh-s", target_language: str = "fr"
) -> str:
    """Formate le prompt d'extraction : langues et libellés T-V du profil cible.

    `__T_V_LABELS__` reçoit les étiquettes canoniques du profil (`tu`/`vous` pour
    le français) ; sans distinction T-V côté cible, le prompt invite à n'extraire
    des `address_forms` que si la **source** en porte une (schéma canonique).
    """
    src = get_profile(source_language).name
    tgt = get_profile(target_language).name
    politeness = get_profile(target_language).politeness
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
    return (
        prompt_text.replace("__SOURCE_LANGUAGE__", src)
        .replace("__TARGET_LANGUAGE__", tgt)
        .replace("__T_V_LABELS__", t_v)
    )


def system_prompt_for(
    prompts_dir: str | Path,
    version: str,
    source_language: str = "zh-s",
    target_language: str = "fr",
) -> str:
    """Prompt système d'extraction : fichier versionné, repli sur le texte v1/v2."""
    prompt_text = load_extract_prompt(prompts_dir, version)
    if prompt_text is None:
        return build_system_prompt(source_language, target_language)
    return format_extract_prompt(prompt_text, source_language, target_language)


def build_system_prompt(source_language: str = "zh-s", target_language: str = "fr") -> str:
    """Prompt système historique (v1/v2, sans fichier `extract.md`)."""
    src = get_profile(source_language).name
    tgt = get_profile(target_language).name
    return (
        f"Tu es un extracteur pour un pipeline de traduction d'une œuvre en {src} vers {tgt}. "
        "Du chapitre fourni, extrais : les entités (personnages, lieux, factions, objets, "
        "techniques, titres) avec leur rôle ; les relations entre entités ; les faits sur les "
        "personnages ; les formes d'appel entre personnages (distinction T-V : qui s'adresse "
        "à qui, tutoiement ou vouvoiement) ; le registre dominant ; un résumé de 5 à 10 "
        "lignes ; et les segments à "
        "risque (poésie, expressions idiomatiques, références culturelles). Réponds UNIQUEMENT "
        "en JSON strictement conforme au schéma fourni. "
        f"Langue de sortie : les libellés textuels (fact, evidence, summary, note) sont dans "
        f"la langue source ({src}) ; les énumérations du schéma restent inchangées."
    )


def _chapter_text(chapter: Chapter) -> str:
    """Texte du chapitre, chaque segment préfixé par son identifiant.

    Les identifiants sont **nécessaires** : le schéma de sortie demande
    `risks[].segment_id`, et le prompt annonce depuis v3 « un chapitre (texte
    normalisé, segments avec IDs) ». Sans eux, le modèle inventait des
    identifiants (`seg-1`, `seg-001`) et `persist_risks` rejetait **toutes** les
    notes de risque : le canal « risques » était mort, donc l'escalade d'effort
    C2.2 et le juge renforcé ne se déclenchaient jamais.
    """
    return "\n".join(f"[{seg.id}] {seg.source_text}" for seg in chapter.segments)


def build_map_messages(
    chapter: Chapter,
    source_language: str = "zh-s",
    target_language: str = "fr",
    *,
    system_prompt: str | None = None,
) -> list[dict[str, str]]:
    """Messages du map : le schéma de sortie est porté par le tool
    `extractor_output` (function calling), jamais inliné dans le prompt.
    Le doubler coûtait ~1k tokens de préfixe par chapitre et provoquait une
    dérive JSON (écho du schéma dans les champs de la sortie)."""
    user = f"Chapitre {chapter.index} :\n{_chapter_text(chapter)}"
    return [
        {
            "role": "system",
            "content": system_prompt
            if system_prompt is not None
            else build_system_prompt(source_language, target_language),
        },
        {"role": "user", "content": user},
    ]


def _map_key(work: Work, chapter: Chapter, prompt_version: str, model: str) -> str:
    """Clé d'idempotence de l'extraction d'un chapitre, sur IDs/versions (invariant 1).

    Le format de l'entrée (`MAP_INPUT_VERSION`) y figure : un préfixe d'ID
    ajouté aux segments change la demande adressée au modèle, donc son
    extraction doit être rejouée, pas servie depuis le cache.
    """
    return idempotency_key(
        "map",
        work.id,
        f"c{chapter.index:04d}",
        chapter_hash(chapter),
        f"in{MAP_INPUT_VERSION}",
        prompt_version,
        model,
    )


def _failure_details(failed: list[tuple[str, str]]) -> str:
    """Détail d'une consolidation d'échecs : `étiquettes — cause(s) : …`.

    L'étiquette seule (« 500 chapitre(s) en échec ») est indébuggable : la cause
    racine (modèle absent du backend, budget, schéma…) doit figurer dans
    l'erreur. Causes distinctes avec effectif et étiquette témoin, bornées à 3 ;
    étiquettes bornées à 50.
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
) -> ChapterExtraction:
    key = _map_key(work, chapter, prompt_version, model)
    extraction, _call = await gateway.complete(
        session=session,
        role="extractor",
        messages=build_map_messages(
            chapter,
            work.source_language,
            work.target_language,
            system_prompt=system_prompt,
        ),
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
    prompt_version: str,
    model: str,
    concurrency: int = 4,
    system_prompt: str | None = None,
    checkpoint: Checkpoint | None = None,
    progress: ProgressFn | None = None,
) -> dict[int, ChapterExtraction]:
    """Extraction de tous les chapitres, parallélisée (concurrency bornée).

    `checkpoint` (pause coopérative, D-W3) est consulté avant chaque chapitre :
    aucune unité n'est coupée en plein milieu, la reprise repart à la suivante et
    l'idempotence par chapitre garantit zéro doublon. `progress` est appelé après
    chaque chapitre (`phase="map"`, `current`/`total`).
    """
    sem = asyncio.Semaphore(concurrency)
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
                )
                await session.commit()
            except Exception:
                # Les lignes `llm_calls` des tentatives échouées (invariant 9 :
                # tout appel journalisé) doivent survivre au rollback du
                # chapitre — la session est dédiée, on la committe avant de
                # propager. Ces lignes `error` ne sont jamais un cache
                # (`find_llm_call` ne reprend que les clés `ok`).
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

    results = await asyncio.gather(
        *(_one(c) for c in work.chapters), return_exceptions=True
    )
    # Consolidation (parité avec le map Batch) : un chapitre en échec n'interrompt
    # pas ses voisins, leurs extractions sont conservées (chaque `_one` commit) ;
    # l'erreur finale liste les chapitres fautifs et la cause racine — le
    # relancement du job ne reprend que ceux-ci (clés d'idempotence). Une
    # annulation n'est jamais un échec de chapitre : elle est relancée telle quelle.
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


async def map_work_batch(
    gateway: LlmGateway,
    session_factory: async_sessionmaker[AsyncSession],
    work: Work,
    *,
    prompt_version: str,
    model: str,
    system_prompt: str | None = None,
    checkpoint: Checkpoint | None = None,
    progress: ProgressFn | None = None,
) -> dict[int, ChapterExtraction]:
    """Extraction de tous les chapitres via le Batch API (une soumission par lot).

    `checkpoint` est consulté avant la soumission (unité = lot entier).

    Idempotent : les clés déjà `ok` en `llm_calls` ne sont pas re-soumises. Parité de
    robustesse avec le map synchrone : les chapitres réussis sont persistés (résumé +
    ligne `llm_calls`) indépendamment des échecs ; tout échec provoque `BatchError`, et
    la reprise re-soumet alors uniquement les échecs (les succès étant consolidés).
    """
    batch = gateway.batch
    if batch is None:
        raise LlmError("client batch non configuré (`batch_enabled` est à False)")
    if checkpoint is not None:
        await checkpoint()
    total = len(work.chapters)
    if progress is not None:
        await progress(
            {
                "phase": "map (batch)",
                "current": 0,
                "total": total,
                "message": "soumission du lot d'extraction",
            }
        )
    requests = [
        BatchRequest(
            idempotency_key=_map_key(work, chapter, prompt_version, model),
            messages=build_map_messages(
                chapter,
                work.source_language,
                work.target_language,
                system_prompt=system_prompt,
            ),
            schema=ChapterExtraction,
            prompt_version=prompt_version,
            temperature=0.0,
        )
        for chapter in work.chapters
    ]
    async with session_factory() as session:
        results, failures = await batch.run(session=session, role="extractor", requests=requests)
        await session.commit()  # consolide les lignes llm_calls des succès

    extractions: dict[int, ChapterExtraction] = {}
    consolidated = 0
    for chapter in work.chapters:
        key = _map_key(work, chapter, prompt_version, model)
        if key in failures:
            continue
        extraction = cast(ChapterExtraction, results[key][0])
        extractions[chapter.index] = extraction
        async with session_factory() as s2:
            await _store_chapter_summary(s2, work.id, chapter, extraction)
            await s2.commit()
        consolidated += 1
        if progress is not None:
            await progress(
                {
                    "phase": "map (batch)",
                    "current": consolidated,
                    "total": total,
                    "message": f"chapitre {chapter.index} consolidé",
                }
            )

    if failures:
        failed = [
            (f"c{chapter.index:04d}", failures[_map_key(work, chapter, prompt_version, model)])
            for chapter in sorted(work.chapters, key=lambda c: c.index)
            if _map_key(work, chapter, prompt_version, model) in failures
        ]
        raise BatchError(
            f"lot d'extraction : {len(failed)} chapitre(s) en échec ({_failure_details(failed)})"
        )
    return extractions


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
