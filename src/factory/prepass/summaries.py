"""Résumés hiérarchiques : chapitre → arc → œuvre (map-reduce, invariant 3).

Les résumés de chapitre (produits par le map) sont réduits en résumés d'arc puis
en résumé d'œuvre. Alimentent le bloc ARC du contexte (`scope="arc"`,
`ref_id = {work_id}.a{index:02d}`), l'audit d'invalidation et la future webui.

Idempotent : la clé d'idempotence dépend des **réfs + versions** des entrées
(invariant 1) — changer un résumé de chapitre re-déclenche la réduction de son
arc. Append-only : un texte inchangé ne crée pas de version.
"""

from __future__ import annotations

import hashlib
from collections.abc import Awaitable, Callable

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from factory.db.orm import Summary
from factory.languages import get_profile
from factory.llm.gateway import LlmGateway, idempotency_key
from factory.llm.parallel import DEFAULT_PHASE_CONCURRENCY, fan_out, unit_limit, unit_session
from factory.models.ir import Arc, Work
from factory.models.prepass import SummaryFold

# Taille d'un lot de réduction (map-reduce hiérarchique au-delà).
CHUNK = 20

# Palier de progression d'un pliage : libellé de l'appel de pliage terminé.
FoldProgressFn = Callable[[str], Awaitable[None]]


def fold_call_count(entry_count: int) -> int:
    """Nombre d'appels LLM d'un pliage : lots de `CHUNK`, pliage final inclus.

    Déterministe depuis le compte d'entrées : sert à établir l'échelle de
    progression (`summary_fold_plan`) sans lancer les appels.
    """
    calls = 0
    remaining = entry_count
    while remaining > CHUNK:
        remaining = (remaining + CHUNK - 1) // CHUNK
        calls += remaining
    return calls + 1


def arc_ref_id(work_id: str, arc_index: int) -> str:
    """Réf canonique d'un résumé d'arc (attendue par contexte et audit)."""
    return f"{work_id}.a{arc_index:02d}"


def work_ref_id(work_id: str) -> str:
    return work_id


def build_fold_messages(
    label: str,
    entries: list[tuple[str, str]],
    source_language: str = "zh-s",
    target_language: str = "fr",
) -> list[dict[str, str]]:
    """Messages de réduction : `{(ref_id, texte)}` → résumé condensé.

    Prompt neutre en langue : les noms de langues viennent des profils, la
    réponse est demandée dans la langue des résumés fournis (toute paire).
    """
    src = get_profile(source_language).name
    tgt = get_profile(target_language).name
    system = (
        f"Tu rédiges un résumé de synthèse pour un pipeline de traduction d'une œuvre "
        f"en {src} vers {tgt}. À partir des résumés fournis ({label}), produis un résumé "
        "condensé qui conserve les faits marquants, l'évolution des personnages et l'état "
        "du récit à la fin de la partie couverte. N'invente rien. Réponds dans la même "
        "langue que les résumés fournis, UNIQUEMENT en JSON conforme au schéma."
    )
    user = "\n".join(f"- [{ref}] {text}" for ref, text in entries)
    return [
        {"role": "system", "content": system},
        {"role": "user", "content": user},
    ]


def _inputs_digest(entries: list[tuple[str, int, str]]) -> str:
    """Empreinte des entrées sur réfs + versions (jamais de texte brut, invariant 1)."""
    joined = "|".join(f"{ref}@{version}" for ref, version, _text in sorted(entries))
    return hashlib.sha256(joined.encode("utf-8")).hexdigest()[:16]


async def _latest_summaries(
    session: AsyncSession, work_id: str, scope: str
) -> list[tuple[str, int, str]]:
    """Dernière version de chaque résumé `(ref_id, version, texte)` d'un scope."""
    rows = (
        (
            await session.execute(
                select(Summary).where(Summary.work_id == work_id, Summary.scope == scope)
            )
        )
        .scalars()
        .all()
    )
    latest: dict[str, Summary] = {}
    for row in rows:
        cur = latest.get(row.ref_id)
        if cur is None or row.version > cur.version:
            latest[row.ref_id] = row
    return [(ref, row.version, row.text) for ref, row in sorted(latest.items())]


async def store_summary(
    session: AsyncSession, work_id: str, scope: str, ref_id: str, text: str
) -> None:
    """Append-only : nouvelle version si le texte change (idempotent sinon)."""
    if not text:
        return
    rows = (
        (
            await session.execute(
                select(Summary).where(
                    Summary.work_id == work_id, Summary.scope == scope, Summary.ref_id == ref_id
                )
                .order_by(Summary.version.desc())
            )
        )
        .scalars()
        .all()
    )
    latest = rows[0] if rows else None
    if latest is not None and latest.text == text:
        return
    version = (latest.version if latest is not None else 0) + 1
    session.add(
        Summary(work_id=work_id, scope=scope, ref_id=ref_id, text=text, version=version)
    )
    await session.flush()


async def _fold(
    gateway: LlmGateway,
    session: AsyncSession,
    work: Work,
    label: str,
    entries: list[tuple[str, int, str]],
    *,
    prompt_version: str,
    model: str,
    key_tag: str,
    progress: FoldProgressFn | None = None,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
    concurrency: int = 1,
) -> str:
    """Réduction d'une liste de résumés (map-reduce par lots de `CHUNK`).

    La clé du pliage final est chaînée sur l'empreinte des **entrées réelles**
    (`root_digest`) — les refs intermédiaires étant synthétiques (`s{i}@1`), un
    pliage multi-niveaux dont la clé n'en dépendrait pas rejouerait un résumé
    périmé après changement d'une entrée (trou invariant 6).

    Les lots d'un même niveau sont indépendants : ils tournent en parallèle
    (`concurrency`, session DB par lot) ; les niveaux restent séquentiels (un
    niveau pliage le précédent).
    """
    planned = fold_call_count(len(entries))
    done = 0

    async def _tick() -> None:
        nonlocal done
        done += 1
        if progress is not None:
            await progress(f"{label} — pliage {done}/{planned}")

    root_digest = _inputs_digest(entries)
    current = list(entries)
    step = 0
    while len(current) > CHUNK:
        indexed_chunks = [
            (step, i // CHUNK, current[i : i + CHUNK]) for i in range(0, len(current), CHUNK)
        ]

        async def _one(indexed: tuple[int, int, list[tuple[str, int, str]]]) -> tuple[str, int, str]:
            step_idx, i, chunk = indexed
            digest = _inputs_digest(chunk)
            key = idempotency_key(
                "prepass-fold", work.id, f"{key_tag}.s{step_idx}.{i}", digest,
                prompt_version, model,
            )
            async with unit_session(session_factory, session) as s:
                decision, _call = await gateway.complete(
                    session=s,
                    role="analyst",
                    messages=build_fold_messages(
                        label, [(r, t) for r, _v, t in chunk], work.source_language, work.target_language
                    ),
                    schema=SummaryFold,
                    idempotency_key=key,
                    prompt_version=prompt_version,
                    temperature=0.0,
                )
                # Au fil de l'eau : l'appel (et son cache idempotent) survit à un
                # arrêt — la reprise rejoue sans re-générer (invariant 6).
                await s.commit()
            await _tick()
            return (f"{key_tag}.s{step_idx}.{i}", 1, decision.summary)

        folded = await fan_out(indexed_chunks, _one, limit=unit_limit(session_factory, concurrency))
        current = folded
        step += 1
    key = idempotency_key("prepass-fold", work.id, key_tag, root_digest, prompt_version, model)
    decision, _call = await gateway.complete(
        session=session,
        role="analyst",
        messages=build_fold_messages(
            label, [(r, t) for r, _v, t in current], work.source_language, work.target_language
        ),
        schema=SummaryFold,
        idempotency_key=key,
        prompt_version=prompt_version,
        temperature=0.0,
    )
    await session.commit()
    await _tick()
    return decision.summary


def _arc_entries(
    work: Work, arc: Arc, by_ref: dict[str, tuple[int, str]]
) -> list[tuple[str, int, str]]:
    """Entrées de pliage d'un arc : résumés de chapitre disponibles, par chapitre."""
    entries: list[tuple[str, int, str]] = []
    for chapter in work.chapters:
        if not (arc.chapter_start <= chapter.index <= arc.chapter_end):
            continue
        ref = f"{work.id}.c{chapter.index:04d}"
        if ref in by_ref:
            version, text = by_ref[ref]
            entries.append((ref, version, text))
    return entries


async def summary_fold_plan(session: AsyncSession, work: Work) -> int:
    """Nombre d'appels de pliage prévus (arcs + œuvre) : échelle de progression.

    Reproduit la sélection de `build_arc_summaries`/`build_work_summary` pour
    que les paliers annoncés (`progress`) soient exactement ceux émis.
    """
    chapters = await _latest_summaries(session, work.id, "chapter")
    by_ref = {ref: (version, text) for ref, version, text in chapters}
    total = 0
    arc_units = 0
    for arc in work.arcs:
        entries = _arc_entries(work, arc, by_ref)
        if not entries:
            continue
        arc_units += 1
        total += fold_call_count(len(entries))
    if arc_units:
        return total + fold_call_count(arc_units)
    if chapters:
        return fold_call_count(len(chapters))
    return 0


async def build_arc_summaries(
    gateway: LlmGateway,
    session: AsyncSession,
    work: Work,
    *,
    prompt_version: str,
    model: str,
    progress: FoldProgressFn | None = None,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
    concurrency: int = DEFAULT_PHASE_CONCURRENCY,
) -> int:
    """Résumé d'arc par arc (réduction des résumés de chapitre). Retourne le compte.

    Les arcs sont indépendants (chacun plie ses propres résumés de chapitre) :
    ils tournent en parallèle, session DB par arc. Budget de sessions : au plus
    ≈ `concurrency + arcs_actifs` (lots de pliage parallèles seulement si peu
    d'arcs — `concurrency` réparti entre les deux niveaux) ; borne à connaître
    pour dimensionner le pool (`db.engine.make_engine`).
    """
    chapters = await _latest_summaries(session, work.id, "chapter")
    by_ref = {ref: (version, text) for ref, version, text in chapters}
    active: list[tuple[Arc, list[tuple[str, int, str]]]] = []
    for arc in work.arcs:
        entries = _arc_entries(work, arc, by_ref)
        if entries:
            active.append((arc, entries))
    limit = unit_limit(session_factory, concurrency)
    chunk_parallelism = max(1, limit // min(limit, max(1, len(active))))

    async def _one(item: tuple[Arc, list[tuple[str, int, str]]]) -> int:
        arc, entries = item
        label = f"l'arc {arc.name or arc.index}, chapitres {arc.chapter_start}-{arc.chapter_end}"
        async with unit_session(session_factory, session) as s:
            summary = await _fold(
                gateway,
                s,
                work,
                label,
                entries,
                prompt_version=prompt_version,
                model=model,
                key_tag=arc_ref_id(work.id, arc.index),
                progress=progress,
                session_factory=session_factory if chunk_parallelism > 1 else None,
                concurrency=chunk_parallelism,
            )
            await store_summary(s, work.id, "arc", arc_ref_id(work.id, arc.index), summary)
            await s.commit()
        return 1

    counts = await fan_out(active, _one, limit=limit)
    return sum(counts)


async def build_work_summary(
    gateway: LlmGateway,
    session: AsyncSession,
    work: Work,
    *,
    prompt_version: str,
    model: str,
    progress: FoldProgressFn | None = None,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
    concurrency: int = DEFAULT_PHASE_CONCURRENCY,
) -> str | None:
    """Résumé d'œuvre : réduction des résumés d'arc (ou de chapitre sans arc)."""
    entries = await _latest_summaries(session, work.id, "arc")
    label = "l'œuvre entière, par arcs"
    if not entries:
        entries = await _latest_summaries(session, work.id, "chapter")
        label = "l'œuvre entière, par chapitres"
    if not entries:
        return None
    summary = await _fold(
        gateway,
        session,
        work,
        label,
        entries,
        prompt_version=prompt_version,
        model=model,
        key_tag=work_ref_id(work.id),
        progress=progress,
        session_factory=session_factory,
        concurrency=concurrency,
    )
    await store_summary(session, work.id, "work", work_ref_id(work.id), summary)
    await session.commit()
    return summary
