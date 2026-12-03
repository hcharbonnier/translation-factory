"""Audit externe des metriques du panel de juges, sans LLM (lecture seule).

Usage :
    python scripts/audit_judge_metrics.py
    python scripts/audit_judge_metrics.py --annotations artifacts/annotations \
        --thresholds artifacts/annotations/zh-fr.thresholds.json \
        --out-dir artifacts/audit --seed 20261203 --replicates 2000

Le script ne modifie ni seuils, ni configuration du juge, ni donnees de
production. Les sorties (JSON + Markdown) vont sous `artifacts/audit/` et ne
contiennent que des compteurs, identifiants, SHAs et agregats.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC = REPO_ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from factory.evaluation import judge_audit  # noqa: E402


def _default_databases(repo_root: Path) -> list[Path]:
    candidates = [repo_root / "pilot.db"]
    archive = repo_root / "archive"
    if archive.exists():
        candidates.extend(sorted(archive.glob("pilot-*.db")))
    return [path for path in candidates if path.exists()]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Audit independant (sans LLM) des metriques du panel de juges."
    )
    parser.add_argument(
        "--annotations",
        type=Path,
        default=REPO_ROOT / "artifacts" / "annotations",
        help="repertoire des lignes brutes dev/test (defaut : artifacts/annotations)",
    )
    parser.add_argument("--pair", default="zh-fr", help="paire de langues (defaut : zh-fr)")
    parser.add_argument(
        "--thresholds",
        type=Path,
        default=None,
        help="ThresholdSet JSON (defaut : <annotations>/<pair>.thresholds.json)",
    )
    parser.add_argument(
        "--db",
        action="append",
        type=Path,
        default=None,
        help="base SQLite a inventorier en lecture seule (repetable)",
    )
    parser.add_argument(
        "--out-dir",
        type=Path,
        default=REPO_ROOT / "artifacts" / "audit",
        help="repertoire de sortie (defaut : artifacts/audit)",
    )
    parser.add_argument(
        "--reported-panel",
        default="gpt-6.1-sol",
        help="panel de reference documente (alias : deepseek, gemini, gpt)",
    )
    parser.add_argument("--seed", type=int, default=20261203, help="graine bootstrap")
    parser.add_argument(
        "--replicates", type=int, default=2000, help="replicats bootstrap (defaut : 2000)"
    )
    parser.add_argument("--date", default=None, help="date du rapport (AAAA-MM-JJ)")
    parser.add_argument(
        "--no-injection",
        action="store_true",
        help="ne pas executer la validation par injection deterministe",
    )
    args = parser.parse_args(argv)

    annotation_dir: Path = args.annotations
    thresholds: Path = args.thresholds or annotation_dir / f"{args.pair}.thresholds.json"
    if not annotation_dir.exists():
        parser.error(f"repertoire d'annotations introuvable : {annotation_dir}")
    if not thresholds.exists():
        parser.error(f"ThresholdSet introuvable : {thresholds}")
    databases = args.db if args.db else _default_databases(REPO_ROOT)
    databases = [path for path in databases if path.exists()]

    import json

    artifact = json.loads(thresholds.read_text(encoding="utf-8"))
    panel = judge_audit.load_panel(annotation_dir, pair=args.pair)
    report = judge_audit.build_report(
        panel,
        artifact=artifact,
        reported_panel=args.reported_panel,
        db_paths=databases,
        replicates=args.replicates,
        seed=args.seed,
        run_injection=not args.no_injection,
    )
    report["seed"] = args.seed
    report["replicates"] = args.replicates
    json_path, markdown_path = judge_audit.write_report(report, args.out_dir, date=args.date)

    verdict = report.get("verdict")
    verdict = verdict if isinstance(verdict, dict) else {}
    comparisons = report.get("comparisons")
    comparisons = comparisons if isinstance(comparisons, list) else []
    discrepancies = [
        item for item in comparisons if isinstance(item, dict) and item.get("status") == "DISCREPANCY"
    ]
    print(f"rapport JSON     : {json_path}")
    print(f"rapport Markdown : {markdown_path}")
    print(f"arithmetique reproductible : {verdict.get('arithmetic_reproducible')}")
    print(f"donnees/labels sains       : {verdict.get('data_labels_sound')}")
    print(f"comparaisons               : {len(comparisons)} (discrepances : {len(discrepancies)})")
    for item in discrepancies:
        print(
            f"  DISCREPANCE {item.get('metric')} : reporte={item.get('reported')} "
            f"recalcul={item.get('computed')} delta={item.get('delta')}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
