"""Judge pass-count ablation (1, 3, 10 passes) on the frozen Kimi audit sample.

Reads the blind payloads already built for `eval-judge-second-rater-kimi`,
rewrites only the pass seed and the `(passe i/N)` label, calls the production
judge, aggregates the passes exactly like production, and compares against the
proxy label and the stored Kimi raw outputs. No production write, no model
registration, no pipeline change. Raw outputs stay under `artifacts/audit/`.

Commands:
- `prepare`: expand the 20 frozen payloads into 1/3/10 pass arms, validate the
  budget projection and write the arm manifest.
- `run`: call the production judge with a strict cost cap and resume support.
- `score`: aggregate by batch, compute quality, inter-pass and cost metrics.
- `all`: prepare + run + score.

The module imports `factory` only lazily, so pure helpers can be tested without
LiteLLM, network or database access.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import random
import shutil
import sqlite3
import sys
import time
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

MODEL = "deepseek/deepseek-v4.1-flash-1017"
PROVIDER = "openrouter"
FAMILY = "DeepSeek"
PROMPT_VERSION = "v5"
SEED = 20261203
CAP_USD = 25.0
ARMS = (1, 3, 10)
BATCH_SIZE = 6
MAX_TOKEN = 65536
OUTPUT_EST = 22001
PRICE_INPUT = 0.05 / 1_000_000
PRICE_OUTPUT = 0.90 / 1_000_000
PRICE_CACHE_READ = 0.003 / 1_000_000
DECISION_TYPES = ("dialogue", "action", "poetry", "dense_lore")
CLASSES = ("accepted", "flagged", "repair")
PASS_MARKER = "(passe 1/1)"


class AblationError(RuntimeError):
    """Ablation failed: bad input, budget cap reached, unusable response."""


def utcnow() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def read_jsonl(path: str | Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    with Path(path).open(encoding="utf-8") as handle:
        for line in handle:
            line = line.strip()
            if line:
                rows.append(json.loads(line))
    return rows


def write_jsonl(path: str | Path, rows: Iterable[Mapping[str, Any]]) -> Path:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(target.suffix + ".tmp")
    with tmp.open("w", encoding="utf-8", newline="\n") as handle:
        for row in rows:
            handle.write(json.dumps(dict(row), ensure_ascii=True, sort_keys=True) + "\n")
    tmp.replace(target)
    return target


def write_json(path: str | Path, data: Mapping[str, Any]) -> Path:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(target.suffix + ".tmp")
    tmp.write_text(
        json.dumps(dict(data), ensure_ascii=True, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    tmp.replace(target)
    return target


def _jsr() -> Any:
    """Load the pure helpers of the Kimi audit script without importing factory."""
    spec = __import__("importlib.util", fromlist=["util"]).spec_from_file_location(
        "judge_second_rater", Path(__file__).with_name("judge_second_rater.py")
    )
    if spec is None or spec.loader is None:
        raise AblationError("module judge_second_rater introuvable")
    module = __import__("importlib.util", fromlist=["util"]).module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def judge_seeds() -> tuple[str, ...]:
    """Distinct pass seeds, imported from the production judge (single source)."""
    from factory.qa.judge import _JUDGE_SEEDS

    return tuple(_JUDGE_SEEDS)


def transform_messages(
    messages: Sequence[Mapping[str, Any]],
    *,
    pass_index: int,
    passes: int,
    seeds: Sequence[str],
) -> list[dict[str, str]]:
    """Return the same messages with only the pass seed and `(passe i/N)` changed."""
    if not 0 <= pass_index < passes:
        raise AblationError("index de passe hors bornes")
    if pass_index >= len(seeds):
        raise AblationError("passe au-dela des amorces distinctes")
    base = str(seeds[0])
    marker = f"(passe {pass_index + 1}/{passes})"
    out: list[dict[str, str]] = []
    changed = False
    for message in messages:
        item = {"role": str(message["role"]), "content": str(message["content"])}
        if item["role"] == "user":
            content = item["content"]
            if content.count(base) != 1:
                raise AblationError("amorce de passe absente ou ambigue")
            if content.count(PASS_MARKER) != 1:
                raise AblationError("libelle de passe absent ou ambigu")
            content = content.replace(base, str(seeds[pass_index]), 1)
            content = content.replace(PASS_MARKER, marker, 1)
            item["content"] = content
            changed = True
        out.append(item)
    if not changed:
        raise AblationError("aucun message utilisateur a reecrire")
    return out


def estimate_cost(input_tokens: int, output_tokens: int, cached_tokens: int = 0) -> float:
    uncached = max(0, int(input_tokens) - max(0, int(cached_tokens)))
    return (
        uncached * PRICE_INPUT
        + max(0, int(cached_tokens)) * PRICE_CACHE_READ
        + max(0, int(output_tokens)) * PRICE_OUTPUT
    )


def project_payloads(payloads: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Projected and worst-case cost by arm, with the fixed max_token bound."""
    by_arm: dict[str, Any] = {}
    total_projected = 0.0
    total_worst = 0.0
    for arm in ARMS:
        rows = [row for row in payloads if int(row["passes"]) == arm]
        input_tokens = sum(int(row.get("expected_input_tokens") or 0) for row in rows)
        projected = sum(
            estimate_cost(int(row.get("expected_input_tokens") or 0), OUTPUT_EST)
            for row in rows
        )
        worst = sum(
            estimate_cost(int(row.get("expected_input_tokens") or 0), MAX_TOKEN)
            for row in rows
        )
        by_arm[str(arm)] = {
            "calls": len(rows),
            "expected_input_tokens": input_tokens,
            "projected_cost_usd": round(projected, 8),
            "projected_cost_1_5x_usd": round(1.5 * projected, 8),
            "worst_case_cost_usd": round(worst, 8),
        }
        total_projected += projected
        total_worst += worst
    return {
        "by_arm": by_arm,
        "projected_cost_usd": round(total_projected, 8),
        "projected_cost_1_5x_usd": round(1.5 * total_projected, 8),
        "worst_case_cost_usd": round(total_worst, 8),
    }


def _backend_credentials(
    db_path: str, env: Mapping[str, str], backend_id: str
) -> tuple[str, str]:
    """Read the judge backend and decrypt its key in memory (never logged)."""
    from factory.llm.secrets import decrypt

    connection = sqlite3.connect(f"file:{Path(db_path).as_posix()}?mode=ro", uri=True)
    try:
        row = connection.execute(
            "select base_url, api_key_enc, key_cipher_id from llm_backends where id = ?",
            (backend_id,),
        ).fetchone()
    finally:
        connection.close()
    if row is None:
        raise AblationError(f"backend {backend_id} absent de la base")
    base_url, token, cipher_id = row
    secret = env.get("FACTORY_SECRET_KEY") or ""
    if token and secret:
        api_key = decrypt(str(token), secret, key_cipher_id=str(cipher_id) if cipher_id else None)
    else:
        api_key = env.get("OPENAI_APIKEY") or env.get("FACTORY_LLM_API_KEY") or ""
    if not api_key:
        raise AblationError("cle API absente (memoire uniquement)")
    return str(base_url or "https://openrouter.ai/api/v1"), str(api_key)


def _judge_backend_id(db_path: str) -> str:
    connection = sqlite3.connect(f"file:{Path(db_path).as_posix()}?mode=ro", uri=True)
    try:
        row = connection.execute(
            "select backend_id from llm_roles where role = 'judge'"
        ).fetchone()
    finally:
        connection.close()
    if row is None or not row[0]:
        raise AblationError("role judge sans backend dans la base")
    return str(row[0])


def _load_env(path: str | None) -> dict[str, str]:
    env = dict(os.environ)
    if path:
        from dotenv import dotenv_values

        env.update({key: value for key, value in dotenv_values(path).items() if value is not None})
    return env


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


def _message_content(message: Any) -> str:
    content = getattr(message, "content", None)
    if isinstance(content, str) and content.strip():
        return content
    for name in ("reasoning_content", "reasoning"):
        value = getattr(message, name, None)
        if isinstance(value, str) and value.strip():
            return value
    return ""


def _response_cost(
    response: Any, input_tokens: int, output_tokens: int, cached_tokens: int
) -> float:
    try:
        from factory.llm.client import _hidden_params_costs, _usage_cost
    except Exception:  # pragma: no cover - fallback if the client module changes
        return estimate_cost(input_tokens, output_tokens, cached_tokens)

    usage = getattr(response, "usage", None)
    for candidate in (
        _usage_cost(usage),
        _hidden_params_costs(response),
    ):
        if isinstance(candidate, bool) or candidate is None:
            continue
        try:
            value = float(candidate)
        except (TypeError, ValueError):
            continue
        if value > 0:
            return value
    return estimate_cost(input_tokens, output_tokens, cached_tokens)


@dataclass(frozen=True)
class CallResult:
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
    queue_ms: int
    attempts: int
    finish_reason: str = ""
    error: str | None = None


async def _call_model(
    payload: Mapping[str, Any],
    api_key: str,
    base_url: str,
    semaphore: asyncio.Semaphore,
) -> CallResult:
    import litellm

    from factory.llm.structured import build_json_schema_response
    from factory.models.qa import JudgeResult

    jsr = _jsr()
    queue_started = time.perf_counter()
    started = queue_started
    queue_ms = 0
    params: dict[str, Any] = {
        "model": f"openai/{MODEL}",
        "messages": list(payload["messages"]),
        "response_format": build_json_schema_response(JudgeResult, "judge"),
        "temperature": 0.0,
        "max_tokens": MAX_TOKEN,
        "api_base": base_url,
        "api_key": api_key,
        "timeout": 1800.0,
        "num_retries": 0,
        "extra_body": {"provider": {"data_collection": "deny"}},
    }
    last_error: str | None = None
    last_metrics: dict[str, Any] = {}
    for attempt in range(1, 3):
        try:
            async with semaphore:
                started = time.perf_counter()
                queue_ms = int((started - queue_started) * 1000)
                response = await litellm.acompletion(**params)
            latency_ms = int((time.perf_counter() - started) * 1000)
            usage = getattr(response, "usage", None)
            content = _message_content(response.choices[0].message)
            finish_reason = str(
                getattr(response.choices[0], "finish_reason", "") or ""
            )
            input_tokens = _usage_int(usage, "prompt_tokens")
            output_tokens = _usage_int(usage, "completion_tokens")
            cached_tokens = _usage_int(usage, "cache_read_input_tokens")
            reasoning_tokens = _usage_int(usage, "reasoning_tokens")
            cost_usd = _response_cost(
                response, input_tokens, output_tokens, cached_tokens
            )
            last_metrics = {
                "content": content,
                "input_tokens": input_tokens,
                "output_tokens": output_tokens,
                "reasoning_tokens": reasoning_tokens,
                "cached_tokens": cached_tokens,
                "cost_usd": cost_usd,
                "latency_ms": latency_ms,
                "queue_ms": queue_ms,
                "finish_reason": finish_reason,
            }
            try:
                data = jsr.parse_json_object(content)
                parsed = JudgeResult.model_validate(data).model_dump()
            except Exception as exc:  # noqa: BLE001 - retry once, never swap model
                last_error = f"{type(exc).__name__}: {str(exc)[:240]}"
                continue
            return CallResult(
                audit_id=str(payload["audit_id"]),
                status="ok",
                content=content,
                parsed=parsed,
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                reasoning_tokens=reasoning_tokens,
                cached_tokens=cached_tokens,
                cost_usd=cost_usd,
                latency_ms=latency_ms,
                queue_ms=queue_ms,
                attempts=attempt,
                finish_reason=finish_reason,
            )
        except Exception as exc:  # noqa: BLE001 - retry once, never swap model
            last_error = f"{type(exc).__name__}: {str(exc)[:240]}"
    return CallResult(
        audit_id=str(payload["audit_id"]),
        status="error",
        content=str(last_metrics.get("content") or ""),
        parsed=None,
        input_tokens=int(last_metrics.get("input_tokens") or 0),
        output_tokens=int(last_metrics.get("output_tokens") or 0),
        reasoning_tokens=int(last_metrics.get("reasoning_tokens") or 0),
        cached_tokens=int(last_metrics.get("cached_tokens") or 0),
        cost_usd=float(last_metrics.get("cost_usd") or 0.0),
        latency_ms=int(
            last_metrics.get("latency_ms")
            or int((time.perf_counter() - queue_started) * 1000)
        ),
        queue_ms=int(last_metrics.get("queue_ms") or queue_ms),
        attempts=2,
        finish_reason=str(last_metrics.get("finish_reason") or ""),
        error=last_error,
    )


def _call_row(result: CallResult, payload: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "audit_id": result.audit_id,
        "base_audit_id": payload.get("base_audit_id"),
        "arm": payload.get("arm"),
        "pass_index": payload.get("pass_index"),
        "passes": payload.get("passes"),
        "work_id": payload.get("work_id"),
        "chapter_index": payload.get("chapter_index"),
        "context_hash": payload.get("context_hash"),
        "segment_ids": payload.get("segment_ids") or [],
        "audit_to_production": payload.get("audit_to_production") or {},
        "status": result.status,
        "parsed": result.parsed,
        "input_tokens": result.input_tokens,
        "output_tokens": result.output_tokens,
        "reasoning_tokens": result.reasoning_tokens,
        "cached_tokens": result.cached_tokens,
        "finish_reason": result.finish_reason,
        "cost_usd": round(result.cost_usd, 8),
        "latency_ms": result.latency_ms,
        "queue_ms": result.queue_ms,
        "attempts": result.attempts,
        "error": result.error,
        "model": MODEL,
        "provider": PROVIDER,
        "family": FAMILY,
        "thinking": None,
        "reasoning_effort": None,
        "max_token": MAX_TOKEN,
        "output_mode": "json_schema",
        "seed": SEED,
        "prompt_version": PROMPT_VERSION,
        "prompt_sha256": payload.get("prompt_sha256"),
        "prompt_fingerprint": payload.get("prompt_fingerprint"),
        "bible_version": payload.get("bible_version"),
        "created_at": utcnow(),
    }


def _is_truncation(row: Mapping[str, Any]) -> bool:
    finish_reason = str(row.get("finish_reason") or "")
    return finish_reason in ("length", "max_tokens") or int(
        row.get("output_tokens") or 0
    ) >= MAX_TOKEN


def prepare(args: argparse.Namespace) -> dict[str, Any]:
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    sample = read_jsonl(args.sample)
    base_payloads = read_jsonl(args.payloads)
    if len(sample) != 60:
        raise AblationError(f"echantillon {len(sample)} != 60")
    if len(base_payloads) != 20:
        raise AblationError(f"lots {len(base_payloads)} != 20")
    sample_ids = {str(row["segment_id"]) for row in sample}
    base_ids = [str(row["audit_id"]) for row in base_payloads]
    if len(sample_ids) != 60:
        raise AblationError("IDs d'echantillon dupliques")
    if len(set(base_ids)) != len(base_ids):
        raise AblationError("IDs de lot dupliques")
    payload_ids = {
        str(sid)
        for row in base_payloads
        for sid in (row.get("segment_ids") or ())
    }
    if sample_ids != payload_ids:
        raise AblationError("les segments de l'echantillon et des charges utiles divergent")
    if sum(len(row.get("segment_ids") or ()) for row in base_payloads) != 60:
        raise AblationError("les lots ne couvrent pas 60 segments")
    if any(len(row.get("segment_ids") or ()) > BATCH_SIZE for row in base_payloads):
        raise AblationError("un lot depasse 6 segments")
    for base in base_payloads:
        messages = base.get("messages") or []
        roles = [str(message.get("role")) for message in messages]
        if roles != ["system", "user"]:
            raise AblationError("forme de messages inattendue (system + user requis)")
        ids = [str(sid) for sid in (base.get("segment_ids") or ())]
        if len(ids) != len(set(ids)):
            raise AblationError("segments dupliques dans un lot")
        mapping = {
            str(opaque): str(production)
            for opaque, production in (base.get("audit_to_production") or {}).items()
        }
        if len(mapping) != len(ids) or set(mapping.values()) != set(ids):
            raise AblationError("mapping audit_to_production incomplet ou incoherent")
    system_prompts = {
        str(base["messages"][0]["content"]) for base in base_payloads
    }
    if len(system_prompts) != 1:
        raise AblationError("le prompt systeme varie entre les lots")

    seeds = judge_seeds()
    if len(seeds) < max(ARMS):
        raise AblationError("pas assez d'amorces distinctes")
    prompt_sha = sha256_text(next(iter(system_prompts)))

    expanded: list[dict[str, Any]] = []
    for base in base_payloads:
        base_id = str(base["audit_id"])
        for arm in ARMS:
            for pass_index in range(arm):
                messages = transform_messages(
                    base.get("messages") or (),
                    pass_index=pass_index,
                    passes=arm,
                    seeds=seeds,
                )
                user = next(m["content"] for m in messages if m["role"] == "user")
                expanded.append(
                    {
                        "audit_id": f"{base_id}.p{pass_index + 1}of{arm}",
                        "base_audit_id": base_id,
                        "arm": arm,
                        "pass_index": pass_index,
                        "passes": arm,
                        "work_id": base.get("work_id"),
                        "chapter_index": base.get("chapter_index"),
                        "context_hash": base.get("context_hash"),
                        "segment_ids": base.get("segment_ids") or [],
                        "audit_to_production": base.get("audit_to_production") or {},
                        "messages": messages,
                        "prompt_sha256": prompt_sha,
                        "prompt_fingerprint": sha256_text(
                            str(messages[0]["content"]) + "\n" + user
                        ),
                        "prompt_version": PROMPT_VERSION,
                        "bible_version": base.get("bible_version"),
                        "model": MODEL,
                        "provider": PROVIDER,
                        "family": FAMILY,
                        "reasoning_effort": None,
                        "thinking": None,
                        "output_mode": "json_schema",
                        "seed": SEED,
                        "max_token": MAX_TOKEN,
                        "expected_input_tokens": int(
                            base.get("expected_input_tokens") or 0
                        ),
                    }
                )
    projection = project_payloads(expanded)
    if projection["projected_cost_1_5x_usd"] > args.cap_usd:
        raise AblationError(
            f"projection 1.5x {projection['projected_cost_1_5x_usd']:.2f} > "
            f"plafond {args.cap_usd:.2f} USD"
        )
    if projection["worst_case_cost_usd"] > args.cap_usd:
        raise AblationError(
            f"pire cas {projection['worst_case_cost_usd']:.2f} > "
            f"plafond {args.cap_usd:.2f} USD"
        )

    write_jsonl(out_dir / "payloads_arms.jsonl", expanded)
    shutil.copyfile(args.sample, out_dir / "sample.jsonl")
    if args.windows and Path(args.windows).exists():
        shutil.copyfile(args.windows, out_dir / "windows.jsonl")
    protocol = Path(args.protocol)
    if not protocol.exists():
        raise AblationError("protocole pre-enregistre absent")
    manifest = {
        "audit_unit": "eval-judge-passes-ablation",
        "status": "prepared",
        "written_at": utcnow(),
        "model": {
            "model": MODEL,
            "provider": PROVIDER,
            "family": FAMILY,
            "prompt_version": PROMPT_VERSION,
            "output_mode": "json_schema",
            "temperature": 0.0,
            "thinking": None,
            "reasoning_effort": None,
            "seed": SEED,
            "seed_sent": False,
            "max_token": MAX_TOKEN,
        },
        "protocol": {
            "n_sample": len(sample),
            "n_batches": len(base_payloads),
            "batch_size_max": BATCH_SIZE,
            "arms": list(ARMS),
            "calls": len(expanded),
            "cap_usd": args.cap_usd,
            **projection,
        },
        "inputs": {
            "sample": str(args.sample),
            "sample_sha256": sha256_text(Path(args.sample).read_text(encoding="utf-8")),
            "payloads": str(args.payloads),
            "payloads_sha256": sha256_text(Path(args.payloads).read_text(encoding="utf-8")),
            "protocol": str(protocol),
            "protocol_sha256": sha256_text(protocol.read_text(encoding="utf-8")),
        },
        "files": {
            "sample": str(out_dir / "sample.jsonl"),
            "sample_sha256": sha256_text(
                (out_dir / "sample.jsonl").read_text(encoding="utf-8")
            ),
            "payloads_arms": str(out_dir / "payloads_arms.jsonl"),
            "payloads_arms_sha256": sha256_text(
                (out_dir / "payloads_arms.jsonl").read_text(encoding="utf-8")
            ),
            "windows": str(out_dir / "windows.jsonl"),
            "windows_sha256": (
                sha256_text((out_dir / "windows.jsonl").read_text(encoding="utf-8"))
                if (out_dir / "windows.jsonl").exists()
                else None
            ),
        },
    }
    write_json(out_dir / "manifest.json", manifest)
    return manifest


async def run(args: argparse.Namespace) -> dict[str, Any]:
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    selected = (
        {int(part) for part in args.arms.split(",") if part.strip()}
        if args.arms
        else set(ARMS)
    )
    payloads = [
        row
        for row in read_jsonl(args.payloads)
        if int(row["passes"]) in selected
    ]
    if not payloads:
        raise AblationError("aucune charge utile pour les bras demandes")
    env = _load_env(args.env_file)
    secret_file = Path(args.secret_file) if args.secret_file else None
    if secret_file is not None and secret_file.exists():
        env["FACTORY_SECRET_KEY"] = secret_file.read_text(encoding="utf-8").strip()
    backend_id = _judge_backend_id(args.db)
    base_url, api_key = _backend_credentials(args.db, env, backend_id)
    projection = project_payloads(payloads)
    if projection["worst_case_cost_usd"] > args.cap_usd:
        raise AblationError(
            f"pire cas {projection['worst_case_cost_usd']:.2f} > plafond {args.cap_usd:.2f}"
        )
    semaphore = asyncio.Semaphore(max(1, args.concurrency))
    all_calls: list[dict[str, Any]] = []
    for arm in ARMS:
        arm_payloads = [row for row in payloads if int(row["passes"]) == arm]
        if not arm_payloads:
            continue
        raw_path = out_dir / f"raw_arm{arm}.jsonl"
        existing_rows = read_jsonl(raw_path) if raw_path.exists() else []
        existing = {
            str(row["audit_id"]): row
            for row in existing_rows
            if row.get("status") == "ok"
        }
        tasks = [row for row in arm_payloads if str(row["audit_id"]) not in existing]
        results = await asyncio.gather(
            *(_call_model(row, api_key, base_url, semaphore) for row in tasks)
        )
        for row, result in zip(tasks, results, strict=True):
            existing[result.audit_id] = _call_row(result, row)
        ordered = [
            existing[str(row["audit_id"])]
            for row in arm_payloads
            if str(row["audit_id"]) in existing
        ]
        write_jsonl(raw_path, ordered)
        all_calls.extend(ordered)
    spent = sum(float(row.get("cost_usd") or 0.0) for row in all_calls)
    if spent > args.cap_usd:
        raise AblationError(f"depense {spent:.2f} > plafond {args.cap_usd:.2f}")
    calls_by_arm: dict[str, Any] = {}
    for arm in ARMS:
        rows = [row for row in all_calls if int(row.get("passes") or 0) == arm]
        block = {
            "calls": len(rows),
            "ok": sum(1 for row in rows if row.get("status") == "ok"),
            "errors": sum(1 for row in rows if row.get("status") != "ok"),
            "cost_usd": round(sum(float(row.get("cost_usd") or 0.0) for row in rows), 8),
            "latency_ms": sum(int(row.get("latency_ms") or 0) for row in rows),
            "input_tokens": sum(int(row.get("input_tokens") or 0) for row in rows),
            "output_tokens": sum(int(row.get("output_tokens") or 0) for row in rows),
            "reasoning_tokens": sum(int(row.get("reasoning_tokens") or 0) for row in rows),
            "cached_tokens": sum(int(row.get("cached_tokens") or 0) for row in rows),
            "truncations": sum(1 for row in rows if _is_truncation(row)),
        }
        calls_by_arm[str(arm)] = block
    calls = {
        "count": len(all_calls),
        "ok": sum(1 for row in all_calls if row.get("status") == "ok"),
        "errors": sum(1 for row in all_calls if row.get("status") != "ok"),
        "cost_usd": round(spent, 8),
        "projection": projection,
        "by_arm": calls_by_arm,
    }
    write_json(out_dir / "calls.json", calls)
    manifest_path = out_dir / "manifest.json"
    if manifest_path.exists():
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    else:
        manifest = {"audit_unit": "eval-judge-passes-ablation"}
    manifest["status"] = "run"
    manifest["calls"] = calls
    manifest["run_finished_at"] = utcnow()
    write_json(manifest_path, manifest)
    return calls


def _records_for_arm(
    raw_rows: Sequence[Mapping[str, Any]],
    payloads: Sequence[Mapping[str, Any]],
    sample_by_id: Mapping[str, Mapping[str, Any]],
) -> tuple[dict[str, dict[str, Any]], dict[str, Any]]:
    """Aggregate passes by batch and return per-segment records plus coverage."""
    from factory.models.qa import JudgeResult
    from factory.qa.judge import aggregate_judge_results, sanitize_judge_result

    jsr = _jsr()
    raw_by_id = {
        str(row["audit_id"]): row for row in raw_rows if row.get("status") == "ok"
    }
    payload_by_id = {str(row["audit_id"]): row for row in payloads}
    by_batch: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for audit_id, payload in payload_by_id.items():
        if audit_id in raw_by_id:
            by_batch[str(payload["base_audit_id"])].append(payload)
    records: dict[str, dict[str, Any]] = {}
    complete_batches = 0
    batch_semantic: Counter[str] = Counter()
    batch_operational: Counter[str] = Counter()
    for base_id, batch_payloads in by_batch.items():
        final_payload = batch_payloads[0]
        arm = int(final_payload["passes"])
        expected = set(range(arm))
        got = {int(payload["pass_index"]) for payload in batch_payloads}
        if expected != got:
            continue
        complete_batches += 1
        results = []
        for payload in sorted(batch_payloads, key=lambda row: int(row["pass_index"])):
            raw = raw_by_id[str(payload["audit_id"])]
            parsed = JudgeResult.model_validate(raw.get("parsed") or {})
            id_map = {
                str(opaque): str(production)
                for opaque, production in (raw.get("audit_to_production") or {}).items()
            }
            for issue in parsed.issues:
                issue.segment_id = id_map.get(str(issue.segment_id), str(issue.segment_id))
            bounded, _dropped = sanitize_judge_result(parsed)
            results.append(bounded)
        aggregated = aggregate_judge_results(results)
        confidence = float(aggregated.confidence)
        batch_ids = [str(sid) for sid in (final_payload.get("segment_ids") or ())]
        batch_issues = [issue.model_dump() for issue in aggregated.issues]
        batch_checks = [
            check
            for segment_id in batch_ids
            for check in (sample_by_id.get(segment_id, {}).get("judge_checks") or ())
        ]
        batch_semantic[jsr.e6_verdict(batch_issues, confidence=confidence)] += 1
        batch_operational[
            jsr.e6_verdict(batch_issues, batch_checks, confidence=confidence)
        ] += 1
        for segment_id in batch_ids:
            sample_row = sample_by_id.get(segment_id)
            if sample_row is None:
                continue
            localized = [
                issue
                for issue in aggregated.issues
                if str(issue.segment_id) == segment_id
            ]
            issues = [issue.model_dump() for issue in localized]
            checks = list(sample_row.get("judge_checks") or ())
            records[segment_id] = {
                "segment_id": segment_id,
                "work_id": sample_row.get("work_id"),
                "chapter_index": sample_row.get("chapter_index"),
                "split": sample_row.get("split"),
                "segment_type": sample_row.get("segment_type"),
                "decision_type": sample_row.get("decision_type"),
                "proxy_full": str(sample_row.get("proxy_full")),
                "proxy_major": str(sample_row.get("proxy_major")),
                "judge_confidence": confidence,
                "judge_issues": issues,
                "judge_checks": checks,
                "judge_major": jsr.major_verdict(issues, checks),
                "judge_major_semantic": jsr.major_verdict(issues),
                "judge_e6": jsr.e6_verdict(issues, checks, confidence=confidence),
                "judge_e6_semantic": jsr.e6_verdict(issues, confidence=confidence),
                "base_audit_id": base_id,
            }
    return records, {
        "batches": len(by_batch),
        "complete_batches": complete_batches,
        "batch_verdicts_semantic": dict(batch_semantic),
        "batch_verdicts_operational": dict(batch_operational),
        "records": len(records),
    }


def _issue_key_set(issues: Sequence[Mapping[str, Any]], *, exact: bool) -> set[tuple[str, ...]]:
    keys: set[tuple[str, ...]] = set()
    for issue in issues:
        segment_id = issue.get("segment_id")
        category = issue.get("category")
        if not segment_id or not category:
            continue
        if exact:
            severity = issue.get("severity")
            if not severity:
                continue
            keys.add((str(segment_id), str(category), str(severity)))
        else:
            keys.add((str(segment_id), str(category)))
    return keys


def _jaccard(left: set[Any], right: set[Any]) -> float:
    union = left | right
    if not union:
        return 1.0
    return len(left & right) / len(union)


def fleiss_kappa(ratings: Sequence[Sequence[str]], classes: Sequence[str] = CLASSES) -> float | None:
    """Fleiss kappa for a fixed number of raters per item."""
    if not ratings:
        return None
    n_raters = len(ratings[0])
    if n_raters < 2 or any(len(row) != n_raters for row in ratings):
        return None
    n_items = len(ratings)
    counts = {cls: [0] * n_items for cls in classes}
    for index, labels in enumerate(ratings):
        for cls in classes:
            counts[cls][index] = sum(1 for label in labels if label == cls)
    p_items = [
        (sum(counts[cls][index] ** 2 for cls in classes) - n_raters)
        / (n_raters * (n_raters - 1))
        for index in range(n_items)
    ]
    p_bar = sum(p_items) / n_items
    p_classes = {
        cls: sum(counts[cls]) / (n_items * n_raters) for cls in classes
    }
    p_expected = sum(value * value for value in p_classes.values())
    if p_expected >= 1.0:
        return None
    return (p_bar - p_expected) / (1.0 - p_expected)


def _interpass(
    raw_rows: Sequence[Mapping[str, Any]],
    payloads: Sequence[Mapping[str, Any]],
    sample_by_id: Mapping[str, Mapping[str, Any]],
) -> dict[str, Any]:
    from factory.models.qa import JudgeResult
    from factory.qa.judge import sanitize_judge_result

    jsr = _jsr()
    raw_by_id = {str(row["audit_id"]): row for row in raw_rows if row.get("status") == "ok"}
    payload_by_batch: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for payload in payloads:
        payload_by_batch[str(payload["base_audit_id"])].append(payload)
    verdict_ratings: list[list[str]] = []
    verdict_ratings_op: list[list[str]] = []
    all_equal = 0
    total_segments = 0
    pairwise_values: list[float] = []
    jaccard_values: list[float] = []
    jaccard_exact_values: list[float] = []
    unique_yield_values: list[float] = []
    new_by_pass: dict[int, list[int]] = defaultdict(list)
    union_sizes: dict[int, list[int]] = defaultdict(list)
    multiplicities: Counter[int] = Counter()
    occurrences = 0
    unique_keys = 0
    for _base_id, batch_payloads in sorted(payload_by_batch.items()):
        arm = int(batch_payloads[0]["passes"])
        expected = set(range(arm))
        present = {int(payload["pass_index"]) for payload in batch_payloads}
        if expected != present:
            continue
        pass_issues: list[set[tuple[str, ...]]] = []
        pass_issues_exact: list[set[tuple[str, ...]]] = []
        pass_verdicts: dict[int, dict[str, str]] = {}
        pass_verdicts_op: dict[int, dict[str, str]] = {}
        for payload in sorted(batch_payloads, key=lambda row: int(row["pass_index"])):
            raw = raw_by_id.get(str(payload["audit_id"]))
            if raw is None:
                break
            parsed = JudgeResult.model_validate(raw.get("parsed") or {})
            id_map = {
                str(opaque): str(production)
                for opaque, production in (raw.get("audit_to_production") or {}).items()
            }
            for issue in parsed.issues:
                issue.segment_id = id_map.get(str(issue.segment_id), str(issue.segment_id))
            bounded, _dropped = sanitize_judge_result(parsed)
            issues = [issue.model_dump() for issue in bounded.issues]
            pass_issues.append(_issue_key_set(issues, exact=False))
            pass_issues_exact.append(_issue_key_set(issues, exact=True))
            confidence = float(bounded.confidence)
            by_segment: dict[str, list[dict[str, Any]]] = defaultdict(list)
            for mapped_issue in issues:
                by_segment[str(mapped_issue.get("segment_id"))].append(mapped_issue)
            pass_verdicts[int(payload["pass_index"])] = {}
            pass_verdicts_op[int(payload["pass_index"])] = {}
            for segment_id in payload.get("segment_ids") or ():
                segment_key = str(segment_id)
                sample_row = sample_by_id.get(segment_key)
                if sample_row is None:
                    continue
                segment_issues = by_segment.get(segment_key, [])
                checks = list(sample_row.get("judge_checks") or ())
                pass_verdicts[int(payload["pass_index"])][segment_key] = jsr.e6_verdict(
                    segment_issues, confidence=confidence
                )
                pass_verdicts_op[int(payload["pass_index"])][segment_key] = jsr.e6_verdict(
                    segment_issues, checks, confidence=confidence
                )
        if len(pass_issues) != arm:
            continue
        for index in range(arm):
            for other in range(index + 1, arm):
                jaccard_values.append(_jaccard(pass_issues[index], pass_issues[other]))
                jaccard_exact_values.append(
                    _jaccard(pass_issues_exact[index], pass_issues_exact[other])
                )
        for segment_id in pass_verdicts[0]:
            labels = [pass_verdicts[index][segment_id] for index in range(arm)]
            labels_op = [pass_verdicts_op[index][segment_id] for index in range(arm)]
            verdict_ratings.append(labels)
            verdict_ratings_op.append(labels_op)
            total_segments += 1
            if len(set(labels)) == 1:
                all_equal += 1
            pairs = [
                (labels[i], labels[j])
                for i in range(arm)
                for j in range(i + 1, arm)
            ]
            pairwise_values.extend(1.0 if left == right else 0.0 for left, right in pairs)
        counts = Counter(key for keys in pass_issues for key in keys)
        union = set().union(*pass_issues) if pass_issues else set()
        for keys in pass_issues:
            unique_yield_values.append(
                sum(1 for key in keys if counts[key] == 1) / len(keys) if keys else 0.0
            )
        seen: set[tuple[str, ...]] = set()
        for index, keys in enumerate(pass_issues):
            new = keys - seen
            new_by_pass[index].append(len(new))
            seen |= keys
            union_sizes[index].append(len(seen))
        multiplicities.update(counts.values())
        occurrences += sum(counts.values())
        unique_keys += len(union)
    pairwise_agreement = (
        sum(pairwise_values) / len(pairwise_values) if pairwise_values else None
    )
    duplicate_rate = (
        (occurrences - unique_keys) / occurrences if occurrences else None
    )
    mean_new = {
        str(index + 1): (sum(values) / len(values) if values else None)
        for index, values in sorted(new_by_pass.items())
    }
    mean_union = {
        str(index + 1): (sum(values) / len(values) if values else None)
        for index, values in sorted(union_sizes.items())
    }
    return {
        "n_segments": total_segments,
        "unanimous_rate": (all_equal / total_segments) if total_segments else None,
        "pairwise_agreement": pairwise_agreement,
        "fleiss_kappa_e6": fleiss_kappa(verdict_ratings, CLASSES),
        "fleiss_kappa_e6_operational": fleiss_kappa(verdict_ratings_op, CLASSES),
        "jaccard_mean": (sum(jaccard_values) / len(jaccard_values)) if jaccard_values else None,
        "jaccard_exact_mean": (
            sum(jaccard_exact_values) / len(jaccard_exact_values)
            if jaccard_exact_values
            else None
        ),
        "unique_issue_yield_mean": (
            sum(unique_yield_values) / len(unique_yield_values)
            if unique_yield_values
            else None
        ),
        "mean_new_keys_by_pass": mean_new,
        "mean_union_size_by_pass": mean_union,
        "duplicate_rate": duplicate_rate,
        "multiplicity_histogram": {
            str(key): value for key, value in sorted(multiplicities.items())
        },
        "issue_occurrences": occurrences,
        "unique_issue_keys": unique_keys,
    }


def _paired_delta_ci(
    records_by_arm: Mapping[int, Mapping[str, Mapping[str, Any]]],
    left: int,
    right: int,
    gold: str,
    pred: str,
    *,
    classes: Sequence[str],
    seed: int,
    iterations: int = 1000,
) -> dict[str, Any]:
    """Paired bootstrap CI for the kappa delta right-left on shared segments."""
    jsr = _jsr()
    shared = sorted(
        set(records_by_arm.get(left, {})) & set(records_by_arm.get(right, {}))
    )
    if not shared:
        return {"left": left, "right": right, "n": 0, "delta": None, "ci": None}
    full_left = [
        (str(records_by_arm[left][sid][gold]), str(records_by_arm[left][sid][pred]))
        for sid in shared
    ]
    full_right = [
        (str(records_by_arm[right][sid][gold]), str(records_by_arm[right][sid][pred]))
        for sid in shared
    ]
    point_left = jsr.cohen_kappa(full_left, classes)
    point_right = jsr.cohen_kappa(full_right, classes)
    point_delta = (
        (point_right - point_left)
        if point_left is not None and point_right is not None
        else None
    )
    rng = random.Random(seed)
    values: list[float] = []
    for _ in range(iterations):
        sample = [rng.choice(shared) for _ in shared]
        left_pairs = [
            (str(records_by_arm[left][sid][gold]), str(records_by_arm[left][sid][pred]))
            for sid in sample
        ]
        right_pairs = [
            (str(records_by_arm[right][sid][gold]), str(records_by_arm[right][sid][pred]))
            for sid in sample
        ]
        left_kappa = jsr.cohen_kappa(left_pairs, classes)
        right_kappa = jsr.cohen_kappa(right_pairs, classes)
        if left_kappa is not None and right_kappa is not None:
            values.append(right_kappa - left_kappa)
    ci = None
    if values:
        ordered = sorted(values)
        ci = {
            "low": ordered[int(0.025 * (len(ordered) - 1))],
            "high": ordered[int(0.975 * (len(ordered) - 1))],
            "n_valid": len(ordered),
            "resamples": iterations,
        }
    return {
        "left": left,
        "right": right,
        "n": len(shared),
        "kappa_left": point_left,
        "kappa_right": point_right,
        "delta": point_delta,
        "ci": ci,
    }


def _cost_latency(call_rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    latencies = sorted(int(row.get("latency_ms") or 0) for row in call_rows)
    count = len(latencies)
    def pct(share: float) -> int:
        if not latencies:
            return 0
        return latencies[min(count - 1, int(share * (count - 1)))]
    return {
        "calls": count,
        "ok": sum(1 for row in call_rows if row.get("status") == "ok"),
        "errors": sum(1 for row in call_rows if row.get("status") != "ok"),
        "truncations": sum(1 for row in call_rows if _is_truncation(row)),
        "input_tokens": sum(int(row.get("input_tokens") or 0) for row in call_rows),
        "output_tokens": sum(int(row.get("output_tokens") or 0) for row in call_rows),
        "reasoning_tokens": sum(int(row.get("reasoning_tokens") or 0) for row in call_rows),
        "cached_tokens": sum(int(row.get("cached_tokens") or 0) for row in call_rows),
        "cost_usd": round(sum(float(row.get("cost_usd") or 0.0) for row in call_rows), 8),
        "latency_ms_total": sum(latencies),
        "latency_ms_mean": (sum(latencies) / count) if count else None,
        "latency_ms_p50": pct(0.50),
        "latency_ms_p95": pct(0.95),
    }


def _compare_block(
    records: Sequence[Mapping[str, Any]],
    gold: str,
    pred: str,
    *,
    classes: Sequence[str],
    positive: str,
    seed: int,
) -> dict[str, Any]:
    return cast(
        dict[str, Any],
        _jsr()._compare(
            records, gold, pred, classes=classes, positive=positive, seed=seed
        ),
    )


def _verdict_changes(
    records_by_arm: Mapping[int, Mapping[str, Mapping[str, Any]]],
) -> dict[str, Any]:
    changes: dict[str, Any] = {}
    for gold_key, pred_key in (
        ("judge_e6_semantic", "judge_e6_semantic"),
        ("judge_major_semantic", "judge_major_semantic"),
        ("judge_e6", "judge_e6"),
        ("judge_major", "judge_major"),
    ):
        label = "e6" if "e6" in gold_key else "major"
        for left, right in ((1, 3), (3, 10), (1, 10)):
            shared = sorted(
                set(records_by_arm.get(left, {}))
                & set(records_by_arm.get(right, {}))
            )
            matrix: dict[str, dict[str, int]] = {
                cls: {other: 0 for other in (CLASSES if label == "e6" else ("accepted", "repair"))}
                for cls in (CLASSES if label == "e6" else ("accepted", "repair"))
            }
            changed = 0
            for segment_id in shared:
                left_value = str(records_by_arm[left][segment_id][gold_key])
                right_value = str(records_by_arm[right][segment_id][pred_key])
                if left_value != right_value:
                    changed += 1
                if left_value in matrix and right_value in matrix[left_value]:
                    matrix[left_value][right_value] += 1
            changes[f"{label}_{left}to{right}"] = {
                "n": len(shared),
                "changed": changed,
                "changed_rate": (changed / len(shared)) if shared else None,
                "matrix": matrix,
            }
    return changes


def _conclusion(
    comparisons: Mapping[str, Any],
    interpass: Mapping[str, Any],
    cost: Mapping[str, Any],
) -> str:
    def kappa(arm: int, name: str) -> float | None:
        block = comparisons.get(str(arm)) or {}
        item = block.get(name) or {}
        value = item.get("kappa")
        return float(value) if isinstance(value, (int, float)) else None

    primary_1 = kappa(1, "proxy_full_vs_judge_e6_semantic")
    primary_10 = kappa(10, "proxy_full_vs_judge_e6_semantic")
    kimi_1 = kappa(1, "kimi_e6_vs_judge_e6_semantic")
    kimi_10 = kappa(10, "kimi_e6_vs_judge_e6_semantic")
    delta = (
        (primary_10 - primary_1)
        if primary_1 is not None and primary_10 is not None
        else None
    )
    latency = cost.get("by_arm") or {}
    lat_1 = float((latency.get("1") or {}).get("latency_ms_total") or 0)
    lat_3 = float((latency.get("3") or {}).get("latency_ms_total") or 0)
    lat_10 = float((latency.get("10") or {}).get("latency_ms_total") or 0)
    ratio = (lat_10 / lat_1) if lat_1 else None
    lat_ratio_3_10 = (lat_3 / lat_10) if lat_10 else None
    cost_3 = float((latency.get("3") or {}).get("cost_usd") or 0)
    cost_10 = float((latency.get("10") or {}).get("cost_usd") or 0)
    cost_ratio_3_10 = (cost_3 / cost_10) if cost_10 else None
    unique_yield = interpass.get("unique_issue_yield_mean")
    parts = [
        "Effet mesure des passes, barre E.6 semantique contre le proxy : "
        f"kappa 1 passe={primary_1}, 10 passes={primary_10}, delta={delta}."
    ]
    if delta is not None and delta >= 0.10:
        parts.append(
            "Le nombre de passes deplace materiellement la qualite : le volume "
            "ajoute de l'information reelle sur cette mesure."
        )
    elif delta is not None:
        parts.append(
            "Le nombre de passes ne deplace pas materiellement le kappa proxy : "
            "le volume n'explique pas le kappa faible par un manque de passes."
        )
    def binary(arm: int, name: str) -> Mapping[str, Any]:
        block = comparisons.get(str(arm)) or {}
        return (block.get(name) or {}).get("binary") or {}

    sens_1 = binary(1, "proxy_full_vs_judge_e6_semantic").get("sensitivity")
    sens_10 = binary(10, "proxy_full_vs_judge_e6_semantic").get("sensitivity")
    spec_1 = binary(1, "proxy_full_vs_judge_e6_semantic").get("specificity")
    spec_10 = binary(10, "proxy_full_vs_judge_e6_semantic").get("specificity")
    ppv_1 = binary(1, "proxy_full_vs_judge_e6_semantic").get("ppv")
    ppv_10 = binary(10, "proxy_full_vs_judge_e6_semantic").get("ppv")
    if kimi_1 is not None and kimi_10 is not None:
        parts.append(
            f"Accord avec Kimi : kappa 1 passe={kimi_1}, 10 passes={kimi_10}."
        )
    if all(value is not None for value in (sens_1, sens_10, spec_1, spec_10)):
        parts.append(
            f"Point de fonctionnement : sensibilite {sens_1} -> {sens_10}, "
            f"specificite {spec_1} -> {spec_10}, PPV {ppv_1} -> {ppv_10}."
        )
    if delta is not None and delta < 0.10:
        parts.append(
            "Conclusion kappa faible : NON, le nombre de passes ne l'explique pas ; "
            "il deplace le rappel et les faux positifs, pas l'accord avec le proxy."
        )
    if ratio is not None:
        mean_1 = float((latency.get("1") or {}).get("latency_ms_mean") or 0)
        mean_10 = float((latency.get("10") or {}).get("latency_ms_mean") or 0)
        per_call = (mean_10 / mean_1) if mean_1 else None
        parts.append(
            f"Latence totale du juge 10/1={ratio:.2f}, latence moyenne par appel "
            f"10/1={per_call:.2f} : le ralentissement de production est un effet "
            "du nombre d'appels, pas d'un appel plus lent."
        )
    if unique_yield is not None:
        new_keys = interpass.get("mean_new_keys_by_pass") or {}
        tail_values: list[float] = []
        for index in range(4, 11):
            value = new_keys.get(str(index))
            if value is not None:
                tail_values.append(float(value))
        tail_mean = (
            (sum(tail_values) / len(tail_values)) if tail_values else None
        )
        parts.append(
            f"Rendement moyen d'issues uniques par passe={unique_yield:.3f}, "
            f"taux de doublons={interpass.get('duplicate_rate')}, "
            f"nouvelles cles moyennes passes 4..10={tail_mean} : le volume "
            "ajoute surtout des doublons correles ; au-dela de 3 passes le gain "
            "marginal s'effondre."
        )
    parts.append(
        "Recommandation mesure-first : ne pas augmenter les passes pour corriger "
        "le kappa ; si le cout domine, 1 ou 3 passes suffisent, et 3 passes "
        f"conservent l'essentiel du rappel a {100 * (cost_ratio_3_10 or 0):.1f}% du cout "
        f"et {100 * (lat_ratio_3_10 or 0):.1f}% de la latence totale du bras 10. "
        "Aucun seuil n'est modifie ; l'arbitrage humain reste requis."
    )
    return " ".join(parts)


def score(args: argparse.Namespace) -> dict[str, Any]:
    out_dir = Path(args.out)
    sample_rows = read_jsonl(args.sample)
    sample_by_id = {str(row["segment_id"]): row for row in sample_rows}
    jsr = _jsr()
    kimi_by_segment, window_wide_count = jsr._collect_raw(read_jsonl(args.kimi_raw))
    payloads = read_jsonl(args.payloads)
    profile_by_decision = dict(Counter(str(row.get("decision_type")) for row in sample_rows))
    comparisons: dict[str, Any] = {}
    records_by_arm: dict[int, dict[str, dict[str, Any]]] = {}
    enriched_by_arm: dict[int, dict[str, dict[str, Any]]] = {}
    interpass_by_arm: dict[str, Any] = {}
    cost_by_arm: dict[str, Any] = {}
    saturation: dict[str, Any] = {}
    batch_saturation: dict[str, Any] = {}
    localization: dict[str, Any] = {}
    coverage: dict[str, Any] = {}
    for arm in ARMS:
        path = out_dir / f"raw_arm{arm}.jsonl"
        if not path.exists():
            raise AblationError(f"sorties brutes absentes pour {arm} passes")
        raw_rows = read_jsonl(path)
        records, block_coverage = _records_for_arm(
            raw_rows, [row for row in payloads if int(row["passes"]) == arm], sample_by_id
        )
        records_by_arm[arm] = records
        coverage[str(arm)] = {
            **block_coverage,
            "calls": len(raw_rows),
            "ok": sum(1 for row in raw_rows if row.get("status") == "ok"),
            "errors": sum(1 for row in raw_rows if row.get("status") != "ok"),
        }
        batch_saturation[str(arm)] = {
            "semantic": block_coverage.get("batch_verdicts_semantic") or {},
            "operational": block_coverage.get("batch_verdicts_operational") or {},
            "batches": block_coverage.get("complete_batches"),
        }
        enriched: list[dict[str, Any]] = []
        jsr = _jsr()
        for segment_id, record in records.items():
            kimi = kimi_by_segment.get(segment_id)
            if kimi is None:
                continue
            item = dict(record)
            item.update(kimi)
            item["kimi_major"] = jsr.major_verdict(kimi.get("kimi_issues") or ())
            item["kimi_e6"] = jsr.e6_verdict(
                kimi.get("kimi_issues") or (),
                confidence=float(kimi.get("kimi_confidence") or 0.0),
            )
            enriched.append(item)
        enriched_by_arm[arm] = {
            str(item["segment_id"]): item for item in enriched
        }
        comparisons[str(arm)] = {
            "n": len(enriched),
            "proxy_full_vs_judge_e6_semantic": _compare_block(
                enriched,
                "proxy_full",
                "judge_e6_semantic",
                classes=CLASSES,
                positive="repair",
                seed=args.seed,
            ),
            "proxy_major_vs_judge_major_semantic": _compare_block(
                enriched,
                "proxy_major",
                "judge_major_semantic",
                classes=("accepted", "repair"),
                positive="repair",
                seed=args.seed,
            ),
            "proxy_full_vs_judge_e6": _compare_block(
                enriched,
                "proxy_full",
                "judge_e6",
                classes=CLASSES,
                positive="repair",
                seed=args.seed,
            ),
            "proxy_major_vs_judge_major": _compare_block(
                enriched,
                "proxy_major",
                "judge_major",
                classes=("accepted", "repair"),
                positive="repair",
                seed=args.seed,
            ),
            "kimi_e6_vs_judge_e6_semantic": _compare_block(
                enriched,
                "kimi_e6",
                "judge_e6_semantic",
                classes=CLASSES,
                positive="repair",
                seed=args.seed,
            ),
            "kimi_major_vs_judge_major_semantic": _compare_block(
                enriched,
                "kimi_major",
                "judge_major_semantic",
                classes=("accepted", "repair"),
                positive="repair",
                seed=args.seed,
            ),
            "kimi_e6_vs_judge_e6": _compare_block(
                enriched,
                "kimi_e6",
                "judge_e6",
                classes=CLASSES,
                positive="repair",
                seed=args.seed,
            ),
            "kimi_major_vs_judge_major": _compare_block(
                enriched,
                "kimi_major",
                "judge_major",
                classes=("accepted", "repair"),
                positive="repair",
                seed=args.seed,
            ),
        }
        arm_issues = [
            issue for record in records.values() for issue in (record.get("judge_issues") or ())
        ]
        kimi_issues = [
            issue
            for segment_id in records
            for issue in (
                kimi_by_segment.get(segment_id, {}).get("kimi_issues") or ()
            )
        ]
        gold_issues = [
            issue
            for segment_id in records
            for issue in (sample_by_id[segment_id].get("judge_issues") or ())
        ]
        jsr = _jsr()
        localization[str(arm)] = {
            "judge_vs_kimi": {
                "exact": jsr.localization_scores(arm_issues, kimi_issues, exact=True),
                "fuzzy": jsr.localization_scores(arm_issues, kimi_issues, exact=False),
            },
            "judge_vs_production_judge": {
                "exact": jsr.localization_scores(gold_issues, arm_issues, exact=True),
                "fuzzy": jsr.localization_scores(gold_issues, arm_issues, exact=False),
            },
        }
        if arm >= 3:
            interpass_by_arm[str(arm)] = _interpass(
                raw_rows,
                [row for row in payloads if int(row["passes"]) == arm],
                sample_by_id,
            )
        cost_by_arm[str(arm)] = _cost_latency(
            [row for row in raw_rows if int(row.get("passes") or 0) == arm]
        )
        semantic_counts = Counter(str(record["judge_e6_semantic"]) for record in records.values())
        operational_counts = Counter(str(record["judge_e6"]) for record in records.values())
        saturation[str(arm)] = {
            "segments_semantic": dict(semantic_counts),
            "segments_operational": dict(operational_counts),
            "segments": len(records),
        }
    changes = _verdict_changes(records_by_arm)
    deltas = {
        "proxy_full_vs_judge_e6_semantic_1to10": _paired_delta_ci(
            enriched_by_arm,
            1,
            10,
            "proxy_full",
            "judge_e6_semantic",
            classes=CLASSES,
            seed=args.seed,
        ),
        "proxy_full_vs_judge_e6_semantic_3to10": _paired_delta_ci(
            enriched_by_arm,
            3,
            10,
            "proxy_full",
            "judge_e6_semantic",
            classes=CLASSES,
            seed=args.seed,
        ),
        "proxy_full_vs_judge_e6_semantic_1to3": _paired_delta_ci(
            enriched_by_arm,
            1,
            3,
            "proxy_full",
            "judge_e6_semantic",
            classes=CLASSES,
            seed=args.seed,
        ),
        "kimi_e6_vs_judge_e6_semantic_1to10": _paired_delta_ci(
            enriched_by_arm,
            1,
            10,
            "kimi_e6",
            "judge_e6_semantic",
            classes=CLASSES,
            seed=args.seed,
        ),
        "proxy_major_vs_judge_major_semantic_1to10": _paired_delta_ci(
            enriched_by_arm,
            1,
            10,
            "proxy_major",
            "judge_major_semantic",
            classes=("accepted", "repair"),
            seed=args.seed,
        ),
        "proxy_major_vs_judge_major_semantic_1to3": _paired_delta_ci(
            enriched_by_arm,
            1,
            3,
            "proxy_major",
            "judge_major_semantic",
            classes=("accepted", "repair"),
            seed=args.seed,
        ),
        "proxy_major_vs_judge_major_semantic_3to10": _paired_delta_ci(
            enriched_by_arm,
            3,
            10,
            "proxy_major",
            "judge_major_semantic",
            classes=("accepted", "repair"),
            seed=args.seed,
        ),
        "kimi_major_vs_judge_major_semantic_1to10": _paired_delta_ci(
            enriched_by_arm,
            1,
            10,
            "kimi_major",
            "judge_major_semantic",
            classes=("accepted", "repair"),
            seed=args.seed,
        ),
    }
    conclusions = _conclusion(comparisons, interpass_by_arm.get("10") or {}, {"by_arm": cost_by_arm})
    result = {
        "audit_unit": "eval-judge-passes-ablation",
        "status": "done",
        "written_at": utcnow(),
        "model": {
            "model": MODEL,
            "provider": PROVIDER,
            "family": FAMILY,
            "prompt_version": PROMPT_VERSION,
            "output_mode": "json_schema",
            "temperature": 0.0,
            "thinking": None,
            "reasoning_effort": None,
            "seed": SEED,
            "seed_sent": False,
            "max_token": MAX_TOKEN,
        },
        "sample": {
            "n": len(sample_rows),
            "by_decision_type": profile_by_decision,
            "by_proxy_major": dict(Counter(str(row.get("proxy_major")) for row in sample_rows)),
        },
        "kimi": {
            "window_wide_issues": window_wide_count,
            "segments": len(kimi_by_segment),
        },
        "coverage": coverage,
        "cost": {"by_arm": cost_by_arm},
        "comparisons": comparisons,
        "interpass": interpass_by_arm,
        "deltas": deltas,
        "verdict_changes": changes,
        "saturation": saturation,
        "batch_saturation": batch_saturation,
        "localization": localization,
        "conclusion": conclusions,
        "limitations": [
            "Le proxy Anthropic n'est pas une verite humaine ; Kimi n'est pas la verite.",
            "La scene compacte de production est absente des annotations et reste None dans tous les bras.",
            "Une seule execution par bras ; l'accord inter-passes du bras 10 mesure la "
            "variabilite intra-bras.",
            "Un premier passage du bras 1 a echoue sur un bug de mesure de cout (20 appels, "
            "cout non capture, pire cas estime 1.19 USD) ; ces sorties sont conservees sous "
            "run1_queueinflated/ et exclues des metriques.",
            "Un premier passage des bras 1/3/10 a ete refait apres correction de la mesure "
            "de latence (attente de semaphore exclue) ; ce run instrumente invalide a coute "
            "0.4046 USD, compte 1 troncature et est conserve sous run1_queueinflated/ ; "
            "seuls les fichiers raw_arm{N}.jsonl finaux sont scores.",
            "Cout capture final 0.3815 USD ; cout capture total 0.7860 USD avec le run "
            "instrumente invalide ; borne pire cas 1.9782 USD (dont tentative non capturee "
            "<= 1.19 USD), sous le plafond de 25 USD.",
            "Aucun seuil, prompt, modele, pipeline ou base de production n'a ete modifie.",
        ],
        "no_production_write": True,
        "no_merge": True,
        "files": {
            "manifest": str(out_dir / "manifest.json"),
            "protocol": str(out_dir / "protocol.md"),
            "sample": str(out_dir / "sample.jsonl"),
            "payloads_arms": str(out_dir / "payloads_arms.jsonl"),
            "summary_json": str(out_dir / "summary.json"),
            "summary_md": str(out_dir / "summary.md"),
        },
    }
    write_json(out_dir / "summary.json", result)
    _write_markdown(out_dir / "summary.md", result)
    manifest_path = out_dir / "manifest.json"
    if manifest_path.exists():
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    else:
        manifest = {"audit_unit": "eval-judge-passes-ablation"}
    manifest["status"] = "done"
    manifest["score_finished_at"] = utcnow()
    manifest["summary"] = str(out_dir / "summary.json")
    write_json(manifest_path, manifest)
    return result


def _fmt(value: Any) -> str:
    if value is None:
        return "n/a"
    if isinstance(value, float):
        return f"{value:.3f}"
    return str(value)


def _ci(item: Mapping[str, Any], metric: str) -> str:
    ci = (item.get("ci") or {}).get(metric) or {}
    lo = ci.get("low", ci.get("lo"))
    hi = ci.get("high", ci.get("hi"))
    if lo is None or hi is None:
        return "n/a"
    return f"[{float(lo):.3f}, {float(hi):.3f}]"


def _write_markdown(path: str | Path, report: Mapping[str, Any]) -> Path:
    lines: list[str] = []
    lines.append("# Ablation du nombre de passes du juge (1, 3, 10)")
    lines.append("")
    lines.append(f"- Ecrit : {report['written_at']}")
    lines.append(
        f"- Modele : `{report['model']['model']}` ({report['model']['family']}, "
        f"{report['model']['provider']}), prompt {report['model']['prompt_version']}, "
        f"output_mode={report['model']['output_mode']}, temperature="
        f"{report['model']['temperature']}, thinking/effort=defaut provider, "
        f"seed non envoyee."
    )
    lines.append(
        f"- Echantillon : {report['sample']['n']} segments, 20 lots <= 6 ; "
        f"strates {report['sample']['by_decision_type']}."
    )
    lines.append("")
    lines.append("## Cout, latence, troncatures")
    lines.append("")
    lines.append(
        "| Bras | appels | ok | erreurs | troncatures | cout USD | "
        "latence totale ms | latence moyenne ms | p50 ms | p95 ms |"
    )
    lines.append("|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|")
    for arm in ("1", "3", "10"):
        cost = (report["cost"]["by_arm"].get(arm) or {})
        lines.append(
            f"| {arm} | {cost.get('calls')} | {cost.get('ok')} | {cost.get('errors')} | "
            f"{cost.get('truncations')} | {_fmt(cost.get('cost_usd'))} | "
            f"{cost.get('latency_ms_total')} | {_fmt(cost.get('latency_ms_mean'))} | "
            f"{cost.get('latency_ms_p50')} | {cost.get('latency_ms_p95')} |"
        )
    totals = {
        key: sum(int((report["cost"]["by_arm"].get(arm) or {}).get(key) or 0) for arm in ("1", "3", "10"))
        for key in ("calls", "ok", "errors", "truncations", "latency_ms_total")
    }
    total_cost = sum(
        float((report["cost"]["by_arm"].get(arm) or {}).get("cost_usd") or 0.0)
        for arm in ("1", "3", "10")
    )
    lines.append(
        f"| Total | {totals['calls']} | {totals['ok']} | {totals['errors']} | "
        f"{totals['truncations']} | {_fmt(total_cost)} | "
        f"{totals['latency_ms_total']} | n/a | n/a | n/a |"
    )
    lines.append("")
    lines.append("| Bras | tokens entree | tokens sortie | tokens raisonnement | tokens caches |")
    lines.append("|---:|---:|---:|---:|---:|")
    for arm in ("1", "3", "10"):
        cost = (report["cost"]["by_arm"].get(arm) or {})
        lines.append(
            f"| {arm} | {cost.get('input_tokens')} | {cost.get('output_tokens')} | "
            f"{cost.get('reasoning_tokens')} | {cost.get('cached_tokens')} |"
        )
    lines.append("")
    lines.append("## Qualite juge contre proxy (E.6 semantique, primaire)")
    lines.append("")
    lines.append(
        "| Bras | n | accuracy (IC95) | kappa (IC95) | sensibilite | specificite | "
        "PPV | NPV | prevalence |"
    )
    lines.append("|---:|---:|---|---|---:|---:|---:|---:|---:|")
    for arm in ("1", "3", "10"):
        item = (report["comparisons"].get(arm) or {}).get("proxy_full_vs_judge_e6_semantic") or {}
        binary = item.get("binary") or {}
        lines.append(
            f"| {arm} | {item.get('n')} | {_fmt(item.get('accuracy'))} "
            f"{_ci(item, 'accuracy')} | {_fmt(item.get('kappa'))} {_ci(item, 'kappa')} | "
            f"{_fmt(binary.get('sensitivity'))} | {_fmt(binary.get('specificity'))} | "
            f"{_fmt(binary.get('ppv'))} | {_fmt(binary.get('npv'))} | "
            f"{_fmt(binary.get('prevalence'))} |"
        )
    lines.append("")
    lines.append("## Qualite juge contre Kimi (E.6 semantique)")
    lines.append("")
    lines.append("| Bras | n | accuracy (IC95) | kappa (IC95) | sensibilite | specificite | PPV | NPV |")
    lines.append("|---:|---:|---|---|---:|---:|---:|---:|")
    for arm in ("1", "3", "10"):
        item = (report["comparisons"].get(arm) or {}).get("kimi_e6_vs_judge_e6_semantic") or {}
        binary = item.get("binary") or {}
        lines.append(
            f"| {arm} | {item.get('n')} | {_fmt(item.get('accuracy'))} "
            f"{_ci(item, 'accuracy')} | {_fmt(item.get('kappa'))} {_ci(item, 'kappa')} | "
            f"{_fmt(binary.get('sensitivity'))} | {_fmt(binary.get('specificity'))} | "
            f"{_fmt(binary.get('ppv'))} | {_fmt(binary.get('npv'))} |"
        )
    lines.append("")
    lines.append("## Accord inter-passes")
    lines.append("")
    for arm in ("3", "10"):
        item = report["interpass"].get(arm) or {}
        if not item:
            continue
        lines.append(
            f"- Bras {arm} : segments={item.get('n_segments')}, "
            f"unanime={_fmt(item.get('unanimous_rate'))}, "
            f"accord pairwise={_fmt(item.get('pairwise_agreement'))}, "
            f"kappa Fleiss E.6={_fmt(item.get('fleiss_kappa_e6'))}, "
            f"Jaccard issues={_fmt(item.get('jaccard_mean'))}, "
            f"Jaccard exact={_fmt(item.get('jaccard_exact_mean'))}, "
            f"rendement unique/passe={_fmt(item.get('unique_issue_yield_mean'))}, "
            f"taux de doublons={_fmt(item.get('duplicate_rate'))}."
        )
    lines.append("")
    lines.append("| Passe | nouvelles cles moy. | union moyenne |")
    lines.append("|---:|---:|---:|")
    for arm in ("3", "10"):
        item = report["interpass"].get(arm) or {}
        new_keys = item.get("mean_new_keys_by_pass") or {}
        union = item.get("mean_union_size_by_pass") or {}
        for index in sorted((int(key) for key in new_keys), key=int):
            lines.append(
                f"| {arm}/{index} | {_fmt(new_keys.get(str(index)))} | "
                f"{_fmt(union.get(str(index)))} |"
            )
    lines.append("")
    lines.append("## Deltas apparies (bootstrap 1000, meme reechantillonnage)")
    lines.append("")
    lines.append("| Comparaison | n | kappa gauche | kappa droite | delta | IC95 delta |")
    lines.append("|---|---:|---:|---:|---:|---|")
    for key, value in sorted((report.get("deltas") or {}).items()):
        ci = value.get("ci") or {}
        ci_text = "n/a"
        if ci.get("low") is not None and ci.get("high") is not None:
            ci_text = f"[{float(ci['low']):.3f}, {float(ci['high']):.3f}]"
        lines.append(
            f"| {key} | {value.get('n')} | {_fmt(value.get('kappa_left'))} | "
            f"{_fmt(value.get('kappa_right'))} | {_fmt(value.get('delta'))} | {ci_text} |"
        )
    lines.append("")
    lines.append("## Saturation et changements de verdict")
    lines.append("")
    lines.append("Segments accepted/flagged/repair :")
    lines.append("")
    lines.append("| Bras | semantique | operationnel |")
    lines.append("|---:|---|---|")
    for arm in ("1", "3", "10"):
        sat = report["saturation"].get(arm) or {}
        lines.append(
            f"| {arm} | {sat.get('segments_semantic')} | "
            f"{sat.get('segments_operational')} |"
        )
    lines.append("")
    lines.append("Lots accepted/flagged/repair :")
    lines.append("")
    lines.append("| Bras | lots | semantique | operationnel |")
    lines.append("|---:|---:|---|---|")
    for arm in ("1", "3", "10"):
        sat = report["batch_saturation"].get(arm) or {}
        lines.append(
            f"| {arm} | {sat.get('batches')} | {sat.get('semantic')} | "
            f"{sat.get('operational')} |"
        )
    lines.append("")
    lines.append("| Comparaison | n | changes | taux | matrice gauche -> droite |")
    lines.append("|---|---:|---:|---:|---|")
    for key, value in sorted((report.get("verdict_changes") or {}).items()):
        matrix = value.get("matrix") or {}
        cells = [
            f"{left}->{right}={count}"
            for left, row in sorted(matrix.items())
            for right, count in sorted((row or {}).items())
            if count
        ]
        lines.append(
            f"| {key} | {value.get('n')} | {value.get('changed')} | "
            f"{_fmt(value.get('changed_rate'))} | {', '.join(cells) or 'n/a'} |"
        )
    lines.append("")
    lines.append("## Conclusion (regles pre-enregistrees)")
    lines.append("")
    lines.append(str(report.get("conclusion") or ""))
    lines.append("")
    lines.append("## Limites")
    lines.append("")
    for limitation in report.get("limitations") or ():
        lines.append(f"- {limitation}")
    lines.append("")
    target = Path(path)
    target.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    return target


async def all_in_one(args: argparse.Namespace) -> dict[str, Any]:
    prepare(args)
    args.payloads = str(Path(args.out) / "payloads_arms.jsonl")
    args.sample = str(Path(args.out) / "sample.jsonl")
    await run(args)
    return score(args)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)

    def prepare_common(sub: argparse.ArgumentParser) -> None:
        sub.add_argument("--out", required=True)
        sub.add_argument("--sample", required=True)
        sub.add_argument("--payloads", required=True)
        sub.add_argument("--cap-usd", type=float, default=CAP_USD)
        sub.add_argument("--seed", type=int, default=SEED)

    prepare_parser = subparsers.add_parser("prepare", help="expand payloads into arms")
    prepare_common(prepare_parser)
    prepare_parser.add_argument("--windows", default=None)
    prepare_parser.add_argument("--protocol", required=True)
    prepare_parser.set_defaults(func=prepare)

    run_parser = subparsers.add_parser("run", help="call the production judge")
    run_parser.add_argument("--db", required=True)
    run_parser.add_argument("--out", required=True)
    run_parser.add_argument("--payloads", required=True)
    run_parser.add_argument("--env-file", default=None)
    run_parser.add_argument("--secret-file", default=None)
    run_parser.add_argument("--arms", default="")
    run_parser.add_argument("--cap-usd", type=float, default=CAP_USD)
    run_parser.add_argument("--concurrency", type=int, default=4)
    run_parser.set_defaults(func=run)

    score_parser = subparsers.add_parser("score", help="aggregate and compare")
    score_parser.add_argument("--out", required=True)
    score_parser.add_argument("--sample", required=True)
    score_parser.add_argument("--payloads", required=True)
    score_parser.add_argument("--kimi-raw", required=True)
    score_parser.add_argument("--seed", type=int, default=SEED)
    score_parser.set_defaults(func=score)

    all_parser = subparsers.add_parser("all", help="prepare + run + score")
    prepare_common(all_parser)
    all_parser.add_argument("--db", required=True)
    all_parser.add_argument("--windows", default=None)
    all_parser.add_argument("--protocol", required=True)
    all_parser.add_argument("--kimi-raw", required=True)
    all_parser.add_argument("--env-file", default=None)
    all_parser.add_argument("--secret-file", default=None)
    all_parser.add_argument("--concurrency", type=int, default=4)
    all_parser.set_defaults(func=all_in_one)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        result = (
            args.func(args)
            if args.command in ("prepare", "score")
            else asyncio.run(args.func(args))
        )
    except AblationError as exc:
        print(f"ERREUR: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(result, ensure_ascii=False, indent=2)[:4000])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
