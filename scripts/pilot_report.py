"""Bilan du pilote (J1) : coûts par rôle, statuts, provenance V-8a — lecture seule.

Usage :  uv run python scripts/pilot_report.py <work_id>

Lit `FACTORY_DB_URL` (comme l'application) et n'écrit rien. Les jetons sont la
mesure fiable : un modèle hors carte du SDK ou local est facturé 0 $ (assumé).
"""

from __future__ import annotations

import json
import sys

from sqlalchemy import create_engine, text

from factory.config import get_settings


def _sync_url(url: str) -> str:
    return url.replace("+aiosqlite", "").replace("+asyncpg", "+psycopg")


def main(work_id: str) -> int:
    engine = create_engine(_sync_url(get_settings().db_url))
    like_run = f"%-{work_id}"
    with engine.connect() as conn:
        print(f"== Appels LLM par run et rôle ({work_id}) ==")
        rows = conn.execute(
            text(
                "SELECT run_id, role, COUNT(*) AS calls, SUM(input_tokens) AS tin, "
                "SUM(output_tokens) AS tout, SUM(reasoning_tokens) AS treason, "
                "SUM(cached_tokens) AS tcached, ROUND(SUM(cost_usd), 6) AS usd, "
                "SUM(CASE WHEN status <> 'ok' THEN 1 ELSE 0 END) AS errors "
                "FROM llm_calls WHERE run_id LIKE :r OR run_id LIKE :r2 "
                "GROUP BY run_id, role ORDER BY run_id, role"
            ),
            {"r": like_run, "r2": f"{like_run}#%"},
        ).all()
        header = ("run", "role", "appels", "in", "out", "raisonnement", "cache", "USD", "erreurs")
        print(" | ".join(header))
        for row in rows:
            print(" | ".join(str(v) for v in row))
        by_role: dict[str, list[float]] = {}
        for _run, role, calls, tin, tout, treason, _cached, usd, _err in rows:
            acc = by_role.setdefault(role, [0, 0, 0, 0.0])
            acc[0] += calls
            acc[1] += tin or 0
            acc[2] += (tout or 0) + (treason or 0)
            acc[3] += usd or 0.0
        total_tokens = sum(a[1] + a[2] for a in by_role.values()) or 1
        print("\n== Part par rôle (jetons entrée + sortie + raisonnement) ==")
        for role, (calls, tin, tout, usd) in sorted(by_role.items()):
            share = 100.0 * (tin + tout) / total_tokens
            print(f"{role}: {int(calls)} appels, {int(tin + tout)} jetons ({share:.1f} %), {usd:.6f} USD")

        print("\n== Statuts de traduction (dernière tentative par segment) ==")
        statuses = conn.execute(
            text(
                "SELECT t.status, COUNT(*) FROM translations t "
                "JOIN (SELECT segment_id, MAX(attempt) AS a FROM translations "
                "WHERE segment_id LIKE :p GROUP BY segment_id) m "
                "ON m.segment_id = t.segment_id AND m.a = t.attempt "
                "GROUP BY t.status ORDER BY t.status"
            ),
            {"p": f"{work_id}.%"},
        ).all()
        for status, n in statuses:
            print(f"{status}: {n}")

        print("\n== Provenance du juge (V-8a : clés d'issues par passe) ==")
        payloads = conn.execute(
            text(
                "SELECT q.checks, q.score_version FROM qa_results q "
                "JOIN translations t ON t.id = q.translation_id "
                "WHERE q.kind = 'judge' AND t.segment_id LIKE :p"
            ),
            {"p": f"{work_id}.%"},
        ).all()
        passes = with_keys = rows_judge = 0
        versions: dict[str, int] = {}
        for raw, version in payloads:
            if not raw:
                continue
            data = json.loads(raw) if isinstance(raw, str) else raw
            if isinstance(data, str):
                # Stockage double-encodé (`json.dumps` + colonne `JsonType`) —
                # format applicatif, les lecteurs décodent deux fois.
                data = json.loads(data)
            if not isinstance(data, dict):
                continue
            rows_judge += 1
            versions[str(version)] = versions.get(str(version), 0) + 1
            for p in data.get("passes", []):
                passes += 1
                if "issue_keys" in p:
                    with_keys += 1
        print(f"lignes QA juge : {rows_judge} ; passes : {passes} ; avec issue_keys : {with_keys}")
        print(f"score_version : {versions}")
        if passes and with_keys != passes:
            print("ALERTE : des passes n'ont pas de clés d'issues (lignes d'avant V-8a ?)")
            return 1
    return 0


if __name__ == "__main__":
    if len(sys.argv) != 2:
        print(__doc__)
        raise SystemExit(2)
    raise SystemExit(main(sys.argv[1]))
