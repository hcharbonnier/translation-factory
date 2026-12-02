"""Campagne d'ablation deterministe sur les etats documentes (sans juge, sans LLM).

Les etats et SHAs viennent de ``docs/plan.md`` section 7. Le script ne lance
aucun pipeline, aucun appel LLM et aucun juge : il lit uniquement des bases
SQLite archivees en lecture seule, fige les metriques deterministes deja
persistees, et compare les etats **sur les segments communs**.

Un etat sans base archivee est marque ``NOT AVAILABLE`` avec la preuve
consultee. Une base dont les manifestes de run ne portent pas le SHA de l'etat
est marquee ``PARTIAL`` : les mesures sont reelles, l'attribution au SHA n'est
pas prouvee.

Usage :

    uv run python scripts/eval_ablation_campaign.py \
        --archive-dir /chemin/archive --head-db /chemin/pilot.db \
        --output-dir artifacts/ablations --date 2026-12-02
"""

from __future__ import annotations

import argparse
import json
import os
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from factory.evaluation.ablation import collect_snapshot, compare_snapshots

REPO_ROOT = Path(__file__).resolve().parents[1]

#: Etats documentes (docs/plan.md section 7 "Etats compares").
DOCUMENTED_STATES: tuple[dict[str, str], ...] = (
    {
        "state": "0",
        "label": "baseline-0-pre-qualite",
        "sha": "bc03800727d1c38afd45b95da97aaa8e83ce996f",
        "date": "2026-10-26",
        "db_file": "",
        "documented": "Code: oui (aucune mesure)",
    },
    {
        "state": "1",
        "label": "pilote-J2",
        "sha": "5e47c5c1d3b1c03dfcd99e160f47037b3ab5c2c1",
        "date": "2026-10-30",
        "db_file": "pilot-j1-20261029.db",
        "documented": "mesures: non (example/ et archive/pilot-j1-20261029.db)",
    },
    {
        "state": "J3",
        "label": "J3",
        "sha": "691e6f77a9861dfc290a787af488c6a9c3b9ddbe",
        "date": "2026-11-04",
        "db_file": "pilot-j3-20261104.db",
        "documented": "mesures: non (example/ et archive/pilot-j3-20261104.db)",
    },
    {
        "state": "J4",
        "label": "J4",
        "sha": "e874792267ba6768d2ddcdab4e2724942b1bac70",
        "date": "2026-11-04",
        "db_file": "",
        "documented": "mesures: non (donnees hors depot)",
    },
    {
        "state": "J5",
        "label": "J5",
        "sha": "e296ef60cdded6e7f647245e6c958f8b105a84a4",
        "date": "2026-11-05",
        "db_file": "",
        "documented": "mesures: non (donnees hors depot)",
    },
    {
        "state": "J6",
        "label": "J6",
        "sha": "9460705af3c8456a935b3d58071ca256751a54bc",
        "date": "2026-11-05",
        "db_file": "",
        "documented": "mesures: non (donnees hors depot)",
    },
    {
        "state": "J7",
        "label": "J7",
        "sha": "ff0318973d4685ca6479581fd4967a9ae71b7d71",
        "date": "2026-11-06",
        "db_file": "",
        "documented": "mesures: non (donnees hors depot)",
    },
    {
        "state": "J8",
        "label": "J8",
        "sha": "7378347397763a6758963fa91e600b241652b4c0",
        "date": "2026-11-06",
        "db_file": "",
        "documented": "mesures: non (donnees hors depot)",
    },
    {
        "state": "2",
        "label": "HEAD-apres-J8",
        "sha": "a8c887506b66f133dd2a702e617d7c2f2299324a",
        "date": "2026-12-02",
        "db_file": "<head>",
        "documented": "Code: oui (identique a 08e8bea)",
    },
)


@dataclass(frozen=True)
class ResolvedState:
    state: str
    label: str
    sha: str
    date: str
    documented: str
    db_path: Path | None
    availability: str
    attribution: str


def _resolve(args: argparse.Namespace) -> list[ResolvedState]:
    archive = Path(args.archive_dir) if args.archive_dir else REPO_ROOT / "archive"
    head_db = Path(args.head_db) if args.head_db else REPO_ROOT / "pilot.db"
    resolved: list[ResolvedState] = []
    for spec in DOCUMENTED_STATES:
        db_file = spec["db_file"]
        if db_file == "<head>":
            db_path = head_db if head_db.exists() else None
        elif db_file:
            candidate = archive / db_file
            db_path = candidate if candidate.exists() else None
        else:
            db_path = None

        if db_path is None:
            availability = "NOT AVAILABLE"
            if not db_file:
                attribution = (
                    f"{spec['documented']} - aucune base ni artefact de run "
                    "retrouve dans archive/ ou a la racine du depot"
                )
            else:
                attribution = f"{spec['documented']} - fichier absent : {db_file}"
        else:
            availability = "PARTIAL"
            attribution = (
                f"base presente ({db_path.name}) ; l'attribution au SHA {spec['sha'][:12]} "
                "reste a prouver par les manifestes de run"
            )
        resolved.append(
            ResolvedState(
                state=spec["state"],
                label=spec["label"],
                sha=spec["sha"],
                date=spec["date"],
                documented=spec["documented"],
                db_path=db_path,
                availability=availability,
                attribution=attribution,
            )
        )
    return resolved


def _run_manifests(snapshot: dict[str, Any]) -> list[str]:
    commits = sorted(
        {
            str(run.get("git_commit"))
            for run in snapshot["runs"]
            if run.get("git_commit")
        }
    )
    return commits


def _attribution_note(state: ResolvedState, snapshot: dict[str, Any]) -> str:
    commits = _run_manifests(snapshot)
    short_sha = state.sha[:12]
    if not commits:
        return "aucun manifeste de run ne porte de git_commit"
    if state.sha in commits or any(commit.startswith(short_sha) for commit in commits):
        return f"manifeste(s) de run : {', '.join(commits)} (SHA de l'etat present)"
    return (
        f"manifeste(s) de run : {', '.join(commits)} ; "
        f"aucun ne porte le SHA {short_sha}"
    )


def _fmt(value: Any) -> str:
    if value is None:
        return "-"
    if isinstance(value, float):
        return f"{value:.4f}"
    return str(value)


def _fmt_cost(value: float) -> str:
    return f"{value:.6f}"


def _metrics_row(state: ResolvedState, snapshot: dict[str, Any]) -> dict[str, Any]:
    translations = snapshot["translations"]
    ratio = snapshot["length_ratio"]["overall"]
    qa = snapshot["deterministic_qa"]
    usage = snapshot["llm_usage"]
    statuses = translations["by_status"]
    return {
        "state": state.state,
        "label": state.label,
        "sha": state.sha,
        "db": snapshot["db"]["name"],
        "works": snapshot["totals"]["works"],
        "chapters": snapshot["totals"]["chapters"],
        "segments": snapshot["totals"]["segments"],
        "translations": translations["rows"],
        "segment_coverage": translations["segment_coverage"],
        "segments_retried": translations["segments_retried"],
        "attempt_distribution": translations["attempt_distribution"],
        "accepted": statuses.get("accepted", 0),
        "flagged": statuses.get("flagged", 0),
        "superseded": statuses.get("superseded", 0),
        "ratio_median": ratio["median"],
        "ratio_p10": ratio["p10"],
        "ratio_p90": ratio["p90"],
        "qa_rows": qa["rows"],
        "qa_repair": qa["by_verdict"].get("repair", 0),
        "qa_flagged": qa["by_verdict"].get("flagged", 0),
        "llm_calls_non_judge": usage["non_judge"]["calls"],
        "llm_calls_judge": usage["judge"]["calls"],
        "cost_non_judge_usd": usage["non_judge"]["cost_usd"],
        "cost_judge_usd": usage["judge"]["cost_usd"],
        "latency_p95_non_judge": usage["non_judge"]["latency_ms_p95"],
        "errors_non_judge": usage["non_judge"]["errors"],
        "ratio_by_source_language": snapshot["length_ratio"][
            "by_source_language"
        ],
    }


def _render_markdown(
    *,
    date: str,
    states: list[tuple[ResolvedState, dict[str, Any] | None]],
    comparisons: list[dict[str, Any]],
    duplicate_hashes: list[str],
    evidence_note: str = "",
    verification_note: str = "",
) -> str:
    lines: list[str] = []
    lines.append(f"# Ablation deterministe - {date}")
    lines.append("")
    lines.append(
        "Campagne non-juge : aucune requete LLM, aucun juge, aucune re-traduction, "
        "aucun nouveau corpus. Les valeurs viennent uniquement des bases SQLite "
        "archivees, lues en lecture seule."
    )
    lines.append("")
    lines.append("## Matrice des etats")
    lines.append("")
    lines.append(
        "| Etat | SHA | Base | Disponibilite | Attribution / preuve | "
        "Chapitres | Segments | Traductions | Couverture | "
        "Reprises (segments attempt>1) |"
    )
    lines.append("|---|---|---|---|---|---:|---:|---:|---:|---:|")
    for state, snapshot in states:
        if snapshot is None:
            lines.append(
                f"| {state.state} | `{state.sha[:12]}` | - | {state.availability} | "
                f"{state.attribution} | - | - | - | - | - |"
            )
        else:
            note = state.attribution + " ; " + _attribution_note(state, snapshot)
            row = _metrics_row(state, snapshot)
            lines.append(
                f"| {state.state} | `{state.sha[:12]}` | {row['db']} | "
                f"{state.availability} | {note} | {row['chapters']} | "
                f"{row['segments']} | {row['translations']} | "
                f"{row['segment_coverage']:.3f} | {row['segments_retried']} |"
            )
    lines.append("")
    if duplicate_hashes:
        lines.append(
            "Bases de contenu identique (meme sha256) : "
            + ", ".join(sorted(duplicate_hashes))
            + ". Elles ne constituent pas deux etats distincts."
        )
        lines.append("")
    lines.append("## Metriques deterministes par etat disponible")
    lines.append("")
    lines.append(
        "| Etat | Statuts accepte/flag/superseded | Ratio median toutes langues "
        "[p10, p90] | QA det. (reparation/flag) | Appels hors juge | "
        "Cout hors juge USD | Appels juge | Cout juge USD | "
        "Latence p95 hors juge ms | Erreurs |"
    )
    lines.append(
        "|---|---|---|---:|---:|---:|---:|---:|---:|---:|"
    )
    for state, snapshot in states:
        if snapshot is None:
            continue
        row = _metrics_row(state, snapshot)
        lines.append(
            f"| {state.state} | {row['accepted']}/{row['flagged']}/{row['superseded']} | "
            f"{_fmt(row['ratio_median'])} [{_fmt(row['ratio_p10'])}, "
            f"{_fmt(row['ratio_p90'])}] | {row['qa_rows']} "
            f"({row['qa_repair']}/{row['qa_flagged']}) | "
            f"{row['llm_calls_non_judge']} | {_fmt_cost(row['cost_non_judge_usd'])} | "
            f"{row['llm_calls_judge']} | {_fmt_cost(row['cost_judge_usd'])} | "
            f"{row['latency_p95_non_judge']} | {row['errors_non_judge']} |"
        )
    lines.append("")
    lines.append(
        "Le cout et la latence sont ceux enregistres dans `llm_calls` pour la base "
        "entiere : les bases accumulent plusieurs runs et ne permettent pas "
        "d'attribuer un cout exact a un SHA sans manifeste de run correspondant. "
        "Le cout du juge est isole ; le cout hors juge exclut le role `judge`."
    )
    lines.append("")
    lines.append("## Controles deterministes par etat")
    lines.append("")
    lines.append(
        "Chaque cellule donne `passes/echecs` sur le dernier resultat deterministe "
        "disponible par traduction ; le nombre de segments fautifs est entre "
        "parentheses."
    )
    lines.append("")
    check_names: list[str] = []
    for _state, snapshot in states:
        if snapshot is None:
            continue
        for entry in snapshot["deterministic_qa"]["checks"]:
            if entry["name"] not in check_names:
                check_names.append(entry["name"])
    check_names.sort()
    lines.append("| Controle | " + " | ".join(
        state.state for state, snapshot in states if snapshot is not None
    ) + " |")
    lines.append("|---|" + "---:|" * len(
        [1 for _state, snapshot in states if snapshot is not None]
    ))
    for name in check_names:
        cells = []
        for _state, snapshot in states:
            if snapshot is None:
                continue
            entry = next(
                (
                    item
                    for item in snapshot["deterministic_qa"]["checks"]
                    if item["name"] == name
                ),
                None,
            )
            if entry is None:
                cells.append("-")
            else:
                cells.append(f"{entry['passed']}/{entry['failed']} ({entry['segments']})")
        lines.append(f"| {name} | " + " | ".join(cells) + " |")
    lines.append("")
    lines.append("## Ratio de longueur par langue source")
    lines.append("")
    lines.append(
        "Les ratios ne se comparent pas entre paires de langues : chaque colonne "
        "est la mediane des segments mesures pour cette langue source."
    )
    lines.append("")
    languages: list[str] = []
    for _state, snapshot in states:
        if snapshot is None:
            continue
        for language in snapshot["length_ratio"]["by_source_language"]:
            if language not in languages:
                languages.append(language)
    lines.append("| Etat | " + " | ".join(languages) + " |")
    lines.append("|---|" + "---:|" * len(languages))
    for state, snapshot in states:
        if snapshot is None:
            continue
        by_language = snapshot["length_ratio"]["by_source_language"]
        cells = []
        for language in languages:
            summary = by_language.get(language)
            cells.append(
                "-"
                if summary is None
                else f"{_fmt(summary['median'])} (n={summary['n']})"
            )
        lines.append(f"| {state.state} | " + " | ".join(cells) + " |")
    lines.append("")
    lines.append("## Comparaisons appariees (memes segments)")
    lines.append("")
    if not comparisons:
        lines.append("Aucune paire comparable : moins de deux etats mesurables.")
    for comparison in comparisons:
        lines.append(
            f"### {comparison['reference']} -> {comparison['candidate']}"
        )
        lines.append("")
        lines.append(
            f"- segments communs : {comparison['common_segments']} ; "
            f"seulement reference : {comparison['only_reference']} ; "
            f"seulement candidat : {comparison['only_candidate']}"
        )
        transitions = ", ".join(
            f"{cell}: {count}"
            for cell, count in comparison["status_transitions"].items()
        )
        lines.append(f"- transitions de statut : {transitions or '-'}")
        ratio = comparison["ratio"]
        lines.append(
            f"- ratio median : {_fmt(ratio['reference']['median'])} -> "
            f"{_fmt(ratio['candidate']['median'])} "
            f"(mediane des deltas appariees {_fmt(ratio['delta_median'])}) "
            f"sur {ratio['n']} segments"
        )
        lines.append(
            f"- sens des deltas appariees : baisse {ratio['lower_count']} / "
            f"hausse {ratio['higher_count']} / egalite {ratio['equal_count']}"
        )
        bounds = ", ".join(
            f"{cell}: {count}"
            for cell, count in comparison["ratio_in_bounds_transitions"].items()
        )
        lines.append(
            "- bornes de ratio (paires calibrees seulement) : " + (bounds or "-")
        )
        lines.append("")
    lines.append("## Limites et provenance")
    lines.append("")
    lines.append(
        "- L'attribution d'une base a un SHA documente reste `PARTIAL` quand aucun "
        "manifeste de run ne porte ce SHA : la mesure est reelle, l'egalite de "
        "l'etat de code ne l'est pas."
    )
    lines.append(
        "- Les statuts `accepted`/`flagged`/`superseded` refletent l'historique "
        "des runs persistes (re-traductions, invalidations, changements de "
        "modele) ; une transition de statut n'est pas a elle seule une mesure de "
        "qualite."
    )
    lines.append(
        "- Le ratio de longueur brut depend de la paire et du type de segment ; "
        "les comparaisons appariees ne valent que sur les segments communs, et les "
        "bornes ne sont evaluees que pour les paires calibrees (zh->fr ici)."
    )
    lines.append(
        "- Les couts non nuls ne concernent que les modeles tarifes par la carte "
        "du SDK ; un cout hors carte ou local reste enregistre a 0 $ (assume), "
        "ce qui ne signifie pas un appel gratuit."
    )
    if duplicate_hashes:
        lines.append(
            "- Les bases listees comme identiques partagent le meme sha256 : elles "
            "ne peuvent pas servir de deux etats independants."
        )
    if evidence_note:
        lines.append(f"- Preuve complementaire : {evidence_note}")
    lines.append("")
    lines.append("## Verification")
    lines.append("")
    if verification_note:
        lines.append(verification_note)
    else:
        lines.append("Aucune note de verification fournie.")
    lines.append("")
    lines.append("## Bloque par le juge et par la depense")
    lines.append("")
    lines.append(
        "Les mesures suivantes ne peuvent pas etre produites sans juge ou sans "
        "nouveaux appels LLM ; elles restent hors de cette campagne :"
    )
    lines.append("")
    lines.append(
        "- score MQM humain et accord humain/juge (kappa) par etat et par paire ;"
    )
    lines.append(
        "- precision/rappel des defauts par controle (FP/FN), QE neuronale et "
        "verdict de qualite de traduction ;"
    )
    lines.append(
        "- cout de reference d'un etat non archive : il faudrait re-traduire "
        "l'etat avec des appels LLM (bloque sur depense)."
    )
    lines.append("")
    lines.append("## Reproduction")
    lines.append("")
    lines.append("```sh")
    lines.append(
        "uv run python scripts/eval_ablation_campaign.py \\\n"
        "  --archive-dir <repo>/archive --head-db <repo>/pilot.db \\\n"
        f"  --output-dir artifacts/ablations --date {date}"
    )
    lines.append("```")
    lines.append("")
    lines.append(
        "Chaque instantane est aussi ecrit separement sous "
        "`artifacts/ablations/snapshots/<etat>.json`."
    )
    lines.append("")
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--archive-dir",
        default=os.environ.get("FACTORY_ABLATION_ARCHIVE_DIR"),
        help="repertoire des bases archivees (defaut: <repo>/archive)",
    )
    parser.add_argument(
        "--head-db",
        default=os.environ.get("FACTORY_DB_PATH"),
        help="base de l'etat HEAD (defaut: <repo>/pilot.db)",
    )
    parser.add_argument(
        "--output-dir",
        default=str(REPO_ROOT / "artifacts/ablations"),
        help="repertoire de sortie (sous artifacts/)",
    )
    parser.add_argument(
        "--date",
        default=datetime.now(UTC).strftime("%Y-%m-%d"),
        help="date du rapport (YYYY-MM-DD)",
    )
    parser.add_argument(
        "--evidence-note",
        default="",
        help="preuve complementaire a citer dans le rapport (emplacements verifies)",
    )
    parser.add_argument(
        "--verification-note",
        default="",
        help="resume de verification (tests, lint, typecheck) a citer dans le rapport",
    )
    args = parser.parse_args()

    output_dir = Path(args.output_dir)
    snapshots_dir = output_dir / "snapshots"
    output_dir.mkdir(parents=True, exist_ok=True)
    snapshots_dir.mkdir(parents=True, exist_ok=True)

    states = _resolve(args)
    measured: list[tuple[ResolvedState, dict[str, Any] | None]] = []
    for state in states:
        if state.db_path is None:
            measured.append((state, None))
            continue
        snapshot = collect_snapshot(
            state.db_path, label=state.label, state_sha=state.sha
        )
        snapshot["campaign_state"] = state.state
        (snapshots_dir / f"{state.state}.json").write_text(
            json.dumps(snapshot, ensure_ascii=True, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
            newline="\n",
        )
        measured.append((state, snapshot))

    snapshots = [snapshot for _state, snapshot in measured if snapshot is not None]
    hashes: dict[str, list[str]] = {}
    for snapshot in snapshots:
        hashes.setdefault(snapshot["db"]["sha256"], []).append(snapshot["label"])
    duplicate_hashes = [
        f"{'/'.join(labels)} ({digest[:12]})"
        for digest, labels in sorted(hashes.items())
        if len(labels) > 1
    ]

    comparisons: list[dict[str, Any]] = []
    for index in range(len(snapshots) - 1):
        comparisons.append(compare_snapshots(snapshots[index], snapshots[index + 1]))

    campaign = {
        "schema": "ablation-campaign",
        "schema_version": 1,
        "date": args.date,
        "scope": "non-judge, deterministic, persisted databases only",
        "states": [
            {
                "state": state.state,
                "label": state.label,
                "sha": state.sha,
                "date": state.date,
                "availability": state.availability,
                "attribution": state.attribution,
                "db": None if snapshot is None else snapshot["db"],
                "metrics": None if snapshot is None else _metrics_row(state, snapshot),
            }
            for state, snapshot in measured
        ],
        "comparisons": comparisons,
        "judge_blocked": [
            "MQM human score and human/judge kappa per state",
            "FP/FN per deterministic control, QE and translation quality verdict",
            "cost of a non-archived state (requires new LLM calls)",
        ],
        "duplicate_databases": duplicate_hashes,
        "evidence_note": args.evidence_note,
        "verification_note": args.verification_note,
    }
    (output_dir / f"{args.date}-deterministic-ablation.json").write_text(
        json.dumps(campaign, ensure_ascii=True, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    (output_dir / f"{args.date}-deterministic-ablation.md").write_text(
        _render_markdown(
            date=args.date,
            states=measured,
            comparisons=comparisons,
            duplicate_hashes=duplicate_hashes,
            evidence_note=args.evidence_note,
            verification_note=args.verification_note,
        ),
        encoding="utf-8",
        newline="\n",
    )
    available = [state.label for state, snapshot in measured if snapshot is not None]
    missing = [state.label for state, snapshot in measured if snapshot is None]
    print(f"measured: {', '.join(available) or '-'}")
    print(f"not available: {', '.join(missing) or '-'}")
    print(f"wrote {output_dir / f'{args.date}-deterministic-ablation.md'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
