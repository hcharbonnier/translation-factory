"""CLI d'ablation appariee deterministe (sans reseau, sans LLM).

Compare deux etats archives JSON sur les memes IDs de segment et ecrit un
rapport machine-readable (JSON) et un resume court (markdown).

Usage :

    uv run python scripts/eval/paired_ablation.py \
        --reference archive/j3.json --candidate archive/head.json \
        --output-dir artifacts/paired-ablation --name j3-vs-head

Le format d'entree est decrit dans ``factory/evaluation/paired_ablation.py``.
Aucun etat n'est modifie ; le script ne lit que les deux fichiers fournis.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from factory.evaluation.paired_ablation import (
    DEFAULT_MIN_PAIRS,
    DEFAULT_POWER,
    DEFAULT_REPLICATES,
    DEFAULT_SEED,
    compare_states,
    load_state,
    write_outputs,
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


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--reference", required=True, help="etat de reference (JSON)")
    parser.add_argument("--candidate", required=True, help="etat candidat (JSON)")
    parser.add_argument(
        "--output-dir",
        default=str(REPO_ROOT / "artifacts/paired-ablation"),
        help="repertoire de sortie (defaut: artifacts/paired-ablation)",
    )
    parser.add_argument(
        "--name",
        default="paired-ablation",
        help="nom de base des fichiers de sortie (nom de fichier simple)",
    )
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED, help="graine fixe")
    parser.add_argument(
        "--replicates",
        type=_positive_int,
        default=DEFAULT_REPLICATES,
        help="replicats bootstrap apparies (>= 1)",
    )
    parser.add_argument(
        "--min-pairs",
        type=_positive_int,
        default=DEFAULT_MIN_PAIRS,
        help="nombre minimal de paires pour un verdict (>= 1)",
    )
    parser.add_argument(
        "--reference-label", default=None, help="libelle de la reference (sinon le JSON)"
    )
    parser.add_argument(
        "--candidate-label", default=None, help="libelle du candidat (sinon le JSON)"
    )
    parser.add_argument(
        "--reference-commit", default=None, help="commit de la reference (sinon le JSON)"
    )
    parser.add_argument(
        "--candidate-commit", default=None, help="commit du candidat (sinon le JSON)"
    )
    parser.add_argument(
        "--harness-commit", default=None, help="commit du harnais, consigne au manifeste"
    )
    args = parser.parse_args(argv)

    try:
        reference = load_state(
            args.reference,
            role="reference",
            label=args.reference_label,
            git_commit=args.reference_commit,
        )
        candidate = load_state(
            args.candidate,
            role="candidate",
            label=args.candidate_label,
            git_commit=args.candidate_commit,
        )
        report = compare_states(
            reference,
            candidate,
            seed=args.seed,
            replicates=args.replicates,
            min_pairs=args.min_pairs,
            power=DEFAULT_POWER,
            harness_git_commit=args.harness_commit,
        )
        json_path, markdown_path = write_outputs(report, args.output_dir, name=args.name)
    except (OSError, ValueError) as error:
        parser.error(str(error))
    coverage = report["coverage"]
    print(
        f"segments communs: {coverage['common_segments']} "
        f"(reference seule: {coverage['only_reference_count']}, "
        f"candidat seul: {coverage['only_candidate_count']})"
    )
    for metric in report["metrics"]:
        print(
            f"{metric['metric']}: n={metric['n_pairs']} "
            f"delta={metric['delta']['mean']} "
            f"IC95=[{metric['ci95']['low']}, {metric['ci95']['high']}] "
            f"MDE={metric['mde']} verdict={metric['verdict']}"
        )
    print(f"wrote {json_path}")
    print(f"wrote {markdown_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
