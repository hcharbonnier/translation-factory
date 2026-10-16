"""Audit de cohérence par œuvre (M4) : contrôles déterministes, sans LLM.

Vérifie la cohérence terminologique sur l'ensemble des traductions finales :
variantes de terme (même entité traduite différemment), entités sans décision,
incohérences tu/vous. Résultats exploitables pour l'invalidation ciblée.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, field

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from factory.context.alias_index import AliasIndex
from factory.db.orm import Chapter, Segment, Translation
from factory.models.bible import Bible

FINAL_STATUSES = ("accepted", "flagged")
TRANSLATED_TYPES = {"dialogue", "narration", "poem", "system"}


@dataclass
class AuditFinding:
    kind: str  # term_variant | new_entity | tu_vous
    entity_id: str | None = None
    segment_id: str | None = None
    details: str = ""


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


def _normalize(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip().casefold()


def check_term_variants(
    segments: Sequence[Segment],
    translations: dict[str, str],
    bible: Bible,
    alias_index: AliasIndex,
) -> list[AuditFinding]:
    """Même entité traduite différemment : le terme de bible est absent de la traduction."""
    decision_by_entity = {d.entity_id: d for d in bible.decisions}
    findings: list[AuditFinding] = []
    for seg in segments:
        if seg.type not in TRANSLATED_TYPES:
            continue
        fr = translations.get(seg.id)
        if fr is None:
            continue
        fr_norm = _normalize(fr)
        for entity_id in alias_index.entities_in(seg.source_text):
            decision = decision_by_entity.get(entity_id)
            if decision is None:
                continue
            if _normalize(decision.traduction_fr) not in fr_norm:
                findings.append(
                    AuditFinding(
                        kind="term_variant",
                        entity_id=entity_id,
                        segment_id=seg.id,
                        details=f"terme « {decision.traduction_fr} » absent",
                    )
                )
    return findings


def check_new_entities(
    segments: Sequence[Segment],
    bible: Bible,
    alias_index: AliasIndex,
) -> list[AuditFinding]:
    """Entités présentes dans le source mais sans décision de terminologie."""
    decided = {d.entity_id for d in bible.decisions}
    entity_by_id = {e.id: e for e in bible.entities}
    findings: list[AuditFinding] = []
    seen: set[str] = set()
    for seg in segments:
        for entity_id in alias_index.entities_in(seg.source_text):
            if entity_id in seen or entity_id in decided:
                continue
            seen.add(entity_id)
            ent = entity_by_id.get(entity_id)
            label = ent.canonical_zh if ent is not None else entity_id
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
) -> list[AuditFinding]:
    """Incohérences tu/vous par rapport à la matrice d'appel."""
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
        has_tu = bool(re.search(r"\b(tu|te|toi|tes|t'\w+|ton|ta)\b", fr_text, re.IGNORECASE))
        has_vous = bool(re.search(r"\b(vous|votre|vos|vôtre)\b", fr_text, re.IGNORECASE))
        a = entity_by_id.get(rule.entity_a)
        b = entity_by_id.get(rule.entity_b)
        label = f"{a.canonical_zh if a else rule.entity_a}↔{b.canonical_zh if b else rule.entity_b}"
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
    session: AsyncSession, work_id: str, bible: Bible, alias_index: AliasIndex
) -> AuditResult:
    """Audit de cohérence déterministe sur l'ensemble des traductions finales de l'œuvre."""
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
    best: dict[str, tuple[int, str]] = {}
    for t in translation_rows:
        cur = best.get(t.segment_id)
        if cur is None or t.attempt > cur[0]:
            best[t.segment_id] = (t.attempt, t.texte)
    translations = {sid: v[1] for sid, v in best.items()}

    findings: list[AuditFinding] = []
    findings.extend(check_term_variants(segment_rows, translations, bible, alias_index))
    findings.extend(check_new_entities(segment_rows, bible, alias_index))
    findings.extend(check_tu_vous(segment_rows, translations, bible, alias_index))

    return AuditResult(
        work_id=work_id,
        findings=findings,
        segments_checked=sum(1 for s in segment_rows if s.type in TRANSLATED_TYPES),
    )
