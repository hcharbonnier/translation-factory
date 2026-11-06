"""Audit de cohérence par œuvre (M4) : contrôles déterministes, sans LLM.

Vérifie la cohérence terminologique sur l'ensemble des traductions finales :
variantes de terme (même entité traduite différemment), entités sans décision,
incohérences tu/vous. Depuis G-2, y ajoute la **stylométrie déterministe**
(par chapitre puis par arc, z-score borné). Résultats exploitables pour
l'invalidation ciblée : la boucle fermée (`closed_loop.py`, G-1) rouvre les
écarts `blocking` localisés.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from factory.audit import style
from factory.audit.findings import AuditFinding, AuditResult
from factory.context.alias_index import AliasIndex
from factory.db.orm import Arc as ArcRow
from factory.db.orm import Chapter, Segment, Translation
from factory.db.orm import Work as WorkRow
from factory.languages import get_profile
from factory.models.bible import Bible
from factory.qa import term_check

FINAL_STATUSES = ("accepted", "flagged")
TRANSLATED_TYPES = {"dialogue", "narration", "poem", "system", "title"}

# Progression d'étape (W6 fine) : payload `{phase, current, total, message}`.
ProgressFn = Callable[[dict[str, Any]], Awaitable[None]]


async def _report(
    progress: ProgressFn | None, phase: str, current: int, total: int, message: str = ""
) -> None:
    if progress is None:
        return
    payload: dict[str, Any] = {"phase": phase, "current": current, "total": total}
    if message:
        payload["message"] = message
    await progress(payload)


async def load_final_translation_rows(
    session: AsyncSession, segment_ids: Sequence[str]
) -> dict[str, tuple[int, str]]:
    """Meilleure ligne finale par segment : `(id de ligne, texte)`.

    Tie-break `(attempt, id)` : même règle que le pipeline et l'export — deux
    tentatives de même numéro ne se départagent jamais par l'ordre de la
    requête SQL (déterminisme de l'audit et de l'échantillonnage stylistique).
    """
    ids = list(segment_ids)
    if not ids:
        return {}
    rows = (
        (
            await session.execute(
                select(Translation).where(
                    Translation.segment_id.in_(ids),
                    Translation.status.in_(FINAL_STATUSES),
                )
            )
        )
        .scalars()
        .all()
    )
    best: dict[str, tuple[int, int, str]] = {}
    for row in rows:
        key = (row.attempt, row.id)
        current = best.get(row.segment_id)
        if current is None or key > (current[0], current[1]):
            best[row.segment_id] = (row.attempt, row.id, row.texte)
    return {sid: (value[1], value[2]) for sid, value in best.items()}


def check_term_variants(
    segments: Sequence[Segment],
    translations: dict[str, str],
    bible: Bible,
    alias_index: AliasIndex,
    target_language: str = "fr",
) -> list[AuditFinding]:
    """Même entité traduite différemment : le terme de bible est absent de la traduction.

    Correspondance par `qa.term_check` (frontières de mots + flexions selon le
    profil de langue cible, jamais de sous-chaîne) ; les insertions parasites
    (bon terme présent + noyau résiduel hors de la forme décidée) sont signalées
    comme variantes.
    """
    decision_by_entity = {d.entity_id: d for d in bible.decisions}
    entity_by_id = {e.id: e for e in bible.entities}
    decided_forms = tuple(d.target_form for d in bible.decisions)
    aliases_by_entity: dict[str, list[str]] = {}
    for a in bible.aliases:
        aliases_by_entity.setdefault(a.entity_id, []).append(a.alias_form)
    findings: list[AuditFinding] = []
    for seg in segments:
        if seg.type not in TRANSLATED_TYPES:
            continue
        fr = translations.get(seg.id)
        if fr is None:
            continue
        for entity_id in alias_index.entities_in(seg.source_text):
            decision = decision_by_entity.get(entity_id)
            if decision is None:
                continue
            entity = entity_by_id.get(entity_id)
            mode = term_check.mode_for(entity.type if entity is not None else None)
            if not term_check.term_present(
                decision.target_form, fr, mode, target_language=target_language
            ):
                findings.append(
                    AuditFinding(
                        kind="term_variant",
                        entity_id=entity_id,
                        segment_id=seg.id,
                        details=f"terme « {decision.target_form} » absent",
                    )
                )
                continue
            others = tuple(f for f in decided_forms if f != decision.target_form)
            strays = term_check.find_stray_forms(
                decision.target_form,
                fr,
                others,
                target_language=target_language,
                mode=mode,
                alias_forms=tuple(aliases_by_entity.get(entity_id, ())),
            )
            if strays:
                sample = ", ".join(s.core for s in strays[:3])
                findings.append(
                    AuditFinding(
                        kind="term_variant",
                        entity_id=entity_id,
                        segment_id=seg.id,
                        details=(
                            f"insertion parasite « {sample} » à côté de « {decision.target_form} »"
                        ),
                    )
                )
    return findings


def check_new_entities(
    segments: Sequence[Segment],
    bible: Bible,
    alias_index: AliasIndex,
    seen: set[str] | None = None,
) -> list[AuditFinding]:
    """Entités présentes dans le source mais sans décision de terminologie.

    `seen` (optionnel) partage la déduplication entre plusieurs lots de segments
    — une entité ne donne qu'un signalement sur toute l'œuvre.
    """
    decided = {d.entity_id for d in bible.decisions}
    entity_by_id = {e.id: e for e in bible.entities}
    findings: list[AuditFinding] = []
    if seen is None:
        seen = set()
    for seg in segments:
        for entity_id in alias_index.entities_in(seg.source_text):
            if entity_id in seen or entity_id in decided:
                continue
            seen.add(entity_id)
            ent = entity_by_id.get(entity_id)
            label = ent.canonical_form if ent is not None else entity_id
            findings.append(
                AuditFinding(
                    kind="new_entity",
                    entity_id=entity_id,
                    details=f"entité « {label} » sans décision",
                )
            )
    return findings


def check_tu_vous(
    segments: Sequence[Segment],
    translations: dict[str, str],
    bible: Bible,
    alias_index: AliasIndex,
    target_language: str = "fr",
) -> list[AuditFinding]:
    """Incohérences de vouvoiement par rapport à la matrice d'appel.

    Actif uniquement si le profil de langue cible définit des marqueurs.
    """
    profile = get_profile(target_language)
    if profile.politeness is None:
        return []
    markers = profile.politeness.markers
    entity_by_id = {e.id: e for e in bible.entities}
    findings: list[AuditFinding] = []
    for rule in bible.address_rules:
        present_in: list[str] = []
        for seg in segments:
            if seg.type not in TRANSLATED_TYPES:
                continue
            entities = alias_index.entities_in(seg.source_text)
            if rule.entity_a in entities and rule.entity_b in entities:
                present_in.append(seg.id)
        if not present_in:
            continue
        fr_text = " ".join(translations.get(sid, "") for sid in present_in)
        has_tu = bool(markers.get("tu") and markers["tu"].search(fr_text))
        has_vous = bool(markers.get("vous") and markers["vous"].search(fr_text))
        a = entity_by_id.get(rule.entity_a)
        b = entity_by_id.get(rule.entity_b)
        label = f"{a.canonical_form if a else rule.entity_a}↔{b.canonical_form if b else rule.entity_b}"
        if rule.form == "tu" and has_vous and not has_tu:
            findings.append(
                AuditFinding(
                    kind="tu_vous", entity_id=rule.entity_a,
                    details=f"{label} : « vous » mais règle « tu »",
                )
            )
        elif rule.form == "vous" and has_tu and not has_vous:
            findings.append(
                AuditFinding(
                    kind="tu_vous", entity_id=rule.entity_a,
                    details=f"{label} : « tu » mais règle « vous »",
                )
            )
    return findings


async def audit_work(
    session: AsyncSession,
    work_id: str,
    bible: Bible,
    alias_index: AliasIndex,
    *,
    progress: ProgressFn | None = None,
    style_z: float | None = None,
    style_min_arcs: int | None = None,
) -> AuditResult:
    """Audit de cohérence déterministe sur l'ensemble des traductions finales de l'œuvre.

    `progress` (W6 fine) : un palier par chapitre pour les contrôles
    `variantes terminologiques` et `entités sans décision`, une phase simple
    pour `tu/vous`, puis un palier par chapitre pour `stylométrie` et une phase
    `dérive stylistique` — payload `{phase, current, total, message}`.

    `style_z` / `style_min_arcs` : seuils G-2 (défauts pré-enregistrés dans
    `audit/style.py`, surchargeables par les `Settings` de l'appelant).
    """
    target_language = "fr"
    work_row = await session.get(WorkRow, work_id)
    if work_row is not None:
        target_language = work_row.target_language

    segment_rows = (
        (
            await session.execute(
                select(Segment)
                .join(Chapter, Segment.chapter_id == Chapter.id)
                .where(Chapter.work_id == work_id)
            )
        )
        .scalars()
        .all()
    )
    segment_ids = [s.id for s in segment_rows]
    if not segment_ids:
        return AuditResult(work_id=work_id)

    translation_rows = await load_final_translation_rows(session, segment_ids)
    translations = {sid: value[1] for sid, value in translation_rows.items()}

    # Regroupement par chapitre (ordre d'index) : paliers de progression et
    # parcours déterministe, indépendant de l'ordre de la requête SQL.
    chapter_rows = (
        (
            await session.execute(
                select(Chapter.id, Chapter.index, Chapter.arc_id).where(
                    Chapter.work_id == work_id
                )
            )
        )
        .all()
    )
    index_by_id = {str(cid): int(idx) for cid, idx, _ in chapter_rows}
    arc_by_chapter = {str(cid): arc_id for cid, _, arc_id in chapter_rows}
    rows_by_chapter: dict[str, list[Segment]] = {}
    for seg in segment_rows:
        rows_by_chapter.setdefault(seg.chapter_id, []).append(seg)
    ordered_ids = [cid for cid, _ in sorted(index_by_id.items(), key=lambda t: t[1])]
    total = len(ordered_ids)

    findings: list[AuditFinding] = []
    await _report(progress, "variantes terminologiques", 0, total)
    for k, cid in enumerate(ordered_ids, start=1):
        findings.extend(
            check_term_variants(
                rows_by_chapter.get(cid, []), translations, bible, alias_index, target_language
            )
        )
        await _report(
            progress, "variantes terminologiques", k, total, f"chapitre {index_by_id[cid]}"
        )

    await _report(progress, "entités sans décision", 0, total)
    seen: set[str] = set()
    for k, cid in enumerate(ordered_ids, start=1):
        findings.extend(
            check_new_entities(rows_by_chapter.get(cid, []), bible, alias_index, seen=seen)
        )
        await _report(progress, "entités sans décision", k, total, f"chapitre {index_by_id[cid]}")

    await _report(progress, "tu/vous", 0, 1)
    findings.extend(check_tu_vous(segment_rows, translations, bible, alias_index, target_language))
    await _report(progress, "tu/vous", 1, 1)

    # G-2 : stylométrie déterministe par chapitre puis par arc, z-score borné.
    profile = get_profile(target_language)
    await _report(progress, "stylométrie", 0, total)
    chapter_metrics: dict[str, style.StyleMetrics] = {}
    for k, cid in enumerate(ordered_ids, start=1):
        chapter_metrics[cid] = style.chapter_style_metrics(
            rows_by_chapter.get(cid, []), translations, profile
        )
        await _report(progress, "stylométrie", k, total, f"chapitre {index_by_id[cid]}")

    arc_rows = (
        (await session.execute(select(ArcRow.id, ArcRow.index, ArcRow.name).where(ArcRow.work_id == work_id)))
        .all()
    )
    arcs_by_index: dict[int, style.ArcStyle] = {}
    for arc_id, arc_index, arc_name in arc_rows:
        metrics = style.StyleMetrics()
        for cid, c_arc in arc_by_chapter.items():
            if str(c_arc) == str(arc_id) and cid in chapter_metrics:
                metrics = metrics.merge(chapter_metrics[cid])
        if metrics.measured:
            arcs_by_index[int(arc_index)] = style.ArcStyle(
                index=int(arc_index), name=arc_name, metrics=metrics
            )
    await _report(progress, "dérive stylistique", 0, 1)
    drifts = style.detect_style_drift(
        [arcs_by_index[index] for index in sorted(arcs_by_index)],
        z_threshold=style.STYLE_DRIFT_Z if style_z is None else style_z,
        min_arcs=style.STYLE_DRIFT_MIN_ARCS if style_min_arcs is None else style_min_arcs,
    )
    findings.extend(style.style_drift_findings(drifts))
    await _report(progress, "dérive stylistique", 1, 1)

    return AuditResult(
        work_id=work_id,
        findings=findings,
        segments_checked=sum(1 for s in segment_rows if s.type in TRANSLATED_TYPES),
    )
