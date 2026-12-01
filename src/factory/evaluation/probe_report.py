"""Rapport JSON uniforme des sondes (V-10a).

Une sonde reste pure : ce module ne fait que figer son resultat dans un
document stable. Les champs deterministes (sonde, parametres, versions,
commit, resultat) sont serialises avec des cles triees ; le chemin suit
``artifacts/probes/<work>/<date-UTC>.json``.
"""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from factory.evaluation.probes import ProbeResult
from factory.models.ir import WORK_ID_PATTERN
from factory.provenance import git_commit

SCHEMA = "probe-report"
SCHEMA_VERSION = 1
SPEC_VERSION = "V-10a"

_WORK_PATTERN = re.compile(WORK_ID_PATTERN.pattern)


def utc_timestamp(moment: datetime | None = None) -> str:
    """Horodatage UTC deterministe au format ISO-8601 (secondes)."""
    current = moment if moment is not None else datetime.now(UTC)
    return current.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def build_report(
    result: ProbeResult,
    *,
    work: str,
    parameters: dict[str, Any],
    timestamp: str | None = None,
    commit: str | None = None,
) -> dict[str, Any]:
    """Document de rapport pour un resultat de sonde.

    Forme (cles triees a l'ecriture) ::

        {
          "schema": "probe-report",
          "schema_version": 1,
          "spec_version": "V-10a",
          "probe": "<ProbeResult.name>",
          "work": "<work>",
          "parameters": {...},
          "versions": {"probe": <int>, "threshold_fixed_on": <str|null>},
          "commit": "<sha|null>",
          "timestamp": "<ISO-8601 UTC>",
          "date": "<YYYY-MM-DD>",
          "verdict": "ok|alert|skipped",
          "result": <ProbeResult.to_dict()>
        }
    """
    stamp = timestamp if timestamp is not None else utc_timestamp()
    return {
        "schema": SCHEMA,
        "schema_version": SCHEMA_VERSION,
        "spec_version": SPEC_VERSION,
        "probe": result.name,
        "work": work,
        "parameters": dict(parameters),
        "versions": {
            "probe": result.version,
            "threshold_fixed_on": result.threshold_fixed_on,
        },
        "commit": commit if commit is not None else git_commit(),
        "timestamp": stamp,
        "date": stamp[:10],
        "verdict": result.verdict,
        "result": result.to_dict(),
    }


def report_path(artifacts_dir: str | Path, work: str, timestamp: str) -> Path:
    """Chemin ``<artifacts_dir>/probes/<work>/<date-UTC>.json``."""
    if not _WORK_PATTERN.match(work):
        raise ValueError(f"identifiant d'oeuvre invalide : {work!r}")
    return Path(artifacts_dir) / "probes" / work / f"{timestamp[:10]}.json"


def serialize_report(report: dict[str, Any]) -> str:
    """Serialisation deterministe : cles triees, JSON UTF-8, fin de ligne."""
    return json.dumps(report, ensure_ascii=False, sort_keys=True, indent=2) + "\n"


def write_report(report: dict[str, Any], path: str | Path) -> Path:
    """Ecrit le rapport (parents crees) et retourne le chemin."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(serialize_report(report), encoding="utf-8")
    return target
