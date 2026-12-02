"""Metriques deterministes d'ablation, sans juge et sans appel LLM.

Le module lit une base SQLite **en lecture seule** et fige les mesures deja
persistees : volumes (oeuvres, chapitres, segments), traductions finales,
ratios de longueur, resultats des controles deterministes, reprises et usage
LLM (jetons, cout, latence) tel qu'enregistre dans ``llm_calls``.

Aucune donnee n'est inventee. Un etat sans base archivee n'est pas mesure : le
campagne marque la ligne ``NOT AVAILABLE`` avec la preuve consultee. Les runs
d'une base peuvent avoir ete accumules sur plusieurs etats de code ; le module
expose donc la provenance (``runs.git_commit``, versions de prompt et de
bible) et ne pretend jamais qu'une base egale un SHA documente.

Determinisme : toutes les agregations sont triees, les traductions finales
choisies par ``attempt`` puis ``id`` decroissants, aucun horodatage courant
n'entre dans le document.
"""

from __future__ import annotations

import hashlib
import json
import math
import sqlite3
from pathlib import Path
from typing import Any

from factory.languages import get_profile
from factory.qa.deterministic import RATIO_BOUNDS

SCHEMA = "ablation-deterministic"
SCHEMA_VERSION = 1

#: Bornes statiques du repli de ratio (meme valeur que ``qa.deterministic``).
_DEFAULT_RATIO = (0.5, 3.0)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _columns(conn: sqlite3.Connection, table: str) -> set[str]:
    try:
        return {str(row[1]) for row in conn.execute(f"PRAGMA table_info({table})")}
    except sqlite3.DatabaseError:
        return set()


def _double_json(raw: Any) -> Any:
    """Decode un document JSON eventuellement encode deux fois (``qa_results``)."""
    value = raw
    for _ in range(3):
        if not isinstance(value, str):
            return value
        text = value.strip()
        if not text:
            return None
        try:
            value = json.loads(text)
        except json.JSONDecodeError:
            return None
    return value


def _percentile(values: list[int], fraction: float) -> int:
    if not values:
        return 0
    ordered = sorted(values)
    rank = max(1, math.ceil(fraction * len(ordered)))
    return ordered[min(rank, len(ordered)) - 1]


def _median(values: list[float]) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    middle = len(ordered) // 2
    if len(ordered) % 2:
        return ordered[middle]
    return (ordered[middle - 1] + ordered[middle]) / 2.0


def _summary(values: list[float]) -> dict[str, Any]:
    if not values:
        return {"n": 0, "mean": None, "median": None, "p10": None, "p90": None}
    ordered = sorted(values)
    p10 = ordered[max(0, math.ceil(0.10 * len(ordered)) - 1)]
    p90 = ordered[max(0, math.ceil(0.90 * len(ordered)) - 1)]
    return {
        "n": len(values),
        "mean": round(sum(values) / len(values), 6),
        "median": round(_median(values), 6),
        "p10": round(p10, 6),
        "p90": round(p90, 6),
    }


def _ratio_bounds(
    source_language: str, target_language: str, segment_type: str
) -> tuple[float, float] | None:
    """Bornes de ratio par type pour une paire **calibree**, sinon ``None``.

    Les paires non calibrees utilisent une borne robuste par mediane de fenetre
    dans le controle QA ; elle n'est pas reproductible segment par segment sans
    la fenetre. On ne pretend donc pas mesurer leur conformite ici.
    """
    calibrated = RATIO_BOUNDS.get((source_language, target_language))
    if calibrated is None:
        return None
    return calibrated.get(segment_type, _DEFAULT_RATIO)


def _final_translations(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """Derniere traduction par segment (``attempt`` puis ``id`` decroissants)."""
    work_columns = _columns(conn, "works")
    work_source = "w.source_language" if "source_language" in work_columns else "'?'"
    work_target = "w.target_language" if "target_language" in work_columns else "'?'"
    sql = (
        "SELECT t.segment_id, t.attempt, t.status, t.model, t.prompt_version, "
        "t.texte, s.char_count, s.type, ch.work_id, "
        f"{work_source}, {work_target} "
        "FROM translations t "
        "JOIN segments s ON s.id = t.segment_id "
        "JOIN chapters ch ON ch.id = s.chapter_id "
        "JOIN works w ON w.id = ch.work_id "
        "ORDER BY t.segment_id, t.attempt DESC, t.id DESC"
    )
    latest: dict[str, dict[str, Any]] = {}
    for (
        segment_id,
        attempt,
        status,
        model,
        prompt_version,
        texte,
        source_chars,
        segment_type,
        work_id,
        source_language,
        target_language,
    ) in conn.execute(sql):
        if segment_id in latest:
            continue
        target_chars = len(texte or "")
        source_chars = int(source_chars or 0)
        profile = get_profile(source_language)
        ratio = (
            target_chars / source_chars
            if source_chars >= profile.ratio_min_source_chars and source_chars > 0
            else None
        )
        bounds = _ratio_bounds(source_language, target_language, str(segment_type))
        in_bounds = (
            None
            if ratio is None or bounds is None
            else bool(bounds[0] <= ratio <= bounds[1])
        )
        latest[segment_id] = {
            "segment_id": segment_id,
            "work_id": work_id,
            "source_language": source_language,
            "target_language": target_language,
            "segment_type": segment_type,
            "source_chars": source_chars,
            "target_chars": target_chars,
            "ratio": None if ratio is None else round(ratio, 6),
            "ratio_bounds": None
            if bounds is None
            else [round(bounds[0], 6), round(bounds[1], 6)],
            "ratio_in_bounds": in_bounds,
            "attempt": int(attempt or 0),
            "status": status,
            "model": model,
            "prompt_version": prompt_version,
        }
    return [latest[key] for key in sorted(latest)]


def _latest_qa(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """Dernier resultat deterministe par traduction (append-only, ``id`` max).

    Les bases anterieures a la migration 0021/0022 n'ont pas ``score_version``
    ni ``threshold_set`` : la colonne absente vaut ``None``, jamais une valeur
    inventee.
    """
    columns = _columns(conn, "qa_results")
    selected = ["id", "translation_id", "verdict", "checks", "score"]
    for optional in ("score_version", "threshold_set"):
        selected.append(optional if optional in columns else f"NULL AS {optional}")
    latest: dict[int, dict[str, Any]] = {}
    for row in conn.execute(
        f"SELECT {', '.join(selected)} FROM qa_results "
        "WHERE kind = 'deterministic' ORDER BY id"
    ):
        id_, translation_id, verdict, checks, score, score_version, threshold_set = row
        latest[int(translation_id)] = {
            "id": int(id_),
            "translation_id": int(translation_id),
            "verdict": verdict,
            "checks": _double_json(checks),
            "score": score,
            "score_version": score_version,
            "threshold_set": threshold_set,
        }
    return [latest[key] for key in sorted(latest)]


def _translation_segments(conn: sqlite3.Connection) -> dict[int, str]:
    return {
        int(translation_id): str(segment_id)
        for translation_id, segment_id in conn.execute(
            "SELECT id, segment_id FROM translations ORDER BY id"
        )
    }


def _deterministic_qa(conn: sqlite3.Connection) -> dict[str, Any]:
    rows = _latest_qa(conn)
    by_verdict: dict[str, int] = {}
    by_score_version: dict[str, int] = {}
    by_threshold_set: dict[str, int] = {}
    checks: dict[str, dict[str, Any]] = {}
    for row in rows:
        verdict = str(row["verdict"] or "none")
        by_verdict[verdict] = by_verdict.get(verdict, 0) + 1
        score_version = str(row["score_version"] or "none")
        by_score_version[score_version] = by_score_version.get(score_version, 0) + 1
        threshold_set = str(row["threshold_set"] or "none")
        by_threshold_set[threshold_set] = by_threshold_set.get(threshold_set, 0) + 1
        parsed = row["checks"]
        if not isinstance(parsed, list):
            continue
        for item in parsed:
            if not isinstance(item, dict):
                continue
            name = str(item.get("name"))
            entry = checks.setdefault(
                name,
                {"name": name, "passed": 0, "failed": 0, "severity": set(), "segments": set()},
            )
            if item.get("passed"):
                entry["passed"] += 1
            else:
                entry["failed"] += 1
            if item.get("severity"):
                entry["severity"].add(str(item["severity"]))
            segment_ids = item.get("segment_ids")
            if isinstance(segment_ids, list):
                entry["segments"].update(str(value) for value in segment_ids)
    return {
        "rows": len(rows),
        "by_verdict": dict(sorted(by_verdict.items())),
        "by_score_version": dict(sorted(by_score_version.items())),
        "by_threshold_set": dict(sorted(by_threshold_set.items())),
        "checks": [
            {
                "name": entry["name"],
                "passed": entry["passed"],
                "failed": entry["failed"],
                "severity": sorted(entry["severity"]),
                "segments": len(entry["segments"]),
            }
            for entry in sorted(checks.values(), key=lambda item: item["name"])
        ],
    }


def _llm_usage(conn: sqlite3.Connection) -> dict[str, Any]:
    latencies: dict[str, list[int]] = {}
    for role, latency in conn.execute(
        "SELECT role, latency_ms FROM llm_calls "
        "WHERE latency_ms IS NOT NULL ORDER BY role, id"
    ):
        latencies.setdefault(str(role), []).append(int(latency))

    def aggregate(where: str, params: tuple[Any, ...] = ()) -> list[tuple[Any, ...]]:
        return list(
            conn.execute(
                "SELECT role, count(*), coalesce(sum(input_tokens), 0), "
                "coalesce(sum(output_tokens), 0), coalesce(sum(reasoning_tokens), 0), "
                "coalesce(sum(cached_tokens), 0), coalesce(sum(cost_usd), 0.0), "
                "coalesce(sum(CASE WHEN cost_usd IS NOT NULL THEN 1 ELSE 0 END), 0), "
                "coalesce(sum(CASE WHEN cost_usd IS NULL THEN 1 ELSE 0 END), 0), "
                "coalesce(sum(CASE WHEN status <> 'ok' THEN 1 ELSE 0 END), 0) "
                f"FROM llm_calls {where} GROUP BY role ORDER BY role",
                params,
            )
        )

    def role_rows(rows: list[tuple[Any, ...]]) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for (
            role,
            calls,
            tin,
            tout,
            treason,
            tcached,
            cost,
            cost_recorded,
            cost_missing,
            errors,
        ) in rows:
            values = latencies.get(str(role), [])
            out.append(
                {
                    "role": str(role),
                    "calls": int(calls),
                    "input_tokens": int(tin),
                    "output_tokens": int(tout),
                    "reasoning_tokens": int(treason),
                    "cached_tokens": int(tcached),
                    "cost_usd": round(float(cost), 8),
                    "cost_recorded_calls": int(cost_recorded),
                    "cost_missing_calls": int(cost_missing),
                    "errors": int(errors),
                    "latency_recorded_calls": len(values),
                    "latency_ms_p50": _percentile(values, 0.50),
                    "latency_ms_p95": _percentile(values, 0.95),
                    "latency_ms_max": max(values) if values else 0,
                }
            )
        return out

    def totals(rows: list[dict[str, Any]]) -> dict[str, Any]:
        calls = sum(row["calls"] for row in rows)
        cost = sum(row["cost_usd"] for row in rows)
        cost_recorded = sum(row["cost_recorded_calls"] for row in rows)
        cost_missing = sum(row["cost_missing_calls"] for row in rows)
        values = [
            latency
            for row in rows
            for latency in latencies.get(str(row["role"]), [])
        ]
        return {
            "calls": calls,
            "input_tokens": sum(row["input_tokens"] for row in rows),
            "output_tokens": sum(row["output_tokens"] for row in rows),
            "reasoning_tokens": sum(row["reasoning_tokens"] for row in rows),
            "cached_tokens": sum(row["cached_tokens"] for row in rows),
            "cost_usd": round(cost, 8),
            "cost_recorded_calls": cost_recorded,
            "cost_missing_calls": cost_missing,
            "errors": sum(row["errors"] for row in rows),
            "cost_per_recorded_call_usd": round(cost / cost_recorded, 8)
            if cost_recorded
            else 0.0,
            "latency_recorded_calls": len(values),
            "latency_ms_p50": _percentile(values, 0.50),
            "latency_ms_p95": _percentile(values, 0.95),
            "latency_ms_max": max(values) if values else 0,
        }

    all_rows = role_rows(aggregate(""))
    non_judge = [row for row in all_rows if row["role"] != "judge"]
    judge = [row for row in all_rows if row["role"] == "judge"]

    by_run_role: list[dict[str, Any]] = []
    for row in conn.execute(
        "SELECT coalesce(run_id, 'none'), role, count(*), "
        "coalesce(sum(input_tokens), 0), coalesce(sum(output_tokens), 0), "
        "coalesce(sum(reasoning_tokens), 0), coalesce(sum(cached_tokens), 0), "
        "coalesce(sum(cost_usd), 0.0) "
        "FROM llm_calls GROUP BY run_id, role ORDER BY run_id, role"
    ):
        run_id, role, calls, tin, tout, treason, tcached, cost = row
        by_run_role.append(
            {
                "run_id": str(run_id),
                "role": str(role),
                "calls": int(calls),
                "input_tokens": int(tin),
                "output_tokens": int(tout),
                "reasoning_tokens": int(treason),
                "cached_tokens": int(tcached),
                "cost_usd": round(float(cost), 8),
            }
        )

    return {
        "by_role": all_rows,
        "by_run_role": by_run_role,
        "non_judge": totals(non_judge),
        "judge": totals(judge),
        "total": totals(all_rows),
    }


def _run_provenance(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    columns = _columns(conn, "runs")
    wanted = [
        "id",
        "started_at",
        "finished_at",
        "git_commit",
        "prompts_version",
        "bible_version",
        "config_version",
        "status",
    ]
    selected = [name for name in wanted if name in columns]
    if not selected:
        return []
    runs: list[dict[str, Any]] = []
    for row in conn.execute(f"SELECT {', '.join(selected)} FROM runs ORDER BY id"):
        record = {name: row[index] for index, name in enumerate(selected)}
        models = None
        if "models" in columns:
            raw = conn.execute(
                "SELECT models FROM runs WHERE id = ?", (record.get("id"),)
            ).fetchone()
            decoded = _double_json(raw[0]) if raw else None
            if isinstance(decoded, dict):
                models = {
                    str(role): (spec.get("model") if isinstance(spec, dict) else None)
                    for role, spec in sorted(decoded.items())
                }
        record["models"] = models
        runs.append(record)
    return runs


def collect_snapshot(
    db_path: Path, *, label: str, state_sha: str | None = None
) -> dict[str, Any]:
    """Fige les metriques deterministes d'une base SQLite (lecture seule)."""
    path = Path(db_path)
    uri = "file:" + path.resolve().as_posix() + "?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    try:
        tables = {
            str(row[0])
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name"
            )
        }
        required = {
            "works",
            "chapters",
            "segments",
            "translations",
            "qa_results",
            "llm_calls",
            "runs",
        }
        missing = sorted(required - tables)
        if missing:
            raise ValueError(f"base incomplete, tables manquantes : {missing}")

        totals = {
            table: int(conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0])
            for table in sorted(required)
        }

        works_columns = _columns(conn, "works")
        source_col = (
            "source_language" if "source_language" in works_columns else "'?'"
        )
        target_col = (
            "target_language" if "target_language" in works_columns else "'?'"
        )
        works = [
            {
                "id": str(work_id),
                "source_language": source_language,
                "target_language": target_language,
                "chapters": int(chapters),
                "segments": int(segments),
            }
            for work_id, source_language, target_language, chapters, segments in conn.execute(
                "SELECT w.id, "
                f"{source_col} AS source_language, {target_col} AS target_language, "
                "count(DISTINCT ch.id) AS chapters, count(seg.id) AS segments "
                "FROM works w "
                "LEFT JOIN chapters ch ON ch.work_id = w.id "
                "LEFT JOIN segments seg ON seg.chapter_id = ch.id "
                "GROUP BY w.id ORDER BY w.id"
            )
        ]

        final = _final_translations(conn)
        translation_columns = _columns(conn, "translations")
        statuses: dict[str, int] = {}
        models: dict[str, int] = {}
        prompts: dict[str, int] = {}
        for row in conn.execute(
            "SELECT coalesce(status, 'none'), coalesce(model, 'none'), "
            "coalesce(prompt_version, 'none'), count(*) FROM translations "
            "GROUP BY status, model, prompt_version ORDER BY status, model, prompt_version"
        ):
            status, model, prompt_version, count = row
            statuses[str(status)] = statuses.get(str(status), 0) + int(count)
            models[str(model)] = models.get(str(model), 0) + int(count)
            prompts[str(prompt_version)] = prompts.get(str(prompt_version), 0) + int(count)

        by_work_ratio: dict[str, list[float]] = {}
        by_language_ratio: dict[str, list[float]] = {}
        overall_ratio: list[float] = []
        in_bounds: dict[str, int] = {}
        for row in final:
            ratio = row["ratio"]
            if ratio is None:
                continue
            by_work_ratio.setdefault(str(row["work_id"]), []).append(float(ratio))
            by_language_ratio.setdefault(
                str(row["source_language"]), []
            ).append(float(ratio))
            overall_ratio.append(float(ratio))
            key = str(row["work_id"])
            in_bounds.setdefault(key, 0)
            if row["ratio_in_bounds"]:
                in_bounds[key] += 1

        length_ratio = {
            "by_work": [
                {
                    "work_id": work_id,
                    "n": len(values),
                    **_summary(values),
                    "in_bounds": in_bounds.get(work_id, 0),
                }
                for work_id, values in sorted(by_work_ratio.items())
            ],
            "by_source_language": {
                language: _summary(values)
                for language, values in sorted(by_language_ratio.items())
            },
            "overall": _summary(overall_ratio),
        }

        qa = _deterministic_qa(conn)
        segment_total = totals["segments"]
        translated_segments = len(final)
        attempt_distribution: dict[str, int] = {}
        segments_retried = 0
        for row in final:
            attempt = int(row["attempt"])
            attempt_distribution[str(attempt)] = (
                attempt_distribution.get(str(attempt), 0) + 1
            )
            if attempt > 1:
                segments_retried += 1
        snapshot = {
            "schema": SCHEMA,
            "schema_version": SCHEMA_VERSION,
            "label": label,
            "state_sha": state_sha,
            "db": {
                "name": path.name,
                "size_bytes": path.stat().st_size,
                "sha256": _sha256(path),
            },
            "schema_notes": {
                table: sorted(_columns(conn, table))
                for table in ("translations", "qa_results", "llm_calls", "runs")
            },
            "totals": totals,
            "works": works,
            "runs": _run_provenance(conn),
            "translations": {
                "rows": int(totals["translations"]),
                "segments_total": segment_total,
                "segments_translated": translated_segments,
                "segment_coverage": round(
                    translated_segments / segment_total, 6
                )
                if segment_total
                else 0.0,
                "by_status": dict(sorted(statuses.items())),
                "by_model": dict(sorted(models.items())),
                "by_prompt_version": dict(sorted(prompts.items())),
                "attempt_distribution": dict(sorted(attempt_distribution.items())),
                "segments_retried": segments_retried,
                "has_prompt_fingerprint": "prompt_fingerprint"
                in translation_columns,
            },
            "length_ratio": length_ratio,
            "deterministic_qa": qa,
            "llm_usage": _llm_usage(conn),
            "segments": final,
        }
        return snapshot
    finally:
        conn.close()


def compare_snapshots(reference: dict[str, Any], candidate: dict[str, Any]) -> dict[str, Any]:
    """Comparaison appariee sur les segments presents dans les deux bases."""
    reference_by_id = {row["segment_id"]: row for row in reference["segments"]}
    candidate_by_id = {row["segment_id"]: row for row in candidate["segments"]}
    common = sorted(set(reference_by_id) & set(candidate_by_id))

    status_transitions: dict[str, int] = {}
    ratio_pairs: list[tuple[float, float]] = []
    target_pairs: list[tuple[int, int]] = []
    in_bounds_transitions: dict[str, int] = {}
    only_reference = sorted(set(reference_by_id) - set(candidate_by_id))
    only_candidate = sorted(set(candidate_by_id) - set(reference_by_id))

    for segment_id in common:
        before = reference_by_id[segment_id]
        after = candidate_by_id[segment_id]
        cell = f"{before['status']}->{after['status']}"
        status_transitions[cell] = status_transitions.get(cell, 0) + 1
        target_pairs.append(
            (int(before["target_chars"]), int(after["target_chars"]))
        )
        if before["ratio"] is not None and after["ratio"] is not None:
            ratio_pairs.append((float(before["ratio"]), float(after["ratio"])))
        if before["ratio_in_bounds"] is not None and after["ratio_in_bounds"] is not None:
            cell_bounds = (
                f"{'in' if before['ratio_in_bounds'] else 'out'}"
                f"->{'in' if after['ratio_in_bounds'] else 'out'}"
            )
            in_bounds_transitions[cell_bounds] = (
                in_bounds_transitions.get(cell_bounds, 0) + 1
            )

    ratio_before = [pair[0] for pair in ratio_pairs]
    ratio_after = [pair[1] for pair in ratio_pairs]
    ratio_deltas = [after - before for before, after in ratio_pairs]
    ratio_improved = sum(1 for delta in ratio_deltas if delta < 0)
    ratio_worsened = sum(1 for delta in ratio_deltas if delta > 0)

    return {
        "reference": reference["label"],
        "candidate": candidate["label"],
        "reference_state_sha": reference.get("state_sha"),
        "candidate_state_sha": candidate.get("state_sha"),
        "common_segments": len(common),
        "only_reference": len(only_reference),
        "only_candidate": len(only_candidate),
        "status_transitions": dict(sorted(status_transitions.items())),
        "ratio": {
            "n": len(ratio_pairs),
            "reference": _summary(ratio_before),
            "candidate": _summary(ratio_after),
            "delta_median": round(
                _median([after - before for before, after in ratio_pairs]), 6
            )
            if ratio_pairs
            else None,
            "lower_count": ratio_improved,
            "higher_count": ratio_worsened,
            "equal_count": len(ratio_pairs) - ratio_improved - ratio_worsened,
        },
        "ratio_in_bounds_transitions": dict(sorted(in_bounds_transitions.items())),
        "target_chars": {
            "reference_median": _median([float(pair[0]) for pair in target_pairs])
            if target_pairs
            else None,
            "candidate_median": _median([float(pair[1]) for pair in target_pairs])
            if target_pairs
            else None,
        },
    }
