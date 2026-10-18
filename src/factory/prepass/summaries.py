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

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from factory.db.orm import Summary
from factory.languages import get_profile
from factory.llm.gateway import LlmGateway, idempotency_key
from factory.models.ir import Work
from factory.models.prepass import SummaryFold

# Taille d'un lot de réduction (map-reduce hiérarchique au-delà).
CHUNK = 20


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
) -> str:
    """Réduction d'une liste de résumés (map-reduce par lots de `CHUNK`).

    La clé du pliage final est chaînée sur l'empreinte des **entrées réelles**
    (`root_digest`) — les refs intermédiaires étant synthétiques (`s{i}@1`), un
    pliage multi-niveaux dont la clé n'en dépendrait pas rejouerait un résumé
    périmé après changement d'une entrée (trou invariant 6).
    """
    root_digest = _inputs_digest(entries)
    current = list(entries)
    step = 0
    while len(current) > CHUNK:
        folded: list[tuple[str, int, str]] = []
        for i in range(0, len(current), CHUNK):
            chunk = current[i : i + CHUNK]
            digest = _inputs_digest(chunk)
            key = idempotency_key(
                "prepass-fold", work.id, f"{key_tag}.s{step}.{i // CHUNK}", digest,
                prompt_version, model,
            )
            decision, _call = await gateway.complete(
                session=session,
                role="analyst",
                messages=build_fold_messages(
                    label, [(r, t) for r, _v, t in chunk], work.source_language, work.target_language
                ),
                schema=SummaryFold,
                idempotency_key=key,
                prompt_version=prompt_version,
                temperature=0.0,
            )
            folded.append((f"{key_tag}.s{step}.{i // CHUNK}", 1, decision.summary))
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
    return decision.summary


async def build_arc_summaries(
    gateway: LlmGateway,
    session: AsyncSession,
    work: Work,
    *,
    prompt_version: str,
    model: str,
) -> int:
    """Résumé d'arc par arc (réduction des résumés de chapitre). Retourne le compte."""
    chapters = await _latest_summaries(session, work.id, "chapter")
    by_ref = {ref: (version, text) for ref, version, text in chapters}
    count = 0
    for arc in work.arcs:
        entries: list[tuple[str, int, str]] = []
        for chapter in work.chapters:
            if not (arc.chapter_start <= chapter.index <= arc.chapter_end):
                continue
            ref = f"{work.id}.c{chapter.index:04d}"
            if ref in by_ref:
                version, text = by_ref[ref]
                entries.append((ref, version, text))
        if not entries:
            continue
        label = f"l'arc {arc.name or arc.index}, chapitres {arc.chapter_start}-{arc.chapter_end}"
        summary = await _fold(
            gateway,
            session,
            work,
            label,
            entries,
            prompt_version=prompt_version,
            model=model,
            key_tag=arc_ref_id(work.id, arc.index),
        )
        await store_summary(session, work.id, "arc", arc_ref_id(work.id, arc.index), summary)
        count += 1
    return count


async def build_work_summary(
    gateway: LlmGateway,
    session: AsyncSession,
    work: Work,
    *,
    prompt_version: str,
    model: str,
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
    )
    await store_summary(session, work.id, "work", work_ref_id(work.id), summary)
    return summary
