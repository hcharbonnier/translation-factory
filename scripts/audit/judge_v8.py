# mypy: ignore-errors
"""Experimental judge v8 harness: per-segment acceptance, severity v7 unchanged.

This module implements the *execution* side of the frozen protocol
``docs/preregistration-judge-confidence-v8.md``. It never imports the production
judge, never writes a production database, and never registers a model.

The harness is deliberately split into pure, offline-testable helpers (metrics,
gate, cost guard, prompt rendering, dataset validation, payload building) and a
thin execution layer that is only reached with an explicit ``--execute
--confirm``. The default path is ``dry-run`` and performs no network call.

Artifacts are written under a gitignored directory (``artifacts/audit/...``);
the v8 prompt and the payloads (which contain story text) never enter the
repository. Committed code and tests use synthetic fixtures only.
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import hashlib
import json
import math
import os
import random
import re
import sqlite3
import stat
import statistics
import subprocess
import sys
import time
import unicodedata
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import urlparse

UNIT = "judge-v8-harness"
MODEL = "deepseek/deepseek-v4.1-flash-1017"
PROVIDER = "openrouter"
PROMPT_VERSION = "v8-experimental"
SEED = 20261203
PASSES = 3
MAX_TOKENS = 65536
TEMPERATURE = 0.0
CONCURRENCY = 5
TIMEOUT_S = 1800.0
MAX_ATTEMPTS = 2
CONSECUTIVE_FAILURE_LIMIT = 10
DEFAULT_BASE_URL = "https://openrouter.ai/api/v1"
PROTOCOL_COMMIT_EXPECTED = "3ec03a0"
PROTOCOL_COMMIT_FULL = "3ec03a0a79f6be49d6da0c9577e9e09b475ae601"

PRICE_INPUT = 0.05 / 1_000_000
PRICE_OUTPUT = 0.90 / 1_000_000
OUTPUT_ESTIMATE_TOKENS = 22001
# Safe fallback when a protocol declares no budget: the current v8.1
# preregistration caps the judge at 5 USD (stop at 4 USD). The v8 protocol's
# 25 USD cap is read from its document, never assumed from this constant.
JUDGE_CAP_USD = 5.0
SECOND_ANNOTATOR_CAP_USD = 5.0
BUDGET_STOP_FRACTION = 0.80

KAPPA_MIN = 0.30
ECE_MAX = 0.10
ECE_NEGATIVE_MAX = 0.20
BSS_MIN = 0.0
COVERAGE_MIN = 0.95
EXCLUSION_MAX = 0.05
N_BINS = 10
RESAMPLES = 1000
V2_ADJUSTMENT_RATE = 0.5061
NEAR_GATE_ECE = 0.02
NEAR_GATE_BSS = 0.02

BOOTSTRAP_SEEDS = {
    "panel_dev": SEED + 2000,
    "test": SEED,
    "challenge": SEED + 1000,
    "enriched": SEED + 3000,
}
SENSITIVITY_SEED_OFFSET = 10_000

DEFAULT_V7_DIR = Path("artifacts/audit/2026-12-04-rubric-v7")
DEFAULT_ENRICHED_DIR = Path("artifacts/audit/2026-12-04-positive-enrichment-v2")
DEFAULT_OUT = Path("artifacts/audit/2026-12-04-judge-v8")
DEFAULT_REPAIR_OUT = Path("artifacts/audit/2026-12-04-judge-v8-repair")
DEFAULT_PROTOCOL = Path("docs/preregistration-judge-confidence-v8.md")
DEFAULT_REPAIR_PROTOCOL = Path("docs/preregistration-judge-v8.1-payload-repair.md")

REPAIR_UNIT = "judge-v8.1-repair"
SOURCE_WINDOW_HEADER = "== SOURCE WINDOW (to translate) =="
CANDIDATE_WINDOW_HEADER = "== CANDIDATE TRANSLATION =="
SOURCE_WINDOW_HEADERS = (SOURCE_WINDOW_HEADER, "== FENÊTRE SOURCE (à traduire) ==")
CANDIDATE_WINDOW_HEADERS = (CANDIDATE_WINDOW_HEADER, "== TRADUCTION CANDIDATE ==")
CASES_HEADERS = ("== CASES TO EVALUATE ==", "== CAS À ÉVALUER ==")
SOURCE_ID_RE = re.compile(r"^\[(S\d+)(?:\|[^\]]*)?\]")

#: Protocol section 4.5, plus the frozen v7 prompt (section 3) and the frozen
#: payload artifacts used to rebuild the lots. Hashes are byte hashes.
FROZEN_HASHES = {
    "cases_panel_scored.csv": "fb489ddf940424f5dcf97043f97bab30731f04505d5a22107c021244eed44270",
    "cases_challenge_scored.csv": "9eba2b1cded6b50cefe6f1f3316ce19262ef30f39755aebe1d1a404d11c1b9ba",
    "metrics.json": "68611c20531c8e4a46a7bfbc808fbbaf802966ffa349db72279d58f132a0556c",
    "labels.jsonl": "773392a977508fc5371a3b43c121e5d9dfcb50835f148deba62195fcef43c064",
    "judge_raw.jsonl": "087c2a68d0fb212685f7dcd4ab3e049bfd00e12d1384241069013c197b28c1a9",
    "manifest.json": "4db524594907b9cfdefde58f0de297447f14dff3346c0ee93ca2889b8173136e",
    "prompt_v7.md": "90196345c1fc5b2f75446985a65ab878590a0b845cfdb42e516ddaec18520999",
    "payloads_panel.jsonl": "f017ef1db63ca6823e0a568902129ec7f10dde8323911b3d2851be1a354d3404",
    "payloads_challenge.jsonl": "9c977e45cd7d9d43d04948d2752f2da4acbd645d07826d7e398b390b356c4490",
    "judge_payloads.jsonl": "40fe9079046acd65883394ce13b3641fac733b9ae7070871ce3e1fab0493a864",
}

FROZEN_PROTOCOL_SHA256 = "e1988b43f232d39853d5acfd2770d9ac5032da9f6899e7312992d7af648d2480"

FROZEN_COUNTS = {
    "panel_dev": 39,
    "test": 61,
    "challenge": 32,
    "enriched": 587,
}

#: Class counts stated by the protocol (4.1-4.3). Checked in strict mode.
FROZEN_CLASS_COUNTS = {
    "panel_dev": {"accepted": 22, "flagged": 15, "repair": 2},
    "test": {"accepted": 26, "flagged": 32, "repair": 3},
    "challenge": {"accepted": 13, "flagged": 13, "repair": 6},
    "enriched": {"accepted": 400, "flagged": 169, "repair": 18},
}

FROZEN_STRATA = {
    "extend_control": 369,
    "enrich_flagged": 115,
    "primary_random": 98,
    "enrich_positive": 5,
}

FROZEN_BATCH_COUNTS = {"panel": 40, "challenge": 16, "enriched": 107}
FROZEN_CALL_COUNT = 489

CATEGORIES = (
    "accuracy",
    "terminology",
    "fluency",
    "style",
    "locale_convention",
    "audience",
)
SEVERITIES = ("critical", "major", "minor", "cosmetic")
SEVERITY_RANK = {"cosmetic": 0, "minor": 1, "major": 2, "critical": 3}
SEVERITY_LEVELS = ("none", "cosmetic", "minor", "major", "critical")

#: New prompt section. The v7 severity and confidence sections are taken
#: verbatim from the frozen v7 prompt; this text is the only addition.
ACCEPTANCE_SECTION = """## Acceptation par segment

En plus des défauts localisés, tu produis une probabilité d'acceptation pour
**chaque segment évalué** de la fenêtre, dans le champ `segment_acceptance`.

L'événement demandé est **le même que celui du label de référence** : le
segment serait-il `accepted` par un relecteur expert indépendant (la même
référence que le label Opus), plutôt que `flagged` ou `repair` ? `accepted`
signifie que le relecteur n'aurait **rien à réparer** ; une simple observation
non bloquante ne suffit pas à faire un `repair`, mais un défaut signalé
(`flagged`) n'est **pas** `accepted`. Ce relecteur est un second avis, pas un or
humain : le critère est celui du label, pas une vérité absolue.

La question, segment par segment, est donc : « si ce segment était soumis à un
relecteur expert indépendant, serait-il `accepted` plutôt que `flagged` ou
`repair` ? » `accept_probability` est la probabilité que la classe du relecteur
soit `accepted`. Ce n'est **pas** la confiance dans la sévérité de ton verdict :
c'est la probabilité d'acceptation au sens du label.

`segment_acceptance` contient **exactement une entrée par segment évalué de la
fenêtre** (les IDs des segments à évaluer, jamais les IDs de contexte), sans
doublon, sans identifiant inconnu, sans omission :
`{"segment_id": "S0001", "accept_probability": 0.0}`.

### Échelle ancrée à 11 points

Utilise une valeur dans [0.0, 1.0], aux points 0.0 ; 0.1 ; ... ; 1.0. Sept
ancrages fixes ; les points intermédiaires sont estimés à partir de ces
ancrages, sans définition propre :

- 1.0 : segment fidèle, fluide, sans défaut localisable ; aucun doute.
- 0.9 : sens et forme corrects ; au plus une variation stylistique
  équivalente, non signalable.
- 0.7 : sens correct ; maladresse ou choix de registre local, sans perte de
  sens.
- 0.5 : incertitude réelle ; un relecteur pourrait signaler un défaut mineur ou
  l'accepter.
- 0.3 : défaut probable qui change le sens de façon locale, ou omission
  partielle.
- 0.1 : défaut majeur/critique probable ; le segment ne serait
  vraisemblablement pas accepté.
- 0.0 : contresens ou information inventée évidente.

### Cohérence indicative (pas une contrainte dure)

- un segment avec une issue `critical` ou `major` doit avoir une probabilité
  basse (typiquement <= 0.2) ;
- un segment avec une issue `minor` doit avoir une probabilité intermédiaire
  (typiquement <= 0.6) ;
- un segment sans issue doit avoir une probabilité haute (typiquement >= 0.6),
  sans être forcé à 1.0.

`confidence` conserve exactement sa définition et son échelle v7 (section
« Confiance » ci-dessus) ; il ne remplace pas `segment_acceptance`.
"""


class JudgeV8Error(RuntimeError):
    """Bad input, bad output, frozen hash mismatch or unusable harness state."""


class BudgetStop(JudgeV8Error):
    """The cost guard refused a call (80% checkpoint or hard cap)."""


class OutputError(JudgeV8Error):
    """A judge output does not satisfy the experimental contract."""


def utcnow() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_text(text: str) -> str:
    return sha256_bytes(text.encode("utf-8"))


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def sha256_file_normalized(path: Path) -> str:
    """Hash the text with CRLF normalized to LF (checkout tolerance)."""
    return sha256_bytes(path.read_bytes().replace(b"\r\n", b"\n"))


def prompt_fingerprint(text: str) -> str:
    return sha256_text(json.dumps([text], ensure_ascii=False))


def read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError as exc:
            raise JudgeV8Error(f"{path}:{lineno}: invalid JSON ({exc})") from exc
        if not isinstance(row, dict):
            raise JudgeV8Error(f"{path}:{lineno}: object expected")
        rows.append(row)
    return rows


def read_jsonl_lenient(path: Path) -> list[dict[str, Any]]:
    """Read an append-only journal, ignoring only a trailing partial line."""
    if not path.exists():
        return []
    lines = path.read_text(encoding="utf-8").splitlines()
    rows: list[dict[str, Any]] = []
    for lineno, line in enumerate(lines, 1):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            if lineno == len(lines):
                break
            raise JudgeV8Error(f"{path}:{lineno}: invalid JSON in journal") from None
        if not isinstance(row, dict):
            raise JudgeV8Error(f"{path}:{lineno}: object expected")
        rows.append(row)
    return rows


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp")
    with tmp.open("w", encoding="utf-8", newline="\n") as handle:
        handle.write(text)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(tmp, path)


def write_json(path: Path, data: Mapping[str, Any]) -> None:
    _atomic_write_text(
        path, json.dumps(data, ensure_ascii=False, indent=1, sort_keys=True) + "\n"
    )


def write_jsonl(path: Path, rows: Iterable[Mapping[str, Any]]) -> None:
    text = "".join(json.dumps(dict(row), ensure_ascii=False, sort_keys=True) + "\n" for row in rows)
    _atomic_write_text(path, text)


class RawJournal:
    """Append-only, fsync'ed journal with durable in-flight reservations.

    A reservation is written before the call. If the process dies before the
    final settled row, the restart counts the reservation at its upper bound and
    never re-runs that audit_id. ``finalize_abandoned`` turns such reservations
    into explicit final rows so the compacted journal is the exact state.
    """

    def __init__(self, path: Path):
        self.path = path
        self.rows: list[dict[str, Any]] = []
        self.reservations: dict[str, tuple[float, str | None]] = {}
        self.spent_usd = 0.0
        self.ok_ids: set[str] = set()
        self.split_ids: set[str] = set()
        self.done_ids: set[str] = set()
        for row in read_jsonl_lenient(path):
            if row.get("record_type") == "reserve":
                audit_id = str(row.get("audit_id"))
                reserved = _as_float(row.get("reserved_usd")) or 0.0
                self.reservations[audit_id] = (reserved, row.get("prompt_sha256"))
                continue
            self._index_final(dict(row))
        for audit_id, (reserved, _sha) in self.reservations.items():
            self.spent_usd += reserved
            self.done_ids.add(audit_id)

    def _index_final(self, row: dict[str, Any]) -> None:
        self.rows.append(row)
        audit_id = str(row.get("audit_id"))
        self.reservations.pop(audit_id, None)
        cost = _as_float(row.get("cost_usd"))
        if cost is None:
            cost = _as_float(row.get("reserved_usd"))
        if cost is not None and cost >= 0:
            self.spent_usd += cost
        status = row.get("status")
        if status == "ok":
            self.ok_ids.add(audit_id)
            self.done_ids.add(audit_id)
        elif status == "split":
            self.split_ids.add(audit_id)
            self.done_ids.add(audit_id)
        elif status == "inflight_abandoned":
            self.done_ids.add(audit_id)

    def _append_line(self, row: Mapping[str, Any]) -> None:
        line = json.dumps(dict(row), ensure_ascii=False, sort_keys=True) + "\n"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8", newline="\n") as handle:
            handle.write(line)
            handle.flush()
            os.fsync(handle.fileno())

    def reserve(self, payload: Mapping[str, Any], projected_usd: float) -> None:
        audit_id = str(payload["audit_id"])
        entry = {
            "record_type": "reserve",
            "audit_id": audit_id,
            "reserved_usd": round(projected_usd, 8),
            "prompt_sha256": payload.get("prompt_sha256"),
            "created_at": utcnow(),
        }
        self._append_line(entry)
        self.reservations[audit_id] = (projected_usd, entry["prompt_sha256"])

    def append(self, row: Mapping[str, Any]) -> None:
        item = dict(row)
        self._append_line(item)
        self.reservations.pop(str(item.get("audit_id")), None)
        self._index_final(item)

    def finalize_abandoned(self) -> None:
        if not self.reservations:
            return
        for audit_id, (reserved, sha) in list(self.reservations.items()):
            self.rows.append(
                {
                    "audit_id": audit_id,
                    "status": "inflight_abandoned",
                    "cost_usd": round(reserved, 8),
                    "reserved_usd": round(reserved, 8),
                    "prompt_sha256": sha,
                    "error": "settled at reserved upper bound after interruption",
                }
            )
        self.compact(self.rows)

    def compact(self, rows: Sequence[Mapping[str, Any]]) -> None:
        write_jsonl(self.path, rows)
        self.__init__(self.path)


def read_csv(path: Path) -> list[dict[str, str]]:
    with path.open(encoding="utf-8", newline="") as handle:
        return list(csv.DictReader(handle))


def _as_float(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _as_str(value: Any) -> str:
    return "" if value is None else str(value)


# ---------------------------------------------------------------------------
# Frozen specification / input verification
# ---------------------------------------------------------------------------
def frozen_spec() -> dict[str, Any]:
    spec: dict[str, Any] = {
        "hashes": dict(FROZEN_HASHES),
        "protocol_sha256": FROZEN_PROTOCOL_SHA256,
        "counts": dict(FROZEN_COUNTS),
        "class_counts": {key: dict(value) for key, value in FROZEN_CLASS_COUNTS.items()},
        "strata": dict(FROZEN_STRATA),
        "batches": dict(FROZEN_BATCH_COUNTS),
        "calls": FROZEN_CALL_COUNT,
        "frozen": True,
        "path": "<frozen>",
    }
    spec["sha256"] = sha256_text(json.dumps(spec, ensure_ascii=False, sort_keys=True))
    return spec


def load_spec(path: Path | None) -> dict[str, Any]:
    if path is None:
        return frozen_spec()
    data = read_json(path)
    if not isinstance(data, dict):
        raise JudgeV8Error(f"{path}: spec object expected")
    spec = frozen_spec()
    spec["frozen"] = False
    if "hashes" in data:
        spec["hashes"] = {str(k): str(v) for k, v in data["hashes"].items()}
    if "protocol_sha256" in data:
        spec["protocol_sha256"] = data["protocol_sha256"]
    if "counts" in data:
        spec["counts"] = {str(k): int(v) for k, v in data["counts"].items()}
    if "class_counts" in data:
        spec["class_counts"] = {
            str(k): {str(c): int(n) for c, n in v.items()} for k, v in data["class_counts"].items()
        }
    if "strata" in data:
        spec["strata"] = {str(k): int(v) for k, v in data["strata"].items()}
    if "batches" in data:
        spec["batches"] = {str(k): int(v) for k, v in data["batches"].items()}
    if "calls" in data:
        spec["calls"] = int(data["calls"])
    spec["path"] = str(path)
    spec["sha256"] = sha256_file(path)
    return spec


def input_paths(v7_dir: Path, enriched_dir: Path) -> dict[str, Path]:
    return {
        "cases_panel_scored.csv": v7_dir / "cases_panel_scored.csv",
        "cases_challenge_scored.csv": v7_dir / "cases_challenge_scored.csv",
        "metrics.json": v7_dir / "metrics.json",
        "labels.jsonl": enriched_dir / "labels.jsonl",
        "judge_raw.jsonl": enriched_dir / "judge_raw.jsonl",
        "manifest.json": enriched_dir / "manifest.json",
        "prompt_v7.md": v7_dir / "prompt_v7.md",
        "payloads_panel.jsonl": v7_dir / "payloads_panel.jsonl",
        "payloads_challenge.jsonl": v7_dir / "payloads_challenge.jsonl",
        "judge_payloads.jsonl": enriched_dir / "judge_payloads.jsonl",
    }


def verify_hashes(paths: Mapping[str, Path], expected: Mapping[str, str]) -> dict[str, str]:
    missing = sorted(set(expected) - set(paths))
    if missing:
        raise JudgeV8Error(f"no path configured for expected hashes: {missing}")
    got: dict[str, str] = {}
    mismatches: list[str] = []
    for name, path in paths.items():
        if not path.exists():
            raise JudgeV8Error(f"missing input: {path}")
        digest = sha256_file(path)
        got[name] = digest
        want = expected.get(name)
        if want is None:
            raise JudgeV8Error(f"no expected hash for {name}")
        if digest != want:
            mismatches.append(f"{name}: {digest} != {want}")
    if mismatches:
        raise JudgeV8Error("input hash mismatch:\n  " + "\n  ".join(mismatches))
    return got


def verify_protocol(path: Path, expected: str | None, strict: bool) -> str:
    if not path.exists():
        raise JudgeV8Error(f"missing protocol: {path}")
    digest = sha256_file_normalized(path)
    if strict and expected and digest != expected:
        raise JudgeV8Error(f"protocol hash mismatch: {digest} != {expected}")
    return digest


# ---------------------------------------------------------------------------
# Datasets
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class LabeledCase:
    segment_id: str
    set_name: str
    opus_class: str
    opus_major: str
    opus_severity: str
    opus_category: str
    case_id: str = ""
    stratum: str = ""
    reference_confidence: float | None = None

    @property
    def accepted(self) -> bool:
        return self.opus_class == "accepted"


@dataclass
class Datasets:
    sets: dict[str, list[LabeledCase]]
    by_segment: dict[str, LabeledCase]
    input_hashes: dict[str, str]
    stats: dict[str, Any]

    def count(self, name: str) -> int:
        return len(self.sets.get(name, []))


def _major_from_class(opus_class: str) -> str:
    return "repair" if opus_class == "repair" else "accepted"


def load_datasets(
    v7_dir: Path,
    enriched_dir: Path,
    expected_hashes: Mapping[str, str],
    strict_counts: bool,
) -> Datasets:
    paths = input_paths(v7_dir, enriched_dir)
    hashes = verify_hashes(paths, expected_hashes)

    panel_rows = read_csv(paths["cases_panel_scored.csv"])
    challenge_rows = read_csv(paths["cases_challenge_scored.csv"])
    labels = read_jsonl(paths["labels.jsonl"])
    raw_rows = read_jsonl(paths["judge_raw.jsonl"])
    raw_confidence = {
        str(row.get("audit_id")): _as_float((row.get("parsed") or {}).get("confidence"))
        for row in raw_rows
        if row.get("status") == "ok"
    }

    dev: list[LabeledCase] = []
    test: list[LabeledCase] = []
    for row in panel_rows:
        segment_id = _as_str(row.get("segment_id"))
        split = _as_str(row.get("split"))
        opus_class = _as_str(row.get("opus_class"))
        if (
            not segment_id
            or split not in ("dev", "test")
            or opus_class not in ("accepted", "flagged", "repair")
        ):
            raise JudgeV8Error(f"invalid panel row: {row}")
        case = LabeledCase(
            segment_id=segment_id,
            set_name="panel_dev" if split == "dev" else "test",
            opus_class=opus_class,
            # Protocol 5.1: gold positive is Opus `repair`, negative is
            # `accepted` or `flagged`; never trust a derived CSV column.
            opus_major=_major_from_class(opus_class),
            opus_severity=_as_str(row.get("opus_severity")) or "none",
            opus_category=_as_str(row.get("opus_category")) or "none",
            case_id=_as_str(row.get("case_id")),
            reference_confidence=_as_float(row.get("v7_1_confidence")),
        )
        (dev if split == "dev" else test).append(case)

    challenge: list[LabeledCase] = []
    for row in challenge_rows:
        segment_id = _as_str(row.get("segment_id"))
        opus_class = _as_str(row.get("opus_class"))
        if not segment_id or opus_class not in ("accepted", "flagged", "repair"):
            raise JudgeV8Error(f"invalid challenge row: {row}")
        challenge.append(
            LabeledCase(
                segment_id=segment_id,
                set_name="challenge",
                opus_class=opus_class,
                opus_major=_major_from_class(opus_class),
                opus_severity=_as_str(row.get("opus_severity")) or "none",
                opus_category=_as_str(row.get("opus_category")) or "none",
                case_id=_as_str(row.get("case_id")),
                stratum=_as_str(row.get("stratum")),
                reference_confidence=_as_float(row.get("v7_1_confidence")),
            )
        )

    enriched: list[LabeledCase] = []
    for row in labels:
        segment_id = _as_str(row.get("segment_id"))
        opus_class = _as_str(row.get("opus_class"))
        if not segment_id or opus_class not in ("accepted", "flagged", "repair"):
            raise JudgeV8Error(f"invalid enriched label: {row}")
        audit_id = _as_str(row.get("judge_audit_id"))
        enriched.append(
            LabeledCase(
                segment_id=segment_id,
                set_name="enriched",
                opus_class=opus_class,
                opus_major=_major_from_class(opus_class),
                opus_severity=_as_str(row.get("opus_severity")) or "none",
                opus_category=_as_str(row.get("opus_category")) or "none",
                case_id=_as_str(row.get("opaque_id")),
                stratum=_as_str(row.get("stratum")),
                reference_confidence=raw_confidence.get(audit_id),
            )
        )

    sets = {"panel_dev": dev, "test": test, "challenge": challenge, "enriched": enriched}
    by_segment: dict[str, LabeledCase] = {}
    for name, cases in sets.items():
        ids = [case.segment_id for case in cases]
        if len(ids) != len(set(ids)):
            raise JudgeV8Error(f"{name}: duplicate segment_id")
        for case in cases:
            if case.segment_id in by_segment:
                raise JudgeV8Error(f"segment {case.segment_id} appears in two base sets")
            by_segment[case.segment_id] = case

    stats: dict[str, Any] = {}
    for name, cases in sets.items():
        classes = Counter(case.opus_class for case in cases)
        stats[name] = {
            "n": len(cases),
            "accepted": classes.get("accepted", 0),
            "flagged": classes.get("flagged", 0),
            "repair": classes.get("repair", 0),
        }
    stats["enriched"]["strata"] = dict(Counter(case.stratum for case in enriched))

    if strict_counts:
        validate_frozen_counts(stats, sets)
    elif not all(sets.values()):
        raise JudgeV8Error("fixture mode requires non-empty sets")
    stats["_class_count_policy"] = (
        "totals and repair counts frozen; accepted/flagged split observed, not hard-failed"
    )
    stats["_strata_policy"] = "observed only"

    return Datasets(sets=sets, by_segment=by_segment, input_hashes=hashes, stats=stats)


def validate_frozen_counts(stats: Mapping[str, Any], sets: Mapping[str, Sequence[Any]]) -> None:
    """Protocol-frozen totals and repair counts; the accepted/flagged split is observed.

    Section 4.1 states 422 accepted / 204 non-accepted, but the review rule is
    to refuse only on frozen totals, repair counts and hashes. The observed
    split remains in ``stats`` for the report.
    """
    for name, want in FROZEN_COUNTS.items():
        if len(sets[name]) != want:
            raise JudgeV8Error(f"{name}: {len(sets[name])} cases, expected {want}")
    for name, want in FROZEN_CLASS_COUNTS.items():
        if int(stats[name]["repair"]) != int(want["repair"]):
            raise JudgeV8Error(
                f"{name}: {stats[name]['repair']} repairs, expected {want['repair']}"
            )


# ---------------------------------------------------------------------------
# Prompt and schema
# ---------------------------------------------------------------------------
def render_prompt_v8(v7_prompt: str) -> str:
    if not v7_prompt.startswith("# Prompt v7"):
        raise JudgeV8Error("v7 prompt does not start with its expected header")
    marker = "\n## Verdict\n"
    if v7_prompt.count(marker) != 1:
        raise JudgeV8Error("v7 prompt must contain exactly one '## Verdict' section")
    lines = v7_prompt.splitlines(keepends=True)
    lines[0] = "# Prompt v8-experimental — Juge MQM (sévérité v7 conservée, acceptation par segment)\n"
    body = "".join(lines)
    section = ACCEPTANCE_SECTION.strip("\n")
    return body.replace(marker, "\n" + section + "\n" + marker, 1)


def build_schema() -> dict[str, Any]:
    issues = {
        "type": "array",
        "items": {
            "type": "object",
            "additionalProperties": False,
            "required": ["category", "description", "quote", "segment_id", "severity"],
            "properties": {
                "category": {"enum": list(CATEGORIES), "type": "string"},
                "description": {"type": "string"},
                "quote": {"type": "string"},
                "segment_id": {"type": "string"},
                "severity": {"enum": list(SEVERITIES), "type": "string"},
            },
        },
    }
    acceptance = {
        "type": "array",
        "items": {
            "type": "object",
            "additionalProperties": False,
            "required": ["accept_probability", "segment_id"],
            "properties": {
                "accept_probability": {"type": "number"},
                "segment_id": {"type": "string"},
            },
        },
    }
    return {
        "type": "json_schema",
        "json_schema": {
            "name": "judge_output_v8",
            "strict": True,
            "schema": {
                "type": "object",
                "additionalProperties": False,
                "required": ["confidence", "issues", "notes", "segment_acceptance"],
                "properties": {
                    "confidence": {"type": "number"},
                    "issues": issues,
                    "notes": {"type": "string"},
                    "segment_acceptance": acceptance,
                },
            },
        },
    }


# ---------------------------------------------------------------------------
# Passes and payloads
# ---------------------------------------------------------------------------
def default_pass_seeds() -> tuple[str, ...]:
    from factory.qa.judge import _JUDGE_SEEDS

    return tuple(_JUDGE_SEEDS)


def transform_pass_messages(
    messages: Sequence[Mapping[str, Any]],
    *,
    pass_index: int,
    passes: int,
    seeds: Sequence[str],
) -> list[dict[str, str]]:
    if not 0 <= pass_index < passes:
        raise JudgeV8Error("pass index out of range")
    if pass_index >= len(seeds):
        raise JudgeV8Error("pass beyond distinct seeds")
    base_seed = seeds[0]
    legacy_marker = "(passe 1/1)"
    english_marker = "(pass 1/1)"
    out: list[dict[str, str]] = []
    changed = False
    for message in messages:
        item = {"role": str(message["role"]), "content": str(message["content"])}
        if item["role"] == "user":
            content = item["content"]
            if content.count(base_seed) != 1:
                raise JudgeV8Error("pass seed absent or ambiguous")
            if content.count(legacy_marker) == 1:
                marker = legacy_marker
                replacement = f"(passe {pass_index + 1}/{passes})"
            elif content.count(english_marker) == 1:
                marker = english_marker
                replacement = f"(pass {pass_index + 1}/{passes})"
            else:
                raise JudgeV8Error("pass marker absent or ambiguous")
            content = content.replace(base_seed, str(seeds[pass_index]), 1)
            content = content.replace(marker, replacement, 1)
            item["content"] = content
            changed = True
        out.append(item)
    if not changed:
        raise JudgeV8Error("no user message to rewrite")
    return out


@dataclass
class BasePayload:
    set_name: str
    base_id: str
    messages: list[dict[str, str]]
    segment_ids: list[str]
    id_map: dict[str, str]
    expected_input_tokens: int
    context_hash: str = ""
    work_id: str = ""
    chapter_index: int = 0

    @property
    def prompt_segment_ids(self) -> list[str]:
        return list(self.id_map)


def _derive_id_map(
    segment_ids: Sequence[str], mapping: Mapping[str, str], content: str
) -> dict[str, str]:
    ids = [str(sid) for sid in segment_ids]
    if not ids:
        raise JudgeV8Error("payload has no segment ids")
    if len(ids) != len(set(ids)):
        raise JudgeV8Error("payload has duplicate segment ids")
    clean = {str(k): str(v) for k, v in mapping.items()}
    if clean and all(sid in clean for sid in ids):
        id_map = {sid: clean[sid] for sid in ids}
    elif clean and all(sid in set(clean.values()) for sid in ids):
        reverse = {value: key for key, value in clean.items()}
        if len(reverse) != len(clean):
            raise JudgeV8Error("payload mapping is not injective")
        id_map = {reverse[sid]: sid for sid in ids}
    elif not clean:
        id_map = {sid: sid for sid in ids}
    else:
        raise JudgeV8Error("segment ids are neither prompt ids nor production ids of the mapping")
    for prompt_id in id_map:
        if f"[{prompt_id}" not in content:
            raise JudgeV8Error(f"prompt id {prompt_id} not found in the rendered window")
    return id_map


def load_base_payloads(v7_dir: Path, enriched_dir: Path) -> list[BasePayload]:
    panel = [row for row in read_jsonl(v7_dir / "payloads_panel.jsonl") if row.get("arm") == "v7-1"]
    challenge = [
        row for row in read_jsonl(v7_dir / "payloads_challenge.jsonl") if row.get("arm") == "v7c-1"
    ]
    enriched = read_jsonl(enriched_dir / "judge_payloads.jsonl")

    out: list[BasePayload] = []
    for set_name, rows in (("panel", panel), ("challenge", challenge), ("enriched", enriched)):
        for row in rows:
            messages = [dict(m) for m in row.get("messages") or []]
            if len(messages) < 2 or messages[0].get("role") != "system":
                raise JudgeV8Error(f"{set_name}: malformed messages")
            user = next((m for m in messages if m.get("role") == "user"), None)
            if user is None:
                raise JudgeV8Error(f"{set_name}: no user message")
            segment_ids = [str(sid) for sid in row.get("segment_ids") or []]
            id_map = _derive_id_map(
                segment_ids, row.get("audit_to_production") or {}, str(user.get("content") or "")
            )
            base_id = str(row.get("base_audit_id") or row.get("audit_id"))
            out.append(
                BasePayload(
                    set_name=set_name,
                    base_id=base_id,
                    messages=messages,
                    segment_ids=segment_ids,
                    id_map=id_map,
                    expected_input_tokens=int(row.get("expected_input_tokens") or 0),
                    context_hash=str(row.get("context_hash") or ""),
                    work_id=str(row.get("work_id") or ""),
                    chapter_index=int(row.get("chapter_index") or 0),
                )
            )
    return out


def build_v8_payloads(
    base_payloads: Sequence[BasePayload],
    prompt: str,
    seeds: Sequence[str],
    prompt_sha256: str,
    fingerprint: str,
) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for base in base_payloads:
        messages = [dict(m) for m in base.messages]
        messages[0] = {"role": "system", "content": prompt}
        for pass_index in range(PASSES):
            pass_messages = transform_pass_messages(
                messages, pass_index=pass_index, passes=PASSES, seeds=seeds
            )
            out.append(
                {
                    "audit_id": f"{base.base_id}.v8p{pass_index + 1}of{PASSES}",
                    "base_id": base.base_id,
                    "set_name": base.set_name,
                    "pass_index": pass_index,
                    "passes": PASSES,
                    "arm": "v8",
                    "segment_ids": list(base.segment_ids),
                    "prompt_segment_ids": list(base.id_map),
                    "id_map": dict(base.id_map),
                    "messages": pass_messages,
                    "expected_input_tokens": base.expected_input_tokens,
                    "context_hash": base.context_hash,
                    "work_id": base.work_id,
                    "chapter_index": base.chapter_index,
                    "prompt_sha256": prompt_sha256,
                    "prompt_fingerprint": fingerprint,
                    "prompt_version": PROMPT_VERSION,
                    "model": MODEL,
                    "provider": PROVIDER,
                    "seed": SEED,
                    "max_tokens": MAX_TOKENS,
                }
            )
    return out


# ---------------------------------------------------------------------------
# Output parsing
# ---------------------------------------------------------------------------
@dataclass
class ParsedOutput:
    issues: list[dict[str, Any]]
    confidence: float
    acceptance: dict[str, float]
    missing: list[str]
    duplicates: list[str]
    unknown: list[str]
    invalid_probabilities: list[str]
    unknown_issue_ids: list[str] = field(default_factory=list)

    @property
    def valid(self) -> bool:
        return not (
            self.missing
            or self.duplicates
            or self.unknown
            or self.invalid_probabilities
        )


def parse_output(parsed: Any, expected_ids: Sequence[str]) -> ParsedOutput:
    if not isinstance(parsed, dict):
        raise OutputError("output is not an object")
    allowed = set(expected_ids)
    issues_raw = parsed.get("issues")
    if not isinstance(issues_raw, list):
        raise OutputError("issues is not a list")
    issues: list[dict[str, Any]] = []
    unknown_issue_ids: list[str] = []
    for issue in issues_raw:
        if not isinstance(issue, dict):
            raise OutputError("issue is not an object")
        category = issue.get("category")
        severity = issue.get("severity")
        if category not in CATEGORIES or severity not in SEVERITIES:
            raise OutputError("issue category or severity invalid")
        for key in ("segment_id", "description", "quote"):
            if not isinstance(issue.get(key), str):
                raise OutputError(f"issue {key} is not a string")
        if issue["segment_id"] not in allowed:
            unknown_issue_ids.append(issue["segment_id"])
            continue
        issues.append(
            {
                "segment_id": issue["segment_id"],
                "category": category,
                "severity": severity,
                "description": issue["description"],
                "quote": issue["quote"],
            }
        )
    confidence = _as_float(parsed.get("confidence"))
    if confidence is None or not 0.0 <= confidence <= 1.0:
        raise OutputError("confidence invalid")
    entries = parsed.get("segment_acceptance")
    if not isinstance(entries, list):
        raise OutputError("segment_acceptance is not a list")
    acceptance: dict[str, float] = {}
    duplicates: list[str] = []
    unknown: list[str] = []
    invalid: list[str] = []
    for entry in entries:
        if not isinstance(entry, dict):
            raise OutputError("segment_acceptance entry is not an object")
        segment_id = entry.get("segment_id")
        probability = _as_float(entry.get("accept_probability"))
        if not isinstance(segment_id, str):
            raise OutputError("segment_acceptance segment_id is not a string")
        if segment_id not in allowed:
            unknown.append(segment_id)
            continue
        if segment_id in acceptance:
            duplicates.append(segment_id)
            continue
        if probability is None or not 0.0 <= probability <= 1.0:
            invalid.append(segment_id)
            continue
        acceptance[segment_id] = probability
    missing = [
        sid
        for sid in expected_ids
        if sid not in acceptance and sid not in duplicates and sid not in invalid
    ]
    return ParsedOutput(
        issues=issues,
        confidence=confidence,
        acceptance=acceptance,
        missing=missing,
        duplicates=duplicates,
        unknown=unknown,
        invalid_probabilities=invalid,
        unknown_issue_ids=unknown_issue_ids,
    )


# ---------------------------------------------------------------------------
# Metrics
# ---------------------------------------------------------------------------
def bin_index(probability: float, n_bins: int = N_BINS) -> int:
    if not 0.0 <= probability <= 1.0:
        raise ValueError(f"probability out of range: {probability}")
    if probability >= 1.0:
        return n_bins - 1
    return min(max(int(probability * n_bins), 0), n_bins - 1)


def reliability_table(probabilities: Sequence[float], labels: Sequence[bool]) -> list[dict[str, Any]]:
    if len(probabilities) != len(labels):
        raise ValueError("length mismatch")
    bins: list[dict[str, Any]] = []
    total = len(probabilities)
    for index in range(N_BINS):
        members = [i for i, p in enumerate(probabilities) if bin_index(p) == index]
        if not members:
            bins.append({"lo": round(index / N_BINS, 1), "hi": round((index + 1) / N_BINS, 1), "n": 0})
            continue
        mean_p = sum(probabilities[i] for i in members) / len(members)
        rate = sum(1 for i in members if labels[i]) / len(members)
        bins.append(
            {
                "lo": round(index / N_BINS, 1),
                "hi": round((index + 1) / N_BINS, 1),
                "n": len(members),
                "mean_p": round(mean_p, 6),
                "observed": round(rate, 6),
                "gap": round(rate - mean_p, 6),
            }
        )
    if total:
        bins.append({"n": total, "note": "total"})
    return bins


def ece_acceptance(probabilities: Sequence[float], labels: Sequence[bool]) -> float | None:
    if len(probabilities) != len(labels):
        raise ValueError("length mismatch")
    total = len(probabilities)
    if total == 0:
        return None
    value = 0.0
    for index in range(N_BINS):
        members = [i for i, p in enumerate(probabilities) if bin_index(p) == index]
        if not members:
            continue
        mean_p = sum(probabilities[i] for i in members) / len(members)
        rate = sum(1 for i in members if labels[i]) / len(members)
        value += len(members) / total * abs(rate - mean_p)
    return value


def brier_score(probabilities: Sequence[float], labels: Sequence[bool]) -> float | None:
    if len(probabilities) != len(labels):
        raise ValueError("length mismatch")
    if not probabilities:
        return None
    return sum((p - (1.0 if y else 0.0)) ** 2 for p, y in zip(probabilities, labels, strict=False)) / len(
        probabilities
    )


def bss_score(
    probabilities: Sequence[float], labels: Sequence[bool], p_ref: float | None = None
) -> float | None:
    if len(probabilities) != len(labels):
        raise ValueError("length mismatch")
    total = len(probabilities)
    if total == 0:
        return None
    base = (sum(1 for y in labels if y) / total) if p_ref is None else p_ref
    bs_model = (
        sum(
            (p - (1.0 if y else 0.0)) ** 2
            for p, y in zip(probabilities, labels, strict=False)
        )
        / total
    )
    bs_ref = sum((base - (1.0 if y else 0.0)) ** 2 for y in labels) / total
    if bs_ref == 0:
        return None
    value = 1.0 - bs_model / bs_ref
    return 0.0 if value == 0 else value


def cohen_kappa(gold: Sequence[str], pred: Sequence[str], labels: Sequence[str]) -> float | None:
    n = len(gold)
    if n == 0 or len(pred) != n:
        return None
    po = sum(1 for g, p in zip(gold, pred, strict=False) if g == p) / n
    gold_counts = Counter(gold)
    pred_counts = Counter(pred)
    pe = sum(gold_counts[label] * pred_counts[label] for label in labels) / (n * n)
    if pe >= 1.0:
        return None
    return (po - pe) / (1.0 - pe)


def roc_auc(probabilities: Sequence[float], labels: Sequence[bool]) -> float | None:
    if len(probabilities) != len(labels):
        raise ValueError("length mismatch")
    positives = sum(1 for y in labels if y)
    negatives = len(labels) - positives
    if positives == 0 or negatives == 0:
        return None
    pairs = sorted(zip(probabilities, labels, strict=False))
    rank_sum = 0.0
    i = 0
    while i < len(pairs):
        j = i
        while j + 1 < len(pairs) and pairs[j + 1][0] == pairs[i][0]:
            j += 1
        average_rank = (i + j) / 2.0 + 1.0
        for k in range(i, j + 1):
            if pairs[k][1]:
                rank_sum += average_rank
        i = j + 1
    return (rank_sum - positives * (positives + 1) / 2.0) / (positives * negatives)


def log_loss(probabilities: Sequence[float], labels: Sequence[bool], eps: float = 1e-12) -> float | None:
    if len(probabilities) != len(labels):
        raise ValueError("length mismatch")
    if not probabilities:
        return None
    total = 0.0
    for probability, label in zip(probabilities, labels, strict=False):
        p = min(max(probability, eps), 1.0 - eps)
        total += -(math.log(p) if label else math.log(1.0 - p))
    return total / len(probabilities)


def confusion_matrix(
    gold: Sequence[str], pred: Sequence[str], labels: Sequence[str] = ("accepted", "flagged", "repair")
) -> dict[str, dict[str, int]]:
    matrix = {g: {p: 0 for p in labels} for g in labels}
    for g, p in zip(gold, pred, strict=False):
        matrix[g][p] += 1
    return matrix


def binary_stats(gold: Sequence[str], pred: Sequence[str]) -> dict[str, Any]:
    tp = sum(1 for g, p in zip(gold, pred, strict=False) if g == "repair" and p == "repair")
    fp = sum(1 for g, p in zip(gold, pred, strict=False) if g != "repair" and p == "repair")
    fn = sum(1 for g, p in zip(gold, pred, strict=False) if g == "repair" and p != "repair")
    tn = sum(1 for g, p in zip(gold, pred, strict=False) if g != "repair" and p != "repair")
    n = tp + fp + fn + tn
    return {
        "tp": tp,
        "fp": fp,
        "fn": fn,
        "tn": tn,
        "n": n,
        "sensitivity": None if tp + fn == 0 else tp / (tp + fn),
        "specificity": None if tn + fp == 0 else tn / (tn + fp),
        "ppv": None if tp + fp == 0 else tp / (tp + fp),
        "npv": None if tn + fn == 0 else tn / (tn + fn),
        "prevalence": None if n == 0 else (tp + fn) / n,
    }


def quadratic_weighted_kappa(gold: Sequence[str], pred: Sequence[str]) -> float | None:
    index = {level: position for position, level in enumerate(SEVERITY_LEVELS)}
    n = len(gold)
    if n == 0:
        return None
    k = len(SEVERITY_LEVELS)
    observed = [[0] * k for _ in range(k)]
    gold_counts = [0] * k
    pred_counts = [0] * k
    for g, p in zip(gold, pred, strict=False):
        gi = index.get(g, 0)
        pi = index.get(p, 0)
        observed[gi][pi] += 1
        gold_counts[gi] += 1
        pred_counts[pi] += 1
    numerator = 0.0
    denominator = 0.0
    for i in range(k):
        for j in range(k):
            weight = (i - j) ** 2 / ((k - 1) ** 2)
            numerator += weight * observed[i][j]
            denominator += weight * gold_counts[i] * pred_counts[j] / n
    if denominator == 0:
        return None
    return 1.0 - numerator / denominator


def _prf(gold: set[tuple[Any, ...]], pred: set[tuple[Any, ...]]) -> dict[str, Any]:
    true_positive = len(gold & pred)
    precision = true_positive / len(pred) if pred else None
    recall = true_positive / len(gold) if gold else None
    f1 = (
        None
        if precision is None or recall is None or precision + recall == 0
        else 2 * precision * recall / (precision + recall)
    )
    return {"precision": precision, "recall": recall, "f1": f1, "tp": true_positive}


def localization_metrics(records: Sequence[SegmentRecord]) -> dict[str, Any]:
    gold_exact: set[tuple[Any, ...]] = set()
    gold_fuzzy: set[tuple[Any, ...]] = set()
    pred_exact: set[tuple[Any, ...]] = set()
    pred_fuzzy: set[tuple[Any, ...]] = set()
    for record in records:
        severity = record.case.opus_severity
        category = record.case.opus_category
        if category not in ("", "none") and severity not in ("", "none", "cosmetic"):
            gold_exact.add((record.segment_id, category, severity))
            gold_fuzzy.add((record.segment_id, category))
        for issue in record.retained_issues:
            pred_exact.add((record.segment_id, issue["category"], issue["severity"]))
            pred_fuzzy.add((record.segment_id, issue["category"]))
    return {"exact": _prf(gold_exact, pred_exact), "fuzzy": _prf(gold_fuzzy, pred_fuzzy)}


def percentile(values: Sequence[float], q: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    position = (len(ordered) - 1) * q / 100.0
    low = math.floor(position)
    high = math.ceil(position)
    if low == high:
        return ordered[low]
    return ordered[low] * (high - position) + ordered[high] * (position - low)


def bootstrap_metrics(
    records: Sequence[SegmentRecord], seed: int, resamples: int = RESAMPLES
) -> dict[str, Any]:
    """Paired percentile bootstrap over the analysis population.

    ``p_ref`` is recomputed on every resample because ``bss_score`` derives it
    from the sampled labels. Undefined replicates are skipped and counted.
    """
    n = len(records)
    if any(record.p_med_primary is None for record in records):
        raise ValueError("bootstrap requires the 3/3 analysis population")
    if n == 0:
        return {
            "kappa": {"low": None, "high": None, "n_valid": 0, "resamples": resamples},
            "ece": {"low": None, "high": None, "n_valid": 0, "resamples": resamples},
            "bss": {"low": None, "high": None, "n_valid": 0, "resamples": resamples},
            "auc": {"low": None, "high": None, "n_valid": 0, "resamples": resamples},
            "seed": seed,
        }
    rng = random.Random(seed)
    kappas: list[float] = []
    eces: list[float] = []
    bsses: list[float] = []
    aucs: list[float] = []
    for _ in range(resamples):
        sample = [records[rng.randrange(n)] for _ in range(n)]
        probs = [record.p_med_primary for record in sample]
        labels = [record.case.accepted for record in sample]
        gold = [record.case.opus_major for record in sample]
        pred = [record.machine_major_class for record in sample]
        kappa = cohen_kappa(gold, pred, ["accepted", "repair"])
        ece = ece_acceptance(probs, labels)
        p_ref = sum(1 for label in labels if label) / len(labels) if labels else None
        bss = bss_score(probs, labels, p_ref=p_ref)
        auc = roc_auc(probs, labels)
        if kappa is not None:
            kappas.append(kappa)
        if ece is not None:
            eces.append(ece)
        if bss is not None:
            bsses.append(bss)
        if auc is not None:
            aucs.append(auc)

    def ci(values: list[float]) -> dict[str, Any]:
        return {
            "low": None if not values else round(percentile(values, 2.5), 6),
            "high": None if not values else round(percentile(values, 97.5), 6),
            "n_valid": len(values),
            "resamples": resamples,
        }

    return {
        "kappa": ci(kappas),
        "ece": ci(eces),
        "bss": ci(bsses),
        "auc": ci(aucs),
        "seed": seed,
    }


# ---------------------------------------------------------------------------
# Segment records and issue aggregation
# ---------------------------------------------------------------------------
def aggregate_issues(
    pass_issues: Sequence[Sequence[Mapping[str, Any]]], n_passes: int | None = None
) -> list[dict[str, Any]]:
    """Replicate the v7 production majority aggregation for one segment."""
    n = len(pass_issues) if n_passes is None else n_passes
    if n <= 0:
        return []
    votes: dict[str, int] = defaultdict(int)
    severity: dict[str, str] = {}
    first: dict[str, Mapping[str, Any]] = {}
    order: list[str] = []
    for issues in pass_issues:
        seen: dict[str, str] = {}
        for issue in issues:
            category = str(issue.get("category") or "")
            sev = str(issue.get("severity") or "cosmetic")
            if category not in CATEGORIES:
                continue
            if sev not in SEVERITIES:
                sev = "cosmetic"
            if category not in first:
                first[category] = issue
                order.append(category)
                severity[category] = sev
            elif SEVERITY_RANK.get(sev, 0) > SEVERITY_RANK.get(severity[category], 0):
                severity[category] = sev
            if category not in seen or SEVERITY_RANK.get(sev, 0) > SEVERITY_RANK.get(seen[category], 0):
                seen[category] = sev
        for category in seen:
            votes[category] += 1
    kept: list[dict[str, Any]] = []
    for category in order:
        survived = votes[category] > n / 2 or (severity[category] == "critical" and votes[category] >= 1)
        if survived:
            issue = first[category]
            kept.append(
                {
                    "segment_id": str(issue.get("segment_id") or ""),
                    "category": category,
                    "severity": severity[category],
                    "description": str(issue.get("description") or ""),
                    "quote": str(issue.get("quote") or ""),
                }
            )
    return kept


def classify_issues(issues: Sequence[Mapping[str, Any]]) -> str:
    severities = {str(issue.get("severity")) for issue in issues}
    if severities & {"critical", "major"}:
        return "repair"
    if "minor" in severities:
        return "flagged"
    return "accepted"


def max_severity(issues: Sequence[Mapping[str, Any]]) -> str:
    if not issues:
        return "none"
    return max((str(issue.get("severity")) for issue in issues), key=lambda s: SEVERITY_RANK.get(s, -1))


def machine_major_class(issues: Sequence[Mapping[str, Any]]) -> str:
    major = any(str(issue.get("severity")) in ("critical", "major") for issue in issues)
    return "repair" if major else "accepted"


@dataclass
class SegmentRecord:
    segment_id: str
    set_name: str
    case: LabeledCase
    base_id: str
    probabilities: list[float | None]
    confidences: list[float | None]
    issues_by_pass: list[list[dict[str, Any]]]
    passes_present: list[bool] = field(default_factory=lambda: [True] * PASSES)

    @property
    def coverage(self) -> int:
        return sum(1 for value in self.probabilities if value is not None)

    @property
    def p_med_primary(self) -> float | None:
        if self.coverage != PASSES:
            return None
        return statistics.median([value for value in self.probabilities if value is not None])

    @property
    def p_med_sensitivity(self) -> float | None:
        values = [value for value in self.probabilities if value is not None]
        return statistics.median(values) if values else None

    @property
    def p_mean(self) -> float | None:
        values = [value for value in self.probabilities if value is not None]
        return sum(values) / len(values) if values else None

    @property
    def p_min(self) -> float | None:
        if self.coverage != PASSES:
            return None
        values = [value for value in self.probabilities if value is not None]
        return min(values)

    @property
    def p_max(self) -> float | None:
        if self.coverage != PASSES:
            return None
        values = [value for value in self.probabilities if value is not None]
        return max(values)

    @property
    def p_range(self) -> float | None:
        if self.coverage != PASSES:
            return None
        values = [value for value in self.probabilities if value is not None]
        return max(values) - min(values)

    @property
    def confidence_median(self) -> float | None:
        values = [value for value in self.confidences if value is not None]
        return statistics.median(values) if values else None

    @property
    def retained_issues(self) -> list[dict[str, Any]]:
        return aggregate_issues(
            self.issues_by_pass, n_passes=sum(1 for present in self.passes_present if present)
        )

    @property
    def machine_class(self) -> str:
        return classify_issues(self.retained_issues)

    @property
    def machine_major_class(self) -> str:
        return machine_major_class(self.retained_issues)

    @property
    def machine_severity(self) -> str:
        return max_severity(self.retained_issues)


def build_records(
    datasets: Datasets,
    payloads: Sequence[Mapping[str, Any]],
    raw_rows: Sequence[Mapping[str, Any]],
) -> dict[str, list[SegmentRecord]]:
    by_base: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for payload in payloads:
        by_base[str(payload["base_id"])].append(payload)
    # A failed lot may have been split into children that share the same
    # ``(base_id, pass_index)``; merge every child instead of overwriting.
    raw_by_key: dict[tuple[str, int], list[Mapping[str, Any]]] = defaultdict(list)
    for row in raw_rows:
        raw_by_key[(str(row.get("base_id")), int(row.get("pass_index", -1)))].append(row)

    records: list[SegmentRecord] = []
    seen: set[str] = set()
    for base_id, group in by_base.items():
        first = group[0]
        expected_ids = [str(sid) for sid in first.get("prompt_segment_ids") or []]
        id_map = {str(k): str(v) for k, v in (first.get("id_map") or {}).items()}
        for prompt_id in expected_ids:
            production_id = id_map[prompt_id]
            case = datasets.by_segment.get(production_id)
            if case is None:
                continue
            probabilities: list[float | None] = [None] * PASSES
            confidences: list[float | None] = [None] * PASSES
            issues_by_pass: list[list[dict[str, Any]]] = [[] for _ in range(PASSES)]
            passes_present = [False] * PASSES
            for pass_index in range(PASSES):
                for row in raw_by_key.get((base_id, pass_index), []):
                    if row.get("status") != "ok" or not isinstance(row.get("parsed"), dict):
                        continue
                    row_ids = [str(sid) for sid in row.get("prompt_segment_ids") or expected_ids]
                    try:
                        parsed = parse_output(row["parsed"], row_ids)
                    except OutputError:
                        continue
                    if not parsed.valid:
                        continue
                    if prompt_id in row_ids:
                        passes_present[pass_index] = True
                        confidences[pass_index] = parsed.confidence
                    if prompt_id in parsed.acceptance:
                        probabilities[pass_index] = parsed.acceptance[prompt_id]
                    issues_by_pass[pass_index].extend(
                        issue for issue in parsed.issues if issue["segment_id"] == prompt_id
                    )
            records.append(
                SegmentRecord(
                    segment_id=production_id,
                    set_name=case.set_name,
                    case=case,
                    base_id=base_id,
                    probabilities=probabilities,
                    confidences=confidences,
                    issues_by_pass=issues_by_pass,
                    passes_present=passes_present,
                )
            )
            seen.add(production_id)

    for set_name, cases in datasets.sets.items():
        for case in cases:
            if case.segment_id in seen:
                continue
            records.append(
                SegmentRecord(
                    segment_id=case.segment_id,
                    set_name=set_name,
                    case=case,
                    base_id="",
                    probabilities=[None] * PASSES,
                    confidences=[None] * PASSES,
                    issues_by_pass=[[] for _ in range(PASSES)],
                    passes_present=[False] * PASSES,
                )
            )
    out: dict[str, list[SegmentRecord]] = defaultdict(list)
    for record in records:
        out[record.set_name].append(record)
    for values in out.values():
        values.sort(key=lambda record: record.segment_id)
    return dict(out)


# ---------------------------------------------------------------------------
# Analysis
# ---------------------------------------------------------------------------
@dataclass
class SetAnalysis:
    name: str
    n: int
    n_3of3: int
    n_1plus: int
    n_0of3: int
    coverage: float
    exclusion: float
    kappa: float | None
    ece: float | None
    bss: float | None
    brier: float | None
    auc: float | None
    p_ref: float | None
    reliability: list[dict[str, Any]]
    ci: dict[str, Any]
    reference_ece: float | None = None
    reference_auc: float | None = None
    reference_brier: float | None = None
    reference_log_loss: float | None = None
    reference_reliability: list[dict[str, Any]] = field(default_factory=list)
    secondary: dict[str, Any] = field(default_factory=dict)
    sensitivity: dict[str, Any] = field(default_factory=dict)
    diagnostics: dict[str, Any] = field(default_factory=dict)
    floors: dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {
            "n": self.n,
            "n_3of3": self.n_3of3,
            "n_1plus": self.n_1plus,
            "n_0of3": self.n_0of3,
            "coverage_3of3": round(self.coverage, 6),
            "exclusion_0of3": round(self.exclusion, 6),
            "kappa_major": None if self.kappa is None else round(self.kappa, 6),
            "ece_acceptance": None if self.ece is None else round(self.ece, 6),
            "bss": None if self.bss is None else round(self.bss, 6),
            "brier": None if self.brier is None else round(self.brier, 6),
            "auc": None if self.auc is None else round(self.auc, 6),
            "p_ref": None if self.p_ref is None else round(self.p_ref, 6),
            "ci": self.ci,
            "reference_confidence": {
                "ece": None if self.reference_ece is None else round(self.reference_ece, 6),
                "auc": None if self.reference_auc is None else round(self.reference_auc, 6),
                "brier": None if self.reference_brier is None else round(self.reference_brier, 6),
                "log_loss": (
                    None if self.reference_log_loss is None else round(self.reference_log_loss, 6)
                ),
            },
            "log_loss": (
                None if self.secondary.get("log_loss") is None else round(self.secondary["log_loss"], 6)
            ),
            "secondary": self.secondary,
            "reliability": self.reliability,
            "reference_reliability": self.reference_reliability,
            "sensitivity": self.sensitivity,
            "diagnostics": self.diagnostics,
            "prevalence_floors": self.floors,
        }


def _core_metrics(records: Sequence[SegmentRecord]) -> dict[str, Any]:
    probabilities = [record.p_med_primary for record in records]
    labels = [record.case.accepted for record in records]
    gold = [record.case.opus_major for record in records]
    pred = [record.machine_major_class for record in records]
    p_ref = (sum(1 for label in labels if label) / len(labels)) if labels else None
    return {
        "kappa": cohen_kappa(gold, pred, ["accepted", "repair"]),
        "ece": ece_acceptance(probabilities, labels),
        "bss": bss_score(probabilities, labels),
        "brier": brier_score(probabilities, labels),
        "auc": roc_auc(probabilities, labels),
        "p_ref": p_ref,
    }


def secondary_metrics(records: Sequence[SegmentRecord]) -> dict[str, Any]:
    probabilities = [record.p_med_primary for record in records]
    labels = [record.case.accepted for record in records]
    gold_classes = [record.case.opus_class for record in records]
    pred_classes = [record.machine_class for record in records]
    gold_major = [record.case.opus_major for record in records]
    pred_major = [record.machine_major_class for record in records]
    gold_severity = [record.case.opus_severity for record in records]
    pred_severity = [record.machine_severity for record in records]
    return {
        "log_loss": log_loss(probabilities, labels),
        "confusion": confusion_matrix(gold_classes, pred_classes),
        "binary": binary_stats(gold_major, pred_major),
        "qwk_severity": quadratic_weighted_kappa(gold_severity, pred_severity),
        "localization": localization_metrics(records),
        "three_class_kappa": cohen_kappa(
            gold_classes, pred_classes, ["accepted", "flagged", "repair"]
        ),
    }


def analyze_set(
    name: str,
    records: Sequence[SegmentRecord],
    seed: int,
    resamples: int = RESAMPLES,
    all_records: Sequence[SegmentRecord] | None = None,
) -> SetAnalysis:
    n = len(records)
    primary = [record for record in records if record.coverage == PASSES]
    covered = [record for record in records if record.coverage >= 1]
    excluded = [record for record in records if record.coverage == 0]
    core = _core_metrics(primary)
    ci = bootstrap_metrics(primary, seed, resamples)
    probabilities = [record.p_med_primary for record in primary]
    labels = [record.case.accepted for record in primary]
    ref_records = [record for record in primary if record.case.reference_confidence is not None]
    ref_probs = [record.case.reference_confidence for record in ref_records]
    ref_labels = [record.case.accepted for record in ref_records]
    reference = {
        "ece": ece_acceptance(ref_probs, ref_labels) if ref_probs else None,
        "auc": roc_auc(ref_probs, ref_labels) if ref_probs else None,
        "brier": brier_score(ref_probs, ref_labels) if ref_probs else None,
        "log_loss": log_loss(ref_probs, ref_labels) if ref_probs else None,
        "reliability": reliability_table(ref_probs, ref_labels) if ref_probs else [],
    }
    sensitivity = _sensitivity(covered)
    diagnostics = _diagnostics(name, primary, all_records or records)
    floors = prevalence_floors(primary)
    secondary = secondary_metrics(primary)
    return SetAnalysis(
        name=name,
        n=n,
        n_3of3=len(primary),
        n_1plus=len(covered),
        n_0of3=len(excluded),
        coverage=len(primary) / n if n else 0.0,
        exclusion=len(excluded) / n if n else 0.0,
        kappa=core["kappa"],
        ece=core["ece"],
        bss=core["bss"],
        brier=core["brier"],
        auc=core["auc"],
        p_ref=core["p_ref"],
        reliability=reliability_table(probabilities, labels),
        ci=ci,
        reference_ece=reference["ece"],
        reference_auc=reference["auc"],
        reference_brier=reference["brier"],
        reference_log_loss=reference["log_loss"],
        reference_reliability=reference["reliability"],
        secondary=secondary,
        sensitivity=sensitivity,
        diagnostics=diagnostics,
        floors=floors,
    )


def _sensitivity(records: Sequence[SegmentRecord]) -> dict[str, Any]:
    probabilities = [record.p_med_sensitivity for record in records]
    labels = [record.case.accepted for record in records]
    return {
        "n": len(records),
        "coverage": ">=1 pass",
        "ece_acceptance": ece_acceptance(probabilities, labels),
        "bss": bss_score(probabilities, labels),
        "brier": brier_score(probabilities, labels),
        "log_loss": log_loss(probabilities, labels),
        "auc": roc_auc(probabilities, labels),
        "kappa_major": cohen_kappa(
            [record.case.opus_major for record in records],
            [record.machine_major_class for record in records],
            ["accepted", "repair"],
        ),
    }


def _diagnostics(
    name: str, primary: Sequence[SegmentRecord], all_records: Sequence[SegmentRecord]
) -> dict[str, Any]:
    # P4 must see the real base lot, including its dev and test segments.
    all_by_lot: dict[str, list[float]] = defaultdict(list)
    for record in all_records:
        if record.base_id and record.p_med_primary is not None:
            all_by_lot[record.base_id].append(record.p_med_primary)
    set_lots = {record.base_id for record in primary if record.base_id}
    multi = [
        values
        for base_id, values in all_by_lot.items()
        if base_id in set_lots and len(values) >= 2
    ]
    non_zero = sum(1 for values in multi if statistics.pstdev(values) > 0)
    confidence_ece = ece_acceptance(
        [record.confidence_median for record in primary],
        [record.case.accepted for record in primary],
    )
    p_med_ece = ece_acceptance(
        [record.p_med_primary for record in primary],
        [record.case.accepted for record in primary],
    )
    critical_major = [record for record in primary if record.machine_major_class == "repair"]
    # P6 minor population: any segment bearing a minor issue, even if it also
    # bears a more severe issue.
    minor = [
        record
        for record in primary
        if any(issue["severity"] == "minor" for issue in record.retained_issues)
    ]
    high_on_major = sum(1 for record in critical_major if record.p_med_primary > 0.5)
    high_on_minor = sum(1 for record in minor if record.p_med_primary > 0.8)
    strata = {"<=0.1": [], "0.1-0.3": [], ">0.3": []}
    for record in primary:
        spread = record.p_range
        if spread is None:
            continue
        key = "<=0.1" if spread <= 0.1 else "0.1-0.3" if spread <= 0.3 else ">0.3"
        strata[key].append(record)
    stratum_metrics = {
        key: {
            "n": len(values),
            "ece": ece_acceptance(
                [record.p_med_primary for record in values],
                [record.case.accepted for record in values],
            ),
            "bss": bss_score(
                [record.p_med_primary for record in values],
                [record.case.accepted for record in values],
            ),
        }
        for key, values in strata.items()
    }
    return {
        "p4_resolution": {
            "batches_size_ge_2": len(multi),
            "batches_with_positive_std": non_zero,
            "fraction": round(non_zero / len(multi), 6) if multi else None,
            "prediction_pass": None if not multi else non_zero / len(multi) >= 0.80,
        },
        "p5_event_alignment": {
            "ece_p_med": p_med_ece,
            "ece_confidence_v8": confidence_ece,
            "prediction_pass": (
                None
                if p_med_ece is None or confidence_ece is None
                else p_med_ece < confidence_ece
            ),
        },
        "p6_coherence": {
            "critical_major_n": len(critical_major),
            "critical_major_high_p": high_on_major,
            "critical_major_high_rate": (
                round(high_on_major / len(critical_major), 6) if critical_major else None
            ),
            "minor_n": len(minor),
            "minor_high_p": high_on_minor,
            "minor_high_rate": round(high_on_minor / len(minor), 6) if minor else None,
            "prediction_pass": (
                (not critical_major or high_on_major / len(critical_major) <= 0.20)
                and (not minor or high_on_minor / len(minor) <= 0.20)
            ),
        },
        "m4_p_range_strata": stratum_metrics,
        "set": name,
        "n_records": len(all_records),
    }


def prevalence_floors(records: Sequence[SegmentRecord]) -> dict[str, Any]:
    probabilities = [record.p_med_primary for record in records]
    labels = [record.case.accepted for record in records]
    if not probabilities:
        return {}
    base = sum(1 for label in labels if label) / len(labels)
    constant_base = [base] * len(labels)
    constant_v2 = [V2_ADJUSTMENT_RATE] * len(labels)
    return {
        "constant_base_rate": {
            "rate": round(base, 6),
            "ece": ece_acceptance(constant_base, labels),
            "bss": bss_score(constant_base, labels),
            "eligible": False,
        },
        "constant_v2_rate": {
            "rate": V2_ADJUSTMENT_RATE,
            "ece": ece_acceptance(constant_v2, labels),
            "bss": bss_score(constant_v2, labels),
            "eligible": False,
        },
    }


# ---------------------------------------------------------------------------
# Gate, classification, v8-B
# ---------------------------------------------------------------------------
def gate_for_set(analysis: SetAnalysis) -> dict[str, Any]:
    kappa_ok = analysis.kappa is not None and analysis.kappa >= KAPPA_MIN
    ece_ok = analysis.ece is not None and analysis.ece <= ECE_MAX
    bss_ok = analysis.bss is not None and analysis.bss > BSS_MIN
    bss_ci_low = analysis.ci.get("bss", {}).get("low")
    interval_ok = bss_ci_low is not None and bss_ci_low > 0
    if analysis.name == "test":
        passed = kappa_ok and ece_ok and bss_ok and interval_ok
    else:
        passed = kappa_ok and ece_ok and bss_ok
    reasons: list[str] = []
    if not kappa_ok:
        reasons.append("kappa < 0.30 or undefined")
    if not ece_ok:
        reasons.append("ECE > 0.10 or undefined")
    if not bss_ok:
        reasons.append("BSS <= 0 or undefined")
    if analysis.name == "test" and not interval_ok:
        reasons.append("BSS CI lower bound <= 0")
    return {
        "kappa_ok": kappa_ok,
        "ece_ok": ece_ok,
        "bss_ok": bss_ok,
        "bss_interval_ok": interval_ok,
        "pass": passed,
        "reasons": reasons,
    }


def classify_result(
    test: SetAnalysis, challenge: SetAnalysis
) -> dict[str, Any]:
    coverage_ok = test.coverage >= COVERAGE_MIN and challenge.coverage >= COVERAGE_MIN
    exclusion_ok = test.exclusion <= EXCLUSION_MAX and challenge.exclusion <= EXCLUSION_MAX
    test_gate = gate_for_set(test)
    challenge_gate = gate_for_set(challenge)
    combined = test_gate["pass"] and challenge_gate["pass"]
    kappa_both = (
        test.kappa is not None
        and challenge.kappa is not None
        and test.kappa >= KAPPA_MIN
        and challenge.kappa >= KAPPA_MIN
    )
    bss_both = (
        test.bss is not None
        and challenge.bss is not None
        and test.bss > 0
        and challenge.bss > 0
        and (test.ci.get("bss", {}).get("low") or 0) > 0
    )
    ece_inconclusive = (
        test.ece is not None
        and challenge.ece is not None
        and (test.ece > ECE_MAX or challenge.ece > ECE_MAX)
        and test.ece <= ECE_NEGATIVE_MAX
        and challenge.ece <= ECE_NEGATIVE_MAX
    )
    if not exclusion_ok:
        verdict = "run_invalide"
    elif not coverage_ok:
        verdict = "inconclusif_couverture"
    elif combined:
        verdict = "succes"
    elif kappa_both and bss_both and ece_inconclusive:
        verdict = "inconclusif_calibration"
    else:
        verdict = "negatif_clair"
    return {
        "verdict": verdict,
        "coverage_ok": coverage_ok,
        "exclusion_ok": exclusion_ok,
        "test_gate": test_gate,
        "challenge_gate": challenge_gate,
        "combined_gate_pass": combined,
        "kappa_both": kappa_both,
        "bss_both": bss_both,
        "ece_inconclusive": ece_inconclusive,
    }


def v8_b(records: Sequence[SegmentRecord]) -> dict[str, Any]:
    primary = [record for record in records if record.coverage == PASSES]
    retained = []
    for record in primary:
        values = [value for value in record.probabilities if value is not None]
        binary = [value >= 0.5 for value in values]
        if len(binary) == PASSES and len(set(binary)) == 1:
            retained.append(record)
    coverage = len(retained) / len(primary) if primary else 0.0
    core = _core_metrics(retained)
    return {
        "n_primary": len(primary),
        "n_retained": len(retained),
        "coverage": round(coverage, 6),
        "kappa_major": core["kappa"],
        "ece_acceptance": core["ece"],
        "bss": core["bss"],
        "eligible": bool(
            coverage >= 0.70
            and core["kappa"] is not None
            and core["kappa"] >= KAPPA_MIN
            and core["ece"] is not None
            and core["ece"] <= ECE_MAX
            and core["bss"] is not None
            and core["bss"] > 0
        ),
    }


def second_annotator_trigger(
    test: SetAnalysis, challenge: SetAnalysis, enabled: bool = False
) -> dict[str, Any]:
    reasons: list[str] = []
    for analysis in (test, challenge):
        if analysis.ece is not None and abs(analysis.ece - ECE_MAX) < NEAR_GATE_ECE:
            reasons.append(f"{analysis.name}: ECE {analysis.ece:.4f} within 0.02 of 0.10")
        low = analysis.ci.get("bss", {}).get("low")
        if low is not None and abs(low) < NEAR_GATE_BSS:
            reasons.append(f"{analysis.name}: BSS CI lower {low:.4f} within 0.02 of 0")
    return {
        "enabled": enabled,
        "triggered": bool(reasons),
        "reasons": reasons,
        "cap_usd": SECOND_ANNOTATOR_CAP_USD,
        "note": (
            "enabled by flag; runs only when the frozen trigger fires"
            if enabled
            else "disabled by default; no call is made"
        ),
    }


def select_second_annotator_cases(
    datasets: Datasets, n_per_class: int = 20, seed: int = SEED
) -> list[LabeledCase]:
    pool = list(datasets.sets.get("challenge", [])) + list(datasets.sets.get("enriched", []))
    selected: list[LabeledCase] = []
    for opus_class in ("accepted", "flagged", "repair"):
        group = [case for case in pool if case.opus_class == opus_class]
        group.sort(key=lambda case: sha256_text(f"{seed}:second:{case.segment_id}"))
        selected.extend(group[:n_per_class])
    return selected


def second_annotator_payloads(
    payloads: Sequence[Mapping[str, Any]], cases: Sequence[LabeledCase]
) -> list[dict[str, Any]]:
    selected_ids = {case.segment_id for case in cases}
    out: list[dict[str, Any]] = []
    seen_bases: set[str] = set()
    for payload in payloads:
        if int(payload.get("pass_index", 0)) != 0:
            continue
        if payload.get("set_name") not in ("challenge", "enriched"):
            continue
        id_map = {str(k): str(v) for k, v in (payload.get("id_map") or {}).items()}
        if not any(production in selected_ids for production in id_map.values()):
            continue
        base_id = str(payload.get("base_id"))
        if base_id in seen_bases:
            continue
        seen_bases.add(base_id)
        child = dict(payload)
        child["audit_id"] = f"second.{payload['audit_id']}"
        child["second_annotator"] = True
        out.append(child)
    return out


async def run_second_annotator(
    payloads: Sequence[Mapping[str, Any]],
    cases: Sequence[LabeledCase],
    client: JudgeClient,
    guard: CostGuard | None = None,
    concurrency: int = CONCURRENCY,
) -> dict[str, Any]:
    selected = second_annotator_payloads(payloads, cases)
    guard = guard or CostGuard(cap_usd=SECOND_ANNOTATOR_CAP_USD)
    summary = await execute_payloads(selected, client, guard, concurrency=concurrency)
    return {
        "cases": len(cases),
        "payloads": len(selected),
        "calls": summary["calls"],
        "ok": summary["ok"],
        "errors": summary["errors"],
        "split": summary["split"],
        "spent_usd": summary["spent_usd"],
        "blocked": summary["blocked"],
        "blocked_reason": summary["blocked_reason"],
        "failed": summary["failed"],
        "stop_reason": summary["stop_reason"],
        "rows": summary["rows"],
    }


# ---------------------------------------------------------------------------
# Cost guard
# ---------------------------------------------------------------------------
def estimate_cost(input_tokens: int, output_tokens: int) -> float:
    return max(0, input_tokens) * PRICE_INPUT + max(0, output_tokens) * PRICE_OUTPUT


def projected_call_cost(payload: Mapping[str, Any]) -> float:
    """Conservative per-call upper bound: 1 token per character + max_tokens."""
    chars = sum(len(str(message.get("content") or "")) for message in payload.get("messages") or [])
    input_upper = max(int(payload.get("expected_input_tokens") or 0), chars)
    return estimate_cost(input_upper, MAX_TOKENS)


_PROTOCOL_CAP_LINE_RE = re.compile(
    r"^\s*[-*]?\s*(?P<label>[^\n:]*):\s*\*\*\s*(?:environ\s*|about\s*)?"
    r"(?P<amount>[0-9]+(?:[.,][0-9]+)?)\s*USD\s*\*\*",
    re.IGNORECASE | re.MULTILINE,
)
_PROTOCOL_STOP_RE = re.compile(
    r"(?:arr[e\u00ea]t\s+[a\u00e0]|stop\s+at)\s+\*\*\s*"
    r"(?P<percent>[0-9]+(?:[.,][0-9]+)?)\s*%"
    r"(?:\s*=\s*(?P<amount>[0-9]+(?:[.,][0-9]+)?)\s*USD)?",
    re.IGNORECASE,
)


def _fold_label(text: str) -> str:
    return "".join(
        char
        for char in unicodedata.normalize("NFKD", text.casefold())
        if not unicodedata.combining(char)
    )


@dataclass(frozen=True)
class Budget:
    """Effective judge budget, bound to the preregistered protocol."""

    judge_cap_usd: float
    stop_fraction: float
    second_annotator_cap_usd: float = SECOND_ANNOTATOR_CAP_USD
    source: str = "default"

    @property
    def stop_at_usd(self) -> float:
        return self.judge_cap_usd * self.stop_fraction

    def as_dict(self) -> dict[str, Any]:
        return {
            "judge_cap_usd": self.judge_cap_usd,
            "stop_fraction": self.stop_fraction,
            "second_annotator_cap_usd": self.second_annotator_cap_usd,
            "stop_at_usd": round(self.stop_at_usd, 8),
            "source": self.source,
        }


def validate_budget(cap_usd: float, stop_fraction: float) -> None:
    if not math.isfinite(cap_usd) or cap_usd <= 0:
        raise JudgeV8Error("judge cap must be a positive finite amount")
    if not math.isfinite(stop_fraction) or not 0 < stop_fraction <= 1:
        raise JudgeV8Error("budget stop fraction must be in (0, 1]")


def _unique_amount(values: Sequence[float], *, label: str) -> float:
    unique = sorted({round(value, 8) for value in values})
    if len(unique) > 1:
        raise JudgeV8Error(f"ambiguous protocol {label} caps: {unique}")
    return unique[0]


def parse_protocol_budget(path: Path | None) -> Budget | None:
    """Read the hard cap and checkpoint declared by the protocol document.

    The preregistration is the source of truth for the cap: the harness must
    never enforce a budget that the protocol did not freeze. The parser
    recognises both the legacy French wordings (v8
    "Plafond de la phase juge : **25 USD**", v8.1
    "Plafond dur : **5 USD**. Arret a **80 % = 4 USD**") and their English
    translations ("Judge phase cap: **25 USD**", "Hard cap: **5 USD**.
    Stop at **80 % = 4 USD**"), tolerates accented or unaccented "arret a",
    and refuses ambiguous judge caps. If a document contains both the v8 phase
    cap and a tighter v8.1 hard cap, the tighter cap wins.
    """
    if path is None or not path.exists():
        return None
    text = path.read_text(encoding="utf-8")
    judge_caps: list[float] = []
    hard_caps: list[float] = []
    other_caps: list[float] = []
    for match in _PROTOCOL_CAP_LINE_RE.finditer(text):
        label = _fold_label(match.group("label"))
        if "plafond" not in label and not re.search(r"\bcap\b", label):
            continue
        amount = float(match.group("amount").replace(",", "."))
        if "second" in label or "annotateur" in label or "annotator" in label:
            continue
        if "total" in label and not any(
            word in label for word in ("juge", "judge", "phase")
        ):
            continue
        if "juge" in label or "judge" in label or "phase" in label:
            judge_caps.append(amount)
        elif "dur" in label or "hard" in label:
            hard_caps.append(amount)
        else:
            other_caps.append(amount)
    if judge_caps:
        cap_usd = _unique_amount(judge_caps, label="judge")
    elif hard_caps:
        cap_usd = _unique_amount(hard_caps, label="hard")
    elif other_caps:
        cap_usd = _unique_amount(other_caps, label="budget")
    else:
        return None
    if judge_caps and hard_caps:
        cap_usd = min(cap_usd, _unique_amount(hard_caps, label="hard"))

    stop_fractions: list[float] = []
    stop_amounts: list[float] = []
    for match in _PROTOCOL_STOP_RE.finditer(text):
        stop_fractions.append(float(match.group("percent").replace(",", ".")) / 100.0)
        if match.group("amount") is not None:
            stop_amounts.append(float(match.group("amount").replace(",", ".")))
    stop_fraction = (
        _unique_amount(stop_fractions, label="stop fraction")
        if stop_fractions
        else BUDGET_STOP_FRACTION
    )
    validate_budget(cap_usd, stop_fraction)
    expected_stop = cap_usd * stop_fraction
    for declared in stop_amounts:
        if abs(declared - expected_stop) > max(1e-6, expected_stop * 1e-6):
            raise JudgeV8Error(
                f"protocol stop amount {declared} USD is inconsistent with "
                f"{cap_usd} USD x {stop_fraction} = {expected_stop} USD"
            )
    return Budget(cap_usd, stop_fraction, source="protocol")


def resolve_budget(
    *,
    protocol_path: Path | None,
    judge_cap_usd: float | None,
    stop_fraction: float | None,
) -> Budget:
    """Budget frozen at prepare time: CLI override, else protocol, else v8 default."""
    protocol_budget = parse_protocol_budget(protocol_path)
    cap_usd = judge_cap_usd
    if cap_usd is None:
        cap_usd = protocol_budget.judge_cap_usd if protocol_budget else JUDGE_CAP_USD
    fraction = stop_fraction
    if fraction is None:
        fraction = protocol_budget.stop_fraction if protocol_budget else BUDGET_STOP_FRACTION
    validate_budget(cap_usd, fraction)
    if protocol_budget is not None and cap_usd > protocol_budget.judge_cap_usd + 1e-9:
        raise JudgeV8Error(
            f"judge cap {cap_usd} exceeds the protocol cap {protocol_budget.judge_cap_usd}"
        )
    if protocol_budget is not None and fraction > protocol_budget.stop_fraction + 1e-9:
        raise JudgeV8Error(
            f"stop fraction {fraction} loosens the protocol checkpoint "
            f"{protocol_budget.stop_fraction}"
        )
    source = "cli" if judge_cap_usd is not None or stop_fraction is not None else (
        "protocol" if protocol_budget is not None else "default"
    )
    return Budget(cap_usd, fraction, source=source)


def budget_from_dict(raw: Mapping[str, Any], *, default_source: str = "manifest") -> Budget:
    cap_usd = _as_float(raw.get("judge_cap_usd"))
    stop_fraction = _as_float(raw.get("stop_fraction"))
    if cap_usd is None or stop_fraction is None:
        raise JudgeV8Error("budget is missing judge_cap_usd or stop_fraction")
    validate_budget(cap_usd, stop_fraction)
    second = _as_float(raw.get("second_annotator_cap_usd"))
    return Budget(
        cap_usd,
        stop_fraction,
        second_annotator_cap_usd=(
            second if second is not None and second > 0 else SECOND_ANNOTATOR_CAP_USD
        ),
        source=str(raw.get("source") or default_source),
    )


def budget_from_manifest(manifest: Mapping[str, Any]) -> Budget | None:
    raw = manifest.get("budget")
    if not isinstance(raw, Mapping):
        return None
    return budget_from_dict(raw)


def resolve_run_budget(
    manifest: Mapping[str, Any],
    *,
    protocol_path: Path | None,
    judge_cap_usd: float | None,
    stop_fraction: float | None,
    extra_budget: Budget | None = None,
) -> Budget:
    """Budget used by ``run``: never looser than the prepared or protocol cap."""
    prepared = budget_from_manifest(manifest)
    protocol_budget = parse_protocol_budget(protocol_path)
    candidates = [b for b in (prepared, protocol_budget, extra_budget) if b is not None]
    caps = [b.judge_cap_usd for b in candidates]
    stops = [b.stop_fraction for b in candidates]
    if not caps and judge_cap_usd is None:
        raise JudgeV8Error(
            "manifest has no budget; re-prepare or pass --judge-cap-usd explicitly"
        )
    cap_usd = min(caps) if caps else JUDGE_CAP_USD
    fraction = min(stops) if stops else BUDGET_STOP_FRACTION
    source = "prepared"
    if extra_budget is not None and extra_budget.judge_cap_usd <= cap_usd + 1e-9:
        source = "repair"
    if protocol_budget is not None and protocol_budget.judge_cap_usd <= cap_usd + 1e-9:
        source = "protocol"
    if judge_cap_usd is not None:
        cap_usd = judge_cap_usd
        source = "cli"
    if stop_fraction is not None:
        if stops and stop_fraction > min(stops) + 1e-9:
            raise JudgeV8Error(
                f"run stop fraction {stop_fraction} loosens the prepared/protocol checkpoint "
                f"{min(stops)}"
            )
        fraction = stop_fraction
        source = "cli"
    validate_budget(cap_usd, fraction)
    if prepared is not None and cap_usd > prepared.judge_cap_usd + 1e-9:
        raise JudgeV8Error(
            f"run cap {cap_usd} exceeds the prepared cap {prepared.judge_cap_usd}"
        )
    if protocol_budget is not None and cap_usd > protocol_budget.judge_cap_usd + 1e-9:
        raise JudgeV8Error(
            f"run cap {cap_usd} exceeds the protocol cap {protocol_budget.judge_cap_usd}"
        )
    if extra_budget is not None and cap_usd > extra_budget.judge_cap_usd + 1e-9:
        raise JudgeV8Error(
            f"run cap {cap_usd} exceeds the repair cap {extra_budget.judge_cap_usd}"
        )
    return Budget(
        cap_usd,
        fraction,
        second_annotator_cap_usd=(
            prepared.second_annotator_cap_usd if prepared else SECOND_ANNOTATOR_CAP_USD
        ),
        source=source,
    )


def repair_budget(out_dir: Path) -> Budget | None:
    """Budget that caps a repaired run, read from its repair manifest.

    A v8.1 repair reuses the v8 prepared manifest (25 USD), so the repair
    manifest is the only durable record of the tighter preregistered cap.
    New manifests record the frozen budget values; legacy manifests are read
    through their ``repair_protocol_path``.
    """
    for candidate in (out_dir / "repair_manifest.json", out_dir.parent / "repair_manifest.json"):
        if not candidate.exists():
            continue
        data = read_json(candidate)
        if not isinstance(data, Mapping):
            raise JudgeV8Error(f"{candidate}: repair manifest object expected")
        raw_budget = data.get("budget")
        if isinstance(raw_budget, Mapping):
            return budget_from_dict(raw_budget, default_source="repair_manifest")
        raw_path = data.get("repair_protocol_path")
        if not isinstance(raw_path, str) or not raw_path:
            raise JudgeV8Error(
                f"{candidate}: repair protocol path missing; refusing to infer a budget"
            )
        path = Path(raw_path)
        if not path.is_absolute():
            path = _repo_root() / path
        parsed = parse_protocol_budget(path)
        if parsed is None:
            raise JudgeV8Error(f"{candidate}: repair protocol declares no budget")
        return parsed
    return None


class CostGuard:
    """Reserve-before-call guard: hard cap is never exceeded, 80% stops the run."""

    def __init__(self, cap_usd: float = JUDGE_CAP_USD, stop_fraction: float = BUDGET_STOP_FRACTION):
        if not math.isfinite(cap_usd) or cap_usd <= 0:
            raise ValueError("cap must be positive")
        if not math.isfinite(stop_fraction) or not 0 < stop_fraction <= 1:
            raise ValueError("stop fraction must be in (0, 1]")
        self.cap_usd = cap_usd
        self.stop_fraction = stop_fraction
        self.spent_usd = 0.0
        self.committed_usd = 0.0
        self.blocked_reason: str | None = None

    @property
    def stop_at_usd(self) -> float:
        return self.cap_usd * self.stop_fraction

    @property
    def blocked(self) -> bool:
        return self.blocked_reason is not None

    def try_reserve(self, projected_usd: float) -> bool:
        if self.blocked_reason is not None:
            return False
        if self.spent_usd >= self.cap_usd:
            self.blocked_reason = "budget_cap"
            return False
        if self.spent_usd + self.committed_usd >= self.stop_at_usd:
            self.blocked_reason = "budget_80_percent"
            return False
        if self.spent_usd + self.committed_usd + projected_usd > self.cap_usd:
            self.blocked_reason = "budget_cap"
            return False
        self.committed_usd += projected_usd
        return True

    def release(self, reserved_usd: float) -> None:
        self.committed_usd = max(0.0, self.committed_usd - reserved_usd)

    def settle(self, reserved_usd: float, actual_usd: float) -> None:
        self.committed_usd = max(0.0, self.committed_usd - reserved_usd)
        self.spent_usd += max(0.0, actual_usd)
        if self.spent_usd >= self.cap_usd:
            self.blocked_reason = "budget_cap"
        elif self.spent_usd + self.committed_usd >= self.stop_at_usd and self.blocked_reason is None:
            self.blocked_reason = "budget_80_percent"


# ---------------------------------------------------------------------------
# Judge client
# ---------------------------------------------------------------------------
@dataclass
class CallResult:
    status: str
    content: str | None = None
    parsed: dict[str, Any] | None = None
    input_tokens: int = 0
    output_tokens: int = 0
    cached_tokens: int = 0
    cost_usd: float | None = 0.0
    latency_ms: int = 0
    attempts: int = 1
    finish_reason: str = ""
    model: str = ""
    error: str | None = None
    invalid_output: bool = False
    truncated: bool = False


class CostUnavailable(JudgeV8Error):
    """The call cost cannot be trusted or derived; the run must fail closed."""


def _card_cost(
    card: Mapping[str, Any],
    input_tokens: int,
    output_tokens: int,
    cached_tokens: int,
) -> float:
    """Price one call without double-counting cached prompt tokens."""
    price_in = float(card.get("input_cost_per_token") or 0.0)
    price_out = float(card.get("output_cost_per_token") or 0.0)
    price_cache = float(
        card.get("cache_read_input_token_cost")
        or card.get("input_cost_per_token")
        or 0.0
    )
    cached = min(max(0, cached_tokens), max(0, input_tokens))
    return (
        (max(0, input_tokens) - cached) * price_in
        + max(0, output_tokens) * price_out
        + cached * price_cache
    )


def _sdk_model_cost(
    model: str, input_tokens: int, output_tokens: int, cached_tokens: int
) -> float:
    try:
        import litellm

        card = litellm.model_cost.get(model) or litellm.model_cost.get(model.split("/")[-1])
        if card:
            return _card_cost(card, input_tokens, output_tokens, cached_tokens)
    except Exception:  # noqa: BLE001 - optional SDK lookup
        pass
    if model == MODEL:
        # The protocol fixes this model's card (0.05 / 0.90 USD per M tokens).
        return estimate_cost(input_tokens, output_tokens)
    raise CostUnavailable(f"no model cost for {model}")


def usage_tokens(usage: Mapping[str, Any] | None) -> tuple[int, int, int]:
    """Extract input, output and cached tokens; missing usage fails closed."""
    if not isinstance(usage, Mapping):
        raise CostUnavailable("missing usage")
    input_raw = usage.get("prompt_tokens")
    if input_raw is None:
        input_raw = usage.get("input_tokens")
    output_raw = usage.get("completion_tokens")
    if output_raw is None:
        output_raw = usage.get("output_tokens")
    if input_raw is None and output_raw is None:
        raise CostUnavailable("usage has no token counts")
    details = usage.get("prompt_tokens_details") or usage.get("input_tokens_details") or {}
    cached_raw = details.get("cached_tokens") if isinstance(details, Mapping) else 0
    input_tokens = int(input_raw or 0)
    output_tokens = int(output_raw or 0)
    cached_tokens = int(cached_raw or 0)
    if input_tokens < 0 or output_tokens < 0 or cached_tokens < 0:
        raise CostUnavailable("negative token usage")
    return input_tokens, output_tokens, cached_tokens


def resolve_cost(
    usage: Mapping[str, Any],
    *,
    model: str,
    input_tokens: int,
    output_tokens: int,
    cached_tokens: int,
) -> float:
    raw = usage.get("cost")
    if raw is not None:
        value = _as_float(raw)
        if value is not None and value >= 0:
            return value
        # Invalid provider cost (NaN, negative, non-numeric): fall through.
    if input_tokens < 0 or output_tokens < 0 or cached_tokens < 0:
        raise CostUnavailable("negative token usage")
    if input_tokens == 0 and output_tokens == 0:
        raise CostUnavailable("no cost and no token usage")
    return _sdk_model_cost(model, input_tokens, output_tokens, cached_tokens)


class JudgeClient(Protocol):
    async def call(self, payload: Mapping[str, Any]) -> CallResult: ...


def response_model(data: Mapping[str, Any], requested: str) -> str:
    """Model that actually served the response; a fallback must be priced as itself."""
    return _as_str(data.get("model")) or requested


class HttpJudgeClient:
    """One HTTP attempt per call; retries and splitting are owned by the runner."""

    def __init__(
        self,
        *,
        api_key: str,
        base_url: str = "https://openrouter.ai/api/v1",
        model: str = MODEL,
        timeout_s: float = TIMEOUT_S,
    ):
        if not api_key:
            raise JudgeV8Error("missing API key")
        self.api_key = api_key
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.timeout_s = timeout_s

    async def call(self, payload: Mapping[str, Any]) -> CallResult:
        import httpx

        started = time.perf_counter()
        body = {
            "model": self.model,
            "messages": list(payload["messages"]),
            "temperature": TEMPERATURE,
            "max_tokens": MAX_TOKENS,
            "response_format": build_schema(),
        }
        try:
            async with httpx.AsyncClient(timeout=self.timeout_s) as client:
                response = await client.post(
                    f"{self.base_url}/chat/completions",
                    headers={"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"},
                    json=body,
                )
            latency_ms = int((time.perf_counter() - started) * 1000)
            if response.status_code >= 500 or response.status_code == 429:
                return CallResult(
                    status="error",
                    latency_ms=latency_ms,
                    error=f"retryable HTTP {response.status_code}",
                )
            response.raise_for_status()
            data = response.json()
            if not isinstance(data, Mapping):
                return CallResult(
                    status="error",
                    latency_ms=latency_ms,
                    cost_usd=None,
                    model=self.model,
                    error="untrusted cost: response is not an object",
                )
            served_model = response_model(data, self.model)
            try:
                input_tokens, output_tokens, cached_tokens = usage_tokens(data.get("usage"))
            except CostUnavailable as exc:
                return CallResult(
                    status="error",
                    latency_ms=latency_ms,
                    cost_usd=None,
                    model=served_model,
                    error=f"untrusted cost: {exc}",
                )
            usage = data.get("usage") or {}
            try:
                cost = resolve_cost(
                    usage,
                    model=served_model,
                    input_tokens=input_tokens,
                    output_tokens=output_tokens,
                    cached_tokens=cached_tokens,
                )
            except CostUnavailable as exc:
                return CallResult(
                    status="error",
                    input_tokens=input_tokens,
                    output_tokens=output_tokens,
                    cached_tokens=cached_tokens,
                    cost_usd=None,
                    latency_ms=latency_ms,
                    model=served_model,
                    error=f"untrusted cost: {exc}",
                )
            choices = data.get("choices")
            choice = choices[0] if isinstance(choices, list) and choices else {}
            if not isinstance(choice, Mapping):
                choice = {}
            message = choice.get("message")
            if not isinstance(message, Mapping):
                message = {}
            content = message.get("content")
            finish_reason = str(choice.get("finish_reason") or "")
            if not isinstance(content, str):
                return CallResult(
                    status="error",
                    input_tokens=input_tokens,
                    output_tokens=output_tokens,
                    cached_tokens=cached_tokens,
                    cost_usd=cost,
                    latency_ms=latency_ms,
                    finish_reason=finish_reason,
                    model=served_model,
                    error="missing message content",
                )
            truncated = finish_reason in ("length", "max_tokens")
            try:
                parsed = json.loads(content)
            except json.JSONDecodeError as exc:
                return CallResult(
                    status="error",
                    content=content,
                    input_tokens=input_tokens,
                    output_tokens=output_tokens,
                    cached_tokens=cached_tokens,
                    cost_usd=cost,
                    latency_ms=latency_ms,
                    finish_reason=finish_reason,
                    model=served_model,
                    error=f"invalid JSON: {exc}",
                    invalid_output=True,
                    truncated=truncated,
                )
            return CallResult(
                status="ok",
                content=content,
                parsed=parsed,
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                cached_tokens=cached_tokens,
                cost_usd=cost,
                latency_ms=latency_ms,
                finish_reason=finish_reason,
                model=served_model,
                truncated=truncated,
            )
        except Exception as exc:  # noqa: BLE001 - audit runner records the failure
            return CallResult(
                status="error",
                latency_ms=int((time.perf_counter() - started) * 1000),
                error=f"{type(exc).__name__}: {str(exc)[:240]}",
            )


# ---------------------------------------------------------------------------
# Runner
# ---------------------------------------------------------------------------
def _serialize_parsed(parsed: ParsedOutput | Mapping[str, Any] | None) -> Any:
    if parsed is None or isinstance(parsed, Mapping):
        return parsed
    return {
        "issues": parsed.issues,
        "confidence": parsed.confidence,
        "segment_acceptance": [
            {"segment_id": segment_id, "accept_probability": probability}
            for segment_id, probability in parsed.acceptance.items()
        ],
    }


def _raw_row(
    payload: Mapping[str, Any],
    result: CallResult,
    status: str,
    parsed: ParsedOutput | Mapping[str, Any] | None,
) -> dict[str, Any]:
    return {
        "audit_id": payload["audit_id"],
        "base_id": payload["base_id"],
        "set_name": payload["set_name"],
        "pass_index": payload["pass_index"],
        "prompt_segment_ids": list(payload.get("prompt_segment_ids") or []),
        "status": status,
        "parsed": _serialize_parsed(parsed),
        "content": result.content,
        "error": result.error,
        "input_tokens": result.input_tokens,
        "output_tokens": result.output_tokens,
        "cached_tokens": result.cached_tokens,
        "cost_usd": None if result.cost_usd is None else round(result.cost_usd, 8),
        "latency_ms": result.latency_ms,
        "attempts": result.attempts,
        "finish_reason": result.finish_reason,
        "invalid_output": result.invalid_output,
        "truncated": result.truncated,
        "prompt_sha256": payload["prompt_sha256"],
        "model": result.model or MODEL,
        "seed": SEED,
        "created_at": utcnow(),
    }


def _split_content(content: str, left_ids: list[str], right_ids: list[str]) -> tuple[str, str] | None:
    """Split a rendered window into two subsets, or return None if unsafe.

    Challenge windows use ``[Cxxx]`` blocks. Panel/enriched windows use
    ``[id|type]`` source lines and ``[id]`` candidate lines. Panel payloads
    evaluate a single segment, so they are never split.
    """
    cases_marker = next((marker for marker in CASES_HEADERS if marker in content), None)
    if cases_marker is not None:
        marker = cases_marker
        head, body = content.split(marker, 1)
        lines = body.split("\n")
        first = next(
            (i for i, line in enumerate(lines) if line.startswith("[") and line.endswith("]")), None
        )
        if first is None:
            return None
        preamble = lines[:first]
        blocks: list[tuple[str, list[str]]] = []
        index = first
        while index < len(lines) and lines[index].startswith("[") and lines[index].endswith("]"):
            block_id = lines[index][1:-1].strip()
            block = [lines[index]]
            index += 1
            while index < len(lines) and lines[index].strip():
                block.append(lines[index])
                index += 1
            while index < len(lines) and not lines[index].strip():
                index += 1
            blocks.append((block_id, block))
        footer = lines[index:]
        by_id = {block_id: block for block_id, block in blocks}
        if not set(left_ids) | set(right_ids) <= set(by_id):
            return None

        def rebuild(ids: list[str]) -> str:
            out = list(preamble)
            for block_id, block in blocks:
                if block_id in ids:
                    out.extend(block)
                    out.append("")
            if footer:
                out.extend(footer)
            return head + marker + "\n" + "\n".join(out)

        return rebuild(left_ids), rebuild(right_ids)

    source_marker = next((marker for marker in SOURCE_WINDOW_HEADERS if marker in content), None)
    candidate_marker = next(
        (marker for marker in CANDIDATE_WINDOW_HEADERS if marker in content), None
    )
    if source_marker is not None and candidate_marker is not None:
        before, rest = content.split(source_marker, 1)
        source_body, after_source = rest.split(candidate_marker, 1)
        source_lines = source_body.split("\n")
        candidate_lines = after_source.split("\n")

        def keep_line(line: str, ids: set[str]) -> bool:
            if not line.startswith("["):
                return True
            token = line[1:].split("]", 1)[0].split("|", 1)[0]
            return token in ids

        def rebuild(ids: list[str]) -> str:
            keep = set(ids)
            src = "\n".join(line for line in source_lines if keep_line(line, keep))
            cand = "\n".join(line for line in candidate_lines if keep_line(line, keep))
            return before + source_marker + src + candidate_marker + cand

        return rebuild(left_ids), rebuild(right_ids)

    return None


def split_payload(payload: Mapping[str, Any]) -> tuple[dict[str, Any], dict[str, Any]] | None:
    if payload.get("set_name") == "panel":
        # Protocol 3: panel lots evaluate one segment and are never split.
        return None
    ids = [str(sid) for sid in payload.get("prompt_segment_ids") or []]
    if len(ids) < 2:
        return None
    middle = len(ids) // 2
    left_ids, right_ids = ids[:middle], ids[middle:]
    messages = [dict(message) for message in payload.get("messages") or []]
    user_index = next((i for i, message in enumerate(messages) if message.get("role") == "user"), None)
    if user_index is None:
        return None
    split = _split_content(str(messages[user_index].get("content") or ""), left_ids, right_ids)
    if split is None:
        return None
    out = []
    for suffix, subset, content in (("s1", left_ids, split[0]), ("s2", right_ids, split[1])):
        child = dict(payload)
        child["audit_id"] = f"{payload['audit_id']}.{suffix}"
        child["prompt_segment_ids"] = list(subset)
        child["id_map"] = {sid: payload["id_map"][sid] for sid in subset}
        child_messages = [dict(message) for message in messages]
        child_messages[user_index]["content"] = content
        child["messages"] = child_messages
        out.append(child)
    return out[0], out[1]


def pending_payloads(
    payloads: Sequence[Mapping[str, Any]], journal: RawJournal
) -> list[dict[str, Any]]:
    """Rebuild the pending queue, including failed/partial split children."""
    pending: list[dict[str, Any]] = []

    def expand(payload: Mapping[str, Any]) -> None:
        audit_id = str(payload["audit_id"])
        if audit_id in journal.done_ids and audit_id not in journal.split_ids:
            return
        if audit_id in journal.split_ids:
            children = split_payload(payload)
            if children is not None:
                for child in children:
                    expand(child)
                return
        pending.append(dict(payload))

    for payload in payloads:
        expand(payload)
    return pending


async def execute_payloads(
    payloads: Sequence[Mapping[str, Any]],
    client: JudgeClient,
    guard: CostGuard,
    concurrency: int = CONCURRENCY,
    journal: RawJournal | None = None,
) -> dict[str, Any]:
    remaining = [dict(payload) for payload in payloads]
    results: list[dict[str, Any]] = []
    not_run: list[str] = []
    consecutive_failures = 0
    failed_systemic = False
    stop_reason: str | None = None
    while remaining:
        if guard.blocked:
            stop_reason = guard.blocked_reason
            not_run.extend(str(payload["audit_id"]) for payload in remaining)
            break
        wave = remaining[: max(1, concurrency)]
        remaining = remaining[max(1, concurrency) :]

        async def handle(
            payload: Mapping[str, Any],
        ) -> tuple[dict[str, Any], list[dict[str, Any]], bool, bool]:
            last = CallResult(status="error", error="not attempted")
            parsed: dict[str, Any] | None = None
            status = "error"
            untrusted_cost = False

            def settle_row(row: dict[str, Any]) -> None:
                if journal is not None:
                    journal.append(row)

            for attempt in range(1, MAX_ATTEMPTS + 1):
                projected = projected_call_cost(payload)
                if not guard.try_reserve(projected):
                    row = _raw_row(
                        payload,
                        CallResult(status="error", error=guard.blocked_reason),
                        "not_run",
                        None,
                    )
                    settle_row(row)
                    return row, [], False, False
                if journal is not None:
                    try:
                        journal.reserve(payload, projected)
                    except Exception:
                        guard.release(projected)
                        raise
                try:
                    result = await client.call(payload)
                except Exception as exc:  # noqa: BLE001 - audit runner fails closed
                    result = CallResult(
                        status="error",
                        error=f"client exception: {type(exc).__name__}: {str(exc)[:240]}",
                    )
                result.attempts = attempt
                if result.cost_usd is None:
                    untrusted_cost = True
                    guard.blocked_reason = "untrusted_cost"
                    guard.release(projected)
                    row = _raw_row(payload, result, "error", None)
                    row["reserved_usd"] = projected
                    settle_row(row)
                    return row, [], True, True
                guard.settle(projected, result.cost_usd)
                last = result
                parsed = None
                status = "error"
                if result.status == "ok" and isinstance(result.parsed, dict):
                    try:
                        parsed = parse_output(result.parsed, payload["prompt_segment_ids"])
                    except OutputError as exc:
                        result.error = f"invalid output: {exc}"
                        result.invalid_output = True
                    else:
                        if not parsed.valid:
                            status = "error"
                            result.invalid_output = True
                            result.error = (
                                "invalid segment_acceptance "
                                "(unknown/duplicate/out-of-range)"
                            )
                        elif result.truncated and parsed.missing:
                            status = "error"
                            result.truncated = True
                            result.error = (
                                "truncated output with missing segment_acceptance entries"
                            )
                        else:
                            status = "ok"
                elif result.status == "ok":
                    result.invalid_output = True
                    result.error = "parsed output is not an object"
                if status == "ok" or guard.blocked:
                    break
            row = _raw_row(payload, last, status, parsed)
            children: list[dict[str, Any]] = []
            should_split = status != "ok" and (
                last.invalid_output
                or last.truncated
                or last.finish_reason in ("length", "max_tokens")
            )
            if should_split:
                split = split_payload(payload)
                if split is not None:
                    children = [split[0], split[1]]
                    row["status"] = "split"
                    row["parsed"] = None
                    row["error"] = "split after invalid/truncated output"
            settle_row(row)
            return row, children, status != "ok", untrusted_cost

        wave_results = await asyncio.gather(*(handle(payload) for payload in wave))
        for row, children, failed, untrusted in wave_results:
            results.append(row)
            if untrusted:
                failed_systemic = True
                stop_reason = "untrusted_cost"
                break
            if row["status"] == "ok":
                consecutive_failures = 0
            elif row["status"] != "not_run" and failed:
                consecutive_failures += 1
            if consecutive_failures >= CONSECUTIVE_FAILURE_LIMIT:
                failed_systemic = True
                stop_reason = "consecutive_failures"
                break
            if children:
                remaining.extend(children)
        if failed_systemic:
            not_run.extend(str(payload["audit_id"]) for payload in remaining)
            break
    results.sort(key=lambda row: (row["base_id"], int(row["pass_index"]), row["audit_id"]))
    spent = round(guard.spent_usd, 8)
    return {
        "rows": results,
        "not_run": not_run,
        "spent_usd": spent,
        "blocked": guard.blocked,
        "blocked_reason": guard.blocked_reason,
        "failed": failed_systemic,
        "stop_reason": stop_reason,
        "consecutive_failures": consecutive_failures,
        "failure_limit": CONSECUTIVE_FAILURE_LIMIT,
        "calls": len(results),
        "ok": sum(1 for row in results if row["status"] == "ok"),
        "errors": sum(1 for row in results if row["status"] == "error"),
        "split": sum(1 for row in results if row["status"] == "split"),
        "not_run_count": len(not_run),
    }


# ---------------------------------------------------------------------------
# Metrics assembly
# ---------------------------------------------------------------------------
def apply_v8b_result(
    classification: Mapping[str, Any], v8b: Mapping[str, Any] | None
) -> dict[str, Any]:
    out = dict(classification)
    if v8b is None:
        out["v8_b_executed"] = False
        out["v8_b_failed"] = False
        return out
    out["v8_b_executed"] = True
    out["v8_b_eligible"] = bool(v8b.get("eligible"))
    if v8b.get("eligible"):
        out["v8_b_verdict"] = "inconclusif_calibration"
        out["v8_b_failed"] = False
    else:
        # Protocol 2.6 / 6: an executed and failed v8-B is a final negative.
        out["v8_b_verdict"] = "negatif_clair"
        out["v8_b_failed"] = True
        out["verdict"] = "negatif_clair"
    return out


def compute_metrics(
    datasets: Datasets,
    payloads: Sequence[Mapping[str, Any]],
    raw_rows: Sequence[Mapping[str, Any]],
    resamples: int = RESAMPLES,
) -> dict[str, Any]:
    records_by_set = build_records(datasets, payloads, raw_rows)
    all_records = [record for values in records_by_set.values() for record in values]
    analyses = {
        name: analyze_set(
            name,
            records_by_set.get(name, []),
            BOOTSTRAP_SEEDS[name],
            resamples,
            all_records=all_records,
        )
        for name in ("panel_dev", "test", "challenge", "enriched")
    }
    classification = classify_result(analyses["test"], analyses["challenge"])
    v8b = None
    if classification["verdict"] == "inconclusif_calibration":
        v8b = {
            "test": v8_b(records_by_set.get("test", [])),
            "challenge": v8_b(records_by_set.get("challenge", [])),
        }
        v8b["eligible"] = bool(v8b["test"]["eligible"] and v8b["challenge"]["eligible"])
    classification = apply_v8b_result(classification, v8b)
    trigger = second_annotator_trigger(
        analyses["test"], analyses["challenge"], enabled=False
    )
    return {
        "sets": {name: analysis.as_dict() for name, analysis in analyses.items()},
        "classification": classification,
        "v8_b": v8b,
        "second_annotator": trigger,
        "reference_v7_auc": {"test": 0.604, "challenge": 0.619},
    }


def render_metrics_md(metrics: Mapping[str, Any], manifest: Mapping[str, Any]) -> str:
    lines = [
        "# Judge v8 - experimental metrics",
        "",
        f"- Generated: {utcnow()}",
        f"- Protocol sha256: `{manifest.get('protocol_sha256')}`",
        f"- Prompt v8 sha256: `{manifest.get('prompt_sha256')}`",
        f"- Model: `{manifest.get('model')}`",
        "",
        "## Gate and classification",
        "",
        f"- Verdict: **{metrics['classification']['verdict']}**",
        f"- Coverage prerequisite: {metrics['classification']['coverage_ok']}",
        f"- Exclusion prerequisite: {metrics['classification']['exclusion_ok']}",
        "",
        "| set | n | 3/3 | coverage | kappa | ECE | BSS | BSS CI | AUC |",
        "|---|---:|---:|---:|---:|---:|---:|---|---:|",
    ]
    for name in ("test", "challenge", "panel_dev", "enriched"):
        block = metrics["sets"][name]
        ci = block["ci"]["bss"]
        lines.append(
            f"| {name} | {block['n']} | {block['n_3of3']} | {block['coverage_3of3']:.3f} | "
            f"{_fmt(block['kappa_major'])} | {_fmt(block['ece_acceptance'])} | {_fmt(block['bss'])} | "
            f"[{_fmt(ci['low'])}, {_fmt(ci['high'])}] | {_fmt(block['auc'])} |"
        )
    lines.extend(
        [
            "",
            "## Sensitivity (>=1 pass, non-primary)",
            "",
            "| set | n | ECE | BSS | AUC | kappa |",
            "|---|---:|---:|---:|---:|---:|",
        ]
    )
    for name in ("test", "challenge", "panel_dev", "enriched"):
        block = metrics["sets"][name]["sensitivity"]
        lines.append(
            f"| {name} | {block['n']} | {_fmt(block['ece_acceptance'])} | {_fmt(block['bss'])} | "
            f"{_fmt(block['auc'])} | {_fmt(block['kappa_major'])} |"
        )
    lines.extend(
        [
            "",
            "## Reliability (test, primary 3/3)",
            "",
            "| bin | n | mean p | observed | gap |",
            "|---|---:|---:|---:|---:|",
        ]
    )
    for row in metrics["sets"]["test"]["reliability"]:
        if not row.get("n") or "lo" not in row:
            continue
        lines.append(
            f"| {row['lo']}-{row['hi']} | {row['n']} | {row['mean_p']} | {row['observed']} | {row['gap']} |"
        )
    lines.extend(["", "## Prevalence floors (test)", ""])
    for key, value in metrics["sets"]["test"]["prevalence_floors"].items():
        lines.append(
            f"- {key}: ECE {_fmt(value['ece'])}, BSS {_fmt(value['bss'])}, "
            f"eligible {value['eligible']}"
        )
    lines.extend(["", "## Mechanism diagnostics", ""])
    for name in ("test", "challenge"):
        diag = metrics["sets"][name]["diagnostics"]
        lines.append(
            f"- {name}: P4 {diag['p4_resolution']['fraction']}, "
            f"P5 {diag['p5_event_alignment']['prediction_pass']}, "
            f"P6 {diag['p6_coherence']['prediction_pass']}"
        )
    lines.extend(["", "## Secondary diagnostics (test, primary 3/3)", ""])
    test_block = metrics["sets"]["test"]
    secondary = test_block.get("secondary", {})
    reference = test_block.get("reference_confidence", {})
    lines.append(
        f"- before (confidence): ECE {_fmt(reference.get('ece'))}, "
        f"AUC {_fmt(reference.get('auc'))}, Brier {_fmt(reference.get('brier'))}, "
        f"log loss {_fmt(reference.get('log_loss'))}"
    )
    lines.append(
        f"- after (p_med): Brier {_fmt(test_block.get('brier'))}, "
        f"log loss {_fmt(test_block.get('log_loss'))}"
    )
    binary = secondary.get("binary", {})
    lines.append(
        f"- binary major: sensitivity {_fmt(binary.get('sensitivity'))}, "
        f"specificity {_fmt(binary.get('specificity'))}, PPV {_fmt(binary.get('ppv'))}, "
        f"NPV {_fmt(binary.get('npv'))}"
    )
    lines.append(
        f"- three-class kappa {_fmt(secondary.get('three_class_kappa'))}, "
        f"QWK severity {_fmt(secondary.get('qwk_severity'))}, "
        f"localization exact F1 {_fmt(secondary.get('localization', {}).get('exact', {}).get('f1'))}, "
        f"fuzzy F1 {_fmt(secondary.get('localization', {}).get('fuzzy', {}).get('f1'))}"
    )
    if metrics.get("v8_b"):
        lines.extend(["", "## v8-B", ""])
        for name in ("test", "challenge"):
            block = metrics["v8_b"][name]
            lines.append(
                f"- {name}: retained {block['n_retained']}/{block['n_primary']} "
                f"({block['coverage']}), kappa {_fmt(block['kappa_major'])}, "
                f"ECE {_fmt(block['ece_acceptance'])}, BSS {_fmt(block['bss'])}, "
                f"eligible {block['eligible']}"
            )
    lines.extend(
        [
            "",
            "## Second annotator",
            "",
            f"- triggered: {metrics['second_annotator']['triggered']}",
            f"- enabled: {metrics['second_annotator']['enabled']}",
            f"- cap: {metrics['second_annotator']['cap_usd']} USD",
            "",
        ]
    )
    return "\n".join(lines) + "\n"


def _fmt(value: Any) -> str:
    return "n/a" if value is None else f"{float(value):.4f}"


# ---------------------------------------------------------------------------
# Prepare / run / score / dry-run
# ---------------------------------------------------------------------------
def validate_runtime_options(
    base_url: str, concurrency: int, allow_concurrency_override: bool
) -> None:
    parsed = urlparse(base_url)
    if parsed.scheme != "https" or not parsed.netloc or parsed.username or parsed.password:
        raise JudgeV8Error("--base-url must be a clean https URL")
    if not isinstance(concurrency, int) or concurrency < 1:
        raise JudgeV8Error("--concurrency must be a positive integer")
    if concurrency != CONCURRENCY and not allow_concurrency_override:
        raise JudgeV8Error(
            f"--concurrency is frozen at {CONCURRENCY}; pass "
            "--allow-concurrency-override to change it"
        )


def _assert_safe_out_dir(out_dir: Path) -> None:
    resolved = out_dir.resolve()
    repo = Path(__file__).resolve().parents[2]
    if resolved == repo:
        raise JudgeV8Error("refusing to write artifacts at the repository root")
    if repo in resolved.parents:
        artifacts = (repo / "artifacts").resolve()
        if resolved != artifacts and artifacts not in resolved.parents:
            raise JudgeV8Error(
                "refusing to write inside the repository outside the gitignored artifacts/"
            )
    for name in ("prompts", "src", "tests", "docs", ".git"):
        forbidden = (repo / name).resolve()
        if resolved == forbidden or forbidden in resolved.parents:
            raise JudgeV8Error(f"refusing to write artifacts under {forbidden}")


def _check_key_file(path: Path) -> None:
    if os.name != "posix":
        return
    mode = stat.S_IMODE(path.stat().st_mode)
    if mode != 0o600:
        raise JudgeV8Error(f"key file must have mode 0600, got {oct(mode)}")


def _verify_prepared(
    out_dir: Path, manifest: Mapping[str, Any], payloads: Sequence[Mapping[str, Any]]
) -> None:
    if manifest.get("calls") is not None and int(manifest["calls"]) != len(payloads):
        raise JudgeV8Error(f"payload count {len(payloads)} != manifest calls {manifest['calls']}")
    prompt_path = out_dir / "prompt_v8.md"
    if not prompt_path.exists() or sha256_file(prompt_path) != manifest.get("prompt_sha256"):
        raise JudgeV8Error("rendered prompt artifact does not match the manifest")
    payload_path = out_dir / "payloads.jsonl"
    if not payload_path.exists() or sha256_file(payload_path) != manifest.get("payloads_sha256"):
        raise JudgeV8Error("payload artifact does not match the manifest")
    for payload in payloads:
        if payload.get("prompt_sha256") != manifest.get("prompt_sha256"):
            raise JudgeV8Error(f"payload prompt hash mismatch: {payload.get('audit_id')}")
        system = next(
            (message for message in payload.get("messages") or [] if message.get("role") == "system"),
            None,
        )
        if system is None or sha256_text(str(system.get("content") or "")) != manifest.get(
            "prompt_sha256"
        ):
            raise JudgeV8Error(f"rendered system prompt mismatch: {payload.get('audit_id')}")


def prepare(
    *,
    v7_dir: Path,
    enriched_dir: Path,
    out_dir: Path,
    protocol_path: Path,
    spec_path: Path | None,
    seeds: Sequence[str] | None = None,
    base_url: str = DEFAULT_BASE_URL,
    concurrency: int = CONCURRENCY,
    allow_concurrency_override: bool = False,
    harness_commit: str | None = None,
    judge_cap_usd: float | None = None,
    stop_fraction: float | None = None,
) -> dict[str, Any]:
    _assert_safe_out_dir(out_dir)
    validate_runtime_options(base_url, concurrency, allow_concurrency_override)
    budget = resolve_budget(
        protocol_path=protocol_path,
        judge_cap_usd=judge_cap_usd,
        stop_fraction=stop_fraction,
    )
    spec = load_spec(spec_path)
    strict = bool(spec.get("frozen"))
    protocol_sha = verify_protocol(protocol_path, spec.get("protocol_sha256"), strict)
    resolved_protocol_commit = _git_commit_for_path(protocol_path) or PROTOCOL_COMMIT_FULL
    if strict:
        verify_protocol_commit(resolved_protocol_commit)
    resolved_harness = harness_commit or _git_commit()
    if resolved_harness is None:
        if strict:
            raise JudgeV8Error(
                "cannot resolve the harness commit from its own repository; "
                "pass --harness-commit explicitly"
            )
        resolved_harness = "fixture-unknown"
    datasets = load_datasets(v7_dir, enriched_dir, spec["hashes"], strict)
    paths = input_paths(v7_dir, enriched_dir)
    prompt_path = paths["prompt_v7.md"]
    prompt_sha = sha256_file(prompt_path)
    if strict and prompt_sha != FROZEN_HASHES["prompt_v7.md"]:
        raise JudgeV8Error("prompt v7 hash mismatch")
    v7_prompt = prompt_path.read_text(encoding="utf-8")
    prompt = render_prompt_v8(v7_prompt)
    prompt_sha_v8 = sha256_text(prompt)
    fingerprint = prompt_fingerprint(prompt)
    base_payloads = load_base_payloads(v7_dir, enriched_dir)
    covered_values = [production for base in base_payloads for production in base.id_map.values()]
    if len(covered_values) != len(set(covered_values)):
        raise JudgeV8Error("a production segment appears in more than one base lot")
    covered = set(covered_values)
    missing = sorted(set(datasets.by_segment) - covered)
    if missing:
        raise JudgeV8Error(f"payloads do not cover {len(missing)} labelled segments")
    counts = Counter(base.set_name for base in base_payloads)
    if strict:
        if dict(counts) != FROZEN_BATCH_COUNTS:
            raise JudgeV8Error(f"batch counts {dict(counts)} != {FROZEN_BATCH_COUNTS}")
        if len(base_payloads) * PASSES != FROZEN_CALL_COUNT:
            raise JudgeV8Error("call count != 489")
    if seeds is None:
        seeds = default_pass_seeds()
    payloads = build_v8_payloads(base_payloads, prompt, seeds, prompt_sha_v8, fingerprint)
    lot_composition = [
        {
            "base_id": base.base_id,
            "set": base.set_name,
            "prompt_segment_ids": list(base.id_map),
            "production_ids": list(base.id_map.values()),
        }
        for base in base_payloads
    ]
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "prompt_v8.md").write_text(prompt, encoding="utf-8", newline="\n")
    write_jsonl(out_dir / "payloads.jsonl", payloads)
    manifest = {
        "unit": UNIT,
        "created_at": utcnow(),
        "status": "prepared",
        "protocol_path": str(protocol_path),
        "protocol_sha256": protocol_sha,
        "prompt_v7_sha256": prompt_sha,
        "prompt_sha256": prompt_sha_v8,
        "prompt_fingerprint": fingerprint,
        "prompt_version": PROMPT_VERSION,
        "model": MODEL,
        "provider": PROVIDER,
        "temperature": TEMPERATURE,
        "max_tokens": MAX_TOKENS,
        "passes": PASSES,
        "concurrency": concurrency,
        "backend": {"base_url": base_url, "concurrency": concurrency},
        "timeout_s": TIMEOUT_S,
        "max_attempts": MAX_ATTEMPTS,
        "consecutive_failure_limit": CONSECUTIVE_FAILURE_LIMIT,
        "seed": SEED,
        "pass_seeds_sha256": sha256_text("\n".join(str(seed) for seed in seeds)),
        "bootstrap": {
            "resamples": RESAMPLES,
            "seeds": BOOTSTRAP_SEEDS,
            "sensitivity_offset": SENSITIVITY_SEED_OFFSET,
            "percentiles": [2.5, 97.5],
        },
        "bins": {"count": N_BINS, "convention": "[lo,hi) except last [0.9,1.0]"},
        "gate": {
            "kappa_min": KAPPA_MIN,
            "ece_max": ECE_MAX,
            "ece_negative_max": ECE_NEGATIVE_MAX,
            "bss_min": 0.0,
            "bss_interval_rule": "test CI lower > 0; challenge reported only",
            "coverage_min": COVERAGE_MIN,
            "exclusion_max": EXCLUSION_MAX,
        },
        "budget": {
            **budget.as_dict(),
            "cost_model": {
                "input_usd_per_token": PRICE_INPUT,
                "output_usd_per_token": PRICE_OUTPUT,
            },
        },
        "git_commit": resolved_harness,
        "harness_commit": resolved_harness,
        "protocol_commit": resolved_protocol_commit,
        "protocol_commit_short": resolved_protocol_commit[:7],
        "spec": {"path": spec.get("path"), "sha256": spec.get("sha256"), "frozen": strict},
        "inputs": {
            name: {"sha256": digest, "expected": spec["hashes"].get(name)}
            for name, digest in datasets.input_hashes.items()
        },
        "datasets": datasets.stats,
        "batches": dict(counts),
        "lot_composition": lot_composition,
        "lot_composition_sha256": sha256_text(
            json.dumps(lot_composition, ensure_ascii=False, sort_keys=True)
        ),
        "calls": len(payloads),
        "payloads_sha256": sha256_file(out_dir / "payloads.jsonl"),
    }
    write_json(out_dir / "manifest.json", manifest)
    return manifest


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[2]


def _git_commit() -> str | None:
    try:
        result = subprocess.run(
            ["git", "-C", str(_repo_root()), "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            check=False,
            timeout=10,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return result.stdout.strip() or None


def _git_commit_for_path(path: Path) -> str | None:
    try:
        result = subprocess.run(
            ["git", "-C", str(_repo_root()), "log", "-1", "--format=%H", "--", str(path)],
            capture_output=True,
            text=True,
            check=False,
            timeout=10,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return result.stdout.strip() or None


def verify_protocol_commit(commit: str | None) -> None:
    if not commit or not commit.lower().startswith(PROTOCOL_COMMIT_EXPECTED):
        raise JudgeV8Error(
            f"protocol commit mismatch: {commit!r} does not start with {PROTOCOL_COMMIT_EXPECTED}"
        )


def run_dry(
    *,
    out_dir: Path,
    payloads: Sequence[Mapping[str, Any]],
    manifest: Mapping[str, Any],
    budget: Budget | None = None,
) -> dict[str, Any]:
    _assert_safe_out_dir(out_dir)
    _verify_prepared(out_dir, manifest, payloads)
    effective = budget or budget_from_manifest(manifest) or Budget(
        JUDGE_CAP_USD, BUDGET_STOP_FRACTION, source="default"
    )
    by_base: dict[str, set[int]] = defaultdict(set)
    for payload in payloads:
        by_base[str(payload["base_id"])].add(int(payload["pass_index"]))
    malformed = {base: sorted(passes) for base, passes in by_base.items() if passes != set(range(PASSES))}
    if malformed:
        raise JudgeV8Error(f"payload pass coverage invalid: {malformed}")
    projected = sum(projected_call_cost(payload) for payload in payloads)
    self_check = metric_self_check()
    report = {
        "status": "dry-run",
        "created_at": utcnow(),
        "network_calls": 0,
        "payloads": len(payloads),
        "base_payloads": len(by_base),
        "passes_per_base": PASSES,
        "projected_worst_case_usd": round(projected, 6),
        "judge_cap_usd": effective.judge_cap_usd,
        "stop_at_usd": round(effective.stop_at_usd, 6),
        "budget_source": effective.source,
        "prompt_sha256": manifest.get("prompt_sha256"),
        "schema_has_segment_acceptance": "segment_acceptance"
        in json.dumps(build_schema()["json_schema"]["schema"]),
        "metric_self_check": self_check,
    }
    write_json(out_dir / "dry_run.json", report)
    return report


def metric_self_check() -> dict[str, Any]:
    perfect_p = [0.0, 1.0, 0.0, 1.0]
    perfect_y = [False, True, False, True]
    constant_p = [0.5, 0.5, 0.5, 0.5]
    constant_y = [False, True, False, True]
    over_p = [1.0, 1.0, 1.0, 1.0]
    over_y = [False, True, False, True]
    return {
        "perfect_ece": ece_acceptance(perfect_p, perfect_y),
        "perfect_bss": bss_score(perfect_p, perfect_y),
        "constant_bss": bss_score(constant_p, constant_y),
        "overconfident_bss": bss_score(over_p, over_y),
        "bins": [bin_index(value) for value in (0.0, 0.1, 0.9, 1.0)],
        "ok": (
            ece_acceptance(perfect_p, perfect_y) == 0.0
            and bss_score(constant_p, constant_y) == 0.0
            and (bss_score(over_p, over_y) or 0.0) < 0.0
            and [bin_index(value) for value in (0.0, 0.1, 0.9, 1.0)] == [0, 1, 9, 9]
        ),
    }


def spec_from_manifest(manifest: Mapping[str, Any]) -> dict[str, Any]:
    info = manifest.get("spec") or {}
    if info.get("frozen"):
        spec = frozen_spec()
        expected = info.get("sha256")
        if not expected or expected != spec["sha256"]:
            raise JudgeV8Error("frozen spec hash mismatch; refusing to re-bind")
        return spec
    path_value = info.get("path")
    expected_sha = info.get("sha256")
    if not path_value or not expected_sha:
        raise JudgeV8Error("manifest does not record a usable spec")
    path = Path(str(path_value))
    if not path.exists() or sha256_file(path) != expected_sha:
        raise JudgeV8Error("manifest spec hash mismatch; refusing to re-bind")
    return load_spec(path)


# ---------------------------------------------------------------------------
# v8.1 payload repair (offline, deterministic)
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class SegmentSource:
    segment_id: str
    source_text: str
    source_hash: str
    source_type: str


def _sid_number(segment_id: str) -> int:
    match = re.fullmatch(r"S(\d+)", segment_id)
    if not match:
        raise JudgeV8Error(f"invalid prompt segment id: {segment_id}")
    return int(match.group(1))


def _ids_in_lines(lines: Sequence[str]) -> list[str]:
    out: list[str] = []
    for line in lines:
        match = SOURCE_ID_RE.match(line)
        if match:
            out.append(match.group(1))
    return out


def window_ids(content: str) -> tuple[list[str], list[str]]:
    """Return (source ids, candidate ids) rendered in a v7/v8 payload window."""
    lines = content.split("\n")
    source_index = next(
        (index for index, line in enumerate(lines) if any(h in line for h in SOURCE_WINDOW_HEADERS)),
        None,
    )
    candidate_index = next(
        (index for index, line in enumerate(lines) if any(h in line for h in CANDIDATE_WINDOW_HEADERS)),
        None,
    )
    if source_index is None or candidate_index is None or candidate_index <= source_index:
        raise JudgeV8Error("payload window headers not found")
    source_ids = _ids_in_lines(lines[source_index + 1 : candidate_index])
    candidate_end = len(lines)
    for index in range(candidate_index + 1, len(lines)):
        if not lines[index].strip():
            candidate_end = index
            break
    candidate_ids = _ids_in_lines(lines[candidate_index + 1 : candidate_end])
    return source_ids, candidate_ids


def candidate_only_ids(payload: Mapping[str, Any]) -> list[str]:
    """Candidate ids absent from the source window; empty for non-panel sets."""
    if str(payload.get("set_name")) != "panel":
        return []
    messages = payload.get("messages") or []
    user = next((message for message in messages if message.get("role") == "user"), None)
    if user is None:
        raise JudgeV8Error(f"payload {payload.get('audit_id')}: no user message")
    source_ids, candidate_ids = window_ids(str(user.get("content") or ""))
    source_set = set(source_ids)
    missing = [segment_id for segment_id in candidate_ids if segment_id not in source_set]
    return sorted(set(missing), key=_sid_number)


def insert_missing_source_lines(
    content: str, missing: Sequence[SegmentSource]
) -> str:
    """Insert missing source lines in ascending S-id order, preserving the rest."""
    if not missing:
        return content
    lines = content.split("\n")
    source_index = next(
        (index for index, line in enumerate(lines) if any(h in line for h in SOURCE_WINDOW_HEADERS)),
        None,
    )
    candidate_index = next(
        (index for index, line in enumerate(lines) if any(h in line for h in CANDIDATE_WINDOW_HEADERS)),
        None,
    )
    if source_index is None or candidate_index is None or candidate_index <= source_index:
        raise JudgeV8Error("payload window headers not found")
    block = lines[source_index + 1 : candidate_index]
    trailing: list[str] = []
    while block and not block[-1].strip():
        trailing.insert(0, block.pop())
    existing = list(block)
    for source in sorted(missing, key=lambda item: _sid_number(item.segment_id)):
        new_line = f"[{source.segment_id}|{source.source_type}] {source.source_text}"
        position = len(existing)
        for index, line in enumerate(existing):
            match = SOURCE_ID_RE.match(line)
            if match and _sid_number(match.group(1)) > _sid_number(source.segment_id):
                position = index
                break
        existing.insert(position, new_line)
    lines[source_index + 1 : candidate_index] = existing + trailing
    return "\n".join(lines)


def load_segment_sources(
    pilot_db: Path, segment_ids: Sequence[str]
) -> dict[str, SegmentSource]:
    """Read the 17 source texts from a read-only pilot DB copy and verify hashes."""
    if not pilot_db.exists():
        raise JudgeV8Error(f"pilot DB not found: {pilot_db}")
    wanted = sorted(set(segment_ids))
    out: dict[str, SegmentSource] = {}
    try:
        connection = sqlite3.connect(f"file:{pilot_db.as_posix()}?mode=ro", uri=True)
    except sqlite3.Error as exc:
        raise JudgeV8Error(f"cannot open pilot DB read-only: {exc}") from exc
    try:
        connection.execute("PRAGMA query_only=ON")
        for segment_id in wanted:
            row = connection.execute(
                "SELECT source_text, source_hash, type FROM segments WHERE id = ?",
                (segment_id,),
            ).fetchone()
            if row is None:
                raise JudgeV8Error(f"segment not found in pilot DB: {segment_id}")
            source_text, source_hash, source_type = row
            if not isinstance(source_text, str) or not source_text:
                raise JudgeV8Error(f"empty source_text for segment: {segment_id}")
            if "\n" in source_text or "\r" in source_text:
                raise JudgeV8Error(f"multi-line source_text for segment: {segment_id}")
            if not isinstance(source_hash, str) or not source_hash:
                raise JudgeV8Error(f"empty source_hash for segment: {segment_id}")
            digest = sha256_text(source_text)
            if digest != source_hash:
                raise JudgeV8Error(
                    f"source_hash mismatch for segment {segment_id}: "
                    f"{digest} != {source_hash}"
                )
            if not isinstance(source_type, str) or not source_type:
                raise JudgeV8Error(f"empty type for segment: {segment_id}")
            out[segment_id] = SegmentSource(
                segment_id=segment_id,
                source_text=source_text,
                source_hash=source_hash,
                source_type=source_type,
            )
    finally:
        connection.close()
    return out


def _payload_line(payload: Mapping[str, Any]) -> str:
    return json.dumps(dict(payload), ensure_ascii=False, sort_keys=True)


def _read_payload_lines(path: Path) -> list[tuple[str, dict[str, Any]]]:
    entries: list[tuple[str, dict[str, Any]]] = []
    text = path.read_text(encoding="utf-8")
    for lineno, line in enumerate(text.split("\n"), 1):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError as exc:
            raise JudgeV8Error(f"{path}:{lineno}: invalid JSON ({exc})") from exc
        if not isinstance(row, dict):
            raise JudgeV8Error(f"{path}:{lineno}: object expected")
        entries.append((line, row))
    return entries


def repair_payloads(
    *,
    in_dir: Path,
    out_dir: Path,
    pilot_db: Path,
    dry_run: bool = False,
    harness_commit: str | None = None,
    repair_protocol_commit: str | None = None,
) -> dict[str, Any]:
    """Repair the candidate-only source lines of the prepared v8 payloads.

    Unaffected payload lines are copied byte-for-byte from the input file. Only
    the payloads of the affected lots are rewritten, with the missing source
    lines inserted in deterministic S-id order. The pilot DB is opened read-only
    and every source text is verified against ``segments.source_hash``.
    """
    _assert_safe_out_dir(out_dir)
    input_path = in_dir / "payloads.jsonl"
    if not input_path.exists():
        raise JudgeV8Error(f"missing prepared payloads: {input_path}")
    input_manifest_path = in_dir / "manifest.json"
    if not input_manifest_path.exists():
        raise JudgeV8Error(f"missing prepared manifest: {input_manifest_path}")
    input_manifest = read_json(input_manifest_path)
    input_sha = sha256_file(input_path)
    declared_input_sha = input_manifest.get("payloads_sha256")
    if declared_input_sha and declared_input_sha != input_sha:
        raise JudgeV8Error(
            "prepared payload hash mismatch: "
            f"{input_sha} != {declared_input_sha}"
        )
    entries = _read_payload_lines(input_path)
    declared_calls = input_manifest.get("calls")
    if declared_calls is not None and int(declared_calls) != len(entries):
        raise JudgeV8Error(
            f"prepared payload count {len(entries)} != manifest calls {declared_calls}"
        )
    payloads = [row for _, row in entries]

    by_base: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in payloads:
        by_base[str(row.get("base_id"))].append(row)
    affected: dict[str, list[str]] = {}
    for base_id, group in by_base.items():
        missing = candidate_only_ids(group[0])
        if missing:
            pass_indexes = {int(payload.get("pass_index", -1)) for payload in group}
            if len(group) != PASSES or pass_indexes != set(range(PASSES)):
                raise JudgeV8Error(f"lot {base_id}: payload pass coverage invalid")
            for payload in group:
                if candidate_only_ids(payload) != missing:
                    raise JudgeV8Error(
                        f"lot {base_id}: candidate-only ids differ across passes"
                    )
            affected[base_id] = missing
    lot_id_maps: dict[str, dict[str, str]] = {}
    for base_id in affected:
        lot_id_maps[base_id] = {
            str(key): str(value)
            for key, value in (by_base[base_id][0].get("id_map") or {}).items()
        }
    missing_production_ids: set[str] = set()
    for base_id, ids in affected.items():
        for segment_id in ids:
            production_id = lot_id_maps[base_id].get(segment_id)
            if not production_id:
                raise JudgeV8Error(
                    f"lot {base_id}: prompt id {segment_id} has no production id"
                )
            missing_production_ids.add(production_id)
    missing_production_ids = sorted(missing_production_ids)
    sources_by_production = load_segment_sources(pilot_db, missing_production_ids)

    affected_details: dict[str, list[dict[str, str]]] = {}
    lot_sources: dict[str, list[SegmentSource]] = {}
    for base_id, ids in affected.items():
        id_map = lot_id_maps[base_id]
        details: list[dict[str, str]] = []
        items: list[SegmentSource] = []
        for segment_id in ids:
            production_id = id_map.get(segment_id)
            if not production_id:
                raise JudgeV8Error(
                    f"lot {base_id}: prompt id {segment_id} has no production id"
                )
            source = sources_by_production[production_id]
            items.append(
                SegmentSource(
                    segment_id=segment_id,
                    source_text=source.source_text,
                    source_hash=source.source_hash,
                    source_type=source.source_type,
                )
            )
            details.append(
                {
                    "prompt_segment_id": segment_id,
                    "segment_id": production_id,
                    "source_hash": source.source_hash,
                    "type": source.source_type,
                    "source_text_sha256": sha256_text(source.source_text),
                }
            )
        lot_sources[base_id] = items
        affected_details[base_id] = details

    repaired_entries: list[tuple[str, dict[str, Any]]] = []
    changed_ids: list[str] = []
    changed_payloads: list[dict[str, Any]] = []
    identical = 0
    inserted_occurrences = 0
    for line, row in entries:
        base_id = str(row.get("base_id"))
        if base_id not in affected:
            repaired_entries.append((line, row))
            identical += 1
            continue
        new_payload = dict(row)
        messages = [dict(message) for message in row.get("messages") or []]
        user_index = next(
            (
                index
                for index, message in enumerate(messages)
                if message.get("role") == "user"
            ),
            None,
        )
        if user_index is None:
            raise JudgeV8Error(f"payload {row.get('audit_id')}: no user message")
        old_content = str(messages[user_index].get("content") or "")
        new_content = insert_missing_source_lines(
            old_content, lot_sources[base_id]
        )
        if new_content == old_content:
            raise JudgeV8Error(
                f"payload {row.get('audit_id')}: repair produced no change"
            )
        messages[user_index]["content"] = new_content
        new_payload["messages"] = messages
        changed_ids.append(str(row.get("audit_id")))
        inserted_occurrences += len(affected[base_id])
        repaired_entries.append((_payload_line(new_payload), new_payload))
        changed_payloads.append(new_payload)

    for (_, old), (_, new) in zip(entries, repaired_entries, strict=True):
        for key in (
            "audit_id",
            "base_id",
            "set_name",
            "pass_index",
            "segment_ids",
            "prompt_segment_ids",
            "id_map",
        ):
            if old.get(key) != new.get(key):
                raise JudgeV8Error(
                    f"payload {old.get('audit_id')}: {key} changed during repair"
                )

    inserted_lines = sum(len(ids) for ids in affected.values())
    prompt_in = in_dir / "prompt_v8.md"
    if not prompt_in.exists():
        raise JudgeV8Error(f"missing prepared prompt: {prompt_in}")
    prompt_text = prompt_in.read_text(encoding="utf-8")
    backend_path = in_dir / "backend.json"
    backend_info: dict[str, Any] = {}
    if backend_path.exists():
        raw_backend = read_json(backend_path)
        if isinstance(raw_backend, dict):
            backend_info = {
                key: raw_backend.get(key)
                for key in (
                    "backend_id",
                    "backend_name",
                    "model",
                    "provider",
                    "protocol",
                    "role",
                )
            }
    resolved_harness = harness_commit or _git_commit()
    out_dir.mkdir(parents=True, exist_ok=True)
    repaired_text = "".join(line + "\n" for line, _ in repaired_entries)
    _atomic_write_text(out_dir / "payloads.jsonl", repaired_text)
    _atomic_write_text(
        out_dir / "payloads_repair.jsonl",
        "".join(_payload_line(row) + "\n" for row in changed_payloads),
    )
    _atomic_write_text(out_dir / "prompt_v8.md", prompt_text)

    repaired_sha = sha256_file(out_dir / "payloads.jsonl")
    repair_protocol_commit = repair_protocol_commit or _git_commit_for_path(
        _repo_root() / DEFAULT_REPAIR_PROTOCOL
    )
    repair_budget_spec = parse_protocol_budget(_repo_root() / DEFAULT_REPAIR_PROTOCOL)
    repair_manifest = {
        "unit": REPAIR_UNIT,
        "created_at": utcnow(),
        "input_dir": str(in_dir),
        "input_payloads_sha256": input_sha,
        "input_payloads_count": len(entries),
        "repaired_payloads_sha256": repaired_sha,
        "repaired_payloads_count": len(repaired_entries),
        "changed_payload_count": len(changed_ids),
        "identical_payload_count": identical,
        "missing_source_count": len(missing_production_ids),
        "affected_lot_count": len(affected),
        "inserted_line_count": inserted_lines,
        "inserted_line_occurrences": inserted_occurrences,
        "affected_lots": sorted(affected),
        "affected_details": affected_details,
        "changed_payload_ids": changed_ids,
        "segments": [
            {
                "segment_id": detail["segment_id"],
                "source_hash": detail["source_hash"],
                "type": detail["type"],
                "source_text_sha256": detail["source_text_sha256"],
            }
            for detail in (
                affected_details[base_id][index]
                for base_id in sorted(affected_details)
                for index in range(len(affected_details[base_id]))
            )
        ],
        "insertion_rule": (
            "ascending S-id insertion before the first greater existing source id"
        ),
        "network_calls": 0,
        "dry_run": bool(dry_run),
        "v8_protocol_commit": input_manifest.get("protocol_commit"),
        "v8_protocol_sha256": input_manifest.get("protocol_sha256"),
        "v8_harness_commit": input_manifest.get("harness_commit")
        or input_manifest.get("git_commit"),
        "harness_commit": resolved_harness,
        "backend": backend_info,
        "repair_protocol_path": str(DEFAULT_REPAIR_PROTOCOL),
        "repair_protocol_commit": repair_protocol_commit,
        "budget": repair_budget_spec.as_dict() if repair_budget_spec is not None else None,
    }
    write_json(out_dir / "repair_manifest.json", repair_manifest)

    report = {
        "status": "repair-dry-run" if dry_run else "repaired",
        "created_at": utcnow(),
        "network_calls": 0,
        "input_payloads": len(entries),
        "repaired_payloads": len(repaired_entries),
        "changed_payloads": len(changed_ids),
        "identical_payloads": identical,
        "affected_lots": len(affected),
        "missing_source_lines": len(missing_production_ids),
        "inserted_lines": inserted_lines,
        "inserted_line_occurrences": inserted_occurrences,
        "input_payloads_sha256": input_sha,
        "repaired_payloads_sha256": repaired_sha,
    }
    write_json(out_dir / "repair_report.json", report)

    full_manifest = dict(input_manifest)
    for key in (
        "run",
        "verdict",
        "metrics_sha256",
        "second_annotator",
        "score_deferred",
    ):
        full_manifest.pop(key, None)
    full_manifest.update(
        {
            "unit": REPAIR_UNIT,
            "created_at": utcnow(),
            "status": "repair-dry-run" if dry_run else "prepared",
            "payloads_sha256": repaired_sha,
            "calls": len(repaired_entries),
            "harness_commit": resolved_harness,
            "git_commit": resolved_harness,
            "v8_harness_commit": input_manifest.get("harness_commit")
            or input_manifest.get("git_commit"),
            "v8_protocol_commit": input_manifest.get("protocol_commit"),
            "v8_protocol_sha256": input_manifest.get("protocol_sha256"),
            "repair_protocol_path": str(DEFAULT_REPAIR_PROTOCOL),
            "repair_protocol_commit": repair_protocol_commit,
            "backend": {
                **dict(input_manifest.get("backend") or {}),
                "backend_id": backend_info.get("backend_id"),
                "backend_name": backend_info.get("backend_name"),
                "model": backend_info.get("model") or input_manifest.get("model"),
                "provider": backend_info.get("provider")
                or input_manifest.get("provider"),
            },
            "repair": {
                "input_payloads_sha256": input_sha,
                "repaired_payloads_sha256": repaired_sha,
                "changed_payload_count": len(changed_ids),
                "affected_lots": sorted(affected),
                "changed_payload_ids": changed_ids,
                "repair_protocol_path": str(DEFAULT_REPAIR_PROTOCOL),
                "repair_protocol_commit": repair_protocol_commit,
                "backend_id": backend_info.get("backend_id"),
            },
        }
    )
    write_json(out_dir / "manifest.json", full_manifest)

    if not dry_run:
        run_dir = out_dir / "run"
        run_dir.mkdir(parents=True, exist_ok=True)
        _atomic_write_text(
            run_dir / "payloads.jsonl",
            "".join(_payload_line(row) + "\n" for row in changed_payloads),
        )
        _atomic_write_text(run_dir / "prompt_v8.md", prompt_text)
        run_manifest = dict(full_manifest)
        run_manifest.update(
            {
                "created_at": utcnow(),
                "status": "prepared",
                "payloads_sha256": sha256_file(run_dir / "payloads.jsonl"),
                "calls": len(changed_payloads),
            }
        )
        write_json(run_dir / "manifest.json", run_manifest)

    return report


def merge_raw_rows(
    old_rows: Sequence[Mapping[str, Any]],
    new_rows: Sequence[Mapping[str, Any]],
    affected_base_ids: Iterable[str],
    changed_payload_ids: Sequence[str] | None = None,
) -> list[dict[str, Any]]:
    """Keep unaffected v8 rows, discard all affected-lot v8 rows, append new rows."""
    affected = {str(base_id) for base_id in affected_base_ids}
    merged: list[dict[str, Any]] = []
    for row in old_rows:
        if str(row.get("base_id")) in affected:
            continue
        merged.append(dict(row))
    for row in new_rows:
        base_id = str(row.get("base_id"))
        if base_id not in affected:
            raise JudgeV8Error(
                f"new raw row for a non-affected lot: {row.get('audit_id')}"
            )
        merged.append(dict(row))
    if changed_payload_ids is not None:
        expected = {str(audit_id) for audit_id in changed_payload_ids}
        got = {
            str(row.get("audit_id"))
            for row in new_rows
            if str(row.get("base_id")) in affected
        }
        if got != expected:
            missing = sorted(expected - got)
            extra = sorted(got - expected)
            raise JudgeV8Error(
                f"new raw coverage mismatch: missing={missing} extra={extra}"
            )
    return merged


def merge(
    *,
    in_dir: Path,
    repair_dir: Path,
    new_raw: Path,
    merged_raw: Path,
) -> dict[str, Any]:
    """Merge the 456 unaffected v8 rows with the 33 repaired rows."""
    _assert_safe_out_dir(merged_raw.parent)
    repair_manifest = read_json(repair_dir / "repair_manifest.json")
    affected = [str(base_id) for base_id in repair_manifest.get("affected_lots") or []]
    changed = [
        str(audit_id) for audit_id in repair_manifest.get("changed_payload_ids") or []
    ]
    old_raw_path = in_dir / "raw.jsonl"
    if not old_raw_path.exists():
        raise JudgeV8Error(f"missing v8 raw journal: {old_raw_path}")
    if not new_raw.exists():
        raise JudgeV8Error(f"missing repaired raw journal: {new_raw}")
    old_rows = RawJournal(old_raw_path).rows
    new_rows = RawJournal(new_raw).rows
    affected_set = set(affected)
    discarded = sum(
        1 for row in old_rows if str(row.get("base_id")) in affected_set
    )
    merged = merge_raw_rows(old_rows, new_rows, affected, changed)
    expected_total = repair_manifest.get("repaired_payloads_count")
    if expected_total is not None and len(merged) != int(expected_total):
        raise JudgeV8Error(
            f"merged raw has {len(merged)} rows, expected {expected_total}"
        )
    write_jsonl(merged_raw, merged)
    report = {
        "status": "merged",
        "created_at": utcnow(),
        "network_calls": 0,
        "old_raw_rows": len(old_rows),
        "old_rows_discarded": discarded,
        "old_rows_kept": len(old_rows) - discarded,
        "new_raw_rows": len(new_rows),
        "merged_raw_rows": len(merged),
        "affected_lot_count": len(affected),
        "changed_payload_count": len(changed),
        "merged_raw_sha256": sha256_file(merged_raw),
    }
    write_json(repair_dir / "merge_report.json", report)
    return report


def score(
    *,
    v7_dir: Path,
    enriched_dir: Path,
    out_dir: Path,
    protocol_path: Path,
    raw_path: Path | None,
    resamples: int = RESAMPLES,
) -> dict[str, Any]:
    _assert_safe_out_dir(out_dir)
    if not (out_dir / "manifest.json").exists():
        raise JudgeV8Error("score requires a prepared run (missing manifest.json)")
    manifest = read_json(out_dir / "manifest.json")
    spec = spec_from_manifest(manifest)
    strict = bool(spec.get("frozen"))
    verify_protocol(protocol_path, spec.get("protocol_sha256"), strict)
    datasets = load_datasets(v7_dir, enriched_dir, spec["hashes"], strict)
    payloads = read_jsonl(out_dir / "payloads.jsonl")
    _verify_prepared(out_dir, manifest, payloads)
    raw = read_jsonl(raw_path or (out_dir / "raw.jsonl"))
    for row in raw:
        if row.get("status") in ("ok", "split") and row.get("prompt_sha256") != manifest.get(
            "prompt_sha256"
        ):
            raise JudgeV8Error(f"raw row prompt hash mismatch: {row.get('audit_id')}")
    metrics = compute_metrics(datasets, payloads, raw, resamples)
    metrics["generated_at"] = utcnow()
    metrics["manifest"] = {
        "protocol_sha256": manifest.get("protocol_sha256"),
        "prompt_sha256": manifest.get("prompt_sha256"),
        "model": manifest.get("model"),
        "seed": manifest.get("seed"),
    }
    write_json(out_dir / "metrics.json", metrics)
    (out_dir / "metrics.md").write_text(render_metrics_md(metrics, manifest), encoding="utf-8", newline="\n")
    manifest["status"] = "scored"
    manifest["verdict"] = metrics["classification"]["verdict"]
    manifest["metrics_sha256"] = sha256_file(out_dir / "metrics.json")
    write_json(out_dir / "manifest.json", manifest)
    return metrics


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "command",
        nargs="?",
        default="dry-run",
        choices=("prepare", "run", "score", "dry-run", "repair", "merge"),
    )
    parser.add_argument("--v7-dir", type=Path, default=DEFAULT_V7_DIR)
    parser.add_argument("--enriched-dir", type=Path, default=DEFAULT_ENRICHED_DIR)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    parser.add_argument("--in-dir", type=Path, default=DEFAULT_OUT)
    parser.add_argument("--repair-out", type=Path, default=DEFAULT_REPAIR_OUT)
    parser.add_argument("--pilot-db", type=Path, default=None)
    parser.add_argument("--new-raw", type=Path, default=None)
    parser.add_argument("--merged-raw", type=Path, default=None)
    parser.add_argument("--protocol", type=Path, default=DEFAULT_PROTOCOL)
    parser.add_argument("--spec", type=Path, default=None)
    parser.add_argument("--raw", type=Path, default=None)
    parser.add_argument("--resamples", type=int, default=RESAMPLES)
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--confirm", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--base-url", default=DEFAULT_BASE_URL)
    parser.add_argument("--key-file", type=Path, default=None)
    parser.add_argument("--concurrency", type=int, default=CONCURRENCY)
    parser.add_argument("--allow-concurrency-override", action="store_true")
    parser.add_argument("--judge-cap-usd", type=float, default=None)
    parser.add_argument("--budget-stop-fraction", type=float, default=None)
    parser.add_argument("--second-annotator", action="store_true")
    parser.add_argument("--second-annotator-model", default=None)
    parser.add_argument("--second-annotator-key-file", type=Path, default=None)
    parser.add_argument("--harness-commit", default=None)
    parser.add_argument("--repair-protocol-commit", default=None)
    parser.add_argument("--no-score", action="store_true")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    validate_runtime_options(args.base_url, args.concurrency, args.allow_concurrency_override)
    if args.command == "prepare":
        manifest = prepare(
            v7_dir=args.v7_dir,
            enriched_dir=args.enriched_dir,
            out_dir=args.out,
            protocol_path=args.protocol,
            spec_path=args.spec,
            base_url=args.base_url,
            concurrency=args.concurrency,
            allow_concurrency_override=args.allow_concurrency_override,
            harness_commit=args.harness_commit,
            judge_cap_usd=args.judge_cap_usd,
            stop_fraction=args.budget_stop_fraction,
        )
        print(json.dumps({"status": "prepared", "calls": manifest["calls"]}, indent=1))
        return 0
    if args.command == "dry-run":
        manifest = prepare(
            v7_dir=args.v7_dir,
            enriched_dir=args.enriched_dir,
            out_dir=args.out,
            protocol_path=args.protocol,
            spec_path=args.spec,
            base_url=args.base_url,
            concurrency=args.concurrency,
            allow_concurrency_override=args.allow_concurrency_override,
            harness_commit=args.harness_commit,
            judge_cap_usd=args.judge_cap_usd,
            stop_fraction=args.budget_stop_fraction,
        )
        payloads = read_jsonl(args.out / "payloads.jsonl")
        report = run_dry(out_dir=args.out, payloads=payloads, manifest=manifest)
        print(json.dumps(report, indent=1))
        return 0 if report["metric_self_check"]["ok"] else 1
    if args.command == "score":
        metrics = score(
            v7_dir=args.v7_dir,
            enriched_dir=args.enriched_dir,
            out_dir=args.out,
            protocol_path=args.protocol,
            raw_path=args.raw,
            resamples=args.resamples,
        )
        print(json.dumps({"verdict": metrics["classification"]["verdict"]}, indent=1))
        return 0
    if args.command == "repair":
        if args.pilot_db is None:
            raise JudgeV8Error("repair requires --pilot-db (read-only pilot DB copy)")
        report = repair_payloads(
            in_dir=args.in_dir,
            out_dir=args.repair_out,
            pilot_db=args.pilot_db,
            dry_run=args.dry_run,
            harness_commit=args.harness_commit,
            repair_protocol_commit=args.repair_protocol_commit,
        )
        print(json.dumps(report, indent=1))
        return 0
    if args.command == "merge":
        if args.new_raw is None:
            raise JudgeV8Error("merge requires --new-raw (repaired raw journal)")
        merged_raw = args.merged_raw or (args.repair_out / "raw_merged.jsonl")
        report = merge(
            in_dir=args.in_dir,
            repair_dir=args.repair_out,
            new_raw=args.new_raw,
            merged_raw=merged_raw,
        )
        print(json.dumps(report, indent=1))
        return 0
    if args.command == "run":
        if not (args.out / "manifest.json").exists():
            raise JudgeV8Error("run requires a prepared run; execute 'prepare' or 'dry-run' first")
        if not args.execute or args.dry_run:
            manifest = read_json(args.out / "manifest.json")
            payloads = read_jsonl(args.out / "payloads.jsonl")
            budget = resolve_run_budget(
                manifest,
                protocol_path=args.protocol,
                judge_cap_usd=args.judge_cap_usd,
                stop_fraction=args.budget_stop_fraction,
                extra_budget=repair_budget(args.out),
            )
            report = run_dry(out_dir=args.out, payloads=payloads, manifest=manifest, budget=budget)
            print(json.dumps(report, indent=1))
            return 0 if report["metric_self_check"]["ok"] else 1
        if not args.confirm:
            raise JudgeV8Error("--execute requires --confirm (explicit spend approval)")
        if args.key_file is None:
            raise JudgeV8Error("--execute requires --key-file")
        _assert_safe_out_dir(args.out)
        _check_key_file(args.key_file)
        manifest = read_json(args.out / "manifest.json")
        if not manifest.get("spec", {}).get("frozen"):
            raise JudgeV8Error("--execute refuses a non-frozen fixture spec")
        payloads = read_jsonl(args.out / "payloads.jsonl")
        _verify_prepared(args.out, manifest, payloads)
        budget = resolve_run_budget(
            manifest,
            protocol_path=args.protocol,
            judge_cap_usd=args.judge_cap_usd,
            stop_fraction=args.budget_stop_fraction,
            extra_budget=repair_budget(args.out),
        )
        api_key = args.key_file.read_text(encoding="utf-8").strip()
        raw_path = args.out / "raw.jsonl"
        journal = RawJournal(raw_path)
        journal.finalize_abandoned()
        journal.compact(
            [
                row
                for row in journal.rows
                if row.get("prompt_sha256") == manifest.get("prompt_sha256")
            ]
        )
        guard = CostGuard(
            cap_usd=budget.judge_cap_usd,
            stop_fraction=budget.stop_fraction,
        )
        guard.spent_usd = journal.spent_usd
        pending = pending_payloads(payloads, journal)
        client = HttpJudgeClient(api_key=api_key, base_url=args.base_url)
        summary = asyncio.run(
            execute_payloads(
                pending,
                client,
                guard,
                concurrency=max(1, args.concurrency),
                journal=journal,
            )
        )
        manifest["backend"] = {
            **dict(manifest.get("backend") or {}),
            "base_url": args.base_url,
            "concurrency": args.concurrency,
        }
        manifest["run"] = {
            key: summary[key]
            for key in (
                "calls",
                "ok",
                "errors",
                "split",
                "not_run_count",
                "spent_usd",
                "blocked",
                "blocked_reason",
                "failed",
                "stop_reason",
                "consecutive_failures",
                "failure_limit",
                "not_run",
            )
        }
        manifest["run"]["guard_spent_usd"] = summary["spent_usd"]
        manifest["run"]["spent_usd"] = round(journal.spent_usd, 8)
        manifest["run"]["budget"] = budget.as_dict()
        if summary["failed"]:
            manifest["status"] = "FAILED"
            manifest["verdict"] = "run_invalide"
            write_json(args.out / "manifest.json", manifest)
            print(json.dumps({"status": "FAILED", **manifest["run"]}, indent=1))
            return 4
        manifest["status"] = "blocked" if summary["blocked"] else "run"
        write_json(args.out / "manifest.json", manifest)
        if summary["blocked"]:
            print(json.dumps({"status": "BLOCKED", **manifest["run"]}, indent=1))
            return 3
        if args.no_score:
            manifest["score_deferred"] = True
            write_json(args.out / "manifest.json", manifest)
            print(
                json.dumps(
                    {"status": "done", "score": "deferred", **manifest["run"]},
                    indent=1,
                )
            )
            return 0
        metrics = score(
            v7_dir=args.v7_dir,
            enriched_dir=args.enriched_dir,
            out_dir=args.out,
            protocol_path=args.protocol,
            raw_path=args.out / "raw.jsonl",
            resamples=args.resamples,
        )
        if args.second_annotator:
            trigger = dict(metrics["second_annotator"])
            trigger["enabled"] = True
            if not trigger["triggered"]:
                manifest["second_annotator"] = {"status": "not_triggered", **trigger}
            else:
                if args.second_annotator_model is None:
                    raise JudgeV8Error("--second-annotator requires --second-annotator-model")
                if args.second_annotator_key_file is None:
                    raise JudgeV8Error("--second-annotator requires --second-annotator-key-file")
                _check_key_file(args.second_annotator_key_file)
                second_key = args.second_annotator_key_file.read_text(encoding="utf-8").strip()
                spec = spec_from_manifest(manifest)
                datasets = load_datasets(
                    args.v7_dir, args.enriched_dir, spec["hashes"], bool(spec.get("frozen"))
                )
                cases = select_second_annotator_cases(datasets)
                second_client = HttpJudgeClient(
                    api_key=second_key,
                    base_url=args.base_url,
                    model=args.second_annotator_model,
                )
                second = asyncio.run(
                    run_second_annotator(
                        payloads,
                        cases,
                        second_client,
                        CostGuard(cap_usd=SECOND_ANNOTATOR_CAP_USD),
                        concurrency=max(1, args.concurrency),
                    )
                )
                second_rows = second.pop("rows")
                write_jsonl(args.out / "second_annotator_raw.jsonl", second_rows)
                manifest["second_annotator"] = {
                    "status": (
                        "failed"
                        if second["failed"]
                        else "blocked"
                        if second["blocked"]
                        else "executed"
                    ),
                    **trigger,
                    **second,
                }
            write_json(args.out / "manifest.json", manifest)
        print(json.dumps({"status": "done", "verdict": metrics["classification"]["verdict"]}, indent=1))
        return 0
    return 2


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except JudgeV8Error as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        raise SystemExit(2) from exc
