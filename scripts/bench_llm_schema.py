"""Banc d'essai A/B : effet du schéma JSON (function calling) sur la latence.

Rapport : `docs/rapport.md` (§7).

Trois variantes sur la **même** fenêtre, répétitions entrelacées
(A, B, C, A, B, C…) pour neutraliser la dérive de charge du GPU :

  A = schéma strict complet (`strict_json_schema`) — état actuel du projet ;
  B = schéma simplifié à la main (même information, forme minimale) ;
  C = aucun schéma (`response_format: json_object`) — le prompt décrit la forme.

Ce que le banc mesure (et ce qu'il a donné le 21/10/2026, backend llama.cpp) :
le coût **par token généré** est identique (~19,8 ms/token) dans les trois
variantes ; le schéma réduit la **longueur de la sortie** de 36 % et la
**latence totale** de 36 % — il n'est donc pas un facteur de ralentissement,
mais un facteur de forme, de longueur et de fiabilité.

Usage :
    python scripts/bench_llm_schema.py --model gemma-4-26b-a4b-it --segments 5 --reps 3
    python scripts/bench_llm_schema.py --text "une phrase à traduire"
"""

from __future__ import annotations

import argparse
import json
import os
import statistics
import sys
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from factory.llm.client import thinking_params  # noqa: E402
from factory.llm.roles import RoleConfig  # noqa: E402
from factory.llm.structured import build_tool  # noqa: E402
from factory.models.translation import TranslationOutput  # noqa: E402

SIMPLE_TOOL: dict = {
    "type": "function",
    "function": {
        "name": "translator_output",
        "description": "Sortie structurée",
        "parameters": {
            "type": "object",
            "properties": {
                "translations": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {"id": {"type": "string"}, "target": {"type": "string"}},
                        "required": ["id", "target"],
                        "additionalProperties": False,
                    },
                }
            },
            "required": ["translations"],
            "additionalProperties": False,
        },
    },
}

SYSTEM = (
    "Tu es un traducteur littéraire. Traduis la fenêtre source en français.\n"
    "Les termes de la bible sont OBLIGATOIRES. Pas de texte hors JSON.\n"
    "Sortie : { \"translations\": [ { \"id\": \"<segment_id>\", \"target\": \"<traduction>\" } ] }"
)


def env_value(key: str, default: str = "") -> str:
    """Valeur d'une variable du `.env` du dépôt (jamais journalisée)."""
    env = ROOT / ".env"
    if env.is_file():
        for line in env.read_text(encoding="utf-8", errors="replace").splitlines():
            if line.startswith(f"{key}="):
                return line.split("=", 1)[1].strip()
    return os.environ.get(key, default)


def sample_window(db_url: str, segments: int) -> str:
    """Fenêtre source réelle : les N premiers segments du premier chapitre."""
    import sqlite3

    path = db_url.split("///")[-1]
    if not os.path.isabs(path):
        path = str(ROOT / path)
    con = sqlite3.connect(path)
    con.row_factory = sqlite3.Row
    try:
        row = con.execute(
            'SELECT c.id FROM chapters c WHERE c.id = (SELECT id FROM chapters ORDER BY "index" LIMIT 1)'
        ).fetchone()
        if row is None:
            return ""
        rows = list(
            con.execute(
                'SELECT id, source_text FROM segments WHERE chapter_id=? ORDER BY "index" LIMIT ?',
                (row["id"], segments),
            )
        )
    finally:
        con.close()
    return "\n".join(f"[{r['id']}] {r['source_text']}" for r in rows)


def build_body(variant: str, model: str, user: str, tool: dict) -> dict:
    body: dict = {
        "model": model,
        "messages": [{"role": "system", "content": SYSTEM}, {"role": "user", "content": user}],
        "temperature": 0.2,
        # Mêmes leviers que la production (`thinking_params`) : leviers natifs SDK,
        # l'inférence locale, `reasoning` pour OpenRouter.
        **thinking_params(RoleConfig(model=model, thinking=False)),
    }
    if variant == "A":
        body["tools"] = [tool]
        body["tool_choice"] = {"type": "function", "function": {"name": tool["function"]["name"]}}
    elif variant == "B":
        body["tools"] = [SIMPLE_TOOL]
        body["tool_choice"] = {
            "type": "function",
            "function": {"name": SIMPLE_TOOL["function"]["name"]},
        }
    else:  # C
        body["response_format"] = {"type": "json_object"}
    return body


def call(client: httpx.Client, variant: str, model: str, user: str, tool: dict) -> dict:
    t0 = time.perf_counter()
    try:
        resp = client.post(
            f"{base_url()}/chat/completions", json=build_body(variant, model, user, tool), timeout=900
        )
    except Exception as exc:  # pragma: no cover - réseau
        return {"variant": variant, "ms": round((time.perf_counter() - t0) * 1000), "error": repr(exc)}
    ms = round((time.perf_counter() - t0) * 1000)
    if resp.status_code >= 400:
        return {"variant": variant, "ms": ms, "error": f"HTTP {resp.status_code}: {resp.text[:300]}"}
    data = resp.json()
    usage = data.get("usage") or {}
    message = (data.get("choices") or [{}])[0].get("message") or {}
    calls = message.get("tool_calls") or []
    raw = calls[0]["function"]["arguments"] if calls else (message.get("content") or "")
    count = 0
    try:
        parsed = json.loads(raw) if isinstance(raw, str) else raw
        count = len(parsed.get("translations", []))
    except Exception:
        parsed = None
    return {
        "variant": variant,
        "ms": ms,
        "inp": usage.get("prompt_tokens"),
        "out": usage.get("completion_tokens"),
        "n": count,
    }


def base_url() -> str:
    return env_value("FACTORY_LLM_BASE_URL", "http://127.0.0.1:8080/v1").rstrip("/")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--model", default=env_value("FACTORY_LLM_MODEL", "gemma-4-26b-a4b-it"))
    ap.add_argument("--segments", type=int, default=5)
    ap.add_argument("--reps", type=int, default=3)
    ap.add_argument("--db", default=env_value("FACTORY_DB_URL", "sqlite:///factory.db"))
    ap.add_argument("--text", default="", help="fenêtre source explicite (sinon : tirée de la base)")
    args = ap.parse_args()

    window = args.text or sample_window(args.db, args.segments)
    if not window:
        print("fenêtre source vide : passer --text ou une base exploitable", file=sys.stderr)
        return 2

    user = (
        "== NOYAU DE LA BIBLE (terminologie obligatoire) ==\n- LiYao → LiYao (character)\n\n"
        f"== FENÊTRE SOURCE (à traduire) ==\n{window}\n\n"
        "Traduis la fenêtre source. Réponds UNIQUEMENT en JSON de la forme :\n"
        '{ "translations": [ { "id": "<segment_id>", "target": "<traduction>" } ] }'
    )
    tool = build_tool(TranslationOutput, "translator")

    results: list[dict] = []
    headers = {"Authorization": f"Bearer {env_value('FACTORY_LLM_API_KEY')}"}
    with httpx.Client(headers=headers) as client:
        call(client, "A", args.model, user, tool)  # préchauffage
        for _ in range(args.reps):
            for variant in ("A", "B", "C"):
                row = call(client, variant, args.model, user, tool)
                results.append(row)
                print("  ", row, flush=True)

    print()
    print(f"modèle={args.model}  fenêtre={len(window)} car  reps={args.reps}")
    print(f"{'var':<4}{'médiane ms':>12}{'min ms':>10}{'inp':>8}{'out':>8}{'ms/tok':>9}{'n':>5}")
    for variant in ("A", "B", "C"):
        rows = [r for r in results if r["variant"] == variant and "error" not in r]
        if not rows:
            errors = [r for r in results if r["variant"] == variant and "error" in r]
            print(variant, "ERREUR :", errors[:1])
            continue
        ms = [r["ms"] for r in rows]
        out = rows[0]["out"] or 0
        per_tok = round(statistics.median(ms) / out, 1) if out else 0
        print(
            f"{variant:<4}{statistics.median(ms):>12.0f}{min(ms):>10}{rows[0]['inp'] or 0:>8}"
            f"{out:>8}{per_tok:>9}{rows[0]['n']:>5}"
        )
    print()
    print("Lecture : A/B/C doivent avoir le même « ms/tok » (coût de décodage),")
    print("mais A produit la sortie la plus courte et la latence la plus basse.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
