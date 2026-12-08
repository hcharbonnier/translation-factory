"""Inherited-glossary export (J12/S12.2).

Read-only projection of a work's bible decisions. The projection contains the
work's own decisions plus the inherited ones, which are the rows copied by
``factory.bible.inherit.inherit_bible`` with ``auteur="inherited"`` and a
provenance (``origin_work_id`` / ``origin_ref_id``). In a sequel chain the
provenance points at the ultimate origin work, so exporting a later tome does
not need to walk the chain again.

The export is deterministic and has no translation impact: it only issues
SELECTs, never writes a row, and no hash input is derived from it. Ordering is
``(source form, entity id, target form)`` so two runs over the same state
produce byte-identical JSON and CSV.
"""

from __future__ import annotations

import csv
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from factory.db import persist
from factory.db.orm import Work as WorkRow
from factory.languages import get_profile
from factory.models.bible import Bible

#: Author marker of a row materialized by series inheritance.
INHERITED_AUTHOR = "inherited"

#: Version of the exported JSON/CSV schema (independent of the pipeline).
SCHEMA_VERSION = 1

_CSV_FIELDS = (
    "source_form",
    "target_form",
    "entity_id",
    "entity_type",
    "strategie",
    "auteur",
    "inherited",
    "origin_work_id",
    "origin_ref_id",
)


@dataclass(frozen=True)
class GlossaryEntry:
    """One glossary line: a source term and the target form fixed by the bible."""

    source_form: str
    target_form: str
    entity_id: str
    entity_type: str
    strategie: str | None
    auteur: str
    inherited: bool
    origin_work_id: str | None
    origin_ref_id: str | None

    def as_dict(self) -> dict[str, Any]:
        return {
            "source_form": self.source_form,
            "target_form": self.target_form,
            "entity_id": self.entity_id,
            "entity_type": self.entity_type,
            "strategie": self.strategie,
            "auteur": self.auteur,
            "inherited": self.inherited,
            "origin_work_id": self.origin_work_id,
            "origin_ref_id": self.origin_ref_id,
        }


@dataclass(frozen=True)
class GlossaryExport:
    """Deterministic glossary projection for one work."""

    work_id: str
    source_language: str
    target_language: str
    label: str
    entries: tuple[GlossaryEntry, ...]

    @property
    def own_count(self) -> int:
        return sum(1 for entry in self.entries if not entry.inherited)

    @property
    def inherited_count(self) -> int:
        return sum(1 for entry in self.entries if entry.inherited)

    def as_dict(self) -> dict[str, Any]:
        return {
            "schema_version": SCHEMA_VERSION,
            "work_id": self.work_id,
            "source_language": self.source_language,
            "target_language": self.target_language,
            "label": self.label,
            "entry_count": len(self.entries),
            "own_count": self.own_count,
            "inherited_count": self.inherited_count,
            "entries": [entry.as_dict() for entry in self.entries],
        }


def _entries_from_bible(bible: Bible) -> tuple[GlossaryEntry, ...]:
    entity_by_id = {entity.id: entity for entity in bible.entities}
    entries: list[GlossaryEntry] = []
    for decision in bible.decisions:
        entity = entity_by_id.get(decision.entity_id)
        entries.append(
            GlossaryEntry(
                source_form=entity.canonical_form if entity is not None else decision.entity_id,
                target_form=decision.target_form,
                entity_id=decision.entity_id,
                entity_type=entity.type.value if entity is not None else "",
                strategie=decision.strategie,
                auteur=decision.auteur,
                inherited=decision.auteur == INHERITED_AUTHOR,
                origin_work_id=decision.origin_work_id,
                origin_ref_id=decision.origin_ref_id,
            )
        )
    entries.sort(key=lambda entry: (entry.source_form, entry.entity_id, entry.target_form))
    return tuple(entries)


async def build_glossary(session: AsyncSession, work_id: str) -> GlossaryExport:
    """Project the work's bible into a glossary (local plus inherited entries).

    Read-only: the session is only used for SELECTs. Raises ``ValueError`` when
    the work does not exist.
    """
    work = await session.get(WorkRow, work_id)
    if work is None:
        raise ValueError(f"work not found: {work_id}")
    bible = await persist.load_bible_terms(session, work_id)
    entries = _entries_from_bible(bible) if bible is not None else ()
    return GlossaryExport(
        work_id=work.id,
        source_language=work.source_language,
        target_language=work.target_language,
        label=get_profile(work.target_language).glossary_label or "Glossary",
        entries=entries,
    )


def write_glossary_json(export: GlossaryExport, path: str | Path) -> Path:
    """Write the glossary as UTF-8 JSON (sorted keys, trailing newline)."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(export.as_dict(), ensure_ascii=False, indent=2, sort_keys=True)
    target.write_text(payload + "\n", encoding="utf-8")
    return target


def _csv_value(value: Any) -> Any:
    if value is True:
        return "true"
    if value is False:
        return "false"
    if value is None:
        return ""
    return value


def write_glossary_csv(export: GlossaryExport, path: str | Path) -> Path:
    """Write the glossary as UTF-8 CSV with a fixed column order and LF endings."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=_CSV_FIELDS, lineterminator="\n")
        writer.writeheader()
        for entry in export.entries:
            row = entry.as_dict()
            writer.writerow({field: _csv_value(row[field]) for field in _CSV_FIELDS})
    return target
