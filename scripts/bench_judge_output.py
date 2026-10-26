"""Reproduction du plantage du juge et validation du correctif R0.

Rapport : `docs/rapport.md` (§7, F13).

Constat mesuré : sur ce backend, le modèle juge (`lfm2.5-8b-a1b`) **ne produit
pas de `tool_call`**. Il écrit l'appel d'outil en texte brut, en boucle, et ne
produit jamais de token d'arrêt. Sans `max_tokens`, la génération déroule jusqu'à
saturer le contexte (131 072 tokens) et le serveur répond :

    HTTP 500 — "rpc error: ... Context size has been exceeded."

Le correctif : transporter le **même schéma strict** par
`response_format: {"type": "json_schema", "json_schema": {...}}` au lieu de
`tools` + `tool_choice` — le décodeur guidé du backend impose alors le schéma
et le modèle s'arrête de lui-même.

Usage :
    python scripts/bench_judge_output.py --model lfm2.5-8b-a1b --segments 10
    python scripts/bench_judge_output.py --model gemma-4-26b-a4b-it --segments 88
"""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from factory.llm.client import thinking_params  # noqa: E402
from factory.llm.roles import RoleConfig  # noqa: E402
from factory.llm.structured import build_tool, strict_json_schema  # noqa: E402
from factory.models.qa import JudgeResult  # noqa: E402

PROMPTS = ROOT / "prompts" / "v3"


def env_value(key: str, default: str = "") -> str:
    env = ROOT / ".env"
    if env.is_file():
        for line in env.read_text(encoding="utf-8", errors="replace").splitlines():
            if line.startswith(f"{key}="):
                return line.split("=", 1)[1].strip()
    return os.environ.get(key, default)


def load_window(db_url: str, n_segments: int) -> list[tuple[str, str]]:
    path = db_url.split("///")[-1]
    if not os.path.isabs(path):
        path = str(ROOT / path)
    con = sqlite3.connect(path)
    con.row_factory = sqlite3.Row
    try:
        rows = con.execute(
            'SELECT id, source_text FROM segments WHERE chapter_id=? ORDER BY "index" LIMIT ?',
            ("w001.c0002", n_segments),
        ).fetchall()
    finally:
        con.close()
    return [(r["id"], r["source_text"]) for r in rows]


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--model", default="lfm2.5-8b-a1b")
    ap.add_argument("--segments", type=int, default=10)
    ap.add_argument("--db", default=env_value("FACTORY_DB_URL", "sqlite:///factory.db"))
    ap.add_argument("--base-url", default=env_value("FACTORY_LLM_BASE_URL", "http://127.0.0.1:8080/v1"))
    ap.add_argument("--timeout", type=float, default=1200)
    ap.add_argument(
        "--cases",
        default="ABE",
        help="cas à exécuter : A=tools sans plafond (lent : ~10 min), "
        "B=tools+max_tokens, E=response_format json_schema (correctif R0)",
    )
    args = ap.parse_args()

    srcs = load_window(args.db, args.segments)
    if not srcs:
        print("fenêtre source vide : passer --db ou --segments valides", file=sys.stderr)
        return 2

    judge_prompt = (
        (PROMPTS / "judge.md")
        .read_text(encoding="utf-8")
        .replace("__SOURCE_LANGUAGE__", "anglais")
        .replace("__TARGET_LANGUAGE__", "français")
    )
    window = "\n".join(f"[{sid}] {txt}" for sid, txt in srcs)
    user = (
        "== ENTITÉS PRÉSENTES (terminologie obligatoire) ==\n- LiYao → LiYao (character)\n\n"
        f"== FENÊTRE SOURCE (à traduire) ==\n{window}\n\n"
        f"== TRADUCTION CANDIDATE ==\n{window}\n\n"
        "Angle d'abord l'exactitude du sens (omissions, ajouts, contresens), "
        "puis les autres axes. (passe 1/3)\n\n"
        "Langue de sortie : français.\n\n"
        "Évalue la traduction candidate avec la grille MQM et réponds en JSON."
    )
    tool = build_tool(JudgeResult, "judge")
    schema = strict_json_schema(JudgeResult)
    base = {
        "model": args.model,
        "messages": [{"role": "system", "content": judge_prompt}, {"role": "user", "content": user}],
        "temperature": 0.0,
        # Mêmes leviers que la production (`thinking_params`) : leviers natifs SDK,
        # l'inférence locale, `reasoning` pour OpenRouter.
        **thinking_params(RoleConfig(model=args.model, thinking=False)),
    }
    cases = {
        "A tools + tool_choice (état actuel, sans max_tokens)": {
            **base,
            "tools": [tool],
            "tool_choice": {"type": "function", "function": {"name": tool["function"]["name"]}},
        },
        "B tools + tool_choice + max_tokens=2048": {
            **base,
            "max_tokens": 2048,
            "tools": [tool],
            "tool_choice": {"type": "function", "function": {"name": tool["function"]["name"]}},
        },
        "E response_format json_schema (correctif R0)": {
            **base,
            "response_format": {
                "type": "json_schema",
                "json_schema": {"name": "judge_output", "strict": True, "schema": schema},
            },
        },
    }

    headers = {"Authorization": f"Bearer {env_value('FACTORY_LLM_API_KEY')}"}
    print(f"modèle={args.model} segments={args.segments} base={args.base_url}\n", flush=True)
    with httpx.Client(headers=headers, timeout=args.timeout) as client:
        for label, body in cases.items():
            if label[0] not in args.cases:
                continue
            t0 = time.perf_counter()
            try:
                resp = client.post(f"{args.base_url.rstrip('/')}/chat/completions", json=body)
            except Exception as exc:
                print(f"  {label}\n    → EXCEPTION {exc!r}"[:240], flush=True)
                continue
            ms = round((time.perf_counter() - t0) * 1000)
            if resp.status_code >= 400:
                print(
                    f"  {label}\n    → {ms} ms  HTTP {resp.status_code} : {resp.text[:220]}",
                    flush=True,
                )
                continue
            data = resp.json()
            usage = data.get("usage") or {}
            choice = (data.get("choices") or [{}])[0]
            message = choice.get("message") or {}
            calls = message.get("tool_calls") or []
            raw = calls[0]["function"]["arguments"] if calls else (message.get("content") or "")
            try:
                obj = JudgeResult.model_validate(json.loads(raw))
                verdict = f"VALIDE ({len(obj.issues)} issues, confiance {obj.confidence})"
            except Exception as exc:
                verdict = f"INVALIDE ({str(exc)[:110]})"
            print(
                f"  {label}\n    → {ms} ms  in={usage.get('prompt_tokens')} "
                f"out={usage.get('completion_tokens')}  finish={choice.get('finish_reason')}  "
                f"tool_call={'oui' if calls else 'non'}  {verdict}",
                flush=True,
            )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
