"""External blind adjudication of the judge by Claude Opus 5.5 (offline audit).

This script consumes the blind packet produced by `eval-judge-human-packet`,
builds small blind batches (at most four cases), calls OpenRouter on the remote
machine `ai`, freezes the answers, then scores them against the proxy, the
production judge and Kimi. It never reads the answer key before the run and
never writes to the production database.

Commands:
- `prepare`: parse the packet, build blind batches and payloads, project cost.
- `run`: call the model with a hard budget cap, log every attempt.
- `score`: unblind after the run, compute metrics and disagreement inventory.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from scripts.audit.judge_second_rater import (
    binary_metrics,
    bootstrap_ci,
    cohen_kappa,
    confusion_matrix,
    localization_scores,
    parse_json_object,
)

MODEL = "anthropic/claude-opus-5.5"
PROVIDER = "openrouter"
FAMILY = "Anthropic"
BASE_URL = "https://openrouter.ai/api/v1"
SEED = 20261203
CAP_USD = 30.0
BATCH_SIZE = 4
MAX_TOKEN = 8192
REASONING_EFFORT = "high"
PRICE_INPUT = 0.000004
PRICE_OUTPUT = 0.00002
CLASSES = ("accepted", "flagged", "repair")
OPUS_DECISIONS = ("accept", "flag", "repair")
SEVERITIES = ("critical", "major", "minor", "cosmetic", "none")
CATEGORIES = (
    "accuracy",
    "terminology",
    "fluency",
    "style",
    "locale_convention",
    "audience",
    "none",
)
SEVERITY_RANK = {name: rank for rank, name in enumerate(reversed(SEVERITIES))}
WINDOW_RE = re.compile(r"^## (?:Fenetre|Window) (W\d+)$", re.MULTILINE)
CASE_RE = re.compile(r"H\d{3}")

SYSTEM_PROMPT = """You are an independent bilingual re-evaluator, specialized in
the evaluation of literary translations from simplified Chinese into French.

You are given a context window (source and candidate translation) and a
list of cases to evaluate. Each case is a segment. You evaluate only the
listed cases. You have no automatic verdict, no reference label, no model
identity and no expected answer: judge only the provided text.

MQM v5 GRID - OPERATIONAL DEFINITIONS

accuracy (meaning fidelity): misinterpretation or inverted meaning; information
from the source omitted; added information absent from the source; wrong
reference (character, place or object confused); temporality or causality
shifted.

terminology (bible decisions): term whose translation is decided in the bible
and not respected; proper name diverging from the retained decision;
unauthorized alias variant. Neither register nor forms of address belong to this
axis (see style).

fluency (target language quality): syntactic calque of Chinese; awkward,
ambiguous or unfinished sentence; broken rhythm; involuntary repetition;
language error.

style (voice, tone, register): register unsuitable for the context or the style
guide; forms of address (tu/vous, honorifics) contrary to the address matrix or
the scene; inconsistent voice from one segment to the next; misplaced tone.

locale_convention (French conventions): dialogue punctuation, quotation marks,
number and date formats, capitalization - the conventions of the target
language, not those of the source.

audience (fit for the intended reader): passage made opaque for the target
reader (cultural reference left unprocessed); over-explanation; tone addressed to
the wrong audience.

SEVERITY SCALE (effect on the target reader, not correction effort)

critical: the meaning is wrong or the information is false. Examples: clear
misinterpretation; invented information absent from the source; whole sentence
omitted that changes the understanding of the scene.

major: manifest defect that degrades reading without reversing the meaning.
Examples: bible term violated on a central name; whole clause omitted;
addition of information not present; reference to the wrong person;
shifted temporality.

minor: light and localized defect. Examples: awkward syntactic calque;
awkwardness or repetition; slightly shifted forms of address; inconsistent
dialogue punctuation.

cosmetic: negligible, no effect on reading. Examples: equivalent stylistic
variant; interchangeable punctuation choice; imperfect typography without
ambiguity.

DO NOT REPORT

- justified idiomatic adaptation (fixed expression rendered by its target
  equivalent, even if the words differ);
- register variation intended by the style guide or the scene;
- legitimate explicitation (implicitness made readable, without adding
  information);
- punctuation shifts or sentence reorganization specific to French, when the
  meaning is preserved;
- choices already settled by the bible (assumed kept form, transliteration).

A sincere doubt about such a point: do not report it.

DECISION AND LOCALIZATION RULES

- A major defect is present if the highest severity is critical or
  major.
- decision = repair if a critical or major defect is present.
- decision = flag if no major defect but at least one minor defect worth
  reporting.
- decision = accept if no defect, or cosmetic only.
- The location is the case itself: a single MQM category per case.
- Evaluate each case independently of the other cases in the batch.
- Answer only with the JSON object conforming to the schema, without surrounding text.
"""


class AuditError(RuntimeError):
    """Input, budget or response error."""


def utcnow() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def read_json(path: str | Path) -> Any:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def read_jsonl(path: str | Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for lineno, line in enumerate(Path(path).read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError as exc:
            raise AuditError(f"{path}:{lineno}: invalid JSON ({exc})") from exc
        if not isinstance(row, dict):
            raise AuditError(f"{path}:{lineno}: object expected")
        rows.append(row)
    return rows


def write_json(path: str | Path, data: Mapping[str, Any]) -> Path:
    out = Path(path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
    return out


def write_jsonl(path: str | Path, rows: Iterable[Mapping[str, Any]]) -> Path:
    out = Path(path)
    out.parent.mkdir(parents=True, exist_ok=True)
    text = "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows)
    out.write_text(text, encoding="utf-8", newline="\n")
    return out


@dataclass(frozen=True)
class Window:
    window_id: str
    case_ids: tuple[str, ...]
    sources: Mapping[str, str]
    targets: Mapping[str, str]
    source_order: tuple[str, ...]
    target_order: tuple[str, ...]


@dataclass(frozen=True)
class Batch:
    batch_id: str
    window: Window
    case_ids: tuple[str, ...]


def _section(section: str, *headings: str) -> str:
    start = -1
    heading = ""
    for candidate in headings:
        start = section.find(candidate)
        if start >= 0:
            heading = candidate
            break
    if start < 0:
        return ""
    rest = section[start + len(heading) :]
    match = re.search(r"^### ", rest, flags=re.MULTILINE)
    return rest[: match.start()] if match else rest


def _parse_lines(block: str, *, with_type: bool) -> list[tuple[str, str]]:
    rows: list[tuple[str, str]] = []
    if with_type:
        pattern = re.compile(r"^\[(H\d{3})(?:\|[^\]]+)?\]\s?(.*)$")
    else:
        pattern = re.compile(r"^\[(H\d{3})\]\s?(.*)$")
    for line in block.splitlines():
        match = pattern.match(line.strip())
        if match:
            rows.append((match.group(1), match.group(2).strip()))
    return rows


def _parse_complete_sources(block: str) -> list[tuple[str, str]]:
    rows: list[tuple[str, str]] = []
    matches = list(re.finditer(r"\*\*(H\d{3})\*\*", block))
    for index, match in enumerate(matches):
        end = matches[index + 1].start() if index + 1 < len(matches) else len(block)
        sub = block[match.end() : end]
        source = re.search(
            r"Source \(complete\)\s*:\s*\n\s*`{3,4}(?:text)?\s*\n(.*?)\n`{3,4}",
            sub,
            flags=re.DOTALL,
        )
        if source:
            rows.append((match.group(1), source.group(1).strip()))
    return rows


def parse_packet(text: str) -> list[Window]:
    """Parse the blind packet into windows with source and candidate text."""
    matches = list(WINDOW_RE.finditer(text))
    if not matches:
        raise AuditError("no window found in packet")
    windows: list[Window] = []
    for index, match in enumerate(matches):
        end = matches[index + 1].start() if index + 1 < len(matches) else len(text)
        section = text[match.end() : end]
        assigned_match = re.search(
            r"(?:Cases a arbitrer dans cette fenetre|Cases to adjudicate in this window)\s*:\s*(.+)",
            section,
        )
        if not assigned_match:
            raise AuditError(f"{match.group(1)}: no assigned cases")
        assigned = tuple(CASE_RE.findall(assigned_match.group(1)))
        source_rows = _parse_lines(
            _section(section, "### Source (window)", "### Source (fenetre)"), with_type=True
        )
        target_rows = _parse_lines(
            _section(section, "### Candidate translation (window)", "### Traduction candidate (fenetre)"),
            with_type=False,
        )
        complete_rows = _parse_complete_sources(
            _section(section, "### Complete case texts", "### Textes de case completes")
        )
        sources = dict(source_rows)
        for case_id, source in complete_rows:
            sources.setdefault(case_id, source)
        targets = dict(target_rows)
        missing = [case_id for case_id in assigned if case_id not in sources or case_id not in targets]
        if missing:
            raise AuditError(f"{match.group(1)}: missing source or target for {missing}")
        source_order = [case_id for case_id, _text in source_rows]
        for case_id, _source in complete_rows:
            if case_id not in source_order:
                source_order.append(case_id)
        target_order = [case_id for case_id, _text in target_rows]
        windows.append(
            Window(
                window_id=match.group(1),
                case_ids=assigned,
                sources={case_id: sources[case_id] for case_id in assigned},
                targets={case_id: targets[case_id] for case_id in assigned},
                source_order=tuple(source_order),
                target_order=tuple(target_order),
            )
        )
    seen: set[str] = set()
    for window in windows:
        for case_id in window.case_ids:
            if case_id in seen:
                raise AuditError(f"duplicate case id {case_id} across windows")
            seen.add(case_id)
    return windows


def build_batches(windows: Sequence[Window], *, batch_size: int = BATCH_SIZE) -> list[Batch]:
    batches: list[Batch] = []
    for window in windows:
        for start in range(0, len(window.case_ids), batch_size):
            case_ids = window.case_ids[start : start + batch_size]
            batches.append(
                Batch(
                    batch_id=f"{window.window_id}-{start // batch_size + 1:02d}",
                    window=window,
                    case_ids=case_ids,
                )
            )
    return batches


def _format_context(window: Window, *, source: bool) -> str:
    rows: list[str] = []
    order = window.source_order if source else window.target_order
    values = window.sources if source else window.targets
    for case_id in order:
        if case_id in values:
            rows.append(f"[{case_id}] {values[case_id]}")
    return "\n".join(rows)


def build_messages(batch: Batch) -> list[dict[str, str]]:
    source = _format_context(batch.window, source=True)
    target = _format_context(batch.window, source=False)
    ids = ", ".join(batch.case_ids)
    user = (
        "CONTEXT WINDOW\n\n"
        "Source:\n"
        f"{source}\n\n"
        "Candidate translation:\n"
        f"{target}\n\n"
        f"CASES TO EVALUATE: {ids}\n\n"
        "Return a verdict for each case listed above, and only for "
        "those. Use the window context to understand the meaning, "
        "but localize each defect on the concerned case. Answer only "
        "with the JSON object conforming to the schema."
    )
    return [{"role": "system", "content": SYSTEM_PROMPT}, {"role": "user", "content": user}]


def build_schema(case_ids: Sequence[str]) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": {
            "cases": {
                "type": "array",
                "minItems": len(case_ids),
                "maxItems": len(case_ids),
                "items": {
                    "type": "object",
                    "properties": {
                        "id": {"type": "string", "enum": list(case_ids)},
                        "major_defect": {"type": "string", "enum": ["yes", "no"]},
                        "severity": {"type": "string", "enum": list(SEVERITIES)},
                        "category": {"type": "string", "enum": list(CATEGORIES)},
                        "decision": {"type": "string", "enum": list(OPUS_DECISIONS)},
                        "comment": {"type": "string"},
                    },
                    "required": ["id", "major_defect", "severity", "category", "decision", "comment"],
                    "additionalProperties": False,
                },
            }
        },
        "required": ["cases"],
        "additionalProperties": False,
    }


def validate_answers(parsed: Mapping[str, Any], case_ids: Sequence[str]) -> list[dict[str, str]]:
    cases = parsed.get("cases")
    if not isinstance(cases, list):
        raise AuditError("response has no cases array")
    by_id: dict[str, dict[str, Any]] = {}
    for item in cases:
        if not isinstance(item, dict):
            raise AuditError("case item is not an object")
        case_id = item.get("id")
        if not isinstance(case_id, str) or case_id not in case_ids:
            raise AuditError(f"unexpected case id {case_id!r}")
        if case_id in by_id:
            raise AuditError(f"duplicate case id {case_id!r}")
        for field, allowed in (
            ("major_defect", ("yes", "no")),
            ("severity", SEVERITIES),
            ("category", CATEGORIES),
            ("decision", OPUS_DECISIONS),
        ):
            value = item.get(field)
            if value not in allowed:
                raise AuditError(f"{case_id}: invalid {field}={value!r}")
        if not isinstance(item.get("comment"), str):
            raise AuditError(f"{case_id}: comment must be a string")
        by_id[case_id] = item
    missing = [case_id for case_id in case_ids if case_id not in by_id]
    if missing:
        raise AuditError(f"missing case ids {missing}")
    ordered: list[dict[str, str]] = []
    for case_id in case_ids:
        item = by_id[case_id]
        major = item["major_defect"] == "yes"
        severe = item["severity"] in ("critical", "major")
        repair = item["decision"] == "repair"
        if major != severe or severe != repair:
            raise AuditError(
                f"{case_id}: inconsistent major={major} "
                f"severity={item['severity']} decision={item['decision']}"
            )
        if not major and item["decision"] == "repair":
            raise AuditError(f"{case_id}: non-major case cannot be repair")
        ordered.append(
            {
                "id": case_id,
                "major_defect": item["major_defect"],
                "severity": item["severity"],
                "category": item["category"],
                "decision": item["decision"],
                "comment": item["comment"],
            }
        )
    return ordered


def _estimate_tokens(messages: Sequence[Mapping[str, str]]) -> int:
    text = "".join(str(message.get("content", "")) for message in messages)
    return max(1, len(text) // 3)


def _projected_cost(messages: Sequence[Mapping[str, str]]) -> float:
    input_tokens = _estimate_tokens(messages)
    return input_tokens * PRICE_INPUT + MAX_TOKEN * PRICE_OUTPUT


def prepare(args: argparse.Namespace) -> dict[str, Any]:
    if args.batch_size <= 0:
        raise AuditError("batch size must be positive")
    packet_path = Path(args.packet)
    packet_bytes = packet_path.read_bytes()
    packet_sha = hashlib.sha256(packet_bytes).hexdigest()
    text = packet_bytes.decode("utf-8")
    windows = parse_packet(text)
    batches = build_batches(windows, batch_size=args.batch_size)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    payloads: list[dict[str, Any]] = []
    batch_rows: list[dict[str, Any]] = []
    total_projection = 0.0
    for batch in batches:
        messages = build_messages(batch)
        schema = build_schema(batch.case_ids)
        source_text = _format_context(batch.window, source=True)
        target_text = _format_context(batch.window, source=False)
        projection = _projected_cost(messages)
        total_projection += projection
        payloads.append(
            {
                "batch_id": batch.batch_id,
                "window_id": batch.window.window_id,
                "case_ids": list(batch.case_ids),
                "messages": messages,
                "schema": schema,
                "source_sha256": sha256_text(source_text),
                "target_sha256": sha256_text(target_text),
                "projected_input_tokens": _estimate_tokens(messages),
                "projected_worst_case_usd": round(projection, 6),
            }
        )
        batch_rows.append(
            {
                "batch_id": batch.batch_id,
                "window_id": batch.window.window_id,
                "case_ids": list(batch.case_ids),
                "source_sha256": sha256_text(source_text),
                "target_sha256": sha256_text(target_text),
            }
        )
    if total_projection > args.cap_usd:
        raise AuditError(
            f"projection {total_projection:.2f} USD exceeds cap {args.cap_usd:.2f}; reduce N or block"
        )
    write_jsonl(out / "payloads.jsonl", payloads)
    write_json(out / "batches.json", {"n_batches": len(batch_rows), "batches": batch_rows})
    write_json(
        out / "packet-windows.json",
        {
            "packet_sha256": packet_sha,
            "n_windows": len(windows),
            "n_cases": sum(len(window.case_ids) for window in windows),
            "windows": [
                {
                    "window_id": window.window_id,
                    "case_ids": list(window.case_ids),
                    "sources": {case_id: window.sources[case_id] for case_id in window.case_ids},
                    "targets": {case_id: window.targets[case_id] for case_id in window.case_ids},
                    "source_order": list(window.source_order),
                    "target_order": list(window.target_order),
                }
                for window in windows
            ],
        },
    )
    manifest = {
        "created_at": utcnow(),
        "unit": "eval-judge-opus-adjudication",
        "model": MODEL,
        "provider": PROVIDER,
        "family": FAMILY,
        "seed": SEED,
        "batch_size": args.batch_size,
        "n_cases": sum(len(window.case_ids) for window in windows),
        "n_windows": len(windows),
        "n_batches": len(batches),
        "cap_usd": args.cap_usd,
        "projected_worst_case_usd": round(total_projection, 6),
        "packet_sha256": packet_sha,
        "protocol_sha256": sha256_text((out / "protocol.md").read_text(encoding="utf-8"))
        if (out / "protocol.md").exists()
        else None,
    }
    write_json(out / "manifest.json", manifest)
    return {
        "n_cases": manifest["n_cases"],
        "n_windows": manifest["n_windows"],
        "n_batches": manifest["n_batches"],
        "projected_worst_case_usd": manifest["projected_worst_case_usd"],
        "cap_usd": manifest["cap_usd"],
    }


def _post_json(url: str, payload: Mapping[str, Any], key: str, timeout: int) -> dict[str, Any]:
    data = json.dumps(payload).encode("utf-8")
    request = urllib.request.Request(
        url,
        data=data,
        headers={
            "Authorization": f"Bearer {key}",
            "Content-Type": "application/json",
            "HTTP-Referer": "https://localhost/translation-factory-audit",
            "X-Title": "translation-factory-opus-adjudication",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            result = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")[:2000]
        raise AuditError(f"HTTP {exc.code}: {body}") from exc
    except urllib.error.URLError as exc:
        raise AuditError(f"network error: {exc.reason}") from exc
    if not isinstance(result, dict):
        raise AuditError("response is not a JSON object")
    return result


def _call_once(
    *,
    payload: Mapping[str, Any],
    key: str,
    timeout: int,
) -> dict[str, Any]:
    body = {
        "model": MODEL,
        "messages": payload["messages"],
        "max_tokens": MAX_TOKEN,
        "reasoning": {"effort": REASONING_EFFORT},
        "response_format": {
            "type": "json_schema",
            "json_schema": {
                "name": "opus_adjudication",
                "strict": True,
                "schema": payload["schema"],
            },
        },
        "seed": SEED,
        "usage": {"include": True},
    }
    return _post_json(f"{BASE_URL}/chat/completions", body, key, timeout)


def _usage_value(usage: Mapping[str, Any], name: str) -> int:
    if name == "reasoning_tokens":
        details = usage.get("completion_tokens_details") or {}
        value = details.get("reasoning_tokens") if isinstance(details, Mapping) else None
    elif name == "cached_tokens":
        details = usage.get("prompt_tokens_details") or {}
        value = details.get("cached_tokens") if isinstance(details, Mapping) else None
    else:
        value = usage.get(name)
    return int(value) if isinstance(value, (int, float)) else 0


def _cost_from_usage(usage: Mapping[str, Any]) -> float:
    reported = usage.get("cost")
    if isinstance(reported, (int, float)):
        return float(reported)
    return (
        _usage_value(usage, "prompt_tokens") * PRICE_INPUT
        + _usage_value(usage, "completion_tokens") * PRICE_OUTPUT
    )


def run(args: argparse.Namespace) -> dict[str, Any]:
    out = Path(args.out)
    payloads = read_jsonl(out / "payloads.jsonl")
    key_path = Path(os.environ.get("TF_KEY_FILE", "/tmp/tf-opus/key"))
    if not key_path.exists():
        raise AuditError(f"missing key file {key_path}")
    key = key_path.read_text(encoding="utf-8").strip()
    if not key:
        raise AuditError("empty key file")
    if args.cap_usd <= 0:
        raise AuditError("cap must be positive")
    worst_remaining = sum(float(payload["projected_worst_case_usd"]) for payload in payloads)
    if worst_remaining > args.cap_usd:
        raise AuditError(f"worst-case projection {worst_remaining:.2f} USD exceeds cap {args.cap_usd:.2f}")
    raw_rows: list[dict[str, Any]] = []
    response_rows: list[dict[str, Any]] = []
    spent = 0.0
    totals: Counter[str] = Counter()
    providers: Counter[str] = Counter()
    started = time.time()
    for index, payload in enumerate(payloads, 1):
        projected = spent + float(payload["projected_worst_case_usd"])
        if projected > args.cap_usd:
            raise AuditError(
                f"budget cap would be exceeded: spent {spent:.4f} + "
                f"worst case {float(payload['projected_worst_case_usd']):.4f} > {args.cap_usd:.2f}"
            )
        if spent > args.cap_usd:
            raise AuditError(f"budget cap reached: spent {spent:.4f} USD > {args.cap_usd:.2f}")
        attempt = 0
        last_error: str | None = None
        while attempt < 2:
            attempt += 1
            call_started = time.time()
            try:
                body = _call_once(payload=payload, key=key, timeout=args.timeout)
                choices = body.get("choices")
                if not isinstance(choices, list) or not choices:
                    raise AuditError("response has no choices")
                message = choices[0].get("message") or {}
                content = message.get("content")
                if not isinstance(content, str) or not content.strip():
                    raise AuditError("empty content")
                parsed = parse_json_object(content)
                answers = validate_answers(parsed, payload["case_ids"])
                usage = body.get("usage") or {}
                cost = _cost_from_usage(usage)
                latency_ms = int((time.time() - call_started) * 1000)
                row = {
                    "batch_id": payload["batch_id"],
                    "window_id": payload["window_id"],
                    "case_ids": payload["case_ids"],
                    "status": "ok",
                    "attempts": attempt,
                    "request": {
                        "model": MODEL,
                        "messages": payload["messages"],
                        "max_tokens": MAX_TOKEN,
                        "reasoning": {"effort": REASONING_EFFORT},
                        "response_format": {
                            "type": "json_schema",
                            "json_schema": {
                                "name": "opus_adjudication",
                                "strict": True,
                                "schema": payload["schema"],
                            },
                        },
                        "seed": SEED,
                    },
                    "response": body,
                    "provider": body.get("provider"),
                    "model_response": body.get("model"),
                    "system_fingerprint": body.get("system_fingerprint"),
                    "content": content,
                    "parsed": {"cases": answers},
                    "usage": usage,
                    "cost_usd": cost,
                    "latency_ms": latency_ms,
                    "created_at": utcnow(),
                    "error": None,
                }
                raw_rows.append(row)
                response_rows.append(
                    {
                        "batch_id": payload["batch_id"],
                        "window_id": payload["window_id"],
                        "case_ids": payload["case_ids"],
                        "answers": answers,
                        "usage": usage,
                        "cost_usd": cost,
                        "latency_ms": latency_ms,
                        "created_at": row["created_at"],
                    }
                )
                spent += cost
                totals["calls"] += 1
                totals["input_tokens"] += _usage_value(usage, "prompt_tokens")
                totals["output_tokens"] += _usage_value(usage, "completion_tokens")
                totals["reasoning_tokens"] += _usage_value(usage, "reasoning_tokens")
                totals["cached_tokens"] += _usage_value(usage, "cached_tokens")
                totals["latency_ms"] += latency_ms
                providers[str(body.get("provider"))] += 1
                break
            except AuditError as exc:
                last_error = str(exc)
                if attempt < 2:
                    time.sleep(2)
        if last_error is not None and (not raw_rows or raw_rows[-1]["batch_id"] != payload["batch_id"]):
            raw_rows.append(
                {
                    "batch_id": payload["batch_id"],
                    "window_id": payload["window_id"],
                    "case_ids": payload["case_ids"],
                    "status": "error",
                    "attempts": attempt,
                    "request": {
                        "model": MODEL,
                        "messages": payload["messages"],
                        "max_tokens": MAX_TOKEN,
                        "reasoning": {"effort": REASONING_EFFORT},
                        "seed": SEED,
                    },
                    "response": None,
                    "content": None,
                    "parsed": None,
                    "usage": {},
                    "cost_usd": 0.0,
                    "latency_ms": 0,
                    "created_at": utcnow(),
                    "error": last_error,
                }
            )
            totals["errors"] += 1
        print(f"[{index}/{len(payloads)}] {payload['batch_id']} spent={spent:.4f} USD", file=sys.stderr)
    write_jsonl(out / "raw.jsonl", raw_rows)
    write_jsonl(out / "responses.jsonl", response_rows)
    summary = {
        "created_at": utcnow(),
        "model": MODEL,
        "provider": PROVIDER,
        "family": FAMILY,
        "n_batches": len(payloads),
        "n_calls_ok": totals["calls"],
        "n_errors": totals["errors"],
        "input_tokens": totals["input_tokens"],
        "output_tokens": totals["output_tokens"],
        "reasoning_tokens": totals["reasoning_tokens"],
        "cached_tokens": totals["cached_tokens"],
        "cost_usd": round(spent, 8),
        "cap_usd": args.cap_usd,
        "latency_ms": totals["latency_ms"],
        "elapsed_s": round(time.time() - started, 1),
        "seed": SEED,
        "reasoning_effort": REASONING_EFFORT,
        "temperature": None,
        "providers": dict(providers),
    }
    write_json(out / "run_summary.json", summary)
    csv_lines = ["case_id,major_defect,severity,category,decision,comment"]
    for row in response_rows:
        for answer in row["answers"]:
            comment = answer["comment"].replace('"', '""').replace("\n", " ")
            csv_lines.append(
                f"{answer['id']},{answer['major_defect']},{answer['severity']},"
                f'{answer["category"]},{answer["decision"]},"{comment}"'
            )
    (out / "responses.csv").write_text("\n".join(csv_lines) + "\n", encoding="utf-8", newline="\n")
    if totals["errors"]:
        raise AuditError(f"{totals['errors']} batch(es) failed; see raw.jsonl")
    return summary


def _major(label: str) -> str:
    return "repair" if label == "repair" else "accepted"


def _opus_class(label: str) -> str:
    if label == "accept":
        return "accepted"
    if label == "flag":
        return "flagged"
    return "repair"


def _issue_list(case: Mapping[str, Any], field: str) -> list[dict[str, str]]:
    issues: list[dict[str, str]] = []
    for issue in case.get(field) or []:
        if not isinstance(issue, Mapping):
            continue
        category = issue.get("category")
        severity = issue.get("severity")
        if category and severity:
            issues.append(
                {
                    "segment_id": str(case["segment_id"]),
                    "category": str(category),
                    "severity": str(severity),
                }
            )
    return issues


def _highest_severity(issues: Sequence[Mapping[str, str]]) -> str:
    if not issues:
        return "none"
    return max((str(issue["severity"]) for issue in issues), key=lambda name: SEVERITY_RANK.get(name, 0))


def _first_category(issues: Sequence[Mapping[str, str]]) -> str:
    return str(issues[0]["category"]) if issues else "none"


def _quadratic_weighted_kappa(
    left: Sequence[str], right: Sequence[str], labels: Sequence[str]
) -> float | None:
    if not left:
        return None
    index = {label: position for position, label in enumerate(labels)}
    size = len(labels)
    matrix = [[0 for _ in range(size)] for _ in range(size)]
    for a, b in zip(left, right, strict=True):
        matrix[index[a]][index[b]] += 1
    total = len(left)
    observed = 0.0
    expected = 0.0
    for i in range(size):
        for j in range(size):
            weight = (i - j) ** 2
            observed += weight * matrix[i][j]
            row = sum(matrix[i])
            column = sum(matrix[k][j] for k in range(size))
            expected += weight * row * column / total
    if expected == 0:
        return None
    return 1.0 - observed / expected


def _compare(
    records: Sequence[Mapping[str, Any]],
    gold: str,
    pred: str,
    *,
    classes: Sequence[str],
    positive: str = "repair",
    seed: int,
) -> dict[str, Any]:
    pairs = [(str(record[gold]), str(record[pred])) for record in records]
    result: dict[str, Any] = {
        "n": len(pairs),
        "accuracy": round(sum(1 for a, b in pairs if a == b) / len(pairs), 6) if pairs else None,
        "kappa": cohen_kappa(pairs, classes),
        "confusion": confusion_matrix(pairs, classes),
        "prevalence_gold": round(sum(1 for a, _b in pairs if a == positive) / len(pairs), 6)
        if pairs
        else None,
        "prevalence_pred": round(sum(1 for _a, b in pairs if b == positive) / len(pairs), 6)
        if pairs
        else None,
    }
    result["binary"] = binary_metrics(pairs, positive=positive)
    result["ci"] = {
        "accuracy": bootstrap_ci(
            records,
            lambda sample: (
                sum(1 for record in sample if str(record[gold]) == str(record[pred])) / len(sample)
                if sample
                else None
            ),
            seed=seed,
        ),
        "kappa": bootstrap_ci(
            records,
            lambda sample: cohen_kappa(
                [(str(record[gold]), str(record[pred])) for record in sample], classes
            ),
            seed=seed,
        ),
    }

    def binary_ci(metric: str) -> Callable[[Sequence[Mapping[str, Any]]], float | None]:
        def compute(sample: Sequence[Mapping[str, Any]]) -> float | None:
            value = binary_metrics(
                [(str(record[gold]), str(record[pred])) for record in sample],
                positive=positive,
            )[metric]
            return None if value is None else float(value)

        return compute

    for name in ("sensitivity", "specificity", "ppv", "npv"):
        result["ci"][name] = bootstrap_ci(records, binary_ci(name), seed=seed)
    result["ci"]["prevalence"] = bootstrap_ci(records, binary_ci("prevalence"), seed=seed)
    return result


def _localization(
    records: Sequence[Mapping[str, Any]],
    gold_field: str,
    pred_field: str,
) -> dict[str, Any]:
    gold = [issue for record in records for issue in record[gold_field]]
    pred = [issue for record in records for issue in record[pred_field]]
    return {
        "exact": localization_scores(gold, pred, exact=True),
        "fuzzy": localization_scores(gold, pred, exact=False),
        "n_gold": len(gold),
        "n_pred": len(pred),
    }


def score(args: argparse.Namespace) -> dict[str, Any]:
    out = Path(args.out)
    key = read_json(args.answer_key)
    cases = key.get("cases") or {}
    response_rows = read_jsonl(out / "responses.jsonl")
    answers: dict[str, dict[str, str]] = {}
    for row in response_rows:
        for answer in row["answers"]:
            if answer["id"] in answers:
                raise AuditError(f"duplicate Opus answer for {answer['id']}")
            answers[answer["id"]] = answer
    missing = [case_id for case_id in cases if case_id not in answers]
    if missing:
        raise AuditError(f"missing Opus answers for {missing}")
    extra = sorted(set(answers) - set(cases))
    if extra:
        raise AuditError(f"unexpected Opus answers for {extra}")
    records: list[dict[str, Any]] = []
    for case_id, case in cases.items():
        answer = answers[case_id]
        judge_issues = _issue_list(case, "judge_issues")
        kimi_issues = _issue_list(case, "kimi_issues")
        opus_issues = []
        if answer["decision"] in ("flag", "repair") and answer["category"] != "none":
            opus_issues.append(
                {
                    "segment_id": str(case["segment_id"]),
                    "category": answer["category"],
                    "severity": answer["severity"],
                }
            )
        records.append(
            {
                "case_id": case_id,
                "segment_id": case["segment_id"],
                "split": case["split"],
                "work_id": case["work_id"],
                "segment_type": case.get("segment_type"),
                "decision_type": case.get("decision_type"),
                "judge_decision": case["judge_decision"],
                "judge_major": case["judge_major"],
                "judge_issues": judge_issues,
                "judge_severity": _highest_severity(judge_issues),
                "kimi_decision": case["kimi_decision"],
                "kimi_major": case["kimi_major"],
                "kimi_e6": case["kimi_e6"],
                "kimi_issues": kimi_issues,
                "kimi_severity": _highest_severity(kimi_issues),
                "proxy_full": case["proxy_full"],
                "proxy_major": case["proxy_major"],
                "opus_decision": answer["decision"],
                "opus_class": _opus_class(answer["decision"]),
                "opus_major": _major(answer["decision"]),
                "opus_severity": answer["severity"],
                "opus_category": answer["category"],
                "opus_issues": opus_issues,
            }
        )
    comparisons = {
        "opus_vs_proxy_major": _compare(
            records, "proxy_major", "opus_major", classes=("accepted", "repair"), seed=args.seed
        ),
        "opus_vs_proxy_full": _compare(records, "proxy_full", "opus_class", classes=CLASSES, seed=args.seed),
        "opus_vs_judge_major": _compare(
            records, "judge_major", "opus_major", classes=("accepted", "repair"), seed=args.seed
        ),
        "opus_vs_judge_full": _compare(
            records, "judge_decision", "opus_class", classes=CLASSES, seed=args.seed
        ),
        "opus_vs_kimi_major": _compare(
            records, "kimi_major", "opus_major", classes=("accepted", "repair"), seed=args.seed
        ),
        "opus_vs_kimi_e6": _compare(records, "kimi_e6", "opus_class", classes=CLASSES, seed=args.seed),
        "opus_vs_kimi_operational": _compare(
            records, "kimi_decision", "opus_class", classes=CLASSES, seed=args.seed
        ),
    }
    severity = {
        "opus_vs_judge": {
            "exact": round(
                sum(1 for record in records if record["opus_severity"] == record["judge_severity"])
                / len(records),
                6,
            ),
            "qwk": _quadratic_weighted_kappa(
                [record["opus_severity"] for record in records],
                [record["judge_severity"] for record in records],
                SEVERITIES,
            ),
            "confusion": confusion_matrix(
                [(record["judge_severity"], record["opus_severity"]) for record in records],
                SEVERITIES,
            ),
        },
        "opus_vs_kimi": {
            "exact": round(
                sum(1 for record in records if record["opus_severity"] == record["kimi_severity"])
                / len(records),
                6,
            ),
            "qwk": _quadratic_weighted_kappa(
                [record["opus_severity"] for record in records],
                [record["kimi_severity"] for record in records],
                SEVERITIES,
            ),
            "confusion": confusion_matrix(
                [(record["kimi_severity"], record["opus_severity"]) for record in records],
                SEVERITIES,
            ),
        },
    }
    localization = {
        "opus_vs_judge": _localization(records, "judge_issues", "opus_issues"),
        "opus_vs_kimi": _localization(records, "kimi_issues", "opus_issues"),
    }
    decision_counts = {
        "opus": dict(Counter(record["opus_class"] for record in records)),
        "judge": dict(Counter(record["judge_decision"] for record in records)),
        "kimi_e6": dict(Counter(record["kimi_e6"] for record in records)),
        "proxy_full": dict(Counter(record["proxy_full"] for record in records)),
    }
    severity_counts = {
        "opus": dict(Counter(record["opus_severity"] for record in records)),
        "judge": dict(Counter(record["judge_severity"] for record in records)),
        "kimi": dict(Counter(record["kimi_severity"] for record in records)),
    }
    disagreements: list[dict[str, Any]] = []
    for record in records:
        pairs: list[dict[str, Any]] = []
        for name, gold in (
            ("proxy_major", record["proxy_major"]),
            ("judge_major", record["judge_major"]),
            ("kimi_major", record["kimi_major"]),
        ):
            if record["opus_major"] != gold:
                pairs.append(
                    {
                        "reference": name,
                        "reference_label": gold,
                        "opus_label": record["opus_major"],
                        "reason": "major_bar",
                    }
                )
        if record["opus_class"] != record["proxy_full"]:
            pairs.append(
                {
                    "reference": "proxy_full",
                    "reference_label": record["proxy_full"],
                    "opus_label": record["opus_class"],
                    "reason": "class",
                }
            )
        if record["opus_class"] != record["judge_decision"]:
            reason = "class"
            if record["opus_major"] == record["judge_major"]:
                if record["opus_category"] != _first_category(record["judge_issues"]):
                    reason = "category"
                elif record["opus_severity"] != record["judge_severity"]:
                    reason = "severity"
            pairs.append(
                {
                    "reference": "judge_full",
                    "reference_label": record["judge_decision"],
                    "opus_label": record["opus_class"],
                    "reason": reason,
                }
            )
        if record["opus_class"] != record["kimi_e6"]:
            reason = "class"
            if record["opus_major"] == record["kimi_major"]:
                if record["opus_category"] != _first_category(record["kimi_issues"]):
                    reason = "category"
                elif record["opus_severity"] != record["kimi_severity"]:
                    reason = "severity"
            pairs.append(
                {
                    "reference": "kimi_e6",
                    "reference_label": record["kimi_e6"],
                    "opus_label": record["opus_class"],
                    "reason": reason,
                }
            )
        if pairs:
            disagreements.append(
                {
                    "case_id": record["case_id"],
                    "segment_id": record["segment_id"],
                    "split": record["split"],
                    "opus": {
                        "decision": record["opus_class"],
                        "severity": record["opus_severity"],
                        "category": record["opus_category"],
                    },
                    "references": pairs,
                }
            )
    result = {
        "created_at": utcnow(),
        "model": MODEL,
        "provider": PROVIDER,
        "family": FAMILY,
        "n": len(records),
        "missing": missing,
        "comparisons": comparisons,
        "severity": severity,
        "localization": localization,
        "decision_counts": decision_counts,
        "severity_counts": severity_counts,
        "disagreements": disagreements,
        "n_disagreement_cases": len(disagreements),
    }
    write_json(out / "score.json", result)
    write_json(out / "disagreements.json", {"n": len(disagreements), "cases": disagreements})
    write_json(
        out / "summary.json",
        {
            "created_at": result["created_at"],
            "n": len(records),
            "model": MODEL,
            "family": FAMILY,
            "comparisons": comparisons,
            "severity": severity,
            "localization": localization,
            "decision_counts": decision_counts,
            "severity_counts": severity_counts,
            "n_disagreement_cases": len(disagreements),
        },
    )
    (out / "summary.md").write_text(_render_summary(result), encoding="utf-8", newline="\n")
    return result


def _fmt(value: Any) -> str:
    if value is None:
        return "n/a"
    if isinstance(value, float):
        return f"{value:.3f}"
    return str(value)


def _ci(item: Mapping[str, Any], name: str) -> str:
    ci = (item.get("ci") or {}).get(name) or {}
    if ci.get("low") is None or ci.get("high") is None:
        return "n/a"
    return f"[{ci['low']:.3f}, {ci['high']:.3f}]"


def _render_summary(result: Mapping[str, Any]) -> str:
    lines = [
        "# Opus 5.5 blind adjudication - summary",
        "",
        f"- Created: {result['created_at']}",
        f"- Model: {result['model']} ({result['family']})",
        f"- N: {result['n']}",
        f"- Disagreement cases: {result['n_disagreement_cases']}",
        "",
        "## Opus vs references",
        "",
        "| Comparison | n | accuracy (CI95) | kappa (CI95) | "
        "sensitivity | specificity | PPV | NPV | prevalence (CI95) |",
        "|---|---:|---|---|---:|---:|---:|---:|---:|",
    ]
    for name, item in result["comparisons"].items():
        binary = item.get("binary") or {}
        lines.append(
            f"| {name} | {item['n']} | {_fmt(item['accuracy'])} {_ci(item, 'accuracy')} | "
            f"{_fmt(item['kappa'])} {_ci(item, 'kappa')} | {_fmt(binary.get('sensitivity'))} | "
            f"{_fmt(binary.get('specificity'))} | {_fmt(binary.get('ppv'))} | "
            f"{_fmt(binary.get('npv'))} | {_fmt(item.get('prevalence_gold'))} {_ci(item, 'prevalence')} |"
        )
    lines += [
        "",
        "## Severity",
        "",
        "| Pair | exact | quadratic weighted kappa |",
        "|---|---:|---:|",
    ]
    for name, item in result["severity"].items():
        lines.append(f"| {name} | {_fmt(item['exact'])} | {_fmt(item['qwk'])} |")
    lines += [
        "",
        "## Localization",
        "",
        "| Pair | exact F1 | fuzzy F1 | n gold | n pred |",
        "|---|---:|---:|---:|---:|",
    ]
    for name, item in result["localization"].items():
        lines.append(
            f"| {name} | {_fmt(item['exact']['f1'])} | {_fmt(item['fuzzy']['f1'])} | "
            f"{item['n_gold']} | {item['n_pred']} |"
        )
    lines += [
        "",
        "## Decision counts",
        "",
        "| Source | accepted | flagged | repair |",
        "|---|---:|---:|---:|",
    ]
    for name, counts in result["decision_counts"].items():
        lines.append(
            f"| {name} | {counts.get('accepted', 0)} | "
            f"{counts.get('flagged', 0)} | {counts.get('repair', 0)} |"
        )
    return "\n".join(lines) + "\n"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)
    prepare_parser = subparsers.add_parser("prepare")
    prepare_parser.add_argument("--packet", required=True)
    prepare_parser.add_argument("--out", required=True)
    prepare_parser.add_argument("--batch-size", type=int, default=BATCH_SIZE)
    prepare_parser.add_argument("--cap-usd", type=float, default=CAP_USD)
    prepare_parser.set_defaults(func=prepare)
    run_parser = subparsers.add_parser("run")
    run_parser.add_argument("--out", required=True)
    run_parser.add_argument("--cap-usd", type=float, default=CAP_USD)
    run_parser.add_argument("--timeout", type=int, default=900)
    run_parser.set_defaults(func=run)
    score_parser = subparsers.add_parser("score")
    score_parser.add_argument("--out", required=True)
    score_parser.add_argument("--answer-key", required=True)
    score_parser.add_argument("--seed", type=int, default=SEED)
    score_parser.set_defaults(func=score)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        result = args.func(args)
    except AuditError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(result, ensure_ascii=False, indent=2)[:4000])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
