"""Audit externe a l'aveugle du juge : second rater Kimi K3.1 Pro (offline).

Le script lit une copie SQLite en lecture seule, construit des lots aveugles a
partir du prompt MQM v5 de production, appelle le modele externe par le chemin
LiteLLM du projet et journalise les appels cote audit. Aucune ecriture dans la
base de production ni dans `llm_calls` de production ; les sorties brutes
restent sous `artifacts/audit/` (gitignore).

Commandes :
- `prepare` : echantillon stratifie deterministe, contextes, charges utiles,
  protocole pre-enregistre et projection de cout.
- `run` : appels externes, plafond de budget strict, journal des couts/latences.
- `score` : comparaisons juge/Kimi/proxy, IC bootstrap et desaccords.
- `all` : prepare + run + score.

Aucun import du paquet `factory` au chargement : les tests des fonctions pures
tournent sans LiteLLM ni reseau.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import random
import re
import sqlite3
import sys
import time
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

MODEL = "moonshotai/kimi-k3.1-pro"
PROVIDER = "openrouter"
FAMILY = "MoonshotAI"
BASE_URL = "https://openrouter.ai/api/v1"
BACKEND_ID = "bk_8257aa914bdc"
PROMPT_VERSION = "v5"
REASONING_EFFORT = "high"
MAX_TOKEN = 32768
OUTPUT_MODE = "json_schema"
SEED = 20261203
CAP_USD = 20.0
BATCH_SIZE = 6
CONFIDENCE_THRESHOLD = 0.6
MINOR_ISSUE_THRESHOLD = 3
PRICE_INPUT = 0.000000253
PRICE_OUTPUT = 0.0000088
PRICE_CACHE_READ = 0.00000018
DECISION_TYPES = ("dialogue", "action", "poetry", "dense_lore")
CLASSES = ("accepted", "flagged", "repair")
ACTION_MARKERS = (
    "action",
    "combat",
    "bataille",
    "poursuite",
    "explosion",
    "attaque",
    "fight",
    "chase",
)
SEGMENT_ID_RE = re.compile(r"\b[A-Za-z0-9_-]+\.c\d{4}\.p\d{5}\b")


class AuditError(RuntimeError):
    """Erreur d'audit : jeu illisible, budget depasse, reponse inexploitable."""


@dataclass
class Pop:
    """Un segment du jeu de reference de 100, avec verdicts juge et proxy."""

    segment_id: str
    work_id: str
    chapter_index: int
    split: str
    segment_type: str
    decision_type: str
    source: str
    target: str
    human_full: str
    human_major: str
    judge_issues: tuple[dict[str, Any], ...]
    judge_checks: tuple[dict[str, Any], ...]
    judge_confidence: float
    context_hash: str = ""
    term_count: int = 0
    risk_notes: tuple[str, ...] = ()
    judge_decision: str = "accepted"


@dataclass(frozen=True)
class CallResult:
    """Resultat d'un appel externe, cote audit."""

    audit_id: str
    status: str
    content: str
    parsed: dict[str, Any] | None
    input_tokens: int
    output_tokens: int
    reasoning_tokens: int
    cached_tokens: int
    cost_usd: float
    latency_ms: int
    attempts: int
    error: str | None = None


def utcnow() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def read_jsonl(path: str | Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for lineno, line in enumerate(Path(path).read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            raw = json.loads(line)
        except json.JSONDecodeError as exc:
            raise AuditError(f"{path}:{lineno} : ligne JSON illisible ({exc})") from exc
        if not isinstance(raw, dict):
            raise AuditError(f"{path}:{lineno} : objet JSON attendu")
        rows.append(raw)
    return rows


def write_jsonl(path: str | Path, rows: Iterable[Mapping[str, Any]]) -> Path:
    out = Path(path)
    out.parent.mkdir(parents=True, exist_ok=True)
    text = "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows)
    out.write_text(text, encoding="utf-8", newline="\n")
    return out


def write_json(path: str | Path, data: Mapping[str, Any]) -> Path:
    out = Path(path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
    return out


def _rank(seed: int, segment_id: str) -> str:
    return sha256_text(f"{seed}:{segment_id}")


def _percentile(values: Sequence[int], share: float) -> int:
    if not values:
        return 0
    ordered = sorted(values)
    return ordered[int(share * (len(ordered) - 1))]


def _severity_weight(severity: str) -> int:
    return {"critical": 3, "major": 2, "minor": 1, "cosmetic": 0}.get(severity, 0)


def major_verdict(
    issues: Sequence[Mapping[str, Any]], checks: Sequence[Mapping[str, Any]] = ()
) -> str:
    """Barre majeure : un controle bloquant ou une issue critical/major = repair."""
    if any(not c.get("passed") and c.get("severity") == "blocking" for c in checks):
        return "repair"
    if any(_severity_weight(str(i.get("severity"))) >= 2 for i in issues):
        return "repair"
    return "accepted"


def e6_verdict(
    issues: Sequence[Mapping[str, Any]],
    checks: Sequence[Mapping[str, Any]] = (),
    *,
    confidence: float = 1.0,
    threshold: float = CONFIDENCE_THRESHOLD,
    minor_limit: int = MINOR_ISSUE_THRESHOLD,
) -> str:
    """Regle E.6 de production : repair > flagged > accepted."""
    if any(not c.get("passed") and c.get("severity") == "blocking" for c in checks):
        return "repair"
    if any(_severity_weight(str(i.get("severity"))) >= 2 for i in issues):
        return "repair"
    minors = sum(1 for i in issues if i.get("severity") == "minor")
    if confidence < threshold or minors > minor_limit:
        return "flagged"
    if any(not c.get("passed") for c in checks):
        return "flagged"
    return "accepted"


def classify_decision_type(
    segment_type: str,
    *,
    term_count: int,
    dense_lore_threshold: int,
    risk_notes: Sequence[str] = (),
) -> str:
    """Quatre strates : dialogue, action, poesie, lore dense (system exclu)."""
    if segment_type == "dialogue":
        return "dialogue"
    if segment_type == "poem":
        return "poetry"
    if segment_type == "narration":
        if term_count > dense_lore_threshold:
            return "dense_lore"
        return "action"
    return "system"


def _allocate(total: int, weights: Mapping[str, int]) -> dict[str, int]:
    """Repartition entiere deterministe (plus forts restes, ties par cle)."""
    if total <= 0 or not weights:
        return {key: 0 for key in weights}
    keys = sorted(weights)
    total_weight = sum(weights.values())
    if total_weight <= 0:
        return {key: 0 for key in keys}
    raw = {key: total * weights[key] / total_weight for key in keys}
    base = {key: int(raw[key]) for key in keys}
    remaining = total - sum(base.values())
    order = sorted(keys, key=lambda key: (-(raw[key] - base[key]), key))
    for key in order[:remaining]:
        base[key] += 1
    return base


def select_sample(items: Sequence[Pop], n: int, seed: int = SEED) -> list[Pop]:
    """Echantillon stratifie deterministe : tous les positifs proxy, puis negatifs.

    Strates : type de decision x decision du juge. Tous les positifs proxy
    (`human_major == "repair"`) sont inclus ; le reste est reparti au prorata
    des negatifs, avec au moins un segment par type et par decision du juge
    quand la place le permet. Tirage par rang `sha256(seed:segment_id)`.
    """
    eligible = [item for item in items if item.decision_type in DECISION_TYPES]
    target = min(n, len(eligible))
    if target <= 0:
        return []
    positives = [item for item in eligible if item.human_major == "repair"]
    positives.sort(key=lambda item: _rank(seed, item.segment_id))
    if len(positives) >= target:
        return sorted(positives[:target], key=lambda item: item.segment_id)
    selected = list(positives)
    remaining = target - len(selected)
    negatives = [item for item in eligible if item.human_major != "repair"]
    selected.extend(_stratified_negatives(negatives, remaining, seed))
    selected.sort(key=lambda item: item.segment_id)
    return selected


def _stratified_negatives(negatives: Sequence[Pop], k: int, seed: int) -> list[Pop]:
    if k <= 0 or not negatives:
        return []
    by_type: dict[str, list[Pop]] = defaultdict(list)
    for item in negatives:
        by_type[item.decision_type].append(item)
    types = sorted(by_type)
    type_quota = {key: 0 for key in types}
    left = k
    for key in types:
        if left > 0:
            type_quota[key] = 1
            left -= 1
    if left > 0:
        extra = _allocate(left, {key: len(by_type[key]) for key in types})
        for key in types:
            type_quota[key] += extra[key]
    selected: list[Pop] = []
    for key in types:
        quota = min(type_quota[key], len(by_type[key]))
        items = sorted(by_type[key], key=lambda item: _rank(seed, item.segment_id))
        if quota <= 0:
            continue
        by_decision: dict[str, list[Pop]] = defaultdict(list)
        for item in items:
            by_decision[item.judge_decision].append(item)
        decisions = sorted(by_decision)
        decision_quota = {decision: 0 for decision in decisions}
        left_decision = quota
        for decision in decisions:
            if left_decision > 0:
                decision_quota[decision] = 1
                left_decision -= 1
        if left_decision > 0:
            extra = _allocate(
                left_decision, {decision: len(by_decision[decision]) for decision in decisions}
            )
            for decision in decisions:
                decision_quota[decision] += extra[decision]
        for decision in decisions:
            selected.extend(by_decision[decision][: decision_quota[decision]])
    selected_ids = {item.segment_id for item in selected}
    if len(selected) < k:
        rest = sorted(
            (item for item in negatives if item.segment_id not in selected_ids),
            key=lambda item: _rank(seed, item.segment_id),
        )
        selected.extend(rest[: k - len(selected)])
    return selected[:k]


def make_opaque_ids(ids: Sequence[str], seed: int = SEED) -> dict[str, str]:
    """Mapping deterministe ID production -> ID audit opaque (ordre melange)."""
    unique = sorted(set(ids))
    random.Random(seed).shuffle(unique)
    return {segment_id: f"S{index:04d}" for index, segment_id in enumerate(unique, 1)}


def blind_messages(
    messages: Sequence[Mapping[str, str]],
    *,
    id_map: Mapping[str, str],
    titles: Sequence[str] = (),
) -> list[dict[str, str]]:
    """Retire IDs production, titres et identites des messages du rater."""
    replacements = {segment_id: opaque for segment_id, opaque in id_map.items()}
    for index, title in enumerate(titles, 1):
        if title and len(title) >= 4:
            replacements.setdefault(title, f"TITRE_{index:02d}")
    blinded: list[dict[str, str]] = []
    for message in messages:
        content = str(message.get("content", ""))
        content = SEGMENT_ID_RE.sub(
            lambda match: id_map.get(match.group(0), f"ID_{sha256_text(match.group(0))[:8]}"),
            content,
        )
        for old in sorted(replacements, key=len, reverse=True):
            if old:
                content = content.replace(old, replacements[old])
        blinded.append({"role": str(message.get("role", "user")), "content": content})
    return blinded


def confusion_matrix(
    pairs: Sequence[tuple[str, str]], classes: Sequence[str] = CLASSES
) -> dict[str, dict[str, int]]:
    """Matrice gold x pred (lignes = reference, colonnes = prediction)."""
    matrix = {gold: {pred: 0 for pred in classes} for gold in classes}
    for gold, pred in pairs:
        if gold in matrix and pred in matrix[gold]:
            matrix[gold][pred] += 1
    return matrix


def cohen_kappa(pairs: Sequence[tuple[str, str]], classes: Sequence[str] = CLASSES) -> float | None:
    """Kappa de Cohen ; `None` si indefini (une seule classe des deux cotes)."""
    n = len(pairs)
    if n == 0:
        return None
    matrix = confusion_matrix(pairs, classes)
    hits = sum(matrix[cls][cls] for cls in classes)
    human_counts = {cls: sum(matrix[cls].values()) for cls in classes}
    machine_counts = {cls: sum(matrix[gold][cls] for gold in classes) for cls in classes}
    po = hits / n
    pe = sum((human_counts[cls] / n) * (machine_counts[cls] / n) for cls in classes)
    if pe >= 1.0:
        return None
    return (po - pe) / (1.0 - pe)


def binary_metrics(pairs: Sequence[tuple[str, str]], positive: str = "repair") -> dict[str, Any]:
    """Sensibilite/specificite/PPV/NPV/prevalence sur une barre binaire."""
    tp = sum(1 for gold, pred in pairs if gold == positive and pred == positive)
    fn = sum(1 for gold, pred in pairs if gold == positive and pred != positive)
    fp = sum(1 for gold, pred in pairs if gold != positive and pred == positive)
    tn = sum(1 for gold, pred in pairs if gold != positive and pred != positive)
    n = tp + fn + fp + tn

    def ratio(num: int, den: int) -> float | None:
        return num / den if den else None

    return {
        "tp": tp,
        "fn": fn,
        "fp": fp,
        "tn": tn,
        "n": n,
        "prevalence": ratio(tp + fn, n),
        "sensitivity": ratio(tp, tp + fn),
        "specificity": ratio(tn, tn + fp),
        "ppv": ratio(tp, tp + fp),
        "npv": ratio(tn, tn + fn),
        "machine_acceptance": ratio(tn + fn, n),
        "accuracy": ratio(tp + tn, n),
    }


def _issue_key(issue: Mapping[str, Any], *, exact: bool) -> tuple[str, ...] | None:
    segment_id = issue.get("segment_id")
    category = issue.get("category")
    if not segment_id or not category:
        return None
    if exact:
        severity = issue.get("severity")
        if not severity:
            return None
        return (str(segment_id), str(category), str(severity))
    return (str(segment_id), str(category))


def localization_scores(
    gold: Sequence[Mapping[str, Any]],
    pred: Sequence[Mapping[str, Any]],
    *,
    exact: bool,
) -> dict[str, float | int | None]:
    """Precision/rappel/F1 de localisation (exact = segment+categorie+severite)."""
    gold_keys = {key for issue in gold if (key := _issue_key(issue, exact=exact)) is not None}
    pred_keys = {key for issue in pred if (key := _issue_key(issue, exact=exact)) is not None}
    intersection = gold_keys & pred_keys
    precision = len(intersection) / len(pred_keys) if pred_keys else None
    recall = len(intersection) / len(gold_keys) if gold_keys else None
    f1 = (
        2 * precision * recall / (precision + recall)
        if precision is not None and recall is not None and (precision + recall) > 0
        else None
    )
    return {
        "gold": len(gold_keys),
        "pred": len(pred_keys),
        "tp": len(intersection),
        "precision": precision,
        "recall": recall,
        "f1": f1,
    }


def expected_calibration_error(
    confidences: Sequence[float], accepted: Sequence[bool], *, bins: int = 10
) -> dict[str, Any] | None:
    if not confidences or len(confidences) != len(accepted):
        return None
    n = len(confidences)
    table: list[dict[str, Any]] = []
    ece = 0.0
    for index in range(bins):
        lo = index / bins
        hi = (index + 1) / bins
        last = index == bins - 1
        entries = [
            (conf, acc)
            for conf, acc in zip(confidences, accepted, strict=True)
            if (lo <= conf < hi) or (last and conf == hi)
        ]
        if not entries:
            table.append({"lo": round(lo, 2), "hi": round(hi, 2), "n": 0})
            continue
        mean_conf = sum(conf for conf, _ in entries) / len(entries)
        accepted_rate = sum(1 for _, acc in entries if acc) / len(entries)
        ece += (len(entries) / n) * abs(mean_conf - accepted_rate)
        table.append(
            {
                "lo": round(lo, 2),
                "hi": round(hi, 2),
                "n": len(entries),
                "mean_confidence": round(mean_conf, 4),
                "accepted_rate": round(accepted_rate, 4),
            }
        )
    return {"n": n, "ece": round(ece, 4), "bins": table}


def bootstrap_ci(
    records: Sequence[Mapping[str, Any]],
    metric: Callable[[Sequence[Mapping[str, Any]]], float | None],
    *,
    seed: int = SEED,
    resamples: int = 1000,
    stratify_by: str = "split",
) -> dict[str, Any]:
    """IC percentile bootstrap stratifie (seedee)."""
    if not records:
        return {"low": None, "high": None, "n_valid": 0, "resamples": resamples}
    rng = random.Random(seed)
    groups: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for record in records:
        groups[str(record.get(stratify_by) or "all")].append(record)
    values: list[float] = []
    for _ in range(resamples):
        sample: list[Mapping[str, Any]] = []
        for group in groups.values():
            sample.extend(group[rng.randrange(len(group))] for _ in range(len(group)))
        value = metric(sample)
        if value is not None:
            values.append(value)
    if not values:
        return {"low": None, "high": None, "n_valid": 0, "resamples": resamples}
    values.sort()
    return {
        "low": round(values[int(0.025 * (len(values) - 1))], 6),
        "high": round(values[int(0.975 * (len(values) - 1))], 6),
        "n_valid": len(values),
        "resamples": resamples,
    }


def parse_json_object(text: str) -> dict[str, Any]:
    """Extrait le premier objet JSON equilibre (tolerant au raisonnement autour)."""
    stripped = text.strip()
    candidates = [stripped]
    fenced = re.search(r"```(?:json)?\s*(.*?)```", stripped, flags=re.DOTALL)
    if fenced:
        candidates.append(fenced.group(1).strip())
    for candidate in candidates:
        try:
            data = json.loads(candidate)
        except json.JSONDecodeError:
            continue
        if isinstance(data, dict):
            return data
    for start in (match.start() for match in re.finditer(r"\{", stripped)):
        depth = 0
        in_string = False
        escaped = False
        for index in range(start, len(stripped)):
            char = stripped[index]
            if in_string:
                if escaped:
                    escaped = False
                elif char == "\\":
                    escaped = True
                elif char == '"':
                    in_string = False
                continue
            if char == '"':
                in_string = True
            elif char == "{":
                depth += 1
            elif char == "}":
                depth -= 1
                if depth == 0:
                    try:
                        data = json.loads(stripped[start : index + 1])
                    except json.JSONDecodeError:
                        break
                    if isinstance(data, dict):
                        return data
                    break
    raise AuditError("aucun objet JSON exploitable dans la reponse du rater")


def estimate_cost(input_tokens: int, output_tokens: int) -> float:
    return input_tokens * PRICE_INPUT + output_tokens * PRICE_OUTPUT


def load_population(annotations_dir: str | Path) -> list[Pop]:
    """Charge les 100 segments de reference (feuilles + labels majeurs)."""
    root = Path(annotations_dir)
    population: list[Pop] = []
    for work_id in ("wpilot", "wwitness"):
        filled = {
            str(row["segment_id"]): row
            for row in read_jsonl(root / f"{work_id}.filled.jsonl")
        }
        major = {
            str(row["segment_id"]): row
            for row in read_jsonl(root / "major" / f"{work_id}.filled.jsonl")
        }
        judged: dict[str, dict[str, Any]] = {}
        for split in ("dev", "test"):
            for row in read_jsonl(root / f"{work_id}.{split}.jsonl"):
                judged[str(row["segment_id"])] = row
        for segment_id in sorted(filled):
            if segment_id not in major or segment_id not in judged:
                continue
            sheet = filled[segment_id]
            judge = judged[segment_id]
            issues = tuple(judge.get("issues") or ())
            checks = tuple(judge.get("checks") or ())
            confidence = float(judge.get("confidence") or 0.0)
            population.append(
                Pop(
                    segment_id=segment_id,
                    work_id=work_id,
                    chapter_index=int(segment_id.split(".c")[1].split(".")[0]),
                    split=str(sheet.get("split") or "dev"),
                    segment_type=str(sheet.get("segment_type") or ""),
                    decision_type="system",
                    source=str(sheet.get("source") or ""),
                    target=str(sheet.get("target") or ""),
                    human_full=str(sheet.get("human") or "accepted"),
                    human_major=str(major[segment_id].get("human") or "accepted"),
                    judge_issues=issues,
                    judge_checks=checks,
                    judge_confidence=confidence,
                    judge_decision=e6_verdict(issues, checks, confidence=confidence),
                )
            )
    return population


def _load_threshold(population: Sequence[Pop]) -> int:
    values = [item.term_count for item in population if item.segment_type == "narration"]
    return _percentile(values, 0.75)


def enrich_population(population: Sequence[Pop], db_path: str | Path) -> None:
    """Complete densite, notes de risque, hash de contexte et type de decision."""
    path = Path(db_path)
    connection = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True)
    try:
        for item in population:
            term_row = connection.execute(
                "select count(*) from segment_terms where segment_id = ?", (item.segment_id,)
            ).fetchone()
            item.term_count = int(term_row[0]) if term_row else 0
            item.risk_notes = tuple(
                str(row[0])
                for row in connection.execute(
                    "select note from segment_risks where segment_id = ?", (item.segment_id,)
                )
                if row[0]
            )
            hash_row = connection.execute(
                "select context_hash from translations where segment_id = ? "
                "and status in ('accepted', 'flagged') order by attempt desc, id desc limit 1",
                (item.segment_id,),
            ).fetchone()
            item.context_hash = str(hash_row[0] or "") if hash_row else ""
    finally:
        connection.close()
    threshold = _load_threshold(population)
    for item in population:
        item.decision_type = classify_decision_type(
            item.segment_type,
            term_count=item.term_count,
            dense_lore_threshold=threshold,
            risk_notes=item.risk_notes,
        )


def build_windows(population: Sequence[Pop]) -> list[dict[str, Any]]:
    """Verdict de fenetre de production (saturation), sans texte brut."""
    by_window: dict[tuple[str, str], list[Pop]] = defaultdict(list)
    for item in population:
        if item.context_hash:
            by_window[(item.work_id, item.context_hash)].append(item)
    rows: list[dict[str, Any]] = []
    for (work_id, context_hash), items in sorted(by_window.items()):
        issues = [issue for item in items for issue in item.judge_issues]
        seen: set[tuple[str, str, tuple[str, ...]]] = set()
        checks: list[dict[str, Any]] = []
        for item in items:
            for check in item.judge_checks:
                key = (
                    str(check.get("name") or ""),
                    str(check.get("severity") or ""),
                    tuple(sorted(str(sid) for sid in (check.get("segment_ids") or ()))),
                )
                if key in seen:
                    continue
                seen.add(key)
                checks.append(dict(check))
        confidence = items[0].judge_confidence
        rows.append(
            {
                "context_hash": context_hash,
                "work_id": work_id,
                "chapter_index": items[0].chapter_index,
                "segment_ids": sorted(item.segment_id for item in items),
                "n_segments": len(items),
                "judge_verdict": e6_verdict(issues, checks, confidence=confidence),
                "judge_confidence": confidence,
                "judge_issue_count": len(issues),
                "checks_failed": sum(1 for check in checks if not check.get("passed")),
            }
        )
    return rows


async def build_payloads(
    sample: Sequence[Pop],
    *,
    db_path: str,
    prompts_dir: str,
    seed: int,
) -> list[dict[str, Any]]:
    """Assemble les contextes de production et rend les lots aveugles."""
    from sqlalchemy import select

    from factory.audit.invalidation import rebuild_window_context
    from factory.context.alias_index import AliasIndex
    from factory.context.assembler import Window, slice_context
    from factory.context.continuity import latest_final_by_segment, window_groups
    from factory.db import persist
    from factory.db.engine import ensure_schema, make_engine, make_session_factory
    from factory.db.orm import Segment as SegmentRow
    from factory.db.orm import Translation as TranslationRow
    from factory.llm.config_store import load_models_config
    from factory.llm.roles import RoleConfig
    from factory.llm.tokens import estimate_tokens
    from factory.qa.judge import build_judge_messages, load_judge_prompt

    engine = make_engine(url=f"sqlite+aiosqlite:///{Path(db_path).as_posix()}")
    await ensure_schema(engine)
    session_factory = make_session_factory(engine)
    payloads: list[dict[str, Any]] = []
    try:
        async with session_factory() as session:
            models = await load_models_config(session)
            try:
                translator_cfg = models.get("translator")
            except Exception:
                translator_cfg = RoleConfig(model="offline-audit")
            judge_prompt = load_judge_prompt(prompts_dir, PROMPT_VERSION)
            prompt_sha = sha256_text(judge_prompt)
            by_work: dict[str, list[Pop]] = defaultdict(list)
            for item in sample:
                by_work[item.work_id].append(item)
            for work_id, work_sample in sorted(by_work.items()):
                work = await persist.load_work(session, work_id)
                bible = await persist.load_bible(session, work_id)
                if work is None or bible is None:
                    raise AuditError(f"oeuvre ou bible absente pour {work_id}")
                alias_index = AliasIndex(
                    [(alias.alias_form, alias.entity_id) for alias in bible.aliases]
                )
                chapter_ids = [f"{work_id}.c{chapter.index:04d}" for chapter in work.chapters]
                translation_rows = (
                    (
                        await session.execute(
                            select(TranslationRow)
                            .join(SegmentRow, TranslationRow.segment_id == SegmentRow.id)
                            .where(SegmentRow.chapter_id.in_(chapter_ids))
                        )
                    )
                    .scalars()
                    .all()
                )
                current = latest_final_by_segment(translation_rows)
                for chapter in work.chapters:
                    groups = window_groups(chapter.segments, current)
                    for context_hash, group_segments in groups.items():
                        if not context_hash:
                            continue
                        sampled = [
                            item
                            for item in work_sample
                            if item.chapter_index == chapter.index
                            and item.context_hash == context_hash
                        ]
                        if not sampled:
                            continue
                        context, _cfg, _effort = await rebuild_window_context(
                            session,
                            work,
                            bible,
                            alias_index,
                            chapter,
                            group_segments,
                            translator_cfg,
                            PROMPT_VERSION,
                            effort_window=Window(
                                work_id=work.id,
                                chapter_index=chapter.index,
                                segments=tuple(chapter.segments),
                            ),
                        )
                        sampled.sort(key=lambda item: item.segment_id)
                        for start in range(0, len(sampled), BATCH_SIZE):
                            batch = sampled[start : start + BATCH_SIZE]
                            batch_ids = [item.segment_id for item in batch]
                            batch_context = slice_context(context, batch_ids)
                            translations = {
                                segment_id: current[segment_id].texte
                                for segment_id in batch_ids
                                if segment_id in current
                            }
                            messages = build_judge_messages(
                                batch_context,
                                translations,
                                judge_prompt,
                                pass_index=0,
                                passes=1,
                                target_language=work.target_language,
                                scene=None,
                            )
                            raw_text = "\n".join(
                                str(message.get("content", "")) for message in messages
                            )
                            all_ids = sorted(set(batch_ids) | set(SEGMENT_ID_RE.findall(raw_text)))
                            id_map = make_opaque_ids(all_ids, seed)
                            titles = [
                                work.title,
                                work.author or "",
                                chapter.title or "",
                                work.id,
                            ]
                            titles.extend(arc.name or "" for arc in work.arcs)
                            blinded = blind_messages(messages, id_map=id_map, titles=titles)
                            user = "\n\n".join(
                                str(message.get("content", "")) for message in blinded
                            )
                            input_tokens = sum(
                                estimate_tokens(str(message.get("content", "")))
                                for message in blinded
                            )
                            projected = estimate_cost(input_tokens, MAX_TOKEN)
                            audit_id = hashlib.sha256(
                                f"{work_id}:{context_hash}:{','.join(batch_ids)}".encode()
                            ).hexdigest()[:16]
                            payloads.append(
                                {
                                    "audit_id": audit_id,
                                    "work_id": work_id,
                                    "chapter_index": chapter.index,
                                    "context_hash": context_hash,
                                    "segment_ids": batch_ids,
                                    "audit_to_production": {
                                        opaque: segment_id
                                        for segment_id, opaque in id_map.items()
                                    },
                                    "messages": blinded,
                                    "prompt_sha256": prompt_sha,
                                    "prompt_version": PROMPT_VERSION,
                                    "prompt_fingerprint": sha256_text(judge_prompt + "\n" + user),
                                    "bible_version": bible.version,
                                    "model": MODEL,
                                    "provider": PROVIDER,
                                    "family": FAMILY,
                                    "reasoning_effort": REASONING_EFFORT,
                                    "max_token": MAX_TOKEN,
                                    "output_mode": OUTPUT_MODE,
                                    "seed": seed,
                                    "expected_input_tokens": input_tokens,
                                    "projected_cost_usd": round(projected, 8),
                                }
                            )
    finally:
        await engine.dispose()
    payloads.sort(key=lambda payload: _rank(seed, payload["audit_id"]))
    return payloads


def write_protocol(path: str | Path, *, n_max: int, n_sample: int, projected: float) -> Path:
    text = f"""# Pre-enregistrement : audit externe a l'aveugle du juge par Kimi K3.1 Pro

- Unite : eval-judge-second-rater-kimi
- Date : {utcnow()}
- Modele : `{MODEL}`, provider `{PROVIDER}`, famille `{FAMILY}`
- Independance : MoonshotAI, distinct du juge DeepSeek
  (`deepseek/deepseek-v4.1-flash-1017`) et du proxy Anthropic
  (`claude-sonnet-5.5`) ; le rater ne voit ni verdict, ni score, ni identite.
- Echantillon : N <= {n_max} segments de la population fixe de 100
  (39 dev + 61 test), hors `system` ; strates type de decision (dialogue,
  action, poesie, lore dense) x decision du juge (accepted/flagged/repair) x
  label proxy majeur (accepted/repair). Tous les positifs proxy sont inclus.
- Tirage : rang deterministe `sha256({SEED}:segment_id)` ; IDs d'audit opaques
  melanges avec la graine {SEED} ; mapping rouvert apres gel des notes.
- Inclusions : source et traduction publiee presentes dans `pilot.db`, verdict
  juge et label proxy connus, contexte v5 reconstructible, segment unique.
  Exclusions : source/traduction/verdict manquants, contexte tronque, doublon,
  cible non francaise, `system`.
- Aveuglement : le rater recoit guide de style, resumes, arc, entites,
  continuite et fenetre source ; jamais le verdict, le score, les issues du
  juge, le label proxy, l'identite de l'oeuvre, du chapitre, du traducteur ou
  du modele, ni une reponse attendue.
- Grille : prompt MQM v5, six axes, severites critical/major/minor/cosmetic ;
  localisation par segment (une issue = un ID). Barre majeure = tout
  critical/major ou controle bloquant ; E.6 = repair, sinon flagged, sinon
  accepted.
- Appels : un lot <= {BATCH_SIZE} segments, une passe ; `thinking` actif via
  `reasoning_effort={REASONING_EFFORT}`, `max_token={MAX_TOKEN}`,
  `output_mode={OUTPUT_MODE}`, temperature par defaut du provider, graine
  {SEED}. Aucun changement de modele en cours d'audit.
- Cout : plafond dur {CAP_USD:.2f} USD. Projection avant appel : {projected:.2f} USD.
  Si la projection depasse le plafond, reduire N ou arreter ; jamais depasser
  silencieusement.
- Comparaisons : juge vs Kimi, Kimi vs proxy, juge vs proxy ; kappa de Cohen,
  accuracy, matrice de confusion, prevalence, sensibilite/specificite, PPV/NPV,
  E6 exact/flou F1, saturation des verdicts de fenetre, ECE de la confiance
  Kimi (10 tranches), IC bootstrap 95 % (1000 briques, graine {SEED}, stratifie
  dev/test), ventilations severite/localite/oeuvre.
- Desaccords : inventaire par paire, ID de segment et raison structurelle
  courte ; aucun texte brut dans les rapports.
- Limites : Kimi n'est pas la verite ; les labels proxy sont un seul annotateur
  Anthropic traite comme humain par decision ; l'arbitrage humain reste
  obligatoire et hors perimetre. La scene compacte de production n'est pas
  reconstruite (absente des annotations).
- Echantillon effectif : {n_sample} segments.
"""
    out = Path(path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text, encoding="utf-8", newline="\n")
    return out


async def prepare(args: argparse.Namespace) -> dict[str, Any]:
    """Echantillon, charges utiles, protocole et projection."""
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    population = load_population(args.annotations)
    enrich_population(population, args.db)
    sample = select_sample(population, args.n, args.seed)
    if not sample:
        raise AuditError("echantillon vide")
    windows = build_windows(population)
    payloads = await build_payloads(
        sample, db_path=args.db, prompts_dir=args.prompts, seed=args.seed
    )
    projected = sum(float(payload["projected_cost_usd"]) for payload in payloads)
    if projected > args.cap_usd:
        raise AuditError(
            f"projection {projected:.2f} USD > plafond {args.cap_usd:.2f} USD : reduire N"
        )
    sample_ids = {item.segment_id for item in sample}
    eligible = [item for item in population if item.decision_type in DECISION_TYPES]
    audit_ids: dict[str, str] = {}
    segment_audit_ids: dict[str, str] = {}
    for payload in payloads:
        for segment_id in payload.get("segment_ids") or ():
            audit_ids[str(segment_id)] = str(payload["audit_id"])
        for opaque, production in (payload.get("audit_to_production") or {}).items():
            segment_audit_ids[str(production)] = str(opaque)
    sample_rows = [
        {
            "audit_id": segment_audit_ids.get(item.segment_id, ""),
            "batch_audit_id": audit_ids.get(item.segment_id, ""),
            "segment_id": item.segment_id,
            "work_id": item.work_id,
            "chapter_index": item.chapter_index,
            "split": item.split,
            "segment_type": item.segment_type,
            "decision_type": item.decision_type,
            "judge_decision": item.judge_decision,
            "judge_major": major_verdict(item.judge_issues, item.judge_checks),
            "judge_issues": list(item.judge_issues),
            "judge_checks": list(item.judge_checks),
            "proxy_full": item.human_full,
            "proxy_major": item.human_major,
            "judge_confidence": item.judge_confidence,
            "issue_count": len(item.judge_issues),
            "checks_failed": sum(1 for check in item.judge_checks if not check.get("passed")),
            "context_hash": item.context_hash,
            "source_chars": len(item.source),
            "target_chars": len(item.target),
        }
        for item in sample
    ]
    write_jsonl(out_dir / "sample.jsonl", sample_rows)
    write_jsonl(out_dir / "payloads.jsonl", payloads)
    write_jsonl(out_dir / "windows.jsonl", windows)
    write_protocol(
        out_dir / "protocol.md", n_max=args.n, n_sample=len(sample), projected=projected
    )
    manifest = {
        "audit_unit": "eval-judge-second-rater-kimi",
        "status": "prepared",
        "written_at": utcnow(),
        "model": {
            "model": MODEL,
            "provider": PROVIDER,
            "family": FAMILY,
            "base_url": BASE_URL,
            "thinking": True,
            "reasoning_effort": REASONING_EFFORT,
            "max_token": MAX_TOKEN,
            "output_mode": OUTPUT_MODE,
            "seed": args.seed,
        },
        "independence": {
            "judge_family": "DeepSeek",
            "proxy_family": "Anthropic",
            "rater_family": FAMILY,
            "independent": True,
        },
        "protocol": {
            "n_max": args.n,
            "n_sample": len(sample),
            "n_eligible": len(eligible),
            "seed": args.seed,
            "batch_size": BATCH_SIZE,
            "passes": 1,
            "cost_cap_usd": args.cap_usd,
            "projected_cost_usd": round(projected, 8),
            "prompt_version": PROMPT_VERSION,
        },
        "population": {
            "n": len(population),
            "eligible": len(eligible),
            "excluded_system": sum(
                1 for item in population if item.decision_type == "system"
            ),
            "by_decision_type": dict(Counter(item.decision_type for item in eligible)),
            "by_judge_decision": dict(Counter(item.judge_decision for item in eligible)),
            "by_proxy_major": dict(Counter(item.human_major for item in eligible)),
            "by_work": dict(Counter(item.work_id for item in eligible)),
            "by_split": dict(Counter(item.split for item in eligible)),
        },
        "sample": {
            "n": len(sample),
            "by_decision_type": dict(Counter(item.decision_type for item in sample)),
            "by_judge_decision": dict(Counter(item.judge_decision for item in sample)),
            "by_proxy_major": dict(Counter(item.human_major for item in sample)),
            "by_work": dict(Counter(item.work_id for item in sample)),
            "by_split": dict(Counter(item.split for item in sample)),
            "segment_ids": sorted(sample_ids),
        },
        "windows": {
            "n": len(windows),
            "by_verdict": dict(Counter(window["judge_verdict"] for window in windows)),
            "sample_ids": sorted(
                set().union(
                    *(
                        set(window["segment_ids"]) & sample_ids
                        for window in windows
                    )
                )
            ),
        },
        "calls": {"count": 0, "cost_usd": 0.0},
        "files": {
            "sample": str(out_dir / "sample.jsonl"),
            "payloads": str(out_dir / "payloads.jsonl"),
            "windows": str(out_dir / "windows.jsonl"),
            "protocol": str(out_dir / "protocol.md"),
        },
    }
    write_json(out_dir / "manifest.json", manifest)
    return manifest


def _audit_id_for(segment_id: str, payloads: Sequence[Mapping[str, Any]]) -> str:
    for payload in payloads:
        if segment_id in (payload.get("segment_ids") or ()):
            return str(payload["audit_id"])
    return ""


def _load_env(path: str | None) -> dict[str, str]:
    env = dict(os.environ)
    if path:
        from dotenv import dotenv_values

        env.update({key: value for key, value in dotenv_values(path).items() if value is not None})
    return env


def _backend_credentials(db_path: str, env: Mapping[str, str]) -> tuple[str, str]:
    """Lit le backend et dechiffre sa cle en memoire (jamais journalisee)."""
    from factory.llm.secrets import decrypt

    connection = sqlite3.connect(f"file:{Path(db_path).as_posix()}?mode=ro", uri=True)
    try:
        row = connection.execute(
            "select base_url, api_key_enc, key_cipher_id from llm_backends where id = ?",
            (BACKEND_ID,),
        ).fetchone()
    finally:
        connection.close()
    if row is None:
        raise AuditError("backend openrouter absent de la base d'audit")
    base_url, token, cipher_id = row
    secret = env.get("FACTORY_SECRET_KEY") or ""
    if token and secret:
        api_key = decrypt(str(token), secret, key_cipher_id=str(cipher_id) if cipher_id else None)
    else:
        api_key = env.get("OPENAI_APIKEY") or env.get("FACTORY_LLM_API_KEY") or ""
    if not api_key:
        raise AuditError("cle API absente (memoire uniquement)")
    return str(base_url or BASE_URL), str(api_key)


def _usage_int(usage: Any, name: str) -> int:
    value = getattr(usage, name, None)
    if value is None and isinstance(usage, Mapping):
        value = usage.get(name)
    if isinstance(value, bool) or value is None:
        return 0
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return 0


def _call_log_row(row: Mapping[str, Any]) -> dict[str, Any]:
    """Vue journal d'appel : jamais le contenu brut ni le mapping d'identites."""
    keys = (
        "audit_id",
        "role",
        "segment_ids",
        "status",
        "input_tokens",
        "output_tokens",
        "reasoning_tokens",
        "cached_tokens",
        "cost_usd",
        "latency_ms",
        "attempts",
        "error",
        "model",
        "provider",
        "family",
        "reasoning_effort",
        "max_token",
        "output_mode",
        "prompt_version",
        "prompt_sha256",
        "prompt_fingerprint",
        "bible_version",
        "created_at",
    )
    row = {key: row.get(key) for key in keys}
    row["role"] = "judge"
    row["thinking"] = True
    row["seed"] = SEED
    return row


def _response_cost(response: Any, input_tokens: int, output_tokens: int) -> float:
    usage = getattr(response, "usage", None)
    candidates: list[Any] = []
    if usage is not None:
        candidates.append(getattr(usage, "cost", None))
    hidden = getattr(response, "_hidden_params", None)
    if isinstance(hidden, Mapping):
        candidates.append(hidden.get("response_cost"))
    for candidate in candidates:
        if isinstance(candidate, bool) or candidate is None:
            continue
        try:
            value = float(candidate)
        except (TypeError, ValueError):
            continue
        if value > 0:
            return value
    try:
        import litellm

        return float(litellm.completion_cost(completion_response=response, model=MODEL))
    except Exception:
        return estimate_cost(input_tokens, output_tokens)


def _message_content(message: Any) -> str:
    content = getattr(message, "content", None)
    if isinstance(content, str) and content.strip():
        return content
    for name in ("reasoning_content", "reasoning"):
        value = getattr(message, name, None)
        if isinstance(value, str) and value.strip():
            return value
    return ""


async def _call_model(payload: Mapping[str, Any], api_key: str, base_url: str) -> CallResult:
    import litellm

    from factory.llm.structured import build_json_schema_response
    from factory.models.qa import JudgeResult

    started = time.perf_counter()
    params: dict[str, Any] = {
        "model": f"openai/{MODEL}",
        "messages": list(payload["messages"]),
        "response_format": build_json_schema_response(JudgeResult, "judge"),
        "reasoning_effort": REASONING_EFFORT,
        "max_tokens": MAX_TOKEN,
        "api_base": base_url,
        "api_key": api_key,
        "timeout": 1800.0,
        "num_retries": 0,
        "extra_body": {
            "provider": {"data_collection": "deny", "zdr": True},
        },
    }
    last_error: str | None = None
    for attempt in range(1, 3):
        try:
            response = await litellm.acompletion(**params)
            latency_ms = int((time.perf_counter() - started) * 1000)
            usage = getattr(response, "usage", None)
            content = _message_content(response.choices[0].message)
            data = parse_json_object(content)
            parsed = JudgeResult.model_validate(data).model_dump()
            input_tokens = _usage_int(usage, "prompt_tokens")
            output_tokens = _usage_int(usage, "completion_tokens")
            return CallResult(
                audit_id=str(payload["audit_id"]),
                status="ok",
                content=content,
                parsed=parsed,
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                reasoning_tokens=_usage_int(usage, "reasoning_tokens"),
                cached_tokens=_usage_int(usage, "cache_read_input_tokens"),
                cost_usd=_response_cost(response, input_tokens, output_tokens),
                latency_ms=latency_ms,
                attempts=attempt,
            )
        except Exception as exc:  # transport ou schema : retry court, jamais de swap
            last_error = f"{type(exc).__name__}: {str(exc)[:240]}"
    return CallResult(
        audit_id=str(payload["audit_id"]),
        status="error",
        content="",
        parsed=None,
        input_tokens=0,
        output_tokens=0,
        reasoning_tokens=0,
        cached_tokens=0,
        cost_usd=0.0,
        latency_ms=int((time.perf_counter() - started) * 1000),
        attempts=2,
        error=last_error,
    )


async def run(args: argparse.Namespace) -> dict[str, Any]:
    """Execute les appels externes avec plafond de budget strict et reprise."""
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    payloads = read_jsonl(args.payloads)
    env = _load_env(args.env_file)
    base_url, api_key = _backend_credentials(args.db, env)
    raw_path = out_dir / "raw.jsonl"
    calls_path = out_dir / "calls.jsonl"
    existing = (
        {str(row["audit_id"]): row for row in read_jsonl(raw_path)}
        if raw_path.exists()
        else {}
    )
    spent = sum(float(row.get("cost_usd") or 0.0) for row in existing.values())
    for payload in payloads:
        audit_id = str(payload["audit_id"])
        if audit_id in existing:
            continue
        projection = float(payload.get("projected_cost_usd") or 0.0)
        if spent + projection > args.cap_usd:
            raise AuditError(
                f"plafond {args.cap_usd:.2f} USD atteint : {spent:.2f} + {projection:.2f} > plafond"
            )
        result = await _call_model(payload, api_key, base_url)
        existing[audit_id] = {
            "audit_id": audit_id,
            "segment_ids": payload.get("segment_ids") or [],
            "audit_to_production": payload.get("audit_to_production") or {},
            "status": result.status,
            "parsed": result.parsed,
            "content": result.content,
            "input_tokens": result.input_tokens,
            "output_tokens": result.output_tokens,
            "reasoning_tokens": result.reasoning_tokens,
            "cached_tokens": result.cached_tokens,
            "cost_usd": round(result.cost_usd, 8),
            "latency_ms": result.latency_ms,
            "attempts": result.attempts,
            "error": result.error,
            "model": MODEL,
            "provider": PROVIDER,
            "family": FAMILY,
            "reasoning_effort": REASONING_EFFORT,
            "max_token": MAX_TOKEN,
            "output_mode": OUTPUT_MODE,
            "prompt_version": PROMPT_VERSION,
            "prompt_sha256": payload.get("prompt_sha256"),
            "prompt_fingerprint": payload.get("prompt_fingerprint"),
            "bible_version": payload.get("bible_version"),
            "created_at": utcnow(),
        }
        spent += result.cost_usd
        write_jsonl(raw_path, existing.values())
        write_jsonl(calls_path, [_call_log_row(row) for row in existing.values()])
    rows = list(existing.values())
    calls = {
        "count": len(rows),
        "ok": sum(1 for row in rows if row.get("status") == "ok"),
        "errors": sum(1 for row in rows if row.get("status") != "ok"),
        "cost_usd": round(sum(float(row.get("cost_usd") or 0.0) for row in rows), 8),
        "latency_ms": sum(int(row.get("latency_ms") or 0) for row in rows),
        "model": MODEL,
        "provider": PROVIDER,
        "family": FAMILY,
    }
    manifest_path = out_dir / "manifest.json"
    if manifest_path.exists():
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    else:
        manifest = {"audit_unit": "eval-judge-second-rater-kimi"}
    manifest["status"] = "run"
    manifest["calls"] = calls
    manifest["run_finished_at"] = utcnow()
    write_json(manifest_path, manifest)
    return calls


def _collect_raw(
    raw_rows: Sequence[Mapping[str, Any]]
) -> tuple[dict[str, dict[str, Any]], int]:
    """Mappe les issues Kimi (IDs opaques) vers les IDs production, par segment."""
    by_segment: dict[str, dict[str, Any]] = {}
    window_wide_total = 0
    for raw in raw_rows:
        if raw.get("status") != "ok" or not isinstance(raw.get("parsed"), Mapping):
            continue
        id_map = {
            str(opaque): str(production)
            for opaque, production in (raw.get("audit_to_production") or {}).items()
        }
        opaque_by_production = {production: opaque for opaque, production in id_map.items()}
        localized: list[dict[str, Any]] = []
        window_wide: list[dict[str, Any]] = []
        for issue in raw["parsed"].get("issues") or ():
            if not isinstance(issue, Mapping):
                continue
            item = dict(issue)
            open_id = item.get("segment_id")
            if isinstance(open_id, str) and open_id in id_map:
                item["segment_id"] = id_map[open_id]
                localized.append(item)
            else:
                item["segment_id"] = None
                window_wide.append(item)
        window_wide_total += len(window_wide)
        confidence = float(raw["parsed"].get("confidence") or 0.0)
        for segment_id in raw.get("segment_ids") or ():
            segment_key = str(segment_id)
            by_segment[segment_key] = {
                "audit_id": opaque_by_production.get(segment_key, ""),
                "batch_audit_id": str(raw.get("audit_id") or ""),
                "kimi_issues": [
                    issue for issue in localized if issue.get("segment_id") == segment_key
                ],
                "kimi_window_wide": list(window_wide),
                "kimi_confidence": confidence,
                "kimi_notes": raw["parsed"].get("notes"),
                "kimi_cost_usd": float(raw.get("cost_usd") or 0.0),
                "kimi_latency_ms": int(raw.get("latency_ms") or 0),
            }
    return by_segment, window_wide_total


def _pairs(records: Sequence[Mapping[str, Any]], gold: str, pred: str) -> list[tuple[str, str]]:
    return [(str(record[gold]), str(record[pred])) for record in records]


def _compare(
    records: Sequence[Mapping[str, Any]],
    gold: str,
    pred: str,
    *,
    classes: Sequence[str],
    positive: str,
    seed: int,
) -> dict[str, Any]:
    pairs = _pairs(records, gold, pred)
    kappa = cohen_kappa(pairs, classes)
    binary = binary_metrics(pairs, positive=positive)
    def accuracy(sample: Sequence[Mapping[str, Any]]) -> float | None:
        if not sample:
            return None
        correct = sum(
            1 for gold_value, pred_value in _pairs(sample, gold, pred) if gold_value == pred_value
        )
        return correct / len(sample)
    return {
        "n": len(records),
        "accuracy": accuracy(records),
        "binary_accuracy": binary["accuracy"],
        "kappa": kappa,
        "confusion": confusion_matrix(pairs, classes),
        "binary": binary,
        "ci": {
            "kappa": bootstrap_ci(
                records,
                lambda sample: cohen_kappa(_pairs(sample, gold, pred), classes),
                seed=seed,
            ),
            "accuracy": bootstrap_ci(records, accuracy, seed=seed),
            "binary_accuracy": bootstrap_ci(
                records,
                lambda sample: binary_metrics(_pairs(sample, gold, pred), positive)["accuracy"],
                seed=seed,
            ),
            "sensitivity": bootstrap_ci(
                records,
                lambda sample: binary_metrics(_pairs(sample, gold, pred), positive)["sensitivity"],
                seed=seed,
            ),
            "specificity": bootstrap_ci(
                records,
                lambda sample: binary_metrics(_pairs(sample, gold, pred), positive)["specificity"],
                seed=seed,
            ),
            "kappa_repair": bootstrap_ci(
                records,
                lambda sample: cohen_kappa(
                    _pairs(sample, gold, pred), (positive, "accepted")
                ),
                seed=seed,
            ),
        },
    }


def _disagreements(records: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for record in records:
        judge_major = str(record["judge_major"])
        kimi_major = str(record["kimi_major"])
        proxy_major = str(record["proxy_major"])
        judge_e6 = str(record["judge_e6"])
        kimi_e6 = str(record["kimi_e6"])
        proxy_e6 = str(record["proxy_full"])
        if judge_major != kimi_major:
            rows.append(
                {
                    "pair": "judge_vs_kimi_major",
                    "segment_id": record["segment_id"],
                    "audit_id": record["audit_id"],
                    "batch_audit_id": record.get("batch_audit_id"),
                    "work_id": record["work_id"],
                    "segment_type": record["segment_type"],
                    "judge_major": judge_major,
                    "kimi_major": kimi_major,
                    "proxy_major": proxy_major,
                    "reason": (
                        "severite/localisation : Kimi signale "
                        f"{len(record['kimi_issues'])} issue(s) localisee(s)"
                    ),
                }
            )
        if kimi_major != proxy_major:
            rows.append(
                {
                    "pair": "kimi_vs_proxy_major",
                    "segment_id": record["segment_id"],
                    "audit_id": record["audit_id"],
                    "batch_audit_id": record.get("batch_audit_id"),
                    "work_id": record["work_id"],
                    "segment_type": record["segment_type"],
                    "kimi_major": kimi_major,
                    "proxy_major": proxy_major,
                    "judge_major": judge_major,
                    "reason": "desaccord de label majeur (proxy vs rater externe)",
                }
            )
        if judge_major != proxy_major:
            rows.append(
                {
                    "pair": "judge_vs_proxy_major",
                    "segment_id": record["segment_id"],
                    "audit_id": record["audit_id"],
                    "batch_audit_id": record.get("batch_audit_id"),
                    "work_id": record["work_id"],
                    "segment_type": record["segment_type"],
                    "judge_major": judge_major,
                    "proxy_major": proxy_major,
                    "kimi_major": kimi_major,
                    "reason": "desaccord juge/proxy, Kimi comme troisieme lecture",
                }
            )
        if judge_e6 != kimi_e6:
            rows.append(
                {
                    "pair": "judge_vs_kimi_e6",
                    "segment_id": record["segment_id"],
                    "audit_id": record["audit_id"],
                    "batch_audit_id": record.get("batch_audit_id"),
                    "work_id": record["work_id"],
                    "segment_type": record["segment_type"],
                    "judge_e6": judge_e6,
                    "kimi_e6": kimi_e6,
                    "proxy_e6": proxy_e6,
                    "reason": "desaccord de classe E.6",
                }
            )
    rows.sort(key=lambda row: (row["pair"], str(row["segment_id"])))
    return rows


def _likely_cause(comparisons: Mapping[str, Any], saturation: Mapping[str, Any]) -> str:
    judge_kimi = comparisons.get("judge_vs_kimi_major_semantic") or {}
    kimi_proxy = comparisons.get("kimi_vs_proxy_major") or {}
    judge_proxy = comparisons.get("judge_semantic_vs_proxy_major") or {}
    kk = judge_kimi.get("kappa")
    kp = kimi_proxy.get("kappa")
    jp = judge_proxy.get("kappa")
    parts = [
        "barre majeure, comparaison semantique (sans checks deterministes partages) : "
        f"kappa juge/Kimi={kk}, Kimi/proxy={kp}, juge/proxy={jp}."
    ]
    if kk is not None and kp is not None and jp is not None:
        if kk > kp and kk > jp:
            parts.append(
                "Les deux raters independants (DeepSeek et Kimi) s'accordent entre eux mieux "
                "qu'avec le proxy : la qualite du label proxy est l'explication la mieux "
                "soutenue par cette paire, sans exclure un desaccord de severite partage."
            )
        elif kp > kk and kp > jp:
            parts.append(
                "Kimi s'accorde davantage avec le proxy qu'avec le juge : la capacite du juge "
                "et/ou le label proxy sont les explications les mieux soutenues."
            )
    if all(value is None or value <= 0 for value in (kk, kp, jp)):
        parts.append(
            "Aucun accord positif mesurable : l'hypothese 'aucun juge eligible' n'est pas "
            "expliquee par une seule cause ; saturation et localisation doivent etre examinees."
        )
    if saturation.get("all_windows") == {"repair": 1}:
        parts.append(
            "Saturation de fenetre : toutes les fenetres sont repair ; la discrimination est "
            "limitee et peut expliquer une partie du kappa faible."
        )
    else:
        parts.append(
            "La saturation n'explique pas tout : la distribution des verdicts de fenetre "
            f"n'est pas mono-classe ({saturation.get('all_windows')})."
        )
    parts.append("Aucune conclusion au-dela de ces mesures ; l'arbitrage humain reste requis.")
    return " ".join(parts)


def _fmt(value: Any) -> str:
    if value is None:
        return "n/a"
    if isinstance(value, float):
        return f"{value:.3f}"
    return str(value)


def _ci(item: Mapping[str, Any], metric: str) -> str:
    ci = (item.get("ci") or {}).get(metric) or {}
    return f"[{_fmt(ci.get('low'))}, {_fmt(ci.get('high'))}]"


def _write_markdown(path: str | Path, report: Mapping[str, Any]) -> Path:
    lines = [
        "# Audit externe a l'aveugle du juge : Kimi K3.1 Pro",
        "",
        f"- Ecrit : {report['written_at']}",
        f"- Modele : `{report['model']['model']}` ({report['model']['family']}, "
        f"{report['model']['provider']}) ; thinking=on, effort=high, max_token=32768.",
        f"- Echantillon : {report['sample']['n_sample']} segments, "
        f"{report['sample']['n_scored']} notes par Kimi.",
        f"- Appels : {report['calls']['count']} ; cout {report['calls']['cost_usd']:.4f} USD ; "
        f"latence totale {report['calls']['latency_ms']} ms.",
        f"- Pre-enregistrement : `{report['files']['protocol']}`.",
        "",
        "## Comparaisons (barre majeure)",
        "",
        "| Paire | n | accuracy (IC95) | kappa (IC95) | sensibilite | specificite | PPV | NPV |",
        "|---|---:|---|---|---:|---:|---:|---:|",
    ]
    for key, label in (
        ("judge_vs_kimi_major_operational", "juge vs Kimi (operationnel)"),
        ("judge_vs_kimi_major_semantic", "juge vs Kimi (semantique)"),
        ("kimi_vs_proxy_major", "Kimi vs proxy"),
        ("judge_semantic_vs_proxy_major", "juge semantique vs proxy"),
        ("judge_vs_proxy_major", "juge operationnel vs proxy"),
    ):
        item = report["comparisons"].get(key) or {}
        binary = item.get("binary") or {}
        lines.append(
            f"| {label} | {_fmt(item.get('n'))} | "
            f"{_fmt(item.get('accuracy'))} {_ci(item, 'accuracy')} | "
            f"{_fmt(item.get('kappa'))} {_ci(item, 'kappa')} | "
            f"{_fmt(binary.get('sensitivity'))} | "
            f"{_fmt(binary.get('specificity'))} | {_fmt(binary.get('ppv'))} | "
            f"{_fmt(binary.get('npv'))} |"
        )
    lines += [
        "",
        "## Comparaisons (E.6)",
        "",
        "| Paire | n | accuracy 3 classes (IC95) | accuracy repair (IC95) | kappa (IC95) |",
        "|---|---:|---|---|---|",
    ]
    for key, label in (
        ("judge_vs_kimi_e6", "juge vs Kimi"),
        ("judge_semantic_vs_kimi_semantic_e6", "juge semantique vs Kimi"),
        ("kimi_vs_proxy_e6", "Kimi vs proxy"),
        ("judge_semantic_vs_proxy_e6", "juge semantique vs proxy"),
        ("judge_vs_proxy_e6", "juge operationnel vs proxy"),
    ):
        item = report["comparisons"].get(key) or {}
        lines.append(
            f"| {label} | {_fmt(item.get('n'))} | "
            f"{_fmt(item.get('accuracy'))} {_ci(item, 'accuracy')} | "
            f"{_fmt(item.get('binary_accuracy'))} {_ci(item, 'binary_accuracy')} | "
            f"{_fmt(item.get('kappa'))} {_ci(item, 'kappa')} |"
        )
    lines += [
        "",
        "## Localisation exacte / floue (juge vs Kimi)",
        "",
        "| Paire | F1 exact | F1 flou |",
        "|---|---:|---:|",
    ]
    for key, item in report["localization"].items():
        lines.append(
            f"| {key} | {_fmt((item.get('exact') or {}).get('f1'))} | "
            f"{_fmt((item.get('fuzzy') or {}).get('f1'))} |"
        )
    lines += [
        "",
        "## Saturation, prevalence, ECE",
        "",
        f"- Fenetres (toutes) : {report['saturation']['all_windows']}",
        f"- Fenetres (echantillon) : {report['saturation']['sample_windows']}",
        f"- Segments echantillon : {report['saturation']['sample_segments']}",
        f"- Prevalence cible echantillon : {report['prevalence']['sample']}",
        f"- ECE Kimi vs proxy (majeur) : {_fmt((report['ece'].get('kimi_vs_proxy_major') or {}).get('ece'))}",
        f"- ECE Kimi vs proxy (E.6) : {_fmt((report['ece'].get('kimi_vs_proxy_e6') or {}).get('ece'))}",
        "- Detail des tranches ECE : `report.json` (10 tranches, confiance vs acceptation).",
        "",
        "## Desaccords",
        "",
        f"- Total : {report['disagreements']['count']} ; par paire : "
        f"{report['disagreements']['by_pair']}",
        f"- Inventaire : `{report['disagreements']['path']}`",
        "",
        "## Cause la plus probable (bornee)",
        "",
        report["likely_cause"],
        "",
        "## Limites",
        "",
    ]
    lines.extend(f"- {limitation}" for limitation in report["limitations"])
    lines.append("")
    out = Path(path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    return out


def score(args: argparse.Namespace) -> dict[str, Any]:
    """Calcule les comparaisons, IC, saturation, ECE et les desaccords."""
    out_dir = Path(args.out)
    sample_rows = read_jsonl(args.sample)
    raw_rows = read_jsonl(args.raw)
    windows = read_jsonl(args.windows)
    raw_by_segment, window_wide_count = _collect_raw(raw_rows)
    records: list[dict[str, Any]] = []
    for row in sample_rows:
        segment_id = str(row["segment_id"])
        kimi = raw_by_segment.get(segment_id)
        if kimi is None:
            continue
        judge_issues = tuple(row.get("judge_issues") or ())
        judge_checks = tuple(row.get("judge_checks") or ())
        judge_confidence = float(row.get("judge_confidence") or 0.0)
        record = {
            **dict(row),
            **kimi,
        }
        record["judge_major"] = major_verdict(judge_issues, judge_checks)
        record["judge_major_semantic"] = major_verdict(judge_issues)
        record["judge_e6"] = e6_verdict(
            judge_issues, judge_checks, confidence=judge_confidence
        )
        record["judge_e6_semantic"] = e6_verdict(
            judge_issues, confidence=judge_confidence
        )
        record["kimi_major"] = major_verdict(record["kimi_issues"])
        record["kimi_major_operational"] = major_verdict(
            record["kimi_issues"], judge_checks
        )
        record["kimi_e6"] = e6_verdict(
            record["kimi_issues"], confidence=float(record["kimi_confidence"])
        )
        record["kimi_e6_operational"] = e6_verdict(
            record["kimi_issues"], judge_checks, confidence=float(record["kimi_confidence"])
        )
        records.append(record)
    if not records:
        raise AuditError("aucun segment note par le rater externe")
    comparisons = {
        "judge_vs_kimi_major_operational": _compare(
            records,
            "judge_major",
            "kimi_major_operational",
            classes=("accepted", "repair"),
            positive="repair",
            seed=args.seed,
        ),
        "judge_vs_kimi_major_semantic": _compare(
            records,
            "judge_major_semantic",
            "kimi_major",
            classes=("accepted", "repair"),
            positive="repair",
            seed=args.seed,
        ),
        "judge_semantic_vs_proxy_major": _compare(
            records,
            "proxy_major",
            "judge_major_semantic",
            classes=("accepted", "repair"),
            positive="repair",
            seed=args.seed,
        ),
        "kimi_vs_proxy_major": _compare(
            records,
            "proxy_major",
            "kimi_major",
            classes=("accepted", "repair"),
            positive="repair",
            seed=args.seed,
        ),
        "judge_vs_proxy_major": _compare(
            records,
            "proxy_major",
            "judge_major",
            classes=("accepted", "repair"),
            positive="repair",
            seed=args.seed,
        ),
        "judge_vs_kimi_e6": _compare(
            records,
            "judge_e6",
            "kimi_e6",
            classes=CLASSES,
            positive="repair",
            seed=args.seed,
        ),
        "judge_semantic_vs_kimi_semantic_e6": _compare(
            records,
            "judge_e6_semantic",
            "kimi_e6",
            classes=CLASSES,
            positive="repair",
            seed=args.seed,
        ),
        "judge_semantic_vs_proxy_e6": _compare(
            records,
            "proxy_full",
            "judge_e6_semantic",
            classes=CLASSES,
            positive="repair",
            seed=args.seed,
        ),
        "kimi_vs_proxy_e6": _compare(
            records,
            "proxy_full",
            "kimi_e6",
            classes=CLASSES,
            positive="repair",
            seed=args.seed,
        ),
        "judge_vs_proxy_e6": _compare(
            records,
            "proxy_full",
            "judge_e6",
            classes=CLASSES,
            positive="repair",
            seed=args.seed,
        ),
    }
    localized_gold = [issue for record in records for issue in (record.get("judge_issues") or ())]
    localized_pred = [issue for record in records for issue in (record.get("kimi_issues") or ())]
    localization = {
        "judge_vs_kimi": {
            "exact": localization_scores(localized_gold, localized_pred, exact=True),
            "fuzzy": localization_scores(localized_gold, localized_pred, exact=False),
        },
        "judge_vs_proxy": {
            "exact": localization_scores(localized_gold, (), exact=True),
            "fuzzy": localization_scores(localized_gold, (), exact=False),
        },
        "kimi_vs_proxy": {
            "exact": localization_scores((), localized_pred, exact=True),
            "fuzzy": localization_scores((), localized_pred, exact=False),
        },
    }
    sample_ids = {str(record["segment_id"]) for record in records}
    saturation = {
        "all_windows": dict(Counter(str(window["judge_verdict"]) for window in windows)),
        "sample_windows": dict(
            Counter(
                str(window["judge_verdict"])
                for window in windows
                if sample_ids & set(window["segment_ids"])
            )
        ),
        "sample_segments": dict(Counter(str(record["judge_e6"]) for record in records)),
    }
    prevalence = {
        "sample": dict(Counter(str(record["proxy_major"]) for record in records)),
        "population": dict(Counter(str(record["judge_major"]) for record in records)),
    }
    ece = {
        "kimi_vs_proxy_major": expected_calibration_error(
            [float(record["kimi_confidence"]) for record in records],
            [str(record["proxy_major"]) == "accepted" for record in records],
        ),
        "kimi_vs_proxy_e6": expected_calibration_error(
            [float(record["kimi_confidence"]) for record in records],
            [str(record["proxy_full"]) == "accepted" for record in records],
        ),
    }
    breakdowns: dict[str, Any] = {}
    for work_id in sorted({str(record["work_id"]) for record in records}):
        subset = [record for record in records if str(record["work_id"]) == work_id]
        breakdowns[f"work:{work_id}"] = {
            "n": len(subset),
            "major": _compare(
                subset,
                "proxy_major",
                "kimi_major",
                classes=("accepted", "repair"),
                positive="repair",
                seed=args.seed,
            ),
            "e6": _compare(
                subset,
                "proxy_full",
                "kimi_e6",
                classes=CLASSES,
                positive="repair",
                seed=args.seed,
            ),
        }
    for split in sorted({str(record["split"]) for record in records}):
        subset = [record for record in records if str(record["split"]) == split]
        breakdowns[f"split:{split}"] = {
            "n": len(subset),
            "major": _compare(
                subset,
                "proxy_major",
                "kimi_major",
                classes=("accepted", "repair"),
                positive="repair",
                seed=args.seed,
            ),
            "e6": _compare(
                subset,
                "proxy_full",
                "kimi_e6",
                classes=CLASSES,
                positive="repair",
                seed=args.seed,
            ),
        }
    severity_breakdown = {
        "major": dict(
            Counter(
                f"{record['proxy_major']}->{record['kimi_major']}" for record in records
            )
        ),
        "e6": dict(
            Counter(f"{record['proxy_full']}->{record['kimi_e6']}" for record in records)
        ),
    }
    locality_breakdown = {
        "localized_judge_issues": len(localized_gold),
        "localized_kimi_issues": len(localized_pred),
        "kimi_window_wide_issues": window_wide_count,
        "segments_with_kimi_window_wide": sum(
            1 for record in records if record.get("kimi_window_wide")
        ),
    }
    disagreements = _disagreements(records)
    disagreements_path = out_dir / "disagreements.json"
    write_json(disagreements_path, {"count": len(disagreements), "rows": disagreements})
    raw_calls = list(raw_rows)
    write_jsonl(out_dir / "calls.jsonl", [_call_log_row(row) for row in raw_calls])
    calls = {
        "count": len(raw_calls),
        "ok": sum(1 for row in raw_calls if row.get("status") == "ok"),
        "errors": sum(1 for row in raw_calls if row.get("status") != "ok"),
        "cost_usd": round(sum(float(row.get("cost_usd") or 0.0) for row in raw_calls), 8),
        "latency_ms": sum(int(row.get("latency_ms") or 0) for row in raw_calls),
        "model": MODEL,
        "provider": PROVIDER,
        "family": FAMILY,
    }
    report = {
        "audit_unit": "eval-judge-second-rater-kimi",
        "status": "done",
        "written_at": utcnow(),
        "model": {
            "model": MODEL,
            "provider": PROVIDER,
            "family": FAMILY,
            "thinking": True,
            "reasoning_effort": REASONING_EFFORT,
            "max_token": MAX_TOKEN,
            "output_mode": OUTPUT_MODE,
            "seed": args.seed,
            "independent_of": ["DeepSeek judge", "Anthropic sonnet-5.5 proxy"],
        },
        "sample": {
            "n_sample": len(sample_rows),
            "n_scored": len(records),
            "by_decision_type": dict(
                Counter(str(row["decision_type"]) for row in sample_rows)
            ),
            "by_judge_decision": dict(
                Counter(str(row["judge_decision"]) for row in sample_rows)
            ),
            "by_proxy_major": dict(
                Counter(str(row["proxy_major"]) for row in sample_rows)
            ),
            "by_work": dict(Counter(str(row["work_id"]) for row in sample_rows)),
            "by_split": dict(Counter(str(row["split"]) for row in sample_rows)),
        },
        "calls": calls,
        "comparisons": comparisons,
        "issue_counts": {
            "judge": len(localized_gold),
            "kimi": len(localized_pred),
            "kimi_window_wide": window_wide_count,
        },
        "localization": localization,
        "saturation": saturation,
        "prevalence": prevalence,
        "ece": ece,
        "breakdowns": {
            "by_work": breakdowns,
            "by_severity": severity_breakdown,
            "by_locality": locality_breakdown,
        },
        "disagreements": {
            "count": len(disagreements),
            "path": str(disagreements_path),
            "by_pair": dict(Counter(row["pair"] for row in disagreements)),
        },
        "likely_cause": _likely_cause(comparisons, saturation),
        "limitations": [
            "Le rater externe n'est pas la verite ; aucun label humain independant n'existe.",
            (
                "Le label de reference est un seul proxy Anthropic (sonnet-5.5) traite "
                "comme humain par decision."
            ),
            "L'arbitrage humain des desaccords reste obligatoire et hors perimetre.",
            (
                "La scene compacte de production n'est pas reconstruite (absente des "
                "annotations) ; le contexte arc/continuite/style/entites est identique."
            ),
            (
                "Les issues du proxy ne sont pas stockees : la localisation exacte/floue "
                "n'est mesurable qu'entre le juge et Kimi."
            ),
        ],
        "no_production_write": True,
        "no_merge": True,
        "files": {
            "manifest": str(out_dir / "manifest.json"),
            "report_json": str(out_dir / "report.json"),
            "report_md": str(out_dir / "report.md"),
            "protocol": str(out_dir / "protocol.md"),
            "sample": str(out_dir / "sample.jsonl"),
            "payloads": str(out_dir / "payloads.jsonl"),
            "raw": str(out_dir / "raw.jsonl"),
            "calls": str(out_dir / "calls.jsonl"),
            "windows": str(out_dir / "windows.jsonl"),
            "disagreements": str(disagreements_path),
        },
    }
    write_json(out_dir / "report.json", report)
    _write_markdown(out_dir / "report.md", report)
    manifest_path = out_dir / "manifest.json"
    if manifest_path.exists():
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        manifest["status"] = "done"
        manifest["calls"] = calls
        manifest["score_finished_at"] = utcnow()
        write_json(manifest_path, manifest)
    return report


async def all_in_one(args: argparse.Namespace) -> dict[str, Any]:
    await prepare(args)
    await run(args)
    return score(args)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)

    def common(sub: argparse.ArgumentParser) -> None:
        sub.add_argument("--db", required=True, help="copie SQLite en lecture seule")
        sub.add_argument("--out", required=True, help="repertoire d'artefacts")
        sub.add_argument("--seed", type=int, default=SEED)

    prepare_parser = subparsers.add_parser("prepare", help="echantillon + charges utiles")
    common(prepare_parser)
    prepare_parser.add_argument("--annotations", required=True)
    prepare_parser.add_argument("--prompts", required=True)
    prepare_parser.add_argument("--n", type=int, default=60)
    prepare_parser.add_argument("--cap-usd", type=float, default=CAP_USD)
    prepare_parser.set_defaults(func=prepare)

    run_parser = subparsers.add_parser("run", help="appels externes")
    common(run_parser)
    run_parser.add_argument("--payloads", required=True)
    run_parser.add_argument("--env-file", default=None)
    run_parser.add_argument("--cap-usd", type=float, default=CAP_USD)
    run_parser.set_defaults(func=run)

    score_parser = subparsers.add_parser("score", help="comparaisons + rapport")
    score_parser.add_argument("--sample", required=True)
    score_parser.add_argument("--raw", required=True)
    score_parser.add_argument("--windows", required=True)
    score_parser.add_argument("--out", required=True)
    score_parser.add_argument("--seed", type=int, default=SEED)
    score_parser.set_defaults(func=score)

    all_parser = subparsers.add_parser("all", help="prepare + run + score")
    common(all_parser)
    all_parser.add_argument("--annotations", required=True)
    all_parser.add_argument("--prompts", required=True)
    all_parser.add_argument("--payloads", required=True)
    all_parser.add_argument("--n", type=int, default=60)
    all_parser.add_argument("--cap-usd", type=float, default=CAP_USD)
    all_parser.add_argument("--env-file", default=None)
    all_parser.set_defaults(func=all_in_one)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        result = asyncio.run(args.func(args))
    except AuditError as exc:
        print(f"ERREUR: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(result, ensure_ascii=False, indent=2)[:4000])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
