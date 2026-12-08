"""CLI d'accord inter-annotateurs deterministe (sans LLM, sans reseau).

Deux entrees possibles :

- `--ratings` : un JSONL au format long (`item_id`, `annotator`, `label`,
  `is_witness`) ;
- `--sheet` (repetable) : `annotateur=feuille.jsonl`, une feuille d'annotation
  aveugle remplie par annotateur (`evaluation/annotation.py`).

Usage :

    uv run python scripts/eval/interannotator.py \
        --ratings artifacts/annotations/ratings.jsonl \
        --output artifacts/interannotator/report.json

    uv run python scripts/eval/interannotator.py \
        --sheet alice=artifacts/annotations/w1.alice.jsonl \
        --sheet bob=artifacts/annotations/w1.bob.jsonl \
        --witness

Le rapport est ecrit en JSON (clefs triees, ASCII, LF) et resume sur stdout.
Aucune entree n'est modifiee.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import TYPE_CHECKING

from factory.evaluation.interannotator import (
    DEFAULT_ALPHA,
    DEFAULT_REPLICATES,
    DEFAULT_SEED,
    METHOD_CHOICES,
    AgreementError,
    Rating,
    format_agreement,
    interannotator_agreement,
    load_ratings,
    ratings_from_sheets,
)

if TYPE_CHECKING:
    from factory.evaluation.annotation import SheetRow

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


def _parse_sheet(text: str) -> tuple[str, Path]:
    if "=" in text:
        name, raw_path = text.split("=", 1)
        name = name.strip()
        path = Path(raw_path)
    else:
        path = Path(text)
        name = path.stem
    if not name:
        raise argparse.ArgumentTypeError("nom d'annotateur non vide attendu")
    return name, path


def _load_sheets(pairs: list[tuple[str, Path]]) -> dict[str, list[SheetRow]]:
    from factory.evaluation.annotation import load_sheet

    sheets: dict[str, list[SheetRow]] = {}
    for name, path in pairs:
        if not path.exists():
            raise FileNotFoundError(f"feuille introuvable : {path}")
        if name in sheets:
            raise ValueError(f"annotateur duplique : {name!r}")
        sheets[name] = list(load_sheet(path))
    return sheets


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument(
        "--ratings",
        type=Path,
        help="etiquettes JSONL au format long",
    )
    group.add_argument(
        "--sheet",
        action="append",
        type=_parse_sheet,
        default=None,
        metavar="ANNOTATOR=PATH",
        help="feuille d'annotation remplie (repetable)",
    )
    parser.add_argument(
        "--method",
        choices=METHOD_CHOICES,
        default="auto",
        help="auto (Cohen si 2 annotateurs, sinon Krippendorff)",
    )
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
        "--witness",
        action="store_true",
        help="marquer tous les items comme oeuvre temoin",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=None,
        help="rapport JSON a ecrire (sinon stdout seulement)",
    )
    args = parser.parse_args(argv)

    try:
        inputs: dict[str, object]
        if args.ratings is not None:
            if not args.ratings.exists():
                raise FileNotFoundError(f"fichier introuvable : {args.ratings}")
            ratings = load_ratings(args.ratings)
            if args.witness:
                ratings = [
                    Rating(
                        item_id=rating.item_id,
                        annotator=rating.annotator,
                        label=rating.label,
                        is_witness=True,
                    )
                    for rating in ratings
                ]
            inputs = {"ratings": str(args.ratings)}
        else:
            sheet_pairs = list(args.sheet or [])
            sheets = _load_sheets(sheet_pairs)
            ratings = ratings_from_sheets(sheets, is_witness=args.witness)
            inputs = {
                "sheets": {name: str(path) for name, path in sheet_pairs},
            }
        report = interannotator_agreement(
            ratings,
            method=args.method,
            seed=args.seed,
            replicates=args.replicates,
            alpha=args.alpha,
        )
    except (AgreementError, OSError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    print(format_agreement(report))
    if args.output is not None:
        payload = {
            "schema": "interannotator",
            "schema_version": 1,
            "seed": args.seed,
            "replicates": args.replicates,
            "alpha": args.alpha,
            "inputs": inputs,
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
