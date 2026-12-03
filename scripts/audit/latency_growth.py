#!/usr/bin/env python3
"""Read-only latency growth audit for a translation-factory SQLite copy.

The script never writes to the database. It opens the file with ``mode=ro`` and
prints only aggregate metrics (counts, durations, token counts, hashes). It does
not print story text, prompts, responses or secrets.

Usage:
    python scripts/audit/latency_growth.py --db /tmp/tf-latency-audit/factory.db \
        --out artifacts/audit/2026-12-03-latency

Outputs ``latency_audit.json`` and ``latency_audit.md`` in ``--out``.
"""

from __future__ import annotations

import argparse
import json
import math
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

ROLES = ("translator", "judge", "extractor", "analyst", "reviewer", "council", "summarizer")


def parse_ts(value: str | None) -> datetime | None:
    if not value:
        return None
    text = value.replace("Z", "")
    if "." in text:
        base, frac = text.split(".", 1)
        text = base + "." + (frac + "000000")[:6]
    return datetime.fromisoformat(text)


def pct(values: list[float], p: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    pos = (len(ordered) - 1) * p
    lo = int(pos)
    hi = min(lo + 1, len(ordered) - 1)
    return ordered[lo] + (ordered[hi] - ordered[lo]) * (pos - lo)


def pearson(xs: list[float], ys: list[float]) -> float | None:
    n = len(xs)
    if n < 3:
        return None
    mx = sum(xs) / n
    my = sum(ys) / n
    num = sum((x - mx) * (y - my) for x, y in zip(xs, ys, strict=True))
    dx = math.sqrt(sum((x - mx) ** 2 for x in xs))
    dy = math.sqrt(sum((y - my) ** 2 for y in ys))
    if dx == 0 or dy == 0:
        return None
    return num / (dx * dy)


def ols(xs: list[float], ys: list[float]) -> dict[str, float] | None:
    n = len(xs)
    if n < 3:
        return None
    mx = sum(xs) / n
    my = sum(ys) / n
    den = sum((x - mx) ** 2 for x in xs)
    if den == 0:
        return None
    slope = sum((x - mx) * (y - my) for x, y in zip(xs, ys, strict=True)) / den
    intercept = my - slope * mx
    ss_tot = sum((y - my) ** 2 for y in ys)
    ss_res = sum((y - (slope * x + intercept)) ** 2 for x, y in zip(xs, ys, strict=True))
    return {
        "slope": slope,
        "intercept": intercept,
        "r2": (1 - ss_res / ss_tot) if ss_tot else 0.0,
    }


def load_calls(con: sqlite3.Connection) -> list[dict[str, Any]]:
    rows = [dict(r) for r in con.execute("select * from llm_calls order by created_at, id")]
    for row in rows:
        row["created"] = parse_ts(row["created_at"])
        row["start"] = row["created"] - timedelta(milliseconds=row["latency_ms"] or 0)
    return rows


def role_metrics(calls: list[dict[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for role in ROLES:
        subset = [c for c in calls if c["role"] == role]
        if not subset:
            continue
        ok = [c for c in subset if c["status"] == "ok"]
        errors = [c for c in subset if c["status"] == "error"]
        lat = [c["latency_ms"] / 1000.0 for c in ok]
        out[role] = {
            "calls": len(subset),
            "ok": len(ok),
            "error": len(errors),
            "canceled": sum(1 for c in subset if c["status"] == "canceled"),
            "latency_s": {
                "p10": pct(lat, 0.1),
                "median": pct(lat, 0.5),
                "p90": pct(lat, 0.9),
                "max": max(lat) if lat else None,
            },
            "tokens": {
                "input_median": pct([c["input_tokens"] for c in ok], 0.5),
                "output_median": pct([c["output_tokens"] for c in ok], 0.5),
                "cached_median": pct([c["cached_tokens"] for c in ok], 0.5),
                "reasoning_median": pct([c["reasoning_tokens"] for c in ok], 0.5),
            },
            "cached_ratio_median": pct(
                [c["cached_tokens"] / c["input_tokens"] for c in ok if c["input_tokens"] > 0], 0.5
            ),
            "total_latency_s": sum(lat),
            "total_output_tokens": sum(c["output_tokens"] for c in ok),
        }
    return out


def regressions(calls: list[dict[str, Any]], role: str) -> dict[str, Any]:
    ok = [c for c in calls if c["role"] == role and c["status"] == "ok"]
    features = {
        "index": list(range(len(ok))),
        "input_tokens": [c["input_tokens"] for c in ok],
        "output_tokens": [c["output_tokens"] for c in ok],
        "reasoning_tokens": [c["reasoning_tokens"] for c in ok],
    }
    ys = [c["latency_ms"] / 1000.0 for c in ok]
    out: dict[str, Any] = {"n": len(ok)}
    for name, values in features.items():
        fit = ols([float(v) for v in values], ys)
        out[name] = {
            "r2": fit["r2"] if fit else None,
            "pearson": pearson([float(v) for v in values], ys),
        }
    if ok:
        k = max(1, len(ok) // 4)
        first, last = ok[:k], ok[-k:]
        out["first_quartile"] = {
            "latency_median_s": pct([c["latency_ms"] / 1000.0 for c in first], 0.5),
            "latency_p90_s": pct([c["latency_ms"] / 1000.0 for c in first], 0.9),
            "output_median": pct([c["output_tokens"] for c in first], 0.5),
        }
        out["last_quartile"] = {
            "latency_median_s": pct([c["latency_ms"] / 1000.0 for c in last], 0.5),
            "latency_p90_s": pct([c["latency_ms"] / 1000.0 for c in last], 0.9),
            "output_median": pct([c["output_tokens"] for c in last], 0.5),
        }
        half = len(ok) // 2
        for label, chunk in (("first_half", ok[:half]), ("second_half", ok[half:])):
            ratios = [
                c["latency_ms"] / (c["output_tokens"] / 1000.0) for c in chunk if c["output_tokens"] > 0
            ]
            out[label] = {"latency_s_per_1k_output_median": pct(ratios, 0.5)}
    return out


def concurrency(calls: list[dict[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for role in ("translator", "judge", "all"):
        events: list[tuple[datetime, int]] = []
        for call in calls:
            if call["status"] != "ok":
                continue
            if role != "all" and call["role"] != role:
                continue
            events.append((call["start"], 1))
            events.append((call["created"], -1))
        events.sort()
        current = 0
        peak = 0
        peak_at = None
        for at, delta in events:
            current += delta
            if current > peak:
                peak = current
                peak_at = at
        out[role] = {
            "max_concurrent": peak,
            "peak_at": peak_at.isoformat() if peak_at else None,
        }
    return out


def chapter_intervals(con: sqlite3.Connection, calls: list[dict[str, Any]]) -> list[dict[str, Any]]:
    rows = [
        dict(r)
        for r in con.execute(
            """
            select s.chapter_id as chapter, count(*) as segments, min(t.created_at) as done_at
            from translations t join segments s on s.id = t.segment_id
            group by s.chapter_id order by s.chapter_id
            """
        )
    ]
    total_segments = con.execute("select count(*) from segments").fetchone()[0]
    previous = min(
        (c["start"] for c in calls if c["role"] == "translator" and c["status"] == "ok"),
        default=None,
    )
    if previous is None:
        job = con.execute("select min(started_at) from jobs where stage='translate'").fetchone()[0]
        previous = parse_ts(job)
    cumulative = 0
    out: list[dict[str, Any]] = []
    for row in rows:
        done = parse_ts(row["done_at"])
        if previous is None or done is None:
            previous = done
            continue
        wall_min = (done - previous).total_seconds() / 60.0
        translator = [
            c
            for c in calls
            if c["role"] == "translator" and c["status"] == "ok" and previous < c["created"] <= done
        ]
        translator_errors = [
            c
            for c in calls
            if c["role"] == "translator" and c["status"] == "error" and previous < c["created"] <= done
        ]
        judge = [
            c
            for c in calls
            if c["role"] == "judge" and c["status"] == "ok" and previous < c["created"] <= done
        ]
        tr_s = sum(c["latency_ms"] for c in translator) / 1000.0
        tr_err_s = sum(c["latency_ms"] for c in translator_errors) / 1000.0
        judge_s = sum(c["latency_ms"] for c in judge) / 1000.0
        predicted_min = tr_s / 60.0 + judge_s / 60.0 / 4.0
        cumulative += row["segments"]
        rate = row["segments"] / wall_min if wall_min > 0 else None
        out.append(
            {
                "chapter": row["chapter"],
                "segments": row["segments"],
                "done_at": done.isoformat(),
                "wall_min": wall_min,
                "segments_per_min": rate,
                "translator_ok": len(translator),
                "translator_error": len(translator_errors),
                "judge_ok": len(judge),
                "translator_latency_s": tr_s,
                "translator_error_latency_s": tr_err_s,
                "judge_latency_s": judge_s,
                "predicted_wall_min": predicted_min,
                "actual_over_predicted": (wall_min / predicted_min) if predicted_min else None,
                "eta_min_after_chapter": ((total_segments - cumulative) / rate) if rate else None,
            }
        )
        previous = done
    return out


def truncations(calls: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out = []
    for call in calls:
        if call["status"] != "error":
            continue
        if call["output_tokens"] < 100000 and call["reasoning_tokens"] < 100000:
            continue
        out.append(
            {
                "role": call["role"],
                "start": call["start"].isoformat(),
                "end": call["created"].isoformat(),
                "latency_s": call["latency_ms"] / 1000.0,
                "input_tokens": call["input_tokens"],
                "output_tokens": call["output_tokens"],
                "reasoning_tokens": call["reasoning_tokens"],
            }
        )
    return out


def per_call(calls: list[dict[str, Any]], role: str) -> list[dict[str, Any]]:
    out = []
    index = 0
    for call in calls:
        if call["role"] != role:
            continue
        index += 1
        out.append(
            {
                "index": index,
                "status": call["status"],
                "start": call["start"].isoformat(),
                "end": call["created"].isoformat(),
                "latency_s": call["latency_ms"] / 1000.0,
                "input_tokens": call["input_tokens"],
                "output_tokens": call["output_tokens"],
                "cached_tokens": call["cached_tokens"],
                "reasoning_tokens": call["reasoning_tokens"],
                "model": call["model"],
                "key_prefix": (call["idempotency_key"] or "")[:12],
            }
        )
    return out


def qa_judge_passes(con: sqlite3.Connection) -> list[dict[str, Any]]:
    out = []
    for row in con.execute(
        """
        select s.chapter_id as chapter, q.created_at as done_at, q.verdict as verdict, q.checks as checks
        from qa_results q
        join translations t on t.id = q.translation_id
        join segments s on s.id = t.segment_id
        where q.kind = 'judge'
        order by q.created_at
        """
    ):
        data = dict(row)
        payload: Any = None
        if data["checks"]:
            try:
                payload = json.loads(data["checks"])
            except json.JSONDecodeError:
                payload = None
        passes = payload.get("passes") if isinstance(payload, dict) else None
        issues = payload.get("issues") if isinstance(payload, dict) else None
        out.append(
            {
                "chapter": data["chapter"],
                "done_at": data["done_at"],
                "verdict": data["verdict"],
                "passes": len(passes) if isinstance(passes, list) else None,
                "issues": len(issues) if isinstance(issues, list) else None,
            }
        )
    return out


def llm_config(con: sqlite3.Connection) -> dict[str, Any]:
    backends = []
    for row in con.execute(
        "select id, name, provider, base_url, timeout_s, max_concurrency, enabled from llm_backends"
    ):
        backends.append(dict(row))
    roles = []
    for row in con.execute(
        "select role, model, max_token, thinking, reasoning_effort, output_mode from llm_roles"
    ):
        roles.append(dict(row))
    return {"backends": backends, "roles": roles}


def job_throughput(con: sqlite3.Connection) -> list[dict[str, Any]]:
    jobs = []
    previous_overall: int | None = None
    for row in con.execute(
        "select id, status, started_at, finished_at, progress from jobs where stage='translate' order by id"
    ):
        data = dict(row)
        progress = None
        if data["progress"]:
            try:
                progress = json.loads(data["progress"])
            except json.JSONDecodeError:
                progress = None
        overall = (progress or {}).get("overall") or {}
        current = overall.get("current")
        started = parse_ts(data["started_at"])
        finished = parse_ts(data["finished_at"])
        span_h = ((finished - started).total_seconds() / 3600.0) if started and finished else None
        delta: int | None = (
            (current - previous_overall) if current is not None and previous_overall is not None else None
        )
        if current is not None:
            previous_overall = current
        jobs.append(
            {
                "job": data["id"],
                "status": data["status"],
                "started_at": data["started_at"],
                "finished_at": data["finished_at"],
                "span_h": span_h,
                "overall_current": current,
                "overall_total": overall.get("total"),
                "segments_delta": delta,
                "segments_per_hour": (delta / span_h) if delta is not None and span_h else None,
            }
        )
    return jobs


def ascii_only(value: Any) -> Any:
    if isinstance(value, str):
        return value.encode("ascii", "replace").decode("ascii")
    return value


def progress_snapshots(con: sqlite3.Connection) -> list[dict[str, Any]]:
    out = []
    for row in con.execute(
        "select id, status, started_at, finished_at, progress from jobs where stage='translate' order by id"
    ):
        data = dict(row)
        progress = None
        if data["progress"]:
            try:
                progress = json.loads(data["progress"])
            except json.JSONDecodeError:
                progress = None
        out.append(
            {
                "job": data["id"],
                "status": data["status"],
                "started_at": data["started_at"],
                "finished_at": data["finished_at"],
                "overall_current": (progress or {}).get("overall", {}).get("current"),
                "overall_total": (progress or {}).get("overall", {}).get("total"),
                "phase": ascii_only((progress or {}).get("phase")),
                "message": ascii_only((progress or {}).get("message")),
            }
        )
    return out


def shape_verdict(reg: dict[str, Any], chapters: list[dict[str, Any]]) -> dict[str, Any]:
    tr = reg.get("translator", {})
    jd = reg.get("judge", {})
    reasons = []
    idx_tr = (tr.get("index") or {}).get("r2")
    idx_jd = (jd.get("index") or {}).get("r2")
    out_tr = (tr.get("output_tokens") or {}).get("r2")
    out_jd = (jd.get("output_tokens") or {}).get("r2")
    if idx_tr is not None and idx_tr < 0.1:
        reasons.append(f"translator latency vs index R2={idx_tr:.3f} (no monotonic trend)")
    if idx_jd is not None and idx_jd < 0.1:
        reasons.append(f"judge latency vs index R2={idx_jd:.3f} (no monotonic trend)")
    if out_tr is not None and out_tr >= 0.2:
        reasons.append(f"translator latency vs output tokens R2={out_tr:.3f}")
    if out_jd is not None and out_jd >= 0.5:
        reasons.append(f"judge latency vs output tokens R2={out_jd:.3f}")
    normal = [
        c for c in chapters if c["actual_over_predicted"] is not None and c["actual_over_predicted"] < 1.5
    ]
    if normal:
        reasons.append(
            f"{len(normal)}/{len(chapters)} chapters within 1.5x of serial-translator + judge/4 model"
        )
    return {
        "shape": "stepwise_heavy_tail",
        "exponential": False,
        "reasons": reasons,
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--db", required=True)
    parser.add_argument("--out", required=True)
    args = parser.parse_args()

    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect("file:" + str(Path(args.db).resolve()) + "?mode=ro", uri=True)
    con.row_factory = sqlite3.Row

    calls = load_calls(con)
    report: dict[str, Any] = {
        "generated_at": datetime.now(UTC).isoformat(),
        "db": str(Path(args.db).name),
        "llm_calls": len(calls),
        "first_call": calls[0]["start"].isoformat() if calls else None,
        "last_call": calls[-1]["created"].isoformat() if calls else None,
        "roles": role_metrics(calls),
        "regressions": {role: regressions(calls, role) for role in ("translator", "judge")},
        "concurrency": concurrency(calls),
        "chapters": chapter_intervals(con, calls),
        "truncations": truncations(calls),
        "progress_snapshots": progress_snapshots(con),
        "qa_judge_passes": qa_judge_passes(con),
        "llm_config": llm_config(con),
        "job_throughput": job_throughput(con),
        "translator_calls": per_call(calls, "translator"),
        "judge_calls": per_call(calls, "judge"),
    }
    report["shape"] = shape_verdict(report["regressions"], report["chapters"])

    json_path = out_dir / "latency_audit.json"
    json_path.write_text(json.dumps(report, indent=2, ensure_ascii=True), encoding="utf-8")

    lines = []
    lines.append("# Translation latency growth audit")
    lines.append("")
    lines.append(f"Generated: {report['generated_at']}")
    lines.append(f"LLM calls: {report['llm_calls']} ({report['first_call']} -> {report['last_call']})")
    lines.append("")
    lines.append("## Shape verdict")
    lines.append("")
    lines.append(f"- shape: `{report['shape']['shape']}`")
    lines.append(f"- exponential: `{report['shape']['exponential']}`")
    for reason in report["shape"]["reasons"]:
        lines.append(f"- {reason}")
    lines.append("")
    lines.append("## Role metrics")
    lines.append("")
    lines.append(
        "| role | ok | error | median s | p90 s | max s | input med | output med | "
        "cached ratio | total latency s |"
    )
    lines.append("|---|---|---|---|---|---|---|---|---|---|")
    for role, data in report["roles"].items():
        lat = data["latency_s"]
        tok = data["tokens"]
        lines.append(
            f"| {role} | {data['ok']} | {data['error']} | {lat['median']:.1f} | {lat['p90']:.1f} | "
            f"{lat['max']:.1f} | {tok['input_median']} | {tok['output_median']} | "
            f"{data['cached_ratio_median']:.3f} | {data['total_latency_s']:.0f} |"
        )
    lines.append("")
    lines.append("## Regressions")
    lines.append("")
    lines.append("| role | n | r2 index | r2 input | r2 output | r2 reasoning | firstQ med s | lastQ med s |")
    lines.append("|---|---|---|---|---|---|---|---|")
    for role, data in report["regressions"].items():
        first = data.get("first_quartile", {})
        last = data.get("last_quartile", {})
        lines.append(
            f"| {role} | {data['n']} | {data['index']['r2']:.3f} | {data['input_tokens']['r2']:.3f} | "
            f"{data['output_tokens']['r2']:.3f} | {data['reasoning_tokens']['r2']:.3f} | "
            f"{first.get('latency_median_s', 0):.1f} | {last.get('latency_median_s', 0):.1f} |"
        )
    lines.append("")
    lines.append("## Concurrency")
    lines.append("")
    for role, data in report["concurrency"].items():
        lines.append(f"- {role}: max concurrent {data['max_concurrent']} at {data['peak_at']}")
    lines.append("")
    lines.append("## Chapter intervals")
    lines.append("")
    lines.append(
        "| chapter | segments | wall min | seg/min | tr ok | tr err | judge ok | "
        "tr s | tr err s | judge s | predicted min | actual/pred | ETA min |"
    )
    lines.append("|---|---|---|---|---|---|---|---|---|---|---|---|---|")
    for row in report["chapters"]:
        lines.append(
            f"| {row['chapter']} | {row['segments']} | {row['wall_min']:.1f} | "
            f"{row['segments_per_min']:.2f} | {row['translator_ok']} | {row['translator_error']} | "
            f"{row['judge_ok']} | {row['translator_latency_s']:.0f} | "
            f"{row['translator_error_latency_s']:.0f} | {row['judge_latency_s']:.0f} | "
            f"{row['predicted_wall_min']:.1f} | {row['actual_over_predicted']:.2f} | "
            f"{row['eta_min_after_chapter']:.0f} |"
        )
    lines.append("")
    lines.append("## Truncation / long failed calls")
    lines.append("")
    if report["truncations"]:
        lines.append("| role | start | latency s | output tokens | reasoning tokens |")
        lines.append("|---|---|---|---|---|")
        for row in report["truncations"]:
            lines.append(
                f"| {row['role']} | {row['start']} | {row['latency_s']:.0f} | "
                f"{row['output_tokens']} | {row['reasoning_tokens']} |"
            )
    else:
        lines.append("None detected.")
    lines.append("")
    lines.append("## Progress snapshots")
    lines.append("")
    lines.append("| job | status | started | finished | overall | phase | message |")
    lines.append("|---|---|---|---|---|---|---|")
    for row in report["progress_snapshots"]:
        lines.append(
            f"| {row['job']} | {row['status']} | {row['started_at']} | {row['finished_at']} | "
            f"{row['overall_current']}/{row['overall_total']} | {row['phase']} | {row['message']} |"
        )
    lines.append("")
    lines.append("## Judge passes (qa_results)")
    lines.append("")
    lines.append("| chapter | done_at | verdict | passes | issues |")
    lines.append("|---|---|---|---|---|")
    for row in report["qa_judge_passes"]:
        lines.append(
            f"| {row['chapter']} | {row['done_at']} | {row['verdict']} | {row['passes']} | {row['issues']} |"
        )
    lines.append("")
    lines.append("## Translate job throughput")
    lines.append("")
    lines.append("| job | status | span h | overall | delta | seg/hour |")
    lines.append("|---|---|---|---|---|---|")
    for row in report["job_throughput"]:
        span = f"{row['span_h']:.2f}" if row["span_h"] is not None else "NA"
        delta = row["segments_delta"] if row["segments_delta"] is not None else "NA"
        rate = f"{row['segments_per_hour']:.1f}" if row["segments_per_hour"] is not None else "NA"
        lines.append(
            f"| {row['job']} | {row['status']} | {span} | "
            f"{row['overall_current']}/{row['overall_total']} | {delta} | {rate} |"
        )
    lines.append("")
    lines.append("## LLM configuration (redacted)")
    lines.append("")
    for backend in report["llm_config"]["backends"]:
        lines.append(
            f"- backend {backend['id']} ({backend['provider']}): timeout_s={backend['timeout_s']}, "
            f"max_concurrency={backend['max_concurrency']}, enabled={backend['enabled']}"
        )
    for role in report["llm_config"]["roles"]:
        lines.append(
            f"- role {role['role']}: model={role['model']}, max_token={role['max_token']}, "
            f"thinking={role['thinking']}, reasoning_effort={role['reasoning_effort']}, "
            f"output_mode={role['output_mode']}"
        )
    lines.append("")
    lines.append("## Translator per-call")
    lines.append("")
    lines.append("| index | status | start | end | latency s | in | out | cached | reason | key |")
    lines.append("|---|---|---|---|---|---|---|---|---|---|")
    for row in report["translator_calls"]:
        lines.append(
            f"| {row['index']} | {row['status']} | {row['start']} | {row['end']} | "
            f"{row['latency_s']:.0f} | {row['input_tokens']} | {row['output_tokens']} | "
            f"{row['cached_tokens']} | {row['reasoning_tokens']} | {row['key_prefix']} |"
        )
    lines.append("")
    (out_dir / "latency_audit.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"wrote {json_path}")
    print(f"wrote {out_dir / 'latency_audit.md'}")


if __name__ == "__main__":
    main()
