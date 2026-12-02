"""Mesure deterministe des collisions d'alias residuelles sur un corpus.

Aucun LLM, aucun juge. Le script lit la table d'alias *courante* (derniere
version par `(entity_id, alias_form)`) et les segments source d'une base
SQLite ou PostgreSQL, puis compte les collisions definies dans
`factory.evaluation.alias_collisions`.

Exemple SQLite :

    uv run python scripts/measure_alias_collisions.py \
        --db pilot.db --works wpilot wwitness \
        --json-out artifacts/prepass/2026-12-02-alias-collisions.json \
        --markdown-out artifacts/prepass/2026-12-02-alias-collisions.md

Exemple PostgreSQL jetable (les memes lignes pilote sont d'abord copiees) :

    uv run python scripts/measure_alias_collisions.py \
        --db postgresql+psycopg://factory:factory@127.0.0.1:55433/factory \
        --load-from pilot.db --works wpilot wwitness \
        --markdown-out artifacts/prepass/2026-12-02-alias-collisions-pg.md

Le mode SQLite est ouvert en lecture seule ; la mesure PostgreSQL ouvre une
transaction `READ ONLY` : la mesure ne modifie jamais la base mesuree. Le
chargement `--load-from` ecrit uniquement dans la base cible (jetable) et
purge d'abord les six tables copiees pour rester idempotent. Les artefacts ne
contiennent que des comptes, des IDs, des positions et des formes d'alias
courtes (echappees ASCII) ; aucun texte de segment n'est ecrit.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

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


def _is_postgres(raw: str) -> bool:
    return raw.startswith(
        (
            "postgres://",
            "postgresql://",
            "postgresql+psycopg://",
            "postgresql+psycopg2://",
        )
    )


def _postgres_url(raw: str) -> str:
    """Force le pilote psycopg 3, seul present dans les dependances du projet."""

    if raw.startswith("postgres://"):
        return "postgresql+psycopg://" + raw[len("postgres://") :]
    for prefix in ("postgresql://", "postgresql+psycopg2://"):
        if raw.startswith(prefix):
            return "postgresql+psycopg://" + raw[len(prefix) :]
    return raw


def _redacted_database(raw: str) -> str:
    """URL de base sans identifiants, pour les artefacts et la sortie standard."""

    from sqlalchemy.engine import make_url

    try:
        return make_url(raw).render_as_string(hide_password=True)
    except Exception:  # pragma: no cover - defensive, never log the raw URL
        return "<database>"


def copy_sqlite_to_database(source: Path, target_url: str) -> dict[str, int]:
    """Copie les lignes pilote d'une base SQLite vers la base cible.

    Seules les tables utiles a la mesure sont copiees (oeuvres, arcs, chapitres,
    segments, entites, alias). La purge et l'insertion forment **une seule
    transaction** : une erreur d'insertion annule tout, jamais de chargement
    partiel. L'ordre de purge suit l'inverse des FK. Le schema cible suit les
    modeles ORM courants : les colonnes absentes de la source (migrations
    posterieures) gardent leur valeur par defaut. Aucun texte n'est imprime.
    """

    from sqlalchemy import MetaData, Table, create_engine, delete, select

    from factory.db.orm import Alias, Arc, Chapter, Entity, Segment, Work

    if not source.exists():
        raise SystemExit(f"database not found: {source}")
    tables = [
        Work.__table__,
        Arc.__table__,
        Chapter.__table__,
        Segment.__table__,
        Entity.__table__,
        Alias.__table__,
    ]
    source_engine = create_engine(f"sqlite:///{source.resolve().as_posix()}", future=True)
    target_engine = create_engine(_postgres_url(target_url), future=True)
    counts: dict[str, int] = {}
    try:
        # DDL hors transaction de donnees : `create_all` est idempotent et ne
        # purge rien. La purge + insertion ci-dessous restent atomiques.
        with target_engine.begin() as conn:
            tables[0].metadata.create_all(conn, tables=tables)
        metadata = MetaData()
        with source_engine.connect() as src, target_engine.begin() as dst:
            for table in reversed(tables):
                dst.execute(delete(table))
            for table in tables:
                source_table = Table(table.name, metadata, autoload_with=src)
                target_columns = {column.name for column in table.columns}
                rows = [
                    {key: value for key, value in mapping.items() if key in target_columns}
                    for mapping in src.execute(select(source_table)).mappings()
                ]
                if rows:
                    dst.execute(table.insert(), rows)
                counts[table.name] = len(rows)
    finally:
        source_engine.dispose()
        target_engine.dispose()
    return counts


def _measure_engine(conn: Any, works: list[str]) -> dict[str, WorkCollisionReport]:
    """Mesure via une connexion SQLAlchemy (PostgreSQL, lecture seule)."""

    from sqlalchemy import bindparam, text

    if not works:
        return {}
    found_statement = text("select id from works where id in :ids").bindparams(
        bindparam("ids", expanding=True)
    )
    found = {row[0] for row in conn.execute(found_statement, {"ids": works})}
    missing = sorted(set(works) - found)
    if missing:
        raise SystemExit("missing works: " + ", ".join(missing))

    reports: dict[str, WorkCollisionReport] = {}
    for work_id in works:
        source_language = conn.execute(
            text("select source_language from works where id = :work_id"),
            {"work_id": work_id},
        ).scalar_one()
        canonical_forms = [
            row[0]
            for row in conn.execute(
                text("select canonical_form from entities where work_id = :work_id"),
                {"work_id": work_id},
            )
            if row[0]
        ]
        alias_rows = conn.execute(
            text(
                "select a.entity_id, a.alias_form, a.version, coalesce(a.auteur, ''), a.id "
                "from aliases a join entities e on e.id = a.entity_id "
                "where e.work_id = :work_id "
                "order by a.entity_id, a.alias_form, a.version, a.id"
            ),
            {"work_id": work_id},
        ).all()
        alias_forms = {form for form, _entity_id in current_alias_rows(alias_rows)}
        canonical_not_in_aliases = sum(
            1 for form in canonical_forms if form not in alias_forms
        )
        segments = conn.execute(
            text(
                'select s.id, ch."index", s.source_text '
                "from segments s join chapters ch on ch.id = s.chapter_id "
                'where ch.work_id = :work_id order by ch."index", s."index"'
            ),
            {"work_id": work_id},
        ).all()
        reports[work_id] = measure_work(
            work_id=work_id,
            source_language=source_language,
            entities=len(canonical_forms),
            alias_rows=alias_rows,
            segments=segments,
            canonical_forms_not_in_aliases=canonical_not_in_aliases,
        )
    return reports


def measure_postgres(url: str, works: list[str]) -> dict[str, WorkCollisionReport]:
    """Mesure une base PostgreSQL dans une transaction explicitement READ ONLY."""

    from sqlalchemy import create_engine

    engine = create_engine(_postgres_url(url), future=True)
    try:
        with engine.connect() as conn:
            conn.exec_driver_sql("SET TRANSACTION READ ONLY")
            reports = _measure_engine(conn, works)
            conn.rollback()
            return reports
    finally:
        engine.dispose()


def _reports_fingerprint(reports: dict[str, WorkCollisionReport]) -> str:
    """Empreinte deterministe des comptes/IDs mesures (aucun texte de segment)."""

    canonical = {
        work_id: {
            "source_language": report.source_language,
            "entities": report.entities,
            "alias_rows": report.alias_rows,
            "distinct_forms": report.distinct_forms,
            "canonical_forms_not_in_aliases": report.canonical_forms_not_in_aliases,
            "segments": report.segments,
            "ambiguous_occurrences": dict(sorted(report.ambiguous_occurrences.items())),
            "table_collisions": [
                [collision.form, list(collision.entity_ids)]
                for collision in report.table_collisions
            ],
            "span_collisions": [
                [
                    collision.segment_id,
                    collision.chapter_index,
                    collision.start,
                    collision.end,
                    collision.form,
                    list(collision.entity_ids),
                ]
                for collision in report.span_collisions
            ],
        }
        for work_id, report in reports.items()
    }
    encoded = json.dumps(canonical, ensure_ascii=True, sort_keys=True).encode("ascii")
    return hashlib.sha256(encoded).hexdigest()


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
    *,
    engine: str = "SQLite",
    digest_label: str = "database_sha256",
) -> dict[str, object]:
    return {
        "generated_at": generated,
        "database": database,
        "database_engine": engine,
        digest_label: database_sha256,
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
    *,
    engine: str = "SQLite",
    digest_label: str = "Database sha256",
) -> str:
    lines = [
        "# Residual alias collisions - deterministic measurement",
        "",
        f"- Written (UTC): {generated}",
        f"- Database: {database}",
        f"- Database engine: {engine}",
        f"- {digest_label}: {database_sha256}",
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
        "| Work | Source | Entities | Current alias rows | Distinct forms | "
        "Canonical not in aliases | Segments | Table collisions | Span collisions | Verdict |",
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
        "- The current alias table is not date-filtered by chapter. Using the whole",
        "  table can only over-report collisions, so a zero result is robust.",
        "- The alias table is the source-side matching table, not the target-form",
        "  nomenclature table. Target-form collisions are a different metric (A-8/N3).",
        "- The same frozen definition and read-only queries apply to SQLite and",
        "  PostgreSQL; the engine is named in the header above.",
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
    parser.add_argument(
        "--db",
        default=DEFAULT_DB,
        help="SQLite file path, sqlite URL, or PostgreSQL URL",
    )
    parser.add_argument(
        "--load-from",
        help="SQLite pilot copy to load into a PostgreSQL target before measuring",
    )
    parser.add_argument("--works", nargs="+", default=list(DEFAULT_WORKS))
    parser.add_argument("--json-out")
    parser.add_argument("--markdown-out")
    args = parser.parse_args()

    generated = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    if _is_postgres(args.db):
        target_url = _postgres_url(args.db)
        database = _redacted_database(args.db)
        if args.load_from:
            source = _db_path(args.load_from)
            counts = copy_sqlite_to_database(source, target_url)
            print(
                "loaded "
                + ", ".join(f"{name}={count}" for name, count in counts.items())
            )
        reports = measure_postgres(target_url, args.works)
        database_sha256 = _reports_fingerprint(reports)
        engine = "PostgreSQL"
        digest_label = "Measured-data fingerprint (sha256)"
    else:
        if args.load_from:
            raise SystemExit("--load-from requires a PostgreSQL --db URL")
        path = _db_path(args.db)
        conn = _connect(path)
        try:
            reports = measure(conn, args.works)
        finally:
            conn.close()
        database = path.name
        database_sha256 = _sha256(path)
        engine = "SQLite"
        digest_label = "Database sha256"

    for work_id, report in sorted(reports.items()):
        print(
            f"{work_id}: {report.entities} entities, {report.alias_rows} current alias rows, "
            f"{report.distinct_forms} distinct forms, "
            f"{report.canonical_forms_not_in_aliases} canonical forms not in aliases, "
            f"{report.segments} segments, table_collisions={report.table_collision_count}, "
            f"span_collisions={report.span_collision_count}"
        )

    payload = _json_payload(
        reports,
        database,
        database_sha256,
        generated,
        engine=engine,
        digest_label="database_sha256" if engine == "SQLite" else "data_fingerprint",
    )
    if args.json_out:
        _write(args.json_out, json.dumps(payload, ensure_ascii=True, indent=2, sort_keys=True) + "\n")
    if args.markdown_out:
        _write(
            args.markdown_out,
            _markdown_payload(
                reports,
                database,
                database_sha256,
                generated,
                engine=engine,
                digest_label=digest_label,
            ),
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
