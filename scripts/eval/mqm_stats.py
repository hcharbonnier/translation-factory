"""CLI de statistiques de scores MQM (sans LLM, sans reseau).

Compare deux systemes apparies par `item_id` : IC bootstrap des moyennes,
comparaison appariee, tailles d'effet, test du signe et test de permutation,
plus la stratification `is_witness`.

Usage :

    uv run python scripts/eval/mqm_stats.py \
        --scores artifacts/annotations/scores.jsonl \
        --system-a baseline --system-b candidate \
        --output artifacts/mqm-stats/report.json

Format d'entree JSONL : `item_id`, `system`, `score`, `is_witness` optionnel.
Le rapport est ecrit en JSON (clefs triees, ASCII, LF) et resume sur stdout.
Aucune entree n'est modifiee.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from factory.evaluation.interannotator import (
    DEFAULT_ALPHA,
    DEFAULT_PERMUTATIONS,
    DEFAULT_REPLICATES,
    DEFAULT_SEED,
    ScoreError,
    format_scores,
    load_scores,
    mqm_score_report,
)

REPO_ROOT = Path(__file__).resolve().parents[2]


def _positive_int(text: str) -> int:
    try:
        value = int(text)
    except ValueError as error:
        raise argparse.ArgumentTypeError(f"entier attendu : {text!r}") from error
    if value < 1:
        raise argparse.ArgumentTypeError("valeur >= 1 attendue")
    return value


def _probability(text: str) -> float:
    try:
        value = float(text)
    except ValueError as error:
        raise argparse.ArgumentTypeError(f"nombre attendu : {text!r}") from error
    if not 0.0 < value < 1.0:
        raise argparse.ArgumentTypeError("alpha attendu dans (0, 1)")
    return value


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scores", type=Path, required=True, help="scores JSONL")
    parser.add_argument("--system-a", required=True, help="systeme de reference")
    parser.add_argument("--system-b", required=True, help="systeme candidat")
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED, help="graine fixe")
    parser.add_argument(
        "--replicates",
        type=_positive_int,
        default=DEFAULT_REPLICATES,
        help="replicats bootstrap (>= 1)",
    )
    parser.add_argument(
        "--alpha",
        type=_probability,
        default=DEFAULT_ALPHA,
        help="risque bilateral (defaut 0.05)",
    )
    parser.add_argument(
        "--permutations",
        type=_positive_int,
        default=DEFAULT_PERMUTATIONS,
        help="permutations de signe (>= 1)",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=None,
        help="rapport JSON a ecrire (sinon stdout seulement)",
    )
    args = parser.parse_args(argv)

    try:
        if not args.scores.exists():
            raise FileNotFoundError(f"fichier introuvable : {args.scores}")
        rows = load_scores(args.scores)
        report = mqm_score_report(
            rows,
            system_a=args.system_a,
            system_b=args.system_b,
            seed=args.seed,
            replicates=args.replicates,
            alpha=args.alpha,
            permutations=args.permutations,
        )
    except (ScoreError, OSError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    print(format_scores(report))
    if args.output is not None:
        payload = {
            "schema": "mqm-stats",
            "schema_version": 1,
            "seed": args.seed,
            "replicates": args.replicates,
            "alpha": args.alpha,
            "permutations": args.permutations,
            "inputs": {"scores": str(args.scores)},
            "report": report.to_dict(),
        }
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(
            json.dumps(payload, ensure_ascii=True, indent=1, sort_keys=True) + "\n",
            encoding="utf-8",
            newline="\n",
        )
        print(f"report: {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
