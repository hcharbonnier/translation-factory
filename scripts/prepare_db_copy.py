"""One-shot DB-copy preparation for the second-chance gate measurement.

Only touches ./pilot-run.db. Switch the judge to a usable model (thinking off),
enable the gate, keep min_gain at its configured default, and append a
llm_config_versions row for provenance.
"""

from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path

path = sys.argv[1] if len(sys.argv) > 1 else "pilot-run.db"
target = Path(path).resolve()
repository_pilot = (Path(__file__).resolve().parents[1] / "pilot.db").resolve()
if target.name.lower() == "pilot.db" or target == repository_pilot:
    raise SystemExit(
        "refusing to modify the repository pilot.db; pass the measurement copy "
        "(default: pilot-run.db)"
    )
con = sqlite3.connect(path)
con.row_factory = sqlite3.Row

JUDGE = "deepseek/deepseek-v4.1-flash-1017"

with con:
    judge = con.execute("select * from llm_roles where role='judge'").fetchone()
    previous = dict(judge)
    con.execute(
        "update llm_roles set model=?, max_token=32768, output_mode='json_schema', "
        "updated_at=datetime('now'), updated_by='eval-second-chance-ab-fast' "
        "where role='judge'",
        (JUDGE,),
    )
    con.execute(
        "update app_settings set value='true', updated_at=datetime('now') "
        "where key='second_chance_enabled'"
    )
    con.execute(
        "insert or replace into app_settings(key,value,updated_at) values "
        "('second_chance_min_gain','0.05',datetime('now'))"
    )
    version = (con.execute("select max(version) from llm_config_versions").fetchone()[0] or 0) + 1
    con.execute(
        "insert into llm_config_versions(version, snapshot, changed_by, reason, created_at) "
        "values (?,?,?,?,datetime('now'))",
        (
            version,
            json.dumps(
                {
                    "judge": {
                        "from": previous["model"],
                        "to": JUDGE,
                        "thinking": False,
                        "why": "qwen/qwen3.8-flash unusable (600-850 s/call); "
                        "measurement judge substitution",
                    },
                    "second_chance_enabled": True,
                    "second_chance_min_gain": 0.05,
                }
            ),
            "eval-second-chance-ab-fast",
            "judge substitution for A/B gate measurement",
        ),
    )

print(
    "judge role after:",
    dict(con.execute("select role, model from llm_roles where role='judge'").fetchone()),
)
print("settings:", [tuple(r) for r in con.execute(
    "select key, value from app_settings where key like 'second_chance%'")])
print("config version:", version)
