"""Invalidation par hash (M4, invariant 6).

À chaque changement de bible (nouvelle décision, nouvelle version), les segments
dépendants sont invalidés : recalcul du `context_hash`, marquage `stale`, file de
re-traduction priorisée. L'invalidation est déterministe et idempotente : la
cascade (chapitre N → N+1 via `last_translated`) est gérée naturellement car les
traductions `stale` ne sont plus considérées comme finales.

F-7 : la vérification rejoue les **fenêtres de traduction** telles qu'elles
sont arrivées en base — les groupes de `context_hash` (sous-fenêtres, divisions,
re-traductions ciblées) — en reconstruisant pour chacune le même contexte qu'à
la production (continuité uniforme `window_tail`, difficulté du chapitre
entier). Un hash est donc reproductible depuis son contenu, quelle que soit la
partition ; deux formes de fenêtre sont acceptées : le groupe de segments
lui-même (fenêtres F-7) et le chapitre entier (anciennes lignes et
re-traductions ciblées de `retranslate_segments`). Les segments sans
provenance (aucune ligne finale, ou hash vide) n'ont rien à rejouer : ils
n'invalident jamais le chapitre.
"""

from __future__ import annotations

from collections.abc import Sequence

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from factory.context.alias_index import AliasIndex
from factory.context.assembler import (
    AssembledContext,
    Continuity,
    Window,
    arc_summary_for,
    assemble_context,
    effective_translator,
)
from factory.context.continuity import (
    current_final_rows,
    previous_summary,
    window_form_candidates,
    window_groups,
    window_tail,
)
from factory.db import persist
from factory.db.orm import Chapter as ChapterRow
from factory.db.orm import Segment, Translation
from factory.db.orm import Work as WorkRow
from factory.llm.roles import RoleConfig
from factory.models.bible import Bible
from factory.models.ir import Chapter, Work
from factory.models.ir import Segment as IrSegment

FINAL_STATUSES = ("accepted", "flagged")
LAST_LINES_LIMIT = 3
# Borne les clauses `IN` de l'invalidation non batchee (tres grandes oeuvres).
STALE_CHAPTER_CHUNK = 500


async def rebuild_window_context(
    session: AsyncSession,
    work: Work,
    bible: Bible,
    alias_index: AliasIndex,
    chapter: Chapter,
    segments: Sequence[IrSegment],
    translator_cfg: RoleConfig,
    prompt_version: str,
    *,
    effort_window: Window | None = None,
    prev_summary: tuple[str | None, int | None, str | None] | None = None,
) -> tuple[AssembledContext, RoleConfig, str | None]:
    """Assemble le contexte d'une fenêtre de traduction (F-7, replay exact).

    **Implémentation unique** de l'assemblage : la production (`_build_window_context`)
    et le replay d'invalidation passent par ici — toute divergence rendrait les
    hash stockés irreproductibles (invariant 6). Continuité par règle uniforme
    (`window_tail`), difficulté du chapitre entier (C2.2 : spec effectif,
    escaladé par `effective_translator` si la fenêtre est difficile — sinon les
    chapitres durs paraîtraient stale en permanence), arc et résumés à jour.
    `effort_window` porte le calcul de difficulté quand il diffère de la fenêtre
    traduite ; `prev_summary` pré-calcule le résumé du chapitre précédent
    (scopé au chapitre, rejoué par chaque groupe d'un même chapitre).
    Retourne `(contexte, spec effectif, effort)`.
    """
    if not segments:
        raise ValueError("fenêtre vide : rien à rejouer")
    window = Window(work_id=work.id, chapter_index=chapter.index, segments=tuple(segments))
    arc = next(
        (a for a in work.arcs if a.chapter_start <= chapter.index <= a.chapter_end), None
    )
    # D-7 : l'arc précédent amorce l'arc par son état de fin (invariant 8) —
    # dérivé de la bible, jamais des traductions de l'arc précédent.
    prev_arc = None
    if arc is not None:
        prev_arc = max(
            (a for a in work.arcs if a.chapter_end < arc.chapter_start),
            key=lambda a: a.chapter_end,
            default=None,
        )
    arc_sum = arc_summary_for(bible, work.id, arc)
    if prev_summary is not None:
        prev_ref, prev_version, prev_text = prev_summary
    else:
        prev_ref, prev_version, prev_text = await previous_summary(
            session, bible, work, chapter.index
        )
    last_translated = await window_tail(
        session, work, chapter, segments[0].index, LAST_LINES_LIMIT
    )
    continuity = Continuity(
        prev_summary_ref=prev_ref,
        prev_summary_version=prev_version,
        prev_summary_text=prev_text,
        last_translated=tuple(last_translated),
    )
    if effort_window is None:
        effort_window = Window(
            work_id=work.id, chapter_index=chapter.index, segments=tuple(chapter.segments)
        )
    eff_cfg, effort = effective_translator(translator_cfg, effort_window, bible)
    context = assemble_context(
        window=window,
        bible=bible,
        alias_index=alias_index,
        arc=arc,
        arc_summary=arc_sum,
        continuity=continuity,
        translator_model=eff_cfg.spec,
        prompt_version=prompt_version,
        prev_arc=prev_arc,
        target_language=work.target_language,
        translation_policy=work.translation_policy,
    )
    return context, eff_cfg, effort


async def find_stale_chapters(
    session: AsyncSession,
    work_id: str,
    bible: Bible,
    alias_index: AliasIndex,
    translator_cfg: RoleConfig,
    prompt_version: str,
    *,
    chapter_indices: Sequence[int] | None = None,
) -> list[int]:
    """Retourne les indices de chapitres dont le `context_hash` a changé.

    `chapter_indices` restreint la vérification à un périmètre connu (delta
    D-9 : seules les fenêtres contenant une nouvelle forme peuvent changer) —
    sans lui, tous les chapitres traduits sont rejoués.

    La file des chapitres traduits est sondée **avant** tout chargement : sans
    traduction finale, rien à comparer, et le roman entier ne paie jamais le
    voyage en mémoire (R7) — seuls les chapitres recomputés sont chargés.
    """
    if chapter_indices is not None:
        scope = sorted({int(index) for index in chapter_indices})
        if not scope:
            return []
    else:
        scope = None
    query = (
        select(ChapterRow.index)
        .join(Segment, ChapterRow.id == Segment.chapter_id)
        .join(Translation, Segment.id == Translation.segment_id)
        .where(
            ChapterRow.work_id == work_id,
            Translation.status.in_(FINAL_STATUSES),
        )
        .group_by(ChapterRow.index)
        .order_by(ChapterRow.index)
    )
    if scope is not None:
        query = query.where(ChapterRow.index.in_(scope))
    rows = (await session.execute(query)).scalars().all()
    if not rows:
        return []

    work = await persist.load_work(session, work_id, chapter_indices=set(rows))
    if work is None:
        return []

    stale: list[int] = []
    for chapter_index in rows:
        chapter = next((c for c in work.chapters if c.index == chapter_index), None)
        if chapter is None:
            continue
        # Fenêtres réellement produites (F-7) : les groupes de `context_hash`
        # des lignes finales **courantes** (BF-11 : une re-traduction ciblée
        # peut publier un segment sous un hash nouveau tout en laissant ses
        # frères à l'ancien — un seul hash masquerait les segments obsolètes).
        # Chaque groupe est rejoué comme fenêtre de traduction : le chapitre
        # n'est à jour que si **chaque** fenêtre reproduit son hash, depuis ses
        # propres segments ou depuis le chapitre entier (anciennes lignes d'un
        # seul bloc, re-traductions ciblées de `retranslate_segments`). Le
        # groupe `None` (sans provenance : ligne finale absente ou hash vide —
        # édition humaine sans tentative antérieure) n'a rien à rejouer : il
        # n'invalide jamais le chapitre.
        current = await current_final_rows(session, chapter.segments)
        if not current:
            continue
        groups = window_groups(chapter.segments, current)
        # Le résumé du chapitre précédent est scopé au chapitre : calculé une
        # fois, rejoué par chaque groupe.
        prev = await previous_summary(session, bible, work, chapter.index)
        fresh = True
        for context_hash, segments in groups.items():
            if context_hash is None:
                continue
            matched = False
            for window_segments in window_form_candidates(chapter, segments):
                context, _eff_cfg, _effort = await rebuild_window_context(
                    session,
                    work,
                    bible,
                    alias_index,
                    chapter,
                    window_segments,
                    translator_cfg,
                    prompt_version,
                    prev_summary=prev,
                )
                if context.context_hash == context_hash:
                    matched = True
                    break
            if not matched:
                fresh = False
                break
        if not fresh:
            stale.append(chapter_index)

    return stale


async def _mark_chapter_stale(session: AsyncSession, work_id: str, chapter_index: int) -> int:
    """Marque les traductions finales d'un chapitre comme `stale` (sans commit)."""
    chapter_id = f"{work_id}.c{chapter_index:04d}"
    target_segments = select(Segment.id).where(Segment.chapter_id == chapter_id)
    stale_ids = (
        (
            await session.execute(
                select(Translation.id).where(
                    Translation.status.in_(FINAL_STATUSES),
                    Translation.segment_id.in_(target_segments),
                )
            )
        )
        .scalars()
        .all()
    )
    n = len(stale_ids)
    if n:
        # UPDATE par sous-requete (pas de clause `IN` geante) : la purge QA
        # ci-dessous borne deja ses lots de variables.
        await session.execute(
            update(Translation)
            .where(
                Translation.status.in_(FINAL_STATUSES),
                Translation.segment_id.in_(target_segments),
            )
            .values(status="stale")
        )
        # Un verdict ne reste jamais rattaché à une ligne invalidée : le texte
        # qu'il décrivait n'est plus courant (règle unique, constat w007).
        await persist.delete_qa_for_translations(session, stale_ids)
        # W6 : le compteur de chapitres reflete la file de re-traduction.
        await session.execute(
            update(ChapterRow).where(ChapterRow.id == chapter_id).values(status="stale")
        )
    return int(n)


async def _mark_chapters_stale_chunk(
    session: AsyncSession, work_id: str, chapter_indices: list[int]
) -> int:
    """Marque un lot de chapitres en une transaction (sans commit).

    Le lot est borne par `STALE_CHAPTER_CHUNK` pour eviter une clause `IN`
    geante (limite de variables SQLite/PostgreSQL sur les tres grandes oeuvres).
    """
    chapter_ids = [f"{work_id}.c{int(ci):04d}" for ci in chapter_indices]
    target_segments = select(Segment.id).where(Segment.chapter_id.in_(chapter_ids))
    stale_ids = (
        (
            await session.execute(
                select(Translation.id).where(
                    Translation.status.in_(FINAL_STATUSES),
                    Translation.segment_id.in_(target_segments),
                )
            )
        )
        .scalars()
        .all()
    )
    n = len(stale_ids)
    if n:
        # Chapitres a marquer : calcules **avant** l'UPDATE des traductions
        # (apres, plus aucune ligne n'est finale).
        chapters_with_final = (
            (
                await session.execute(
                    select(Segment.chapter_id)
                    .join(Translation, Translation.segment_id == Segment.id)
                    .where(
                        Translation.status.in_(FINAL_STATUSES),
                        Segment.chapter_id.in_(chapter_ids),
                    )
                    .distinct()
                )
            )
            .scalars()
            .all()
        )
        await session.execute(
            update(Translation)
            .where(
                Translation.status.in_(FINAL_STATUSES),
                Translation.segment_id.in_(target_segments),
            )
            .values(status="stale")
        )
        # Les verdicts des lignes invalidées ne décrivent plus le texte courant.
        await persist.delete_qa_for_translations(session, stale_ids)
        # Seuls les chapitres qui avaient des lignes finales passent `stale`
        # (meme semantique que la boucle historique, sans faux marquage).
        await session.execute(
            update(ChapterRow)
            .where(ChapterRow.id.in_(chapters_with_final))
            .values(status="stale")
        )
    return int(n)


async def mark_stale(
    session: AsyncSession,
    work_id: str,
    chapter_indices: list[int],
    *,
    batch_commit: bool = True,
    lock_work: bool = False,
) -> int:
    """Marque les traductions finales des chapitres comme `stale`.

    Par defaut (`batch_commit=True`), chaque chapitre est commite separement :
    le verrou d'ecriture SQLite est relache entre deux chapitres et une panne
    laisse un prefixe `stale` (reprise idempotente : les lignes deja `stale` ne
    sont plus finales et les autres restent a marquer). Passer
    `batch_commit=False` fait une seule transaction atomique avec l'appelant
    (utile quand des ecritures de bible doivent rester dans la meme
    transaction) ; les chapitres sont alors traites par lots bornes pour
    eviter une clause `IN` geante. `lock_work` re-acquiert le verrou de ligne
    `works` a chaque lot pour serialiser les ecritures avec la creation de jobs.
    """
    if not chapter_indices:
        return 0
    indices = sorted({int(index) for index in chapter_indices})
    if batch_commit:
        count = 0
        for ci in indices:
            if lock_work:
                await session.execute(
                    update(WorkRow)
                    .where(WorkRow.id == work_id)
                    .values(job_lock_seq=WorkRow.job_lock_seq + 1)
                )
            count += await _mark_chapter_stale(session, work_id, ci)
            await session.commit()
        return count

    count = 0
    for start in range(0, len(indices), STALE_CHAPTER_CHUNK):
        count += await _mark_chapters_stale_chunk(
            session, work_id, indices[start : start + STALE_CHAPTER_CHUNK]
        )
    await session.flush()
    return count


async def mark_segments_stale(
    session: AsyncSession,
    work_id: str,
    chapter_index: int,
    segment_ids: Sequence[str],
) -> int:
    """Invalidation **ciblée** de segments (G-1) : seules leurs lignes finales
    passent `stale`, jamais le chapitre entier.

    Utilisée par la boucle d'audit avant la re-traduction ciblée : les autres
    segments du chapitre gardent leur ligne finale et leurs fenêtres (`F-7`) —
    une invalidation de chapitre ferait tomber toutes les fenêtres du chapitre
    et re-traduirait bien plus que les écarts constatés. Le chapitre passe en
    `stale` pour refléter la file, `sync_chapter_status` le refixe après
    publication.

    Les `qa_results` des lignes invalidées sont supprimés : un verdict ne doit
    jamais rester rattaché à une traduction `stale` (constat w002 : 42 lignes).
    La re-traduction republie une paire QA sur la nouvelle ligne finale ; les
    autres segments de la fenêtre la résolvent par `context_hash`
    (`persist.qa_rows_for_translation`).
    """
    targets = sorted({str(segment_id) for segment_id in segment_ids})
    if not targets:
        return 0
    chapter_id = f"{work_id}.c{chapter_index:04d}"
    stale_ids = (
        (
            await session.execute(
                select(Translation.id).where(
                    Translation.status.in_(FINAL_STATUSES),
                    Translation.segment_id.in_(targets),
                )
            )
        )
        .scalars()
        .all()
    )
    count = len(stale_ids)
    if not count:
        return 0
    await session.execute(
        update(Translation)
        .where(Translation.id.in_(stale_ids))
        .values(status="stale")
    )
    # Le verdict attaché à une ligne remplacée n'a plus de texte courant :
    # le supprimer évite une QA orpheline sur une traduction `stale`.
    await persist.delete_qa_for_translations(session, stale_ids)
    await session.execute(
        update(ChapterRow).where(ChapterRow.id == chapter_id).values(status="stale")
    )
    await session.flush()
    return count


async def invalidate_stale(
    session: AsyncSession,
    work_id: str,
    bible: Bible,
    alias_index: AliasIndex,
    translator_cfg: RoleConfig,
    prompt_version: str,
    *,
    chapter_indices: Sequence[int] | None = None,
    batch_commit: bool = False,
    lock_work: bool = False,
) -> list[int]:
    """Trouve et marque les chapitres stale. Retourne la file priorisee de re-traduction.

    `batch_commit` / `lock_work` sont transmis a `mark_stale` (voir sa
    docstring) ; par defaut le marquage reste atomique avec l'appelant.
    """
    stale = await find_stale_chapters(
        session,
        work_id,
        bible,
        alias_index,
        translator_cfg,
        prompt_version,
        chapter_indices=chapter_indices,
    )
    if stale:
        await mark_stale(
            session,
            work_id,
            stale,
            batch_commit=batch_commit,
            lock_work=lock_work,
        )
    return stale
