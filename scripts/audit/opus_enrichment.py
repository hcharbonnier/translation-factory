"""Expand the Opus 5.5 reference gold from 60 to up to 100 cases (offline audit).

The first 60 cases were adjudicated blind by Claude Opus 5.5 in unit
`eval-judge-opus-adjudication`.  This script builds a second blind packet for
the 40 held-out cases of the 100-case judge panel, so the same model can be run
on them with the same protocol.  A second command combines the frozen 60-case
answers with the new 40-case answers and recomputes the judge, arm and Kimi
metrics against the expanded Opus gold.

No network call, no production write, no model registration, no pipeline
change.  The packet contains source and candidate text only; the answer key is
confidential and stays under the gitignored artifacts directory.  Reports keep
identifiers, labels and metrics, never story text.

Commands:
- `build`: build the blind held-out packet and its answer key.
- `score-expanded`: combine 60 + 40 answers and recompute the metrics.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
from collections import Counter
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from scripts.audit.judge_second_rater import (
    SEED,
    Pop,
    enrich_population,
    load_population,
    major_verdict,
    read_jsonl,
)
from scripts.audit.opus_reference_metrics import (
    ARMS,
    CLASSES,
    MAJOR_CLASSES,
    _by_split,
    _capacity_gate,
    _compare,
    _ece,
    _ece_ci,
    _highest_severity,
    _issue_list,
    _load_arm_records,
    _localization,
    _major,
    _opus_class,
    _severity,
)

MODEL = "anthropic/claude-opus-5.5"
FAMILY = "Anthropic"
BATCH_SIZE = 4
CAP_USD = 20.0
WINDOW_SIZE = 4
HELD_PREFIX = "H"
SEVERITY_ORDER = ("none", "cosmetic", "minor", "major", "critical")


class EnrichmentError(RuntimeError):
    """Input, packet or scoring inconsistency."""


def utcnow() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def write_json(path: Path, data: Mapping[str, Any]) -> None:
    path.write_text(
        json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
        newline="\n",
    )


def _rank(segment_id: str) -> str:
    return sha256_text(f"{SEED}:enrichment:{segment_id}")


def _load_titles(db_path: Path) -> list[tuple[str, str]]:
    connection = sqlite3.connect(f"file:{db_path.as_posix()}?mode=ro", uri=True)
    try:
        chapter_titles = [
            str(row[0])
            for row in connection.execute("select title from chapters")
            if row[0]
        ]
        work_titles = [
            str(row[0])
            for row in connection.execute("select title from works")
            if row[0]
        ]
    finally:
        connection.close()
    pairs = [(title, "TITRE_03") for title in chapter_titles]
    pairs += [(title, "TITRE_OEUVRE") for title in work_titles]
    return sorted(
        (pair for pair in pairs if len(pair[0]) >= 4),
        key=lambda p: len(p[0]),
        reverse=True,
    )


def _redact(text: str, titles: Sequence[tuple[str, str]]) -> str:
    value = text
    for title, placeholder in titles:
        value = value.replace(title, placeholder)
    return value


def _case_payload(item: Pop, titles: Sequence[tuple[str, str]]) -> dict[str, Any]:
    issues = [
        {
            "category": str(issue.get("category")),
            "severity": str(issue.get("severity")),
        }
        for issue in item.judge_issues
        if issue.get("category") and issue.get("severity")
    ]
    return {
        "segment_id": item.segment_id,
        "work_id": item.work_id,
        "chapter_index": item.chapter_index,
        "split": item.split,
        "segment_type": item.segment_type,
        "decision_type": item.decision_type,
        "judge_decision": item.judge_decision,
        "judge_major": major_verdict(item.judge_issues, item.judge_checks),
        "judge_confidence": item.judge_confidence,
        "judge_issue_count": len(issues),
        "judge_issues": issues,
        "proxy_full": item.human_full,
        "proxy_major": item.human_major,
        "source_chars": len(item.source),
        "target_chars": len(item.target),
        "source": _redact(item.source, titles),
        "target": _redact(item.target, titles),
    }


def _packet_text(
    windows: Sequence[Sequence[tuple[str, dict[str, Any]]]],
) -> str:
    lines = [
        "# Packet d'arbitrage aveugle - cas retenus (MQM v5)",
        "",
        "- Version : 1.0",
        f"- Date de generation : {utcnow()}",
        (
            f"- Cas a arbitrer : {sum(len(window) for window in windows)} segments, "
            f"regroupes en {len(windows)} lots de contexte"
        ),
        "",
        "> **Aveuglement.** Ce packet ne contient aucun verdict automatique, aucun label",
        "> de reference, aucune identite de modele, aucun titre d'oeuvre ou de chapitre,",
        "> ni aucune reponse attendue. Ne pas ouvrir la cle de correction avant la fin.",
        "",
        "## 1. Objet",
        "",
        "Vous arbitrez des segments traduits du chinois simplifie vers le francais.",
        "Chaque case `Hxxx` est un segment a arbitrer. Les cases sont regroupees en",
        "petits lots ; evaluez chaque case independamment des autres cases du lot.",
        "",
        "Certains textes contiennent `TITRE_03` ou `TITRE_OEUVRE` : ce sont des titres",
        "masques pour l'aveuglement. Ne les traitez pas comme des erreurs de traduction ;",
        "jugez le reste du segment.",
        "",
        "Pour chaque case `Hxxx`, repondez aux cinq points du formulaire :",
        "",
        "1. **Defaut majeur present ?** oui / non.",
        "2. **Severite la plus haute** : critical / major / minor / cosmetic / none.",
        "3. **Localisation** : le segment est la case elle-meme ; indiquez la categorie",
        "   MQM (accuracy, terminology, fluency, style, locale_convention, audience).",
        "4. **Decision** : accept / flag / repair.",
        "5. **Commentaire** (optionnel) : justification courte, en francais.",
        "",
        "Regle de decision :",
        "",
        "- `repair` : au moins un defaut `critical` ou `major`.",
        "- `flag` : pas de defaut majeur, mais au moins un defaut `minor` utile a signaler.",
        "- `accept` : aucun defaut, ou seulement du `cosmetic`.",
        "",
        "## 2. Grille MQM v5 - definitions operationnelles",
        "",
        "- `accuracy` (fidelite du sens) : contresens ou sens inverse ; information de la",
        "  source **omise** ; information **ajoutee** absente de la source ; reference",
        "  fausse (personnage, lieu ou objet confondus) ; temporalite ou causalite",
        "  deplacees.",
        "- `terminology` (decisions de la bible) : terme dont la traduction est **decidee**",
        "  dans la bible et non respectee ; nom propre divergent de la decision retenue ;",
        "  variante d'alias non autorisee. Ni le registre ni les marques d'adresse",
        "  n'appartiennent a cet axe (voir `style`).",
        "- `fluency` (qualite de la langue cible) : calque syntaxique du chinois ; phrase",
        "  maladroite, ambigue ou inachevee ; rythme casse ; repetition involontaire ;",
        "  faute de langue.",
        "- `style` (voix, ton, registre) : registre inadapte au contexte ou au guide de",
        "  style ; marques d'adresse (tutoiement, vouvoiement, honorifiques) contraires a",
        "  la matrice d'appel ou a la scene ; voix incoherente d'un segment a l'autre ;",
        "  ton decale.",
        "- `locale_convention` (conventions du francais) : ponctuation des dialogues,",
        "  guillemets, formats de nombres et de dates, majuscules - les conventions de la",
        "  langue cible, pas celles de la source.",
        "- `audience` (adequation au lecteur vise) : passage rendu opaque pour le lecteur",
        "  cible (reference culturelle laissee sans traitement) ; explicitation poussee a",
        "  l'exces ; ton adresse au mauvais public.",
        "",
        "## 3. Bareme de severite",
        "",
        "Le niveau suit l'**effet sur le lecteur cible**, pas l'effort de correction.",
        "",
        "- `critical` : le sens est faux ou l'information est fausse. Exemples :",
        "  contresens net ; information inventee absente de la source ; phrase entiere",
        "  omise qui change la comprehension de la scene.",
        "- `major` : defaut manifeste qui degrade la lecture sans renverser le sens.",
        "  Exemples : terme de bible viole sur un nom central ; proposition entiere omise ;",
        "  ajout d'une information non presente ; reference a la mauvaise personne ;",
        "  idiome rendu litteralement quand le sens en souffre ; relation entre personnages",
        "  ou temporalite deplacee.",
        "- `minor` : defaut leger et localise. Exemples : calque syntaxique genant ;",
        "  maladresse ou repetition ; marques d'adresse legerement decalees ; ponctuation",
        "  de dialogue incoherente.",
        "- `cosmetic` : negligeable, sans effet sur la lecture. Exemples : variante",
        "  stylistique equivalente ; choix de ponctuation interchangeable ; typographie",
        "  imparfaite sans ambiguite.",
        "",
        "## 4. Ne pas signaler",
        "",
        "- l'adaptation idiomatique justifiee (expression figee rendue par son equivalent",
        "  cible, meme si les mots different) ;",
        "- la variation de registre voulue par le guide de style ou par la scene ;",
        "- l'explicitation legitime (sous-entendu rendu lisible, sans ajout d'information) ;",
        "- le deplacement de ponctuation ou la reorganisation de phrase propre au francais,",
        "  quand le sens est preserve ;",
        "- les choix deja tranches par la bible (forme conservee assumee, translitteration).",
        "",
        "Un doute sincere sur un point de ce type : ne le signalez pas.",
        "",
        "## 5. Localisation",
        "",
        "- Un defaut = une case `Hxxx` et une seule categorie MQM.",
        "- Le segment est deja identifie par la case ; ne creez pas d'identifiant.",
        "",
        "## 6. Comment remplir",
        "",
        "Valeurs autorisees :",
        "",
        "- `major_defect` : `yes` ou `no`.",
        "- `severity` : `critical`, `major`, `minor`, `cosmetic`, `none`.",
        "- `category` : `accuracy`, `terminology`, `fluency`, `style`,",
        "  `locale_convention`, `audience`, `none`.",
        "- `decision` : `accept`, `flag`, `repair`.",
        "",
        "Ne laissez aucune case vide. Si vous hesitez, choisissez la severite la plus",
        "basse qui vous parait defendable et expliquez le doute dans le commentaire.",
        "",
        "---",
        "",
    ]
    for index, window in enumerate(windows, start=1):
        ids = [case_id for case_id, _case in window]
        lines.append(f"## Fenetre W{index:02d}")
        lines.append("")
        lines.append(
            "Cases a arbitrer dans cette fenetre : " + ", ".join(f"`{x}`" for x in ids)
        )
        lines.append("")
        lines.append("### Source (fenetre)")
        lines.append("")
        lines.append("````text")
        for case_id, case in window:
            segment_type = str(case.get("segment_type") or "contexte")
            lines.append(f"[{case_id}|{segment_type}] {case['source']}")
        lines.append("````")
        lines.append("")
        lines.append("### Traduction candidate (fenetre)")
        lines.append("")
        lines.append("````text")
        for case_id, case in window:
            lines.append(f"[{case_id}] {case['target']}")
        lines.append("````")
        lines.append("")
        lines.append("### Formulaires")
        lines.append("")
        for case_id, _case in window:
            lines.append(f"#### {case_id}")
            lines.append("")
            lines.append("- Defaut majeur present ? `[ ] oui` `[ ] non`")
            lines.append(
                "- Severite la plus haute : `[ ] critical` `[ ] major` `[ ] minor` "
                "`[ ] cosmetic` `[ ] none`"
            )
            lines.append(
                "- Localisation : segment "
                + f"`{case_id}`"
                + " ; categorie : `[ ] accuracy` `[ ] terminology` `[ ] fluency` "
                "`[ ] style` `[ ] locale_convention` `[ ] audience` `[ ] none`"
            )
            lines.append("- Decision : `[ ] accept` `[ ] flag` `[ ] repair`")
            lines.append("- Commentaire (optionnel) :")
            lines.append("")
        lines.append("---")
        lines.append("")
    return "\n".join(lines) + "\n"


def _instructions_text(n_cases: int, n_windows: int) -> str:
    return f"""# Instructions d'arbitrage aveugle - cas retenus

- Unite : eval-judge-opus-enrichment
- Packet : `packet.md`
- Cle de correction : `heldout-answer-key.json` (confidentielle, ne pas montrer a l'annotateur)
- Reponses : formulaire du packet ou CSV `responses-template.csv`

## Pre-enregistrement

- Population : 40 segments retenus du panel de 100 du 2026-12-03, hors echantillon
  de 60 deja arbitre.
- Selection : tous les cas retenus, sans sous-echantillonnage.
- Aveuglement : aucun verdict automatique, aucun label de reference, aucune
  identite de modele, aucun titre d'oeuvre ou de chapitre, aucune reponse
  attendue ne figure dans `packet.md`.
- Unite d'arbitrage : le segment. Chaque case `Hxxx` correspond a un segment.
- Passe unique : une seule annotation par cas.
- Perimetre : arbitrage aveugle ; aucune modification du code, de la base ou de
  la production.
- Date de gel : {utcnow()}. Toute modification ulterieure du packet doit etre
  versionnee et signalee.

## Procedure

1. Lire `packet.md` sections 1 a 5.
2. Pour chaque lot, lire la source et la traduction candidate.
3. Pour chaque case `Hxxx`, remplir les cinq champs du formulaire.
4. Ne pas ouvrir `heldout-answer-key.json` avant la fin.
5. Enregistrer les reponses sans changer les identifiants.

## Format de reponses

```csv
audit_id,major_defect,severity,category,decision,comment
H061,yes,major,accuracy,repair,"Exemple de commentaire"
```

Valeurs autorisees :

- `major_defect` : `yes`, `no`
- `severity` : `critical`, `major`, `minor`, `cosmetic`, `none`
- `category` : `accuracy`, `terminology`, `fluency`, `style`,
  `locale_convention`, `audience`, `none`
- `decision` : `accept`, `flag`, `repair`

Regle de decision :

- `repair` si `major_defect=yes` ou `severity` dans `critical`/`major`.
- `flag` si pas de defaut majeur mais au moins un `minor`.
- `accept` si `none` ou `cosmetic` seulement.

## Limites

- L'arbitre n'est pas une verite absolue ; c'est la reference de ce lot.
- Le packet ne montre que le segment cible, sans fenetre de contexte elargie.
- Aucun texte brut ne doit etre copie dans un fichier versionne.
- Nombre de cas : {n_cases} ; nombre de lots : {n_windows}.
"""


def build(args: argparse.Namespace) -> dict[str, Any]:
    annotations = Path(args.annotations)
    db_path = Path(args.db)
    sample_path = Path(args.sample)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)

    sample_rows = read_jsonl(sample_path)
    sample_ids = {str(row["segment_id"]) for row in sample_rows}
    if len(sample_ids) != 60:
        raise EnrichmentError(f"expected 60 sample ids, got {len(sample_ids)}")

    population = load_population(annotations)
    enrich_population(population, db_path)
    if len(population) != 100:
        raise EnrichmentError(f"expected 100 population cases, got {len(population)}")

    held = [item for item in population if item.segment_id not in sample_ids]
    if len(held) != 40:
        raise EnrichmentError(f"expected 40 held-out cases, got {len(held)}")
    if any(not item.source.strip() or not item.target.strip() for item in held):
        raise EnrichmentError("held-out case with empty source or target")

    titles = _load_titles(db_path)
    ordered = sorted(held, key=lambda item: _rank(item.segment_id))
    mapping = {
        item.segment_id: f"{HELD_PREFIX}{61 + index:03d}"
        for index, item in enumerate(ordered)
    }
    cases: dict[str, dict[str, Any]] = {}
    for item in ordered:
        case = _case_payload(item, titles)
        case_id = mapping[item.segment_id]
        cases[case_id] = case

    window_rows: list[list[tuple[str, dict[str, Any]]]] = []
    ordered_cases = [
        (mapping[item.segment_id], cases[mapping[item.segment_id]]) for item in ordered
    ]
    for start in range(0, len(ordered_cases), WINDOW_SIZE):
        window_rows.append(ordered_cases[start : start + WINDOW_SIZE])

    packet_path = out / "packet.md"
    packet_path.write_text(_packet_text(window_rows), encoding="utf-8", newline="\n")

    key_cases: dict[str, dict[str, Any]] = {}
    for case_id, case in cases.items():
        key_cases[case_id] = {
            key: value for key, value in case.items() if key not in ("source", "target")
        }
        key_cases[case_id]["held_out"] = True
    key = {
        "CONFIDENTIAL": True,
        "warning": "Ne pas montrer a l'annotateur. Ne pas ouvrir avant la fin des reponses.",
        "created_at": utcnow(),
        "seed": SEED,
        "n_cases": len(key_cases),
        "id_rule": "H ids = sha256('20261203:enrichment:<segment_id>') rank, sorted ascending, offset 60.",
        "cases": key_cases,
    }
    key_path = out / "heldout-answer-key.json"
    write_json(key_path, key)

    instructions_path = out / "instructions.md"
    instructions_path.write_text(
        _instructions_text(len(cases), len(window_rows)), encoding="utf-8", newline="\n"
    )

    counts: dict[str, Any] = {
        "n_cases": len(cases),
        "n_windows": len(window_rows),
        "window_sizes": dict(
            sorted(Counter(len(window) for window in window_rows).items())
        ),
        "split": dict(Counter(case["split"] for case in cases.values())),
        "work_id": dict(Counter(case["work_id"] for case in cases.values())),
        "segment_type": dict(Counter(case["segment_type"] for case in cases.values())),
        "decision_type": dict(
            Counter(case["decision_type"] for case in cases.values())
        ),
        "judge_decision": dict(
            Counter(case["judge_decision"] for case in cases.values())
        ),
        "judge_major": dict(Counter(case["judge_major"] for case in cases.values())),
        "proxy_full": dict(Counter(case["proxy_full"] for case in cases.values())),
        "proxy_major": dict(Counter(case["proxy_major"] for case in cases.values())),
        "system_excluded_from_kimi": sum(
            1 for case in cases.values() if case["decision_type"] == "system"
        ),
    }
    summary = {
        "created_at": utcnow(),
        **counts,
        "source_population": str(annotations),
        "source_sample": str(sample_path),
        "source_db": str(db_path),
        "note": "Counts only; no raw text, no work/chapter titles in this summary.",
    }
    write_json(out / "summary.json", summary)
    summary_md = [
        "# Dated summary - held-out packet",
        "",
        f"- Created: {summary['created_at']}",
        f"- Cases: {counts['n_cases']}",
        f"- Windows: {counts['n_windows']} (sizes {counts['window_sizes']})",
        f"- Split: {counts['split']}",
        f"- Work: {counts['work_id']}",
        f"- Decision type: {counts['decision_type']}",
        f"- Judge major: {counts['judge_major']}",
        f"- Proxy major: {counts['proxy_major']}",
        f"- System cases (excluded from Kimi population): {counts['system_excluded_from_kimi']}",
        "",
        "## Handling",
        "",
        "- `packet.md` is the only file shown to the adjudicator.",
        "- `heldout-answer-key.json` is confidential and used only for scoring.",
        "- All files stay under the gitignored `artifacts/audit/2026-12-04-opus-enrichment/`.",
    ]
    (out / "summary.md").write_text(
        "\n".join(summary_md) + "\n", encoding="utf-8", newline="\n"
    )

    manifest: dict[str, Any] = {
        "created_at": summary["created_at"],
        "unit": "eval-judge-opus-enrichment",
        "seed": SEED,
        "files": {
            name: {"bytes": path.stat().st_size, "sha256": sha256_file(path)}
            for name, path in {
                "packet.md": packet_path,
                "heldout-answer-key.json": key_path,
                "instructions.md": instructions_path,
                "summary.json": out / "summary.json",
                "summary.md": out / "summary.md",
            }.items()
        },
        "note": "Gitignored artifacts; do not commit raw text.",
    }
    write_json(out / "MANIFEST.json", manifest)
    return {
        "n_cases": len(cases),
        "n_windows": len(window_rows),
        "packet_sha256": manifest["files"]["packet.md"]["sha256"],
        "answer_key_sha256": manifest["files"]["heldout-answer-key.json"]["sha256"],
        "counts": counts,
    }


def _load_key(path: Path) -> dict[str, dict[str, Any]]:
    data = json.loads(path.read_text(encoding="utf-8"))
    cases = data.get("cases")
    if not isinstance(cases, dict):
        raise EnrichmentError(f"{path}: no cases object")
    return {str(case_id): dict(case) for case_id, case in cases.items()}


def _load_answers(path: Path) -> dict[str, dict[str, str]]:
    answers: dict[str, dict[str, str]] = {}
    for row in read_jsonl(path):
        for answer in row.get("answers") or []:
            case_id = str(answer["id"])
            if case_id in answers:
                raise EnrichmentError(f"duplicate Opus answer for {case_id}")
            answers[case_id] = {
                "id": case_id,
                "major_defect": str(answer["major_defect"]),
                "severity": str(answer["severity"]),
                "category": str(answer["category"]),
                "decision": str(answer["decision"]),
                "comment": str(answer.get("comment") or ""),
            }
    return answers


def _row(
    case_id: str,
    case: Mapping[str, Any],
    answer: Mapping[str, str],
    *,
    arm_records: Mapping[int, Mapping[str, Mapping[str, Any]]],
    has_kimi: bool,
) -> dict[str, Any]:
    segment_id = str(case["segment_id"])
    opus_class = _opus_class(str(answer["decision"]))
    opus_issues: list[dict[str, str]] = []
    if opus_class in ("flagged", "repair") and answer.get("category") != "none":
        opus_issues.append(
            {
                "segment_id": segment_id,
                "category": str(answer["category"]),
                "severity": str(answer["severity"]),
            }
        )
    judge_issues = _issue_list(case, "judge_issues")
    row: dict[str, Any] = {
        "case_id": case_id,
        "segment_id": segment_id,
        "split": str(case["split"]),
        "work_id": str(case["work_id"]),
        "segment_type": case.get("segment_type"),
        "decision_type": case.get("decision_type"),
        "held_out": bool(case.get("held_out")),
        "opus_decision": str(answer["decision"]),
        "opus_class": opus_class,
        "opus_major": _major(str(answer["decision"])),
        "opus_severity": str(answer["severity"]),
        "opus_category": str(answer["category"]),
        "opus_issues": opus_issues,
        "opus_accepted": opus_class == "accepted",
        "proxy_full": str(case["proxy_full"]),
        "proxy_class": str(case["proxy_full"]),
        "proxy_major": str(case["proxy_major"]),
        "judge_class": str(case["judge_decision"]),
        "judge_major": str(case["judge_major"]),
        "judge_issues": judge_issues,
        "judge_severity": _highest_severity(judge_issues),
        "judge_confidence": float(case["judge_confidence"]),
    }
    if has_kimi:
        kimi_issues = _issue_list(case, "kimi_issues")
        row.update(
            {
                "kimi_class": str(case["kimi_e6"]),
                "kimi_major": str(case["kimi_major"]),
                "kimi_operational": str(case["kimi_decision"]),
                "kimi_issues": kimi_issues,
                "kimi_severity": _highest_severity(kimi_issues),
                "kimi_confidence": float(case["kimi_confidence"]),
            }
        )
    for arm in ARMS:
        record = arm_records.get(arm, {}).get(segment_id)
        if record is None:
            continue
        row[f"arm{arm}_class"] = str(record["judge_e6"])
        row[f"arm{arm}_class_semantic"] = str(record["judge_e6_semantic"])
        row[f"arm{arm}_major"] = str(record["judge_major"])
        row[f"arm{arm}_major_semantic"] = str(record["judge_major_semantic"])
        row[f"arm{arm}_issues"] = list(record["judge_issues"])
        row[f"arm{arm}_severity"] = _highest_severity(record["judge_issues"])
        row[f"arm{arm}_confidence"] = float(record["judge_confidence"])
    for prefix in ("judge", "kimi", *(f"arm{arm}" for arm in ARMS)):
        if f"{prefix}_class" in row:
            row[f"{prefix}_correct"] = row[f"{prefix}_class"] == opus_class
    return row


def _predictor_block(
    rows: Sequence[Mapping[str, Any]],
    prefix: str,
    *,
    include_semantic: bool,
    has_confidence: bool = True,
    has_issues: bool = True,
) -> dict[str, Any]:
    major = _compare(rows, "opus_major", f"{prefix}_major", classes=MAJOR_CLASSES)
    three = _compare(rows, "opus_class", f"{prefix}_class", classes=CLASSES)
    test_rows = [row for row in rows if str(row["split"]) == "test"]
    test_major = _compare(
        test_rows, "opus_major", f"{prefix}_major", classes=MAJOR_CLASSES
    )
    block: dict[str, Any] = {
        "n": len(rows),
        "vs_opus": {
            "major_operational": major,
            "three_class_operational": three,
            "by_split_major": _by_split(
                rows,
                "opus_major",
                f"{prefix}_major",
                f"{prefix}_confidence" if has_confidence else None,
                "opus_accepted" if has_confidence else None,
            ),
            "test_only": {
                "major_operational": test_major,
            },
        },
        "vs_proxy": {
            "major_operational": _compare(
                rows, "proxy_major", f"{prefix}_major", classes=MAJOR_CLASSES
            ),
            "three_class_operational": _compare(
                rows, "proxy_full", f"{prefix}_class", classes=CLASSES
            ),
        },
    }
    if has_confidence:
        ece_acceptance = _ece(rows, f"{prefix}_confidence", "opus_accepted")
        ece_correct = _ece(rows, f"{prefix}_confidence", f"{prefix}_correct")
        test_ece = _ece(test_rows, f"{prefix}_confidence", "opus_accepted")
        block["vs_opus"].update(
            {
                "ece_acceptance": ece_acceptance,
                "ece_acceptance_ci": _ece_ci(
                    rows, f"{prefix}_confidence", "opus_accepted"
                ),
                "ece_correct": ece_correct,
                "ece_correct_ci": _ece_ci(
                    rows, f"{prefix}_confidence", f"{prefix}_correct"
                ),
                "capacity_gate": _capacity_gate(major, ece_acceptance),
                "capacity_gate_test_only": _capacity_gate(test_major, test_ece),
            }
        )
        block["vs_opus"]["test_only"]["ece_acceptance"] = test_ece
    else:
        block["vs_opus"].update(
            {
                "ece_acceptance": None,
                "ece_acceptance_ci": None,
                "ece_correct": None,
                "ece_correct_ci": None,
                "capacity_gate": None,
                "capacity_gate_test_only": None,
            }
        )
        block["vs_opus"]["test_only"]["ece_acceptance"] = None
    if has_issues:
        block["vs_opus"]["localization"] = _localization(
            rows, "opus_issues", f"{prefix}_issues"
        )
        block["vs_opus"]["severity"] = _severity(
            rows, "opus_severity", f"{prefix}_severity"
        )
    else:
        block["vs_opus"]["localization"] = None
        block["vs_opus"]["severity"] = None
    if include_semantic:
        block["vs_opus"]["major_semantic"] = _compare(
            rows, "opus_major", f"{prefix}_major_semantic", classes=MAJOR_CLASSES
        )
        block["vs_opus"]["three_class_semantic"] = _compare(
            rows, "opus_class", f"{prefix}_class_semantic", classes=CLASSES
        )
        block["vs_proxy"]["major_semantic"] = _compare(
            rows, "proxy_major", f"{prefix}_major_semantic", classes=MAJOR_CLASSES
        )
        block["vs_proxy"]["three_class_semantic"] = _compare(
            rows, "proxy_full", f"{prefix}_class_semantic", classes=CLASSES
        )
    return block


def _subset(
    rows: Sequence[Mapping[str, Any]], predicate: Any
) -> list[Mapping[str, Any]]:
    return [row for row in rows if predicate(row)]


def _fmt(value: Any) -> str:
    if value is None:
        return "n/a"
    if isinstance(value, float):
        return f"{value:.3f}"
    return str(value)


def _fmt_ci(block: Mapping[str, Any], metric: str) -> str:
    ci = block.get("ci", {}).get(metric, {})
    low = ci.get("low")
    high = ci.get("high")
    if low is None or high is None:
        return "n/a"
    return f"[{float(low):.3f}, {float(high):.3f}]"


def _summary_md(
    *,
    rows: Sequence[Mapping[str, Any]],
    blocks: Mapping[str, Mapping[str, Any]],
    counts: Mapping[str, Any],
    comparison: Mapping[str, Any],
    generated_at: str,
) -> str:
    full = [row for row in rows]
    overlap = [row for row in rows if row.get("kimi_class")]
    held = [row for row in rows if row["held_out"]]
    eligible = [row for row in rows if str(row.get("decision_type")) != "system"]
    lines = [
        "# Opus 5.5 expanded reference gold - summary",
        "",
        f"- Written: {generated_at}",
        f"- Reference: `{MODEL}` ({FAMILY}), blind adjudication; 60 frozen answers + 40 new answers.",
        f"- Expanded N = {len(full)} ({len(overlap)} with arm/Kimi labels, {len(held)} held-out).",
        f"- Opus classes: {counts['opus']} ; severities: {counts['opus_severity']}.",
        f"- Eligible-only N = {len(eligible)} (6 system cases excluded).",
        "",
        "## Major bar against Opus - expanded (N=100)",
        "",
        "| Predictor | n | accuracy (CI95) | kappa (CI95) | sensitivity | specificity | PPV | NPV | prevalence Opus |",
        "|---|---:|---|---|---:|---:|---:|---:|---:|",
    ]
    for name in ("production_judge", "proxy"):
        block = blocks[name]["full"]["vs_opus"]["major_operational"]
        lines.append(
            "| {name} | {n} | {acc} {acc_ci} | {kappa} {kappa_ci} | {sens} | {spec} | {ppv} | {npv} | {prev} |".format(
                name=name,
                n=block["n"],
                acc=_fmt(block["accuracy"]),
                acc_ci=_fmt_ci(block, "accuracy"),
                kappa=_fmt(block["kappa"]),
                kappa_ci=_fmt_ci(block, "kappa"),
                sens=_fmt(block["binary"].get("sensitivity")),
                spec=_fmt(block["binary"].get("specificity")),
                ppv=_fmt(block["binary"].get("ppv")),
                npv=_fmt(block["binary"].get("npv")),
                prev=_fmt(block["prevalence_gold"]),
            )
        )
    lines += [
        "",
        "### Confusion (expanded, reference Opus)",
        "",
        "| Predictor | TN | FP | FN | TP |",
        "|---|---:|---:|---:|---:|",
    ]
    for name in ("production_judge", "proxy"):
        binary = blocks[name]["full"]["vs_opus"]["major_operational"]["binary"]
        lines.append(
            f"| {name} | {binary['tn']} | {binary['fp']} | {binary['fn']} | {binary['tp']} |"
        )
    lines += [
        "",
        "## 60-case overlap (recomputed, should match the frozen 60-case report)",
        "",
        "| Predictor | n | accuracy (CI95) | kappa (CI95) | sensitivity | specificity | PPV | NPV |",
        "|---|---:|---|---|---:|---:|---:|---:|",
    ]
    for name in ("production_judge", "arm_1", "arm_3", "arm_10", "kimi"):
        block = blocks[name]["overlap"]["vs_opus"]["major_operational"]
        lines.append(
            "| {name} | {n} | {acc} {acc_ci} | {kappa} {kappa_ci} | {sens} | {spec} | {ppv} | {npv} |".format(
                name=name,
                n=block["n"],
                acc=_fmt(block["accuracy"]),
                acc_ci=_fmt_ci(block, "accuracy"),
                kappa=_fmt(block["kappa"]),
                kappa_ci=_fmt_ci(block, "kappa"),
                sens=_fmt(block["binary"].get("sensitivity")),
                spec=_fmt(block["binary"].get("specificity")),
                ppv=_fmt(block["binary"].get("ppv")),
                npv=_fmt(block["binary"].get("npv")),
            )
        )
    lines += [
        "",
        "## Held-out only (N=40; no arm/Kimi labels exist on these cases)",
        "",
        "| Predictor | n | accuracy | kappa | sensitivity | specificity | PPV | NPV |",
        "|---|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for name in ("production_judge", "proxy"):
        block = blocks[name]["held"]["vs_opus"]["major_operational"]
        lines.append(
            "| {name} | {n} | {acc} | {kappa} | {sens} | {spec} | {ppv} | {npv} |".format(
                name=name,
                n=block["n"],
                acc=_fmt(block["accuracy"]),
                kappa=_fmt(block["kappa"]),
                sens=_fmt(block["binary"].get("sensitivity")),
                spec=_fmt(block["binary"].get("specificity")),
                ppv=_fmt(block["binary"].get("ppv")),
                npv=_fmt(block["binary"].get("npv")),
            )
        )
    lines += [
        "",
        "## Three classes against Opus (expanded)",
        "",
        "| Predictor | n | 3-class accuracy | 3-class kappa | accept/flag/repair predicted |",
        "|---|---:|---:|---:|---|",
    ]
    for name in ("production_judge", "proxy"):
        block = blocks[name]["full"]["vs_opus"]["three_class_operational"]
        predicted = blocks[name]["predicted"]
        lines.append(
            f"| {name} | {block['n']} | {_fmt(block['accuracy'])} | {_fmt(block['kappa'])} | "
            f"{predicted.get('accepted', 0)}/{predicted.get('flagged', 0)}/{predicted.get('repair', 0)} |"
        )
    lines += [
        "",
        "## Localization and severity against Opus (expanded)",
        "",
        "| Predictor | exact F1 (P/R) | fuzzy F1 (P/R) | issues Opus/predicted | severity exact | QWK |",
        "|---|---|---|---:|---:|---:|",
    ]
    for name in ("production_judge",):
        loc = blocks[name]["full"]["vs_opus"]["localization"]
        sev = blocks[name]["full"]["vs_opus"]["severity"]
        exact = loc["exact"]
        fuzzy = loc["fuzzy"]
        lines.append(
            "| {name} | {ef1} ({ep}/{er}) | {ff1} ({fp}/{fr}) | {ng}/{np} | {se} | {qwk} |".format(
                name=name,
                ef1=_fmt(exact.get("f1")),
                ep=_fmt(exact.get("precision")),
                er=_fmt(exact.get("recall")),
                ff1=_fmt(fuzzy.get("f1")),
                fp=_fmt(fuzzy.get("precision")),
                fr=_fmt(fuzzy.get("recall")),
                ng=loc["n_gold"],
                np=loc["n_pred"],
                se=_fmt(sev["exact"]),
                qwk=_fmt(sev["qwk"]),
            )
        )
    lines += [
        "",
        "## Calibration and capacity gate",
        "",
        "| Predictor | n | ECE acceptance (CI95) | ECE correct | kappa major | verdict |",
        "|---|---:|---|---:|---:|---|",
    ]
    for name in ("production_judge",):
        block = blocks[name]["full"]["vs_opus"]
        gate = block["capacity_gate"]
        ece = block["ece_acceptance"]["ece"] if block["ece_acceptance"] else None
        ece_correct = block["ece_correct"]["ece"] if block["ece_correct"] else None
        ece_ci = block.get("ece_acceptance_ci") or {}
        ece_ci_text = (
            f"[{_fmt(ece_ci.get('low'))}, {_fmt(ece_ci.get('high'))}]"
            if ece_ci.get("low") is not None
            else "n/a"
        )
        lines.append(
            "| {name} | {n} | {ece} {ci} | {ec} | {kappa} | {verdict} ({reason}) |".format(
                name=name,
                n=block["major_operational"]["n"],
                ece=_fmt(ece),
                ci=ece_ci_text,
                ec=_fmt(ece_correct),
                kappa=_fmt(gate["kappa"]),
                verdict=gate["verdict"],
                reason=gate["reason"],
            )
        )
    for name in ("arm_1", "arm_3", "arm_10", "kimi"):
        block = blocks[name]["overlap"]["vs_opus"]
        gate = block["capacity_gate"]
        ece = block["ece_acceptance"]["ece"] if block["ece_acceptance"] else None
        ece_correct = block["ece_correct"]["ece"] if block["ece_correct"] else None
        lines.append(
            "| {name} (60 overlap) | {n} | {ece} | {ec} | {kappa} | {verdict} ({reason}) |".format(
                name=name,
                n=block["major_operational"]["n"],
                ece=_fmt(ece),
                ec=_fmt(ece_correct),
                kappa=_fmt(gate["kappa"]),
                verdict=gate["verdict"],
                reason=gate["reason"],
            )
        )
    lines += [
        "",
        "## Comparison with the frozen 60-case verdict",
        "",
        (
            f"- Frozen 60-case production judge: kappa {_fmt(comparison['frozen']['kappa'])}, "
            f"ECE {_fmt(comparison['frozen']['ece'])}, "
            f"verdict {comparison['frozen']['verdict']}."
        ),
        (
            f"- Expanded 100-case production judge: kappa {_fmt(comparison['expanded']['kappa'])}, "
            f"ECE {_fmt(comparison['expanded']['ece'])}, "
            f"verdict {comparison['expanded']['verdict']}."
        ),
        f"- Capacity verdict changed: {comparison['changed']}.",
        (
            f"- Added Opus positives (held-out): {comparison['held_out_opus_repairs']} "
            f"(total Opus repairs: {comparison['total_opus_repairs']})."
        ),
        "",
        "## Reading notes",
        "",
        "- Arms 1/3/10 and Kimi were only run on the 60-case sample; they have no labels",
        "  on the 40 held-out cases. Their metrics are therefore reported on the 60",
        "  overlap only, and are not extended by this unit.",
        "- The 6 `system` segments of the panel are included in the expanded N=100; the",
        "  eligible-only N=94 excludes them and is reported in `expanded-metrics.json`.",
        "- Opus is an LLM, not a human; it shares the Anthropic family with the sonnet-5.5",
        "  proxy. The reference designation is an operator decision, not human validation.",
        "",
    ]
    return "\n".join(lines)


def score_expanded(args: argparse.Namespace) -> dict[str, Any]:
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    key_60 = _load_key(Path(args.answer_key_60))
    key_40 = _load_key(Path(args.answer_key_40))
    if set(key_60) & set(key_40):
        raise EnrichmentError("60-case and held-out answer keys overlap")
    answers_60 = _load_answers(Path(args.responses_60))
    answers_40 = _load_answers(Path(args.responses_40))
    answers = {**answers_60, **answers_40}
    cases = {**key_60, **key_40}
    if set(answers) != set(cases):
        missing = sorted(set(cases) - set(answers))
        extra = sorted(set(answers) - set(cases))
        raise EnrichmentError(f"answers/keys mismatch: missing={missing} extra={extra}")

    passes_dir = Path(args.passes_dir)
    sample_rows = read_jsonl(passes_dir / "sample.jsonl")
    sample_by_id = {str(row["segment_id"]): row for row in sample_rows}
    payloads = read_jsonl(passes_dir / "payloads_arms.jsonl")
    arm_records = {
        arm: _load_arm_records(
            arm,
            passes_dir=passes_dir,
            payloads=payloads,
            sample_by_id=sample_by_id,
        )
        for arm in ARMS
    }

    rows: list[dict[str, Any]] = []
    for case_id, case in cases.items():
        has_kimi = "kimi_e6" in case
        rows.append(
            _row(
                case_id,
                case,
                answers[case_id],
                arm_records=arm_records,
                has_kimi=has_kimi,
            )
        )
    if len(rows) != 100:
        raise EnrichmentError(f"expected 100 rows, got {len(rows)}")

    full = rows
    overlap = [row for row in rows if row.get("kimi_class")]
    held = [row for row in rows if row["held_out"]]
    eligible = [row for row in rows if str(row.get("decision_type")) != "system"]
    if len(overlap) != 60:
        raise EnrichmentError(f"expected 60 overlap rows, got {len(overlap)}")
    if len(held) != 40:
        raise EnrichmentError(f"expected 40 held-out rows, got {len(held)}")

    blocks: dict[str, Any] = {}
    for name, prefix, subset_name, subset in (
        ("production_judge", "judge", "full", full),
        ("proxy", "proxy", "full", full),
    ):
        proxy_flags = (
            {"has_confidence": False, "has_issues": False} if name == "proxy" else {}
        )
        blocks[name] = {
            subset_name: _predictor_block(
                subset, prefix, include_semantic=False, **proxy_flags
            ),
            "overlap": _predictor_block(
                overlap, prefix, include_semantic=False, **proxy_flags
            ),
            "held": _predictor_block(
                held, prefix, include_semantic=False, **proxy_flags
            ),
            "eligible": _predictor_block(
                eligible, prefix, include_semantic=False, **proxy_flags
            ),
            "predicted": dict(Counter(str(row[f"{prefix}_class"]) for row in subset)),
        }
    for arm in ARMS:
        prefix = f"arm{arm}"
        blocks[f"arm_{arm}"] = {
            "full": _predictor_block(overlap, prefix, include_semantic=True),
            "overlap": _predictor_block(overlap, prefix, include_semantic=True),
            "held": {"n": 0, "note": "no arm labels on held-out cases"},
            "eligible": _predictor_block(overlap, prefix, include_semantic=True),
            "predicted": dict(Counter(str(row[f"{prefix}_class"]) for row in overlap)),
        }
    blocks["kimi"] = {
        "full": _predictor_block(overlap, "kimi", include_semantic=False),
        "overlap": _predictor_block(overlap, "kimi", include_semantic=False),
        "held": {"n": 0, "note": "no Kimi labels on held-out cases"},
        "eligible": _predictor_block(overlap, "kimi", include_semantic=False),
        "predicted": dict(Counter(str(row["kimi_class"]) for row in overlap)),
    }

    counts: dict[str, Any] = {
        "n": len(full),
        "n_overlap": len(overlap),
        "n_held_out": len(held),
        "n_eligible": len(eligible),
        "n_system": len(full) - len(eligible),
        "opus": dict(Counter(str(row["opus_class"]) for row in full)),
        "opus_severity": dict(Counter(str(row["opus_severity"]) for row in full)),
        "opus_overlap": dict(Counter(str(row["opus_class"]) for row in overlap)),
        "opus_held_out": dict(Counter(str(row["opus_class"]) for row in held)),
        "judge": dict(Counter(str(row["judge_class"]) for row in full)),
        "proxy": dict(Counter(str(row["proxy_full"]) for row in full)),
    }

    frozen_path = Path(args.frozen_metrics)
    frozen = json.loads(frozen_path.read_text(encoding="utf-8"))
    frozen_judge = frozen["predictors"]["production_judge"]["vs_opus"]
    frozen_gate = frozen_judge["capacity_gate"]
    expanded_gate = blocks["production_judge"]["full"]["vs_opus"]["capacity_gate"]
    frozen_ece = (
        frozen_judge["ece_acceptance"]["ece"]
        if frozen_judge.get("ece_acceptance")
        else None
    )
    expanded_ece = (
        blocks["production_judge"]["full"]["vs_opus"]["ece_acceptance"]["ece"]
        if blocks["production_judge"]["full"]["vs_opus"]["ece_acceptance"]
        else None
    )
    held_opus_repairs = sum(1 for row in held if row["opus_major"] == "repair")
    comparison: dict[str, Any] = {
        "frozen": {
            "n": frozen.get("reference", {}).get("n"),
            "kappa": frozen_gate.get("kappa"),
            "ece": frozen_ece,
            "verdict": frozen_gate.get("verdict"),
        },
        "expanded": {
            "n": len(full),
            "kappa": expanded_gate.get("kappa"),
            "ece": expanded_ece,
            "verdict": expanded_gate.get("verdict"),
        },
        "changed": frozen_gate.get("verdict") != expanded_gate.get("verdict"),
        "held_out_opus_repairs": held_opus_repairs,
        "total_opus_repairs": counts["opus"].get("repair", 0),
    }

    input_files = {
        "answer_key_60": Path(args.answer_key_60),
        "answer_key_40": Path(args.answer_key_40),
        "responses_60": Path(args.responses_60),
        "responses_40": Path(args.responses_40),
        "frozen_metrics": frozen_path,
        "sample": passes_dir / "sample.jsonl",
        "payloads_arms": passes_dir / "payloads_arms.jsonl",
        **{f"raw_arm{arm}": passes_dir / f"raw_arm{arm}.jsonl" for arm in ARMS},
    }
    inputs = {
        "paths": {name: str(path) for name, path in input_files.items()},
        "sha256": {name: sha256_file(path) for name, path in input_files.items()},
        "model": MODEL,
        "family": FAMILY,
        "seed": SEED,
        "n_cases": len(rows),
        "n_overlap": len(overlap),
        "n_held_out": len(held),
    }
    metrics: dict[str, Any] = {
        "unit": "eval-judge-opus-enrichment",
        "generated_at": utcnow(),
        "reference": {
            "model": MODEL,
            "family": FAMILY,
            "blind": True,
            "n": len(rows),
            "n_overlap": len(overlap),
            "n_held_out": len(held),
            "n_eligible": len(eligible),
            "n_system": len(full) - len(eligible),
            "repairs": counts["opus"].get("repair", 0),
            "flags": counts["opus"].get("flagged", 0),
            "accepts": counts["opus"].get("accepted", 0),
        },
        "counts": counts,
        "predictors": blocks,
        "comparison_60_vs_100": comparison,
        "inputs": inputs,
        "limitations": [
            "Opus is an LLM adjudicator, not a human.",
            "Opus is Anthropic, the same family as the sonnet-5.5 proxy.",
            "Arms 1/3/10 and Kimi have no labels on the 40 held-out cases; their metrics remain n=60.",
            "The 6 system segments are included in N=100; the eligible-only N=94 is reported separately.",
            "Bootstrap CIs remain wide; point estimates must not be overclaimed.",
            "No new LLM call was made in this scoring step; all inputs are frozen artifacts.",
        ],
    }
    write_json(out / "expanded-metrics.json", metrics)
    write_json(out / "expanded-comparison.json", comparison)
    write_json(out / "inputs.json", inputs)

    csv_lines = [
        "case_id,segment_id,split,held_out,opus_class,opus_major,opus_severity,opus_category,"
        "proxy_full,proxy_major,judge_class,judge_major,judge_confidence,"
        "kimi_class,kimi_major,kimi_confidence,"
        + ",".join(f"arm{arm}_class,arm{arm}_major,arm{arm}_confidence" for arm in ARMS)
    ]
    for row in rows:
        values = [
            str(row["case_id"]),
            str(row["segment_id"]),
            str(row["split"]),
            str(bool(row["held_out"])).lower(),
            str(row["opus_class"]),
            str(row["opus_major"]),
            str(row["opus_severity"]),
            str(row["opus_category"]),
            str(row["proxy_full"]),
            str(row["proxy_major"]),
            str(row["judge_class"]),
            str(row["judge_major"]),
            f"{row['judge_confidence']:.4f}",
            str(row.get("kimi_class", "")),
            str(row.get("kimi_major", "")),
            f"{row['kimi_confidence']:.4f}" if "kimi_confidence" in row else "",
        ]
        for arm in ARMS:
            values.extend(
                [
                    str(row.get(f"arm{arm}_class", "")),
                    str(row.get(f"arm{arm}_major", "")),
                    f"{row[f'arm{arm}_confidence']:.4f}"
                    if f"arm{arm}_confidence" in row
                    else "",
                ]
            )
        csv_lines.append(",".join(values))
    (out / "expanded-cases.csv").write_text(
        "\n".join(csv_lines) + "\n", encoding="utf-8", newline="\n"
    )

    summary = _summary_md(
        rows=rows,
        blocks=blocks,
        counts=counts,
        comparison=comparison,
        generated_at=metrics["generated_at"],
    )
    (out / "expanded-summary.md").write_text(summary, encoding="utf-8", newline="\n")
    return metrics


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)

    build_parser_ = subparsers.add_parser(
        "build", help="build held-out packet and answer key"
    )
    build_parser_.add_argument("--annotations", required=True)
    build_parser_.add_argument("--db", required=True)
    build_parser_.add_argument("--sample", required=True)
    build_parser_.add_argument("--out", required=True)
    build_parser_.set_defaults(func=build)

    score_parser = subparsers.add_parser(
        "score-expanded", help="combine 60 + 40 and score"
    )
    score_parser.add_argument("--answer-key-60", required=True)
    score_parser.add_argument("--answer-key-40", required=True)
    score_parser.add_argument("--responses-60", required=True)
    score_parser.add_argument("--responses-40", required=True)
    score_parser.add_argument("--passes-dir", required=True)
    score_parser.add_argument("--frozen-metrics", required=True)
    score_parser.add_argument("--out", required=True)
    score_parser.set_defaults(func=score_expanded)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        result = args.func(args)
    except EnrichmentError as exc:
        print(f"ERROR: {exc}")
        return 2
    print(json.dumps(result, ensure_ascii=False, indent=2)[:4000])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
