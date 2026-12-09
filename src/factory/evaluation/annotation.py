"""V-16 - construction of the annotated game (J1, plan Appendix E.6): blind sheet + merge.

Two stages, **never mixed** (blind review, plan section 2.1):

1. `export_sheet` - **blind** annotation sheet: sample stratified by segment type
   (`dialogue` / `narration` / `poem` / `system`), **dev/test split fixed at
   export** (`sha256(chapter_id) mod 2`, before looking at any judge output),
   source + published translation and **nothing else**: no judge issue, no check,
   no machine verdict - the annotator cannot be biased. Deterministic sampling
   (rank by `sha256(segment_id)`), reproducible from one export to the next.
2. `merge_annotations` - merge of the human decisions (filled sheet) with the
   **actually persisted** machine output (judge issues/confidence, deterministic
   checks of the published row) in the exact format of
   `calibration.load_annotations`, in two files `dev` / `test` - the separation
   is that of the export, never re-decided at merge.

Sheet schema (JSONL, one line per segment):

    {"segment_id": "w1.c0001.p00001", "split": "dev", "segment_type": "dialogue",
     "source": "...", "target": "...", "human": null, "notes": null}

`human` (to be filled by the annotator) = `accepted` / `flagged` / `repair` - the
human decision per segment, same grid as the judge (MQM). `notes` is free
(working aid): it has no place in the `calibrate` schema and is **not** merged.
Any unknown column is **refused** at merge: never a machine verdict slipped into
a sheet supposed to be blind.

Only **published** rows (`accepted` / `flagged`, `persist.FINAL_STATUSES`) are
annotatable; a segment without a published row never enters the sheet.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from factory.db import persist
from factory.db.orm import Chapter, Segment, Translation
from factory.db.qa_payload import decode_qa_payload

#: Annotatable types: the sampling strata (AGENTS.md: dialogues, narration
#: (action/lore), poetry, system messages) - `author_note` excluded.
ANNOTATABLE_TYPES: tuple[str, ...] = ("dialogue", "narration", "poem", "system")

#: Allowed columns in the sheet: any other key is refused (blinding guard -
#: never a machine signal in the sheet).
SHEET_FIELDS: frozenset[str] = frozenset(
    {"segment_id", "split", "segment_type", "source", "target", "human", "notes"}
)

#: Accepted human decisions (common human/machine grid, plan section 7).
HUMAN_DECISIONS: frozenset[str] = frozenset({"accepted", "flagged", "repair"})


class AnnotationError(ValueError):
    """Unreadable sheet, invalid human decision or non-annotatable row."""


def split_for(chapter_id: str) -> Literal["dev", "test"]:
    """Dev/test split **per chapter**, fixed before any annotation.

    `sha256(chapter_id) mod 2`: deterministic, independent of any judge output,
    and uniform over chapters. The segments of a chapter go to the same fold
    (never an intra-chapter leak between dev and test).
    """
    digest = hashlib.sha256(chapter_id.encode("utf-8")).hexdigest()
    return "dev" if int(digest, 16) % 2 == 0 else "test"


def _rank(segment_id: str) -> str:
    """Deterministic sampling order (never an RNG: reproducible)."""
    return hashlib.sha256(segment_id.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class SheetRow:
    """Row of the annotation sheet (blind: no machine signal)."""

    segment_id: str
    split: Literal["dev", "test"]
    segment_type: str
    source: str
    target: str
    human: str | None = None
    notes: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "segment_id": self.segment_id,
            "split": self.split,
            "segment_type": self.segment_type,
            "source": self.source,
            "target": self.target,
            "human": self.human,
            "notes": self.notes,
        }


def write_sheet(rows: list[SheetRow], path: str | Path) -> Path:
    """Write the sheet as JSONL (UTF-8, one line per segment, LF)."""
    out = Path(path)
    out.parent.mkdir(parents=True, exist_ok=True)
    text = "".join(json.dumps(r.to_dict(), ensure_ascii=False) + "\n" for r in rows)
    out.write_text(text, encoding="utf-8", newline="\n")
    return out


def loads_sheet(text: str, *, source: str = "<texte>") -> list[SheetRow]:
    """Parse a JSONL sheet - **strict**: any unknown column is refused."""
    rows: list[SheetRow] = []
    for lineno, line in enumerate(text.splitlines(), 1):
        line = line.strip()
        if not line:
            continue
        try:
            raw = json.loads(line)
        except json.JSONDecodeError as exc:
            raise AnnotationError(f"{source}:{lineno} : ligne illisible ({exc})") from exc
        if not isinstance(raw, dict):
            raise AnnotationError(f"{source}:{lineno} : objet JSON attendu")
        unknown = set(raw) - SHEET_FIELDS
        if unknown:
            raise AnnotationError(
                f"{source}:{lineno} : colonne(s) inconnue(s) {sorted(unknown)} "
                "(la feuille reste aveugle : aucun signal machine)"
            )
        if "segment_id" not in raw:
            raise AnnotationError(f"{source}:{lineno} : segment_id absent")
        split = raw.get("split")
        if split not in ("dev", "test"):
            raise AnnotationError(f"{source}:{lineno} : split dev/test attendu (reçu {split!r})")
        human = raw.get("human")
        notes = raw.get("notes")
        if human is not None and not isinstance(human, str):
            raise AnnotationError(
                f"{source}:{lineno} : `human` chaîne ou null attendu (reçu {type(human).__name__})"
            )
        if notes is not None and not isinstance(notes, str):
            raise AnnotationError(
                f"{source}:{lineno} : `notes` chaîne ou null attendu (reçu {type(notes).__name__})"
            )
        rows.append(
            SheetRow(
                segment_id=str(raw["segment_id"]),
                split=split,
                segment_type=str(raw.get("segment_type", "")),
                source=str(raw.get("source", "")),
                target=str(raw.get("target", "")),
                human=human,
                notes=notes,
            )
        )
    return rows


def load_sheet(path: str | Path) -> list[SheetRow]:
    return loads_sheet(Path(path).read_text(encoding="utf-8"), source=str(path))


async def export_sheet(
    session: AsyncSession, work_id: str, sample_size: int = 60
) -> list[SheetRow]:
    """Blind sheet: deterministic stratified sample from the published rows.

    Strata = annotatable types present; draw **round by round** in each stratum
    (fixed type order, rank by `sha256(segment_id)`) until `sample_size` - each
    stratum stays represented. The dev/test split is fixed here (`split_for`),
    never re-decided later.
    """
    if sample_size < 1:
        raise AnnotationError(f"sample_size doit être >= 1 (reçu {sample_size})")
    rows = (
        (
            await session.execute(
                select(Segment, Translation, Chapter)
                .join(Translation, Translation.segment_id == Segment.id)
                .join(Chapter, Segment.chapter_id == Chapter.id)
                .where(Chapter.work_id == work_id)
                .where(Translation.status.in_(persist.FINAL_STATUSES))
                .where(Segment.type.in_(ANNOTATABLE_TYPES))
                .order_by(Segment.id, Translation.id)
            )
        )
        .all()
    )
    # A single published row per segment (invariant 9); when in doubt, the last wins.
    published: dict[str, tuple[Segment, Translation, Chapter]] = {
        seg.id: (seg, tr, ch) for seg, tr, ch in rows
    }
    strata: dict[str, list[tuple[Segment, Translation, Chapter]]] = {}
    for entry in published.values():
        strata.setdefault(entry[0].type, []).append(entry)
    for entries in strata.values():
        entries.sort(key=lambda e: _rank(e[0].id))

    ordered_types = [t for t in ANNOTATABLE_TYPES if t in strata]
    picked: list[tuple[Segment, Translation, Chapter]] = []
    index = 0
    while len(picked) < sample_size:
        progressed = False
        for seg_type in ordered_types:
            entries = strata[seg_type]
            if index < len(entries):
                picked.append(entries[index])
                progressed = True
                if len(picked) >= sample_size:
                    break
        if not progressed:
            break
        index += 1
    picked.sort(key=lambda e: e[0].id)
    return [
        SheetRow(
            segment_id=seg.id,
            split=split_for(ch.id),
            segment_type=seg.type,
            source=seg.source_text,
            target=tr.texte,
        )
        for seg, tr, ch in picked
    ]


async def merge_annotations(
    session: AsyncSession, work_id: str, rows: list[SheetRow]
) -> dict[str, list[dict[str, Any]]]:
    """Merge the filled sheet with the persisted machine output -> `calibrate` format.

    Returns the JSONL rows per fold (`dev` / `test`):
    `{"segment_id", "human", "issues", "confidence", "notes", "checks"}` - the
    exact schema of `calibration.load_annotations`. QA is resolved by
    `persist.qa_rows_for_translation` (BF-10: one pair per window, anchored on
    the first published row, resolved by `context_hash`), then restricted to the
    **segment** (B-3): its own judge issues, the checks that concern it (named
    suspects or whole window), the confidence and notes of the shared envelope,
    and - V-8 - its per-pass votes (`issue_keys` restricted to the segment,
    `None` for a pre-V-8a pass: never assumed).
    Rows without `human` are ignored (counted by the caller via `len`); an
    out-of-grid decision, a fold contradicted by `sha256(chapter_id) mod 2` or a
    published text different from the sheet (republication between export and
    merge) is refused (never a re-split or re-pairing at merge). The sheet
    `notes` field (human aid) has no place in the schema and is not merged - it
    is the **judge** `notes` that carries this field.
    """
    segment_ids = [r.segment_id for r in rows if r.human]
    by_id = {r.segment_id: r for r in rows if r.human}
    if not segment_ids:
        raise AnnotationError("feuille sans décision humaine (colonne `human` vide)")
    db_rows = (
        (
            await session.execute(
                select(Segment, Translation, Chapter)
                .join(Translation, Translation.segment_id == Segment.id)
                .join(Chapter, Segment.chapter_id == Chapter.id)
                .where(Chapter.work_id == work_id)
                .where(Segment.id.in_(segment_ids))
                .where(Translation.status.in_(persist.FINAL_STATUSES))
                .order_by(Segment.id, Translation.id)
            )
        )
        .all()
    )
    published: dict[str, tuple[Segment, Translation, Chapter]] = {
        seg.id: (seg, tr, ch) for seg, tr, ch in db_rows
    }
    result: dict[str, list[dict[str, Any]]] = {"dev": [], "test": []}
    for segment_id in sorted(by_id):
        row = by_id[segment_id]
        if row.human not in HUMAN_DECISIONS:
            raise AnnotationError(
                f"{segment_id} : décision humaine invalide (reçu {row.human!r}, "
                f"attendu {sorted(HUMAN_DECISIONS)})"
            )
        entry = published.get(segment_id)
        if entry is None:
            raise AnnotationError(
                f"{segment_id} : aucune ligne publiée (accepted/flagged) — non annotable"
            )
        seg, tr, ch = entry
        expected = split_for(ch.id)
        if row.split != expected:
            raise AnnotationError(
                f"{segment_id} : pli {row.split!r} contredit par le découpage d'export "
                f"({expected}) — jamais de re-découpage à la fusion"
            )
        if tr.texte != row.target:
            raise AnnotationError(
                f"{segment_id} : la traduction publiée a changé depuis l'export "
                "(texte différent de la feuille) — ré-exporter la feuille, "
                "jamais de ré-appariement à la fusion"
            )
        qa_rows = await persist.qa_rows_for_translation(session, tr)
        issues: list[dict[str, Any]] = []
        confidence = 0.0
        judge_notes: str | None = None
        checks: list[dict[str, Any]] = []
        passes: list[dict[str, Any]] = []
        for qa in qa_rows:
            payload = decode_qa_payload(qa.checks)
            if qa.kind == "judge" and isinstance(payload, dict):
                # B-3: the issues of the window envelope are restricted to those
                # localized on this segment - "its own issues". An issue without
                # `segment_id` (old payload) applies to the whole window and is
                # kept, like a check without a named suspect.
                # Confidence and notes remain those of the envelope.
                issues = [
                    issue
                    for issue in (payload.get("issues") or [])
                    if not issue.get("segment_id")
                    or issue["segment_id"] == segment_id
                ]
                confidence = float(payload.get("confidence") or 0.0)
                judge_notes = payload.get("notes")
                # V-8 (H14): per-pass votes, restricted to the segment (same B-3
                # scope: a key without `segment_id` applies to the whole window).
                # `issue_keys` absent = pre-V-8a pass: explicit `None`, never
                # assumed.
                passes = [
                    {
                        "batch_index": int(p.get("batch_index") or 0),
                        "issue_keys": (
                            [
                                list(key)
                                for key in (p.get("issue_keys") or [])
                                if len(key) == 3 and (not key[0] or key[0] == segment_id)
                            ]
                            if "issue_keys" in p
                            else None
                        ),
                    }
                    for p in (payload.get("passes") or [])
                ]
            elif qa.kind == "deterministic" and isinstance(payload, list):
                # Segment scope (B-3): a check that only suspects other segments
                # does not doubt this one; a check without a named suspect flags
                # the whole window and is kept.
                checks = [
                    check
                    for check in payload
                    if not check.get("segment_ids")
                    or segment_id in check["segment_ids"]
                ]
        result[row.split].append(
            {
                "segment_id": segment_id,
                "human": row.human,
                "issues": issues,
                "confidence": confidence,
                "notes": judge_notes,
                "checks": checks,
                "passes": passes,
            }
        )
    return result


def write_calibrate(
    merged: dict[str, list[dict[str, Any]]], output_dir: str | Path, name: str
) -> tuple[Path, Path]:
    """Write `<name>.dev.jsonl` and `<name>.test.jsonl` (`calibrate` format)."""
    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    for split in ("dev", "test"):
        path = out / f"{name}.{split}.jsonl"
        text = "".join(
            json.dumps(row, ensure_ascii=False) + "\n" for row in merged.get(split, [])
        )
        path.write_text(text, encoding="utf-8", newline="\n")
        written.append(path)
    return written[0], written[1]


__all__ = [
    "ANNOTATABLE_TYPES",
    "AnnotationError",
    "HUMAN_DECISIONS",
    "SheetRow",
    "export_sheet",
    "load_sheet",
    "loads_sheet",
    "merge_annotations",
    "split_for",
    "write_calibrate",
    "write_sheet",
]
