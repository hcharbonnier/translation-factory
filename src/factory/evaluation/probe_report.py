"""Rapport JSON uniforme des sondes (V-10a).

Une sonde reste pure : ce module ne fait que figer son resultat dans un
document stable. Les champs deterministes (sonde, parametres, versions,
commit, resultat) sont serialises avec des cles triees ; le chemin suit
``artifacts/probes/<work>/<date-UTC>.json``.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from factory.evaluation.probe_types import ProbeResult
from factory.models.ir import WORK_ID_PATTERN
from factory.provenance import git_commit

SCHEMA = "probe-report"
SCHEMA_VERSION = 1
SPEC_VERSION = "V-10a"

_WORK_PATTERN = re.compile(WORK_ID_PATTERN.pattern)


class ProbeReportExistsError(FileExistsError):
    """Un rapport existe deja pour cette oeuvre et cette date UTC.

    Le contrat de chemin (``probes/<work>/<date>.json``) ne porte pas le nom de
    la sonde : deux passes du meme jour se recouvriraient silencieusement. Le
    refus est explicite et nomme le chemin ; l'operateur choisit ``--force`` ou
    un autre ``--artifacts-dir``.
    """

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        super().__init__(
            f"rapport deja present : {self.path} - "
            "relancer avec --force pour le remplacer, "
            "ou choisir un autre repertoire --artifacts-dir"
        )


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


def _atomic_write(target: Path, payload: str) -> None:
    """Ecrit via un fichier temporaire puis ``os.replace`` (jamais de fichier partiel)."""
    fd, tmp_name = tempfile.mkstemp(
        dir=target.parent, prefix=f".{target.name}.", suffix=".tmp"
    )
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(payload)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, target)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def write_report(
    report: dict[str, Any], path: str | Path, *, force: bool = False
) -> Path:
    """Ecrit le rapport (parents crees) et retourne le chemin.

    Sans ``force``, un fichier cible existant leve ``ProbeReportExistsError``
    sans rien ecrire : le rapport precedent reste intact, octet pour octet.
    ``force=True`` remplace le fichier de facon atomique. Le refus precede toute
    creation de dossier ou de fichier temporaire.
    """
    target = Path(path).resolve()
    if not force and target.exists():
        raise ProbeReportExistsError(target)
    payload = serialize_report(report)
    target.parent.mkdir(parents=True, exist_ok=True)
    _atomic_write(target, payload)
    return target
