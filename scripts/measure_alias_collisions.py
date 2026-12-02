"""Mesure deterministe des collisions d'alias residuelles sur un corpus.

Aucun LLM, aucun juge. Le script lit la table d'alias *courante* (derniere
version par `(entity_id, alias_form)`) et les segments source d'une base
SQLite, puis compte les collisions definies dans
`factory.evaluation.alias_collisions`.

Exemple :

    uv run python scripts/measure_alias_collisions.py \
        --db pilot.db --works wpilot wwitness \
        --json-out artifacts/prepass/2026-12-02-alias-collisions.json \
        --markdown-out artifacts/prepass/2026-12-02-alias-collisions.md

Le mode SQLite en lecture seule est impose : la mesure ne modifie jamais la
base. Les artefacts ne contiennent que des comptes, des IDs, des positions et
des formes d'alias courtes (echappees ASCII) ; aucun texte de segment n'est
ecrit.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

from factory.evaluation.alias_collisions import (
    WorkCollisionReport,
    current_alias_rows,
    measure_work,
)

DEFAULT_WORKS = ("wpilot", "wwitness")
DEFAULT_DB = "pilot.db"

DEFINITION = (
    "Table collision: one current alias form (latest version per (entity_id, "
    "alias_form)) is carried by two or more distinct entity ids in the same "
    "work. Span collision: in a source segment, the exact [start, end) span is "
    "claimed by two or more distinct entity ids. A form maps to one entity in a "
    "plain AliasIndex, so span collisions are the corpus occurrences of table "
    "collisions; both are reported separately. Matching uses runtime word "
    "boundaries (source profile or form script). Overlapping but non-identical "
    "spans are not collisions under this definition."
)


def _db_path(raw: str) -> Path:
    for prefix in ("sqlite+aiosqlite:///", "sqlite:///"):
        if raw.startswith(prefix):
            raw = raw[len(prefix) :]
            break
    else:
        if "://" in raw:
            raise SystemExit(
                "this deterministic measurement supports SQLite only; pass a .db path "
                "or a sqlite:// URL"
            )
    return Path(raw)


def _connect(path: Path) -> sqlite3.Connection:
    if not path.exists():
        raise SystemExit(f"database not found: {path}")
    return sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def measure(
    conn: sqlite3.Connection, works: list[str]
) -> dict[str, WorkCollisionReport]:
    if not works:
        return {}
    placeholders = ",".join("?" for _ in works)
    found = {
        row[0]
        for row in conn.execute(
            f"select id from works where id in ({placeholders})",
            works,
        )
    }
    missing = sorted(set(works) - found)
    if missing:
        raise SystemExit("missing works: " + ", ".join(missing))

    reports: dict[str, WorkCollisionReport] = {}
    for work_id in works:
        source_language = conn.execute(
            "select source_language from works where id = ?", (work_id,)
        ).fetchone()[0]
        canonical_forms = [
            row[0]
            for row in conn.execute(
                "select canonical_form from entities where work_id = ?", (work_id,)
            )
            if row[0]
        ]
        alias_rows = conn.execute(
            "select a.entity_id, a.alias_form, a.version, coalesce(a.auteur, ''), a.id "
            "from aliases a join entities e on e.id = a.entity_id "
            "where e.work_id = ? order by a.entity_id, a.alias_form, a.version, a.id",
            (work_id,),
        ).fetchall()
        alias_forms = {form for form, _entity_id in current_alias_rows(alias_rows)}
        canonical_not_in_aliases = sum(
            1 for form in canonical_forms if form not in alias_forms
        )
        segments = conn.execute(
            'select s.id, ch."index", s.source_text '
            "from segments s join chapters ch on ch.id = s.chapter_id "
            'where ch.work_id = ? order by ch."index", s."index"',
            (work_id,),
        ).fetchall()
        reports[work_id] = measure_work(
            work_id=work_id,
            source_language=source_language,
            entities=len(canonical_forms),
            alias_rows=alias_rows,
            segments=segments,
            canonical_forms_not_in_aliases=canonical_not_in_aliases,
        )
    return reports


def _ascii(value: str) -> str:
    return json.dumps(value, ensure_ascii=True)


def _json_payload(
    reports: dict[str, WorkCollisionReport],
    database: str,
    database_sha256: str,
    generated: str,
) -> dict[str, object]:
    return {
        "generated_at": generated,
        "database": database,
        "database_sha256": database_sha256,
        "definition": DEFINITION,
        "tool": "scripts/measure_alias_collisions.py",
        "works": {
            work_id: {
                "source_language": report.source_language,
                "entities": report.entities,
                "current_alias_rows": report.alias_rows,
                "distinct_forms": report.distinct_forms,
                "canonical_forms_not_in_aliases": report.canonical_forms_not_in_aliases,
                "segments": report.segments,
                "table_collision_count": report.table_collision_count,
                "span_collision_count": report.span_collision_count,
                "table_collisions": [
                    {
                        "form": collision.form,
                        "entity_ids": list(collision.entity_ids),
                    }
                    for collision in report.table_collisions
                ],
                "ambiguous_occurrences": dict(sorted(report.ambiguous_occurrences.items())),
                "span_collisions": [
                    {
                        "segment_id": collision.segment_id,
                        "chapter_index": collision.chapter_index,
                        "start": collision.start,
                        "end": collision.end,
                        "form": collision.form,
                        "entity_ids": list(collision.entity_ids),
                    }
                    for collision in report.span_collisions
                ],
            }
            for work_id, report in sorted(reports.items())
        },
    }


def _markdown_payload(
    reports: dict[str, WorkCollisionReport],
    database: str,
    database_sha256: str,
    generated: str,
) -> str:
    lines = [
        "# Residual alias collisions - deterministic measurement",
        "",
        f"- Written (UTC): {generated}",
        f"- Database: {database}",
        f"- Database sha256: {database_sha256}",
        "- Tool: `scripts/measure_alias_collisions.py`",
        "- Engine: Aho-Corasick over the current alias table, runtime word boundaries",
        "- LLM / judge: none",
        "",
        "## Claim under test",
        "",
        "CHECKLIST section 11 risk line: residual collisions = 0. Measured",
        "interpretation: residual alias collisions on the source-side alias table.",
        "",
        "## Definition (frozen before counting)",
        "",
        DEFINITION,
        "",
        "A work passes only when both counters are zero.",
        "",
        "## Summary",
        "",
        "| Work | Source | Entities | Current alias rows | Distinct forms | Canonical not in aliases | Segments | Table collisions | Span collisions | Verdict |",
        "|---|---|---|---:|---:|---:|---:|---:|---:|---|",
    ]
    for work_id, report in sorted(reports.items()):
        verdict = "PASS" if not report.has_collisions else "FAIL"
        lines.append(
            f"| {work_id} | {report.source_language} | {report.entities} | "
            f"{report.alias_rows} | {report.distinct_forms} | "
            f"{report.canonical_forms_not_in_aliases} | {report.segments} | "
            f"{report.table_collision_count} | {report.span_collision_count} | {verdict} |"
        )
    lines += ["", "## Decision", ""]
    failed = [work_id for work_id, report in reports.items() if report.has_collisions]
    if failed:
        lines.append(
            "FAIL: collisions found in " + ", ".join(sorted(failed)) + "."
        )
    else:
        lines.append(
            "PASS: zero table collisions and zero span collisions. The residual "
            "alias collision claim holds on the measured data."
        )
    lines += [
        "",
        "Target-form nomenclature collisions (A-8/N3) are a different metric and",
        "are not re-counted here.",
        "",
        "## Table collisions",
        "",
    ]
    table_total = sum(report.table_collision_count for report in reports.values())
    if table_total == 0:
        lines.append("None.")
    else:
        for work_id, report in sorted(reports.items()):
            for collision in report.table_collisions:
                lines.append(
                    f"- {work_id}: form {_ascii(collision.form)}, "
                    f"entity_ids: {', '.join(collision.entity_ids)}"
                )
    lines += ["", "## Span collisions", ""]
    span_total = sum(report.span_collision_count for report in reports.values())
    if span_total == 0:
        lines.append("None.")
    else:
        lines.append("First 50, in corpus order.")
        shown = 0
        for work_id, report in sorted(reports.items()):
            for collision in report.span_collisions:
                if shown >= 50:
                    break
                lines.append(
                    f"- {work_id} {collision.segment_id} chapter {collision.chapter_index} "
                    f"[{collision.start},{collision.end}) form {_ascii(collision.form)} "
                    f"entity_ids: {', '.join(collision.entity_ids)}"
                )
                shown += 1
    lines += [
        "",
        "## Limitations",
        "",
        "- Measured on the SQLite pilot copy; PostgreSQL was not exercised by this script.",
        "- The current alias table is not date-filtered by chapter. Using the whole",
        "  table can only over-report collisions, so a zero result is robust.",
        "- The alias table is the source-side matching table, not the target-form",
        "  nomenclature table. Target-form collisions are a different metric (A-8/N3).",
        "- No raw segment text is stored: only counts, ids, positions and short alias forms.",
        "",
    ]
    return "\n".join(lines)


def _write(path: str, text: str) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="ascii", newline="\n")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", default=DEFAULT_DB, help="SQLite file path or sqlite URL")
    parser.add_argument("--works", nargs="+", default=list(DEFAULT_WORKS))
    parser.add_argument("--json-out")
    parser.add_argument("--markdown-out")
    args = parser.parse_args()

    path = _db_path(args.db)
    generated = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    conn = _connect(path)
    try:
        reports = measure(conn, args.works)
    finally:
        conn.close()

    for work_id, report in sorted(reports.items()):
        print(
            f"{work_id}: {report.entities} entities, {report.alias_rows} current alias rows, "
            f"{report.distinct_forms} distinct forms, "
            f"{report.canonical_forms_not_in_aliases} canonical forms not in aliases, "
            f"{report.segments} segments, table_collisions={report.table_collision_count}, "
            f"span_collisions={report.span_collision_count}"
        )

    database_sha256 = _sha256(path)
    payload = _json_payload(reports, path.name, database_sha256, generated)
    if args.json_out:
        _write(args.json_out, json.dumps(payload, ensure_ascii=True, indent=2, sort_keys=True) + "\n")
    if args.markdown_out:
        _write(
            args.markdown_out,
            _markdown_payload(reports, path.name, database_sha256, generated),
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
