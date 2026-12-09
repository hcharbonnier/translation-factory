"""Uniform JSON report for probes (V-10a).

A probe stays pure: this module only freezes its result into a stable
document. The deterministic fields (probe, parameters, versions, commit,
result) are serialized with sorted keys; the path follows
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
    """A report already exists for this work and this UTC date.

    The path contract (``probes/<work>/<date>.json``) does not carry the probe
    name: two passes on the same day would silently overlap. The refusal is
    explicit and names the path; the operator chooses ``--force`` or another
    ``--artifacts-dir``.
    """

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        super().__init__(
            f"rapport deja present : {self.path} - "
            "relancer avec --force pour le remplacer, "
            "ou choisir un autre repertoire --artifacts-dir"
        )


def utc_timestamp(moment: datetime | None = None) -> str:
    """Deterministic UTC timestamp in ISO-8601 format (seconds)."""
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
    """Report document for a probe result.

    Shape (keys sorted at write time) ::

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
    """Path ``<artifacts_dir>/probes/<work>/<date-UTC>.json``."""
    if not _WORK_PATTERN.match(work):
        raise ValueError(f"identifiant d'oeuvre invalide : {work!r}")
    return Path(artifacts_dir) / "probes" / work / f"{timestamp[:10]}.json"


def serialize_report(report: dict[str, Any]) -> str:
    """Deterministic serialization: sorted keys, UTF-8 JSON, line ending."""
    return json.dumps(report, ensure_ascii=False, sort_keys=True, indent=2) + "\n"


def _atomic_write(target: Path, payload: str) -> None:
    """Write via a temporary file then ``os.replace`` (never a partial file)."""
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
    """Write the report (parents created) and return the path.

    Without ``force``, an existing target file raises ``ProbeReportExistsError``
    without writing anything: the previous report stays intact, byte for byte.
    ``force=True`` replaces the file atomically. The refusal precedes any
    directory or temporary file creation.
    """
    target = Path(path).resolve()
    if not force and target.exists():
        raise ProbeReportExistsError(target)
    payload = serialize_report(report)
    target.parent.mkdir(parents=True, exist_ok=True)
    _atomic_write(target, payload)
    return target
