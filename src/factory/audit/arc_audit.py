"""Audit de cohérence par œuvre (M4) : contrôles déterministes, sans LLM.

Vérifie la cohérence terminologique sur l'ensemble des traductions finales :
variantes de terme (même entité traduite différemment), entités sans décision,
incohérences tu/vous. Résultats exploitables pour l'invalidation ciblée : la
boucle fermée (`closed_loop.py`, G-1) rouvre les écarts `blocking` localisés.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from factory.context.alias_index import AliasIndex
from factory.db.orm import Chapter, Segment, Translation
from factory.db.orm import Work as WorkRow
from factory.languages import get_profile
from factory.models.bible import Bible
from factory.qa import term_check

FINAL_STATUSES = ("accepted", "flagged")
TRANSLATED_TYPES = {"dialogue", "narration", "poem", "system", "title"}

#: Gravité d'un signalement (G-4) : seuls les `blocking` rouvrent une
#: traduction ciblée (`audit/closed_loop.py`) ; les `warning` sont rapportés
#: sans réécriture. Une entité sans décision ne peut pas être corrigée par une
#: re-traduction (il manque une décision de bible) : elle reste `warning`.
FINDING_SEVERITY: dict[str, str] = {
    "term_variant": "blocking",
    "tu_vous": "blocking",
    "new_entity": "warning",
}
BLOCKING = "blocking"
WARNING = "warning"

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


@dataclass
class AuditFinding:
    kind: str  # term_variant | new_entity | tu_vous (| style_drift, G-2)
    entity_id: str | None = None
    segment_id: str | None = None
    details: str = ""

    @property
    def severity(self) -> str:
        """`blocking` (rouvre une traduction) ou `warning` (rapporté, G-4)."""
        return FINDING_SEVERITY.get(self.kind, WARNING)

    @property
    def blocking(self) -> bool:
        return self.severity == BLOCKING


@dataclass
class AuditResult:
    work_id: str
    findings: list[AuditFinding] = field(default_factory=list)
    segments_checked: int = 0

    @property
    def term_variants(self) -> list[AuditFinding]:
        return [f for f in self.findings if f.kind == "term_variant"]

    @property
    def new_entities(self) -> list[AuditFinding]:
        return [f for f in self.findings if f.kind == "new_entity"]

    @property
    def tu_vous_issues(self) -> list[AuditFinding]:
        return [f for f in self.findings if f.kind == "tu_vous"]

    def blocking_findings(self) -> list[AuditFinding]:
        return [f for f in self.findings if f.blocking]

    def blocking_targets(self) -> list[str]:
        """Segments à rouvrir : IDs stables triés, jamais de texte brut (inv. 1).

        Un signalement `blocking` sans segment (agrégat, ex. tu/vous d'arc) ne
        cible rien : il est rapporté, la correction ciblée attend G-3.
        """
        return sorted({f.segment_id for f in self.findings if f.blocking and f.segment_id})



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
) -> AuditResult:
    """Audit de cohérence déterministe sur l'ensemble des traductions finales de l'œuvre.

    `progress` (W6 fine) : un palier par chapitre pour les contrôles
    `variantes terminologiques` et `entités sans décision`, une phase simple
    pour `tu/vous` — payload `{phase, current, total, message}`.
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

    translation_rows = (
        (
            await session.execute(
                select(Translation).where(
                    Translation.segment_id.in_(segment_ids),
                    Translation.status.in_(FINAL_STATUSES),
                )
            )
        )
        .scalars()
        .all()
    )
    best: dict[str, tuple[int, int, str]] = {}
    for t in translation_rows:
        # Tie-break `(attempt, id)` : même règle que le pipeline et l'export —
        # deux tentatives de même numéro ne se départagent jamais par l'ordre
        # de la requête SQL (déterminisme de l'audit).
        key = (t.attempt, t.id)
        cur = best.get(t.segment_id)
        if cur is None or key > (cur[0], cur[1]):
            best[t.segment_id] = (t.attempt, t.id, t.texte)
    translations = {sid: v[2] for sid, v in best.items()}

    # Regroupement par chapitre (ordre d'index) : paliers de progression et
    # parcours déterministe, indépendant de l'ordre de la requête SQL.
    chapter_rows = (
        (await session.execute(select(Chapter.id, Chapter.index).where(Chapter.work_id == work_id)))
        .all()
    )
    index_by_id = {str(cid): int(idx) for cid, idx in chapter_rows}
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

    return AuditResult(
        work_id=work_id,
        findings=findings,
        segments_checked=sum(1 for s in segment_rows if s.type in TRANSLATED_TYPES),
    )
