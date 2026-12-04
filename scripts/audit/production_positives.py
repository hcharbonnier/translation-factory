"""Blind case-control audit of production judge positives with Opus 5.5.

The script reads a *copy* of the production SQLite database in read-only mode,
extracts every judge issue localized to a segment, selects judge-flagged
segments and judge-accepted controls, builds a blind packet, calls OpenRouter
with a hard budget cap, and scores the answers against a separate answer key.

Commands:
- ``select``: extract cases, build the blind packet and the answer key, write
  the pre-registered protocol.
- ``prepare``: build blind batches and payloads, project the worst-case cost.
- ``run``: call the model, one attempt per batch, and freeze raw answers.
- ``score``: unblind after the run and compute the case-control metrics.

The script never writes to the production database, never registers a model,
and never sends the answer key to the model.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import random
import sqlite3
import sys
import time
import urllib.error
import urllib.request
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from scripts.audit.judge_second_rater import (
    cohen_kappa,
    confusion_matrix,
    parse_json_object,
)

MODEL = "anthropic/claude-opus-5.5"
PROVIDER = "openrouter"
FAMILY = "Anthropic"
BASE_URL = "https://openrouter.ai/api/v1"
SEED = 20261203
CAP_USD = 20.0
BATCH_SIZE = 4
MAX_TOKEN = 8192
REASONING_EFFORT = "high"
PRICE_INPUT = 0.000004
PRICE_OUTPUT = 0.00002
CONTROL_SEED = 20261203
CONTEXT_RADIUS = 2
LIVE_DB = Path("<remote-workspace>/translation-factory-data/db/factory.db")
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
OPUS_DECISIONS = ("accept", "flag", "repair")
JUDGE_CLASSES = ("accepted", "flagged", "repair")
SEVERITY_RANK = {name: rank for rank, name in enumerate(reversed(SEVERITIES))}

SYSTEM_PROMPT = """Tu es un reevaluateur bilingue independant, specialise dans
l'evaluation de traductions litteraires du chinois simplifie vers le francais.

On te donne des cases a evaluer. Chaque case contient le segment source, sa
traduction candidate, et un petit contexte de segments voisins qui ne doit pas
etre evalue. Tu ne disposes d'aucun verdict automatique, d'aucun label de
reference, d'aucune identite de modele et d'aucune reponse attendue : juge
uniquement le texte fourni.

GRILLE MQM v5 - DEFINITIONS OPERATIONNELLES

accuracy (fidelite du sens) : contresens ou sens inverse ; information de la
source omise ; information ajoutee absente de la source ; reference fausse
(personnage, lieu ou objet confondus) ; temporalite ou causalite deplacees.

terminology (decisions de la bible) : terme dont la traduction est decidee dans
la bible et non respectee ; nom propre divergent de la decision retenue ;
variante d'alias non autorisee. Ni le registre ni les marques d'adresse
n'appartiennent a cet axe (voir style). Si la decision de bible n'est pas
verifiable a partir du texte fourni, ne signale pas de defaut de terminologie.

fluency (qualite de la langue cible) : calque syntaxique du chinois ; phrase
maladroite, ambigue ou inachevee ; rythme casse ; repetition involontaire ;
faute de langue.

style (voix, ton, registre) : registre inadapte au contexte ou au guide de
style ; marques d'adresse (tutoiement, vouvoiement, honorifiques) contraires a
la matrice d'appel ou a la scene ; voix incoherente d'un segment a l'autre ;
ton decale.

locale_convention (conventions du francais) : ponctuation des dialogues,
guillemets, formats de nombres et de dates, majuscules - les conventions de la
langue cible, pas celles de la source.

audience (adequation au lecteur vise) : passage rendu opaque pour le lecteur
cible (reference culturelle laissee sans traitement) ; explicitation poussee a
l'exces ; ton adresse au mauvais public.

BAREME DE SEVERITE (effet sur le lecteur cible, pas l'effort de correction)

critical : le sens est faux ou l'information est fausse. Exemples : contresens
net ; information inventee absente de la source ; phrase entiere omise qui
change la comprehension de la scene.

major : defaut manifeste qui degrade la lecture sans renverser le sens.
Exemples : terme de bible viole sur un nom central ; proposition entiere omise ;
ajout d'une information non presente ; reference a la mauvaise personne ;
temporalite deplacee.

minor : defaut leger et localise. Exemples : calque syntaxique genant ;
maladresse ou repetition ; marques d'adresse legerement decalees ; ponctuation
de dialogue incoherente.

cosmetic : negligeable, sans effet sur la lecture. Exemples : variante
stylistique equivalente ; choix de ponctuation interchangeable ; typographie
imparfaite sans ambiguite.

NE PAS SIGNALER

- l'adaptation idiomatique justifiee (expression figee rendue par son
  equivalent cible, meme si les mots different) ;
- la variation de registre voulue par le guide de style ou par la scene ;
- l'explicitation legitime (sous-entendu rendu lisible, sans ajout
  d'information) ;
- le deplacement de ponctuation ou la reorganisation de phrase propre au
  francais, quand le sens est preserve ;
- les choix deja tranches par la bible (forme conservee assumee,
  translitteration).

Un doute sincere sur un point de ce type : ne le signale pas.

REGLES DE DECISION ET DE LOCALISATION

- Un defaut majeur est present si la severite la plus haute est critical ou
  major.
- decision = repair si un defaut critique ou majeur est present.
- decision = flag si aucun defaut majeur mais au moins un defaut minor
  utile a signaler.
- decision = accept si aucun defaut, ou seulement du cosmetic.
- La localisation est la case elle-meme : une seule categorie MQM par case.
  Si plusieurs defauts de severites differentes coexistent, retiens la
  severite la plus haute et sa categorie, et mentionne les autres dans le
  commentaire.
- Evalue chaque case independamment des autres cases du lot.
- Reponds uniquement avec l'objet JSON conforme au schema, sans texte autour.
"""


class AuditError(RuntimeError):
    """Input, budget or response error."""


def utcnow() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def sha256_file(path: Path) -> str | None:
    if not path.exists():
        return None
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def read_json(path: str | Path) -> Any:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def read_jsonl(path: str | Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for lineno, line in enumerate(
        Path(path).read_text(encoding="utf-8").splitlines(), 1
    ):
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
    out.write_text(
        json.dumps(data, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    return out


def write_jsonl(path: str | Path, rows: Iterable[Mapping[str, Any]]) -> Path:
    out = Path(path)
    out.parent.mkdir(parents=True, exist_ok=True)
    text = "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows)
    out.write_text(text, encoding="utf-8", newline="\n")
    return out


def parse_payload(raw: object) -> dict[str, Any]:
    """Decode a JSON column, tolerating None, bytes and stringified objects."""
    if raw is None:
        return {}
    if isinstance(raw, (bytes, bytearray)):
        raw = raw.decode("utf-8")
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except json.JSONDecodeError:
            return {}
    return raw if isinstance(raw, dict) else {}


def open_ro(path: Path) -> sqlite3.Connection:
    resolved = path.resolve()
    if resolved == LIVE_DB.resolve():
        raise AuditError("refusing the live production DB path; copy it first")
    conn = sqlite3.connect(f"file:{resolved.as_posix()}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    conn.execute("pragma query_only=on")
    return conn


@dataclass(frozen=True)
class TranslationText:
    translation_id: int
    attempt: int
    status: str
    model: str
    texte: str
    source_text: str
    chapter_index: int
    segment_index: int


@dataclass(frozen=True)
class Case:
    opaque_id: str
    segment_id: str
    chapter_index: int
    segment_index: int
    stratum: str
    judge_severity: str
    judge_categories: tuple[str, ...]
    judge_primary_category: str
    judge_qa_ids: tuple[int, ...]
    translation_id: int
    translation_status: str
    translation_model: str
    source_text: str
    target_text: str
    context: tuple[tuple[str, str], ...]


def _severity_rank(value: str) -> int:
    return SEVERITY_RANK.get(value, 0)


def _max_severity(issues: Sequence[Mapping[str, Any]]) -> str:
    if not issues:
        return "none"
    return max(
        (str(issue.get("severity") or "none") for issue in issues), key=_severity_rank
    )


def _primary_category(issues: Sequence[Mapping[str, Any]]) -> str:
    if not issues:
        return "none"
    highest = _max_severity(issues)
    for issue in issues:
        if str(issue.get("severity") or "") == highest:
            return str(issue.get("category") or "none")
    return "none"


def _issue_rows(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute(
        "select q.id qa_id, q.verdict, q.checks, q.judge_model, "
        "t.id anchor_translation_id, t.segment_id anchor_segment_id, "
        "c.[index] chapter_index "
        "from qa_results q "
        "join translations t on t.id = q.translation_id "
        "join segments s on s.id = t.segment_id "
        "join chapters c on c.id = s.chapter_id "
        "where q.kind = 'judge' order by q.id"
    ).fetchall()


def _issue_index(rows: Sequence[sqlite3.Row]) -> tuple[dict[str, dict[str, Any]], int]:
    """Group localized issues by segment, keeping every issue and QA provenance."""
    grouped: dict[str, dict[str, Any]] = {}
    missing_segment = 0
    for row in rows:
        payload = parse_payload(row["checks"])
        issues = payload.get("issues") or []
        if not isinstance(issues, list):
            continue
        for issue in issues:
            if not isinstance(issue, dict):
                continue
            segment_id = issue.get("segment_id")
            if not isinstance(segment_id, str) or not segment_id:
                missing_segment += 1
                continue
            entry = grouped.setdefault(
                segment_id,
                {
                    "issues": [],
                    "qa_ids": [],
                    "anchor_translation_ids": [],
                    "anchor_segment_ids": [],
                },
            )
            entry["issues"].append(
                {
                    "category": str(issue.get("category") or "none"),
                    "severity": str(issue.get("severity") or "none"),
                    "description": str(issue.get("description") or ""),
                    "quote": issue.get("quote"),
                    "needs_confirmation": bool(issue.get("needs_confirmation")),
                    "fallback_severity": issue.get("fallback_severity"),
                }
            )
            if row["qa_id"] not in entry["qa_ids"]:
                entry["qa_ids"].append(int(row["qa_id"]))
            entry["anchor_translation_ids"].append(int(row["anchor_translation_id"]))
            entry["anchor_segment_ids"].append(str(row["anchor_segment_id"]))
    return grouped, missing_segment


def _segment_translations(
    conn: sqlite3.Connection, segment_id: str
) -> list[TranslationText]:
    rows = conn.execute(
        "select t.id, t.attempt, t.status, t.model, t.texte, s.source_text, "
        "c.[index] chapter_index, s.[index] segment_index "
        "from translations t "
        "join segments s on s.id = t.segment_id "
        "join chapters c on c.id = s.chapter_id "
        "where t.segment_id = ? order by t.id",
        (segment_id,),
    ).fetchall()
    return [
        TranslationText(
            translation_id=int(row["id"]),
            attempt=int(row["attempt"]),
            status=str(row["status"]),
            model=str(row["model"] or ""),
            texte=str(row["texte"] or ""),
            source_text=str(row["source_text"] or ""),
            chapter_index=int(row["chapter_index"]),
            segment_index=int(row["segment_index"]),
        )
        for row in rows
    ]


def _choose_translation(
    translations: Sequence[TranslationText],
    *,
    preferred_ids: Sequence[int],
) -> TranslationText | None:
    """Pick the translation the judge actually saw, else the current published row."""
    if not translations:
        return None
    by_id = {item.translation_id: item for item in translations}
    for preferred in preferred_ids:
        if preferred in by_id and by_id[preferred].texte.strip():
            return by_id[preferred]
    current = [
        item
        for item in translations
        if item.status in ("accepted", "flagged") and item.texte.strip()
    ]
    if current:
        return max(current, key=lambda item: item.translation_id)
    with_text = [item for item in translations if item.texte.strip()]
    return max(with_text, key=lambda item: item.translation_id) if with_text else None


def _context(
    conn: sqlite3.Connection,
    *,
    chapter_index: int,
    segment_index: int,
    radius: int = CONTEXT_RADIUS,
) -> tuple[tuple[str, str], ...]:
    rows = conn.execute(
        "select s.id, s.source_text, s.[index] segment_index "
        "from segments s join chapters c on c.id = s.chapter_id "
        "where c.[index] = ? and s.[index] between ? and ? order by s.[index]",
        (chapter_index, segment_index - radius, segment_index + radius),
    ).fetchall()
    pairs: list[tuple[str, str]] = []
    for row in rows:
        if int(row["segment_index"]) == segment_index:
            continue
        translations = _segment_translations(conn, str(row["id"]))
        chosen = _choose_translation(translations, preferred_ids=())
        if chosen is None:
            continue
        pairs.append((chosen.source_text, chosen.texte))
    return tuple(pairs)


def _stratum(issues: Sequence[Mapping[str, Any]]) -> str:
    highest = _max_severity(issues)
    if highest in ("critical", "major"):
        return "severe"
    if highest == "minor":
        return "minor"
    return "exclude"


def _judge_evaluated_segments(rows: Sequence[sqlite3.Row]) -> set[str]:
    evaluated: set[str] = set()
    for row in rows:
        payload = parse_payload(row["checks"])
        for judge_pass in payload.get("passes") or []:
            if not isinstance(judge_pass, dict):
                continue
            for segment_id in judge_pass.get("segment_ids") or []:
                if isinstance(segment_id, str):
                    evaluated.add(segment_id)
    return evaluated


def _select_controls(
    conn: sqlite3.Connection,
    *,
    judge_rows: Sequence[sqlite3.Row],
    issue_segments: set[str],
    evaluated_segments: set[str],
) -> tuple[list[tuple[str, TranslationText]], int]:
    chapters = sorted({int(row["chapter_index"]) for row in judge_rows})
    controls: list[tuple[str, TranslationText]] = []
    skipped = 0
    for chapter in chapters:
        rows = conn.execute(
            "select t.id translation_id, t.attempt, t.status, t.model, t.texte, "
            "s.id segment_id, s.source_text, s.[index] segment_index, c.[index] chapter_index "
            "from translations t join segments s on s.id = t.segment_id "
            "join chapters c on c.id = s.chapter_id "
            "where c.[index] = ? and t.status = 'accepted' "
            "and length(trim(s.source_text)) >= 15 and length(trim(t.texte)) > 0 "
            "order by s.[index]",
            (chapter,),
        ).fetchall()
        candidates = [
            TranslationText(
                translation_id=int(row["translation_id"]),
                attempt=int(row["attempt"]),
                status=str(row["status"]),
                model=str(row["model"] or ""),
                texte=str(row["texte"] or ""),
                source_text=str(row["source_text"] or ""),
                chapter_index=int(row["chapter_index"]),
                segment_index=int(row["segment_index"]),
            )
            for row in rows
            if str(row["segment_id"]) not in issue_segments
            and (not evaluated_segments or str(row["segment_id"]) in evaluated_segments)
        ]
        if not candidates:
            rows = conn.execute(
                "select t.id translation_id, t.attempt, t.status, t.model, t.texte, "
                "s.id segment_id, s.source_text, s.[index] segment_index, "
                "c.[index] chapter_index "
                "from translations t join segments s on s.id = t.segment_id "
                "join chapters c on c.id = s.chapter_id "
                "where c.[index] = ? and t.status = 'accepted' "
                "and length(trim(t.texte)) > 0 order by s.[index]",
                (chapter,),
            ).fetchall()
            candidates = [
                TranslationText(
                    translation_id=int(row["translation_id"]),
                    attempt=int(row["attempt"]),
                    status=str(row["status"]),
                    model=str(row["model"] or ""),
                    texte=str(row["texte"] or ""),
                    source_text=str(row["source_text"] or ""),
                    chapter_index=int(row["chapter_index"]),
                    segment_index=int(row["segment_index"]),
                )
                for row in rows
                if str(row["segment_id"]) not in issue_segments
                and (
                    not evaluated_segments
                    or str(row["segment_id"]) in evaluated_segments
                )
            ]
        if not candidates:
            skipped += 1
            continue
        rng = random.Random(CONTROL_SEED + chapter)
        chosen = rng.choice(candidates)
        controls.append((f"w001.c{chapter:04d}.p{chosen.segment_index:05d}", chosen))
    return controls, skipped


def _case_from_segment(
    conn: sqlite3.Connection,
    *,
    segment_id: str,
    entry: Mapping[str, Any],
    stratum: str,
) -> Case | None:
    translations = _segment_translations(conn, segment_id)
    preferred: list[int] = []
    for anchor_id, anchor_segment in zip(
        entry["anchor_translation_ids"], entry["anchor_segment_ids"], strict=True
    ):
        if anchor_segment == segment_id:
            preferred.append(int(anchor_id))
    chosen = _choose_translation(translations, preferred_ids=preferred)
    if chosen is None:
        return None
    if not chosen.source_text.strip() or not chosen.texte.strip():
        return None
    issues = entry["issues"]
    context = _context(
        conn,
        chapter_index=chosen.chapter_index,
        segment_index=chosen.segment_index,
    )
    return Case(
        opaque_id="",
        segment_id=segment_id,
        chapter_index=chosen.chapter_index,
        segment_index=chosen.segment_index,
        stratum=stratum,
        judge_severity=_max_severity(issues),
        judge_categories=tuple(sorted({str(issue["category"]) for issue in issues})),
        judge_primary_category=_primary_category(issues),
        judge_qa_ids=tuple(int(qa_id) for qa_id in entry["qa_ids"]),
        translation_id=chosen.translation_id,
        translation_status=chosen.status,
        translation_model=chosen.model,
        source_text=chosen.source_text,
        target_text=chosen.texte,
        context=context,
    )


def _case_from_control(
    segment_id: str, translation: TranslationText, context: tuple[tuple[str, str], ...]
) -> Case:
    return Case(
        opaque_id="",
        segment_id=segment_id,
        chapter_index=translation.chapter_index,
        segment_index=translation.segment_index,
        stratum="control",
        judge_severity="none",
        judge_categories=(),
        judge_primary_category="none",
        judge_qa_ids=(),
        translation_id=translation.translation_id,
        translation_status=translation.status,
        translation_model=translation.model,
        source_text=translation.source_text,
        target_text=translation.texte,
        context=context,
    )


def _assign_opaque_ids(cases: Sequence[Case]) -> list[Case]:
    ordered = list(cases)
    random.Random(SEED).shuffle(ordered)
    result: list[Case] = []
    for index, case in enumerate(ordered, 1):
        result.append(
            Case(
                opaque_id=f"C{index:03d}",
                segment_id=case.segment_id,
                chapter_index=case.chapter_index,
                segment_index=case.segment_index,
                stratum=case.stratum,
                judge_severity=case.judge_severity,
                judge_categories=case.judge_categories,
                judge_primary_category=case.judge_primary_category,
                judge_qa_ids=case.judge_qa_ids,
                translation_id=case.translation_id,
                translation_status=case.translation_status,
                translation_model=case.translation_model,
                source_text=case.source_text,
                target_text=case.target_text,
                context=case.context,
            )
        )
    return result


def _packet_document(cases: Sequence[Case]) -> dict[str, Any]:
    return {
        "unit": "eval-judge-production-positives",
        "created_at": utcnow(),
        "instructions": (
            "Evalue uniquement la case listee. Le contexte voisin n'est pas evalue. "
            "Retourne un verdict JSON par case, sans texte autour."
        ),
        "cases": [
            {
                "id": case.opaque_id,
                "context": [
                    {"source": source, "target": target}
                    for source, target in case.context
                ],
                "source": case.source_text,
                "target": case.target_text,
            }
            for case in cases
        ],
    }


def _packet_markdown(cases: Sequence[Case]) -> str:
    lines = [
        "# Blind packet - production judge positives",
        "",
        "Each case contains a source segment, a candidate translation, and a small",
        "non-evaluated context. Evaluate only the marked case.",
        "",
    ]
    for case in cases:
        lines.append(f"## Case {case.opaque_id}")
        if case.context:
            lines.append("Contexte (non evalue) :")
            for source, target in case.context:
                lines.append(f"- SRC: {source}")
                lines.append(f"  TGT: {target}")
        lines.append("Case a evaluer :")
        lines.append(f"- SRC: {case.source_text}")
        lines.append(f"- TGT: {case.target_text}")
        lines.append("")
    return "\n".join(lines)


def _answer_key_document(cases: Sequence[Case]) -> dict[str, Any]:
    return {
        "unit": "eval-judge-production-positives",
        "created_at": utcnow(),
        "cases": {
            case.opaque_id: {
                "segment_id": case.segment_id,
                "chapter_index": case.chapter_index,
                "segment_index": case.segment_index,
                "stratum": case.stratum,
                "judge_severity": case.judge_severity,
                "judge_categories": list(case.judge_categories),
                "judge_primary_category": case.judge_primary_category,
                "judge_qa_ids": list(case.judge_qa_ids),
                "translation_id": case.translation_id,
                "translation_status": case.translation_status,
                "translation_model": case.translation_model,
                "source_sha256": sha256_text(case.source_text),
                "target_sha256": sha256_text(case.target_text),
            }
            for case in cases
        },
    }


def _protocol_document(
    *,
    cases: Sequence[Case],
    db_path: Path,
    db_sha: str | None,
    wal_sha: str | None,
    missing_segment: int,
    unrecoverable: int,
    cosmetic_only: int,
    control_skipped: int,
    issue_rows: int,
) -> str:
    severe = sum(1 for case in cases if case.stratum == "severe")
    minor = sum(1 for case in cases if case.stratum == "minor")
    controls = sum(1 for case in cases if case.stratum == "control")
    batches = (len(cases) + BATCH_SIZE - 1) // BATCH_SIZE
    return f"""# Protocol - production judge positives blind audit

Pre-registered at: {utcnow()}
Unit: eval-judge-production-positives
Branch: eval/judge-production-positives

## Data and provenance

- Source: live SQLite DB copy `{db_path}` (read-only, `mode=ro`,
  `PRAGMA query_only=ON`); the live path is refused by the script.
- DB sha256: `{db_sha}`; WAL sha256: `{wal_sha}`.
- Judge QA rows: {issue_rows}; issues without a `segment_id`: {missing_segment}.
- Recoverable positive segments: {severe + minor}; unrecoverable and excluded:
  {unrecoverable}; cosmetic-only segments excluded: {cosmetic_only}.
- Controls selected: {controls}; chapters without an eligible control:
  {control_skipped}.

## Case-control design (pre-registered)

- N = {len(cases)} cases: {severe + minor} judge-flagged segments
  ({severe} severe = critical/major; {minor} minor-only) and {controls}
  judge-accepted controls (one per chapter, deterministic seed
  {CONTROL_SEED}, accepted status, no judge issue, source length >= 15 when
  available).
- Primary endpoint: PPV of the {severe} severe judge positives, i.e. the
  proportion that Opus also rates critical/major.
- Secondary endpoints: control false-negative rate (Opus critical/major among
  judge-accepted controls), broad PPV over all {severe + minor} judge-flagged
  segments, minor-only severity calibration, category and severity agreement,
  Cohen kappa on the case-control set.
- No prevalence is claimed: the control:positive ratio is fixed by design, not
  sampled from the population.

## Blind packet

- Opaque IDs `C001..C{len(cases):03d}`; source, candidate translation and a
  small non-evaluated context.
- No judge verdict, issue, quote, model identity, work/chapter title, segment
  ID or expected answer is sent. The answer key is separate and never sent.

## Model and calls

- Model: `{MODEL}` via OpenRouter; family {FAMILY}.
- Reasoning effort high; max_tokens {MAX_TOKEN}; seed {SEED}; JSON schema;
  temperature omitted because unsupported.
- Batches of at most {BATCH_SIZE} cases; {batches} batches; one attempt per
  batch; no retry.
- Hard cap {CAP_USD:.2f} USD; the worst-case projection is computed before any
  call and the run refuses to start above the cap.

## Analysis

- Opus severity critical/major = repair; minor = flag; none/cosmetic = accept.
- Primary PPV with Wilson 95% CI; control false-negative rate with Wilson 95%
  CI; exact category/severity agreement; Cohen kappa (binary major and
  three-class decision) on the case-control set.
- False-positive and control false-negative inventories are reported by
  opaque ID, category and severity; raw story text stays in gitignored
  artifacts and is not committed.

## Clean audit path

- No model registration; no production write to `llm_calls`, `qa_results`,
  `translations`, judge, works, jobs, runs or settings.
- Key and temporary files are mode 0600 and removed after the run.
- No secret and no raw story text is committed; artifacts are gitignored.
"""


def select(args: argparse.Namespace) -> dict[str, Any]:
    db_path = Path(args.db)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    os.chmod(out, 0o700)
    conn = open_ro(db_path)
    rows = _issue_rows(conn)
    grouped, missing_segment = _issue_index(rows)
    evaluated = _judge_evaluated_segments(rows)
    issue_segments = set(grouped)

    positives: list[Case] = []
    unrecoverable = 0
    cosmetic_only = 0
    for segment_id, entry in grouped.items():
        stratum = _stratum(entry["issues"])
        if stratum == "exclude":
            cosmetic_only += 1
            continue
        case = _case_from_segment(
            conn, segment_id=segment_id, entry=entry, stratum=stratum
        )
        if case is None:
            unrecoverable += 1
            continue
        positives.append(case)

    controls, control_skipped = _select_controls(
        conn,
        judge_rows=rows,
        issue_segments=issue_segments,
        evaluated_segments=evaluated,
    )
    control_cases: list[Case] = []
    for segment_id, translation in controls:
        context = _context(
            conn,
            chapter_index=translation.chapter_index,
            segment_index=translation.segment_index,
        )
        control_cases.append(_case_from_control(segment_id, translation, context))

    cases = _assign_opaque_ids([*positives, *control_cases])
    packet = _packet_document(cases)
    answer_key = _answer_key_document(cases)
    packet_path = write_json(out / "blind_packet.json", packet)
    write_json(out / "answer_key.json", answer_key)
    (out / "blind_packet.md").write_text(
        _packet_markdown(cases), encoding="utf-8", newline="\n"
    )

    db_sha = sha256_file(db_path)
    wal_sha = sha256_file(Path(f"{db_path}-wal"))
    protocol = _protocol_document(
        cases=cases,
        db_path=db_path,
        db_sha=db_sha,
        wal_sha=wal_sha,
        missing_segment=missing_segment,
        unrecoverable=unrecoverable,
        cosmetic_only=cosmetic_only,
        control_skipped=control_skipped,
        issue_rows=len(rows),
    )
    (out / "protocol.md").write_text(protocol, encoding="utf-8", newline="\n")

    selection = {
        "created_at": utcnow(),
        "unit": "eval-judge-production-positives",
        "db": str(db_path),
        "db_sha256": db_sha,
        "db_wal_sha256": wal_sha,
        "judge_rows": len(rows),
        "issues_without_segment": missing_segment,
        "issue_segments": len(issue_segments),
        "positive_cases": len(positives),
        "severe_cases": sum(1 for case in positives if case.stratum == "severe"),
        "minor_cases": sum(1 for case in positives if case.stratum == "minor"),
        "control_cases": len(control_cases),
        "unrecoverable_positive_segments": unrecoverable,
        "cosmetic_only_excluded": cosmetic_only,
        "control_chapters_skipped": control_skipped,
        "n_cases": len(cases),
        "batch_size": BATCH_SIZE,
        "n_batches": (len(cases) + BATCH_SIZE - 1) // BATCH_SIZE,
        "seed": SEED,
        "control_seed": CONTROL_SEED,
        "model": MODEL,
        "provider": PROVIDER,
        "cap_usd": CAP_USD,
        "packet_sha256": sha256_file(packet_path),
        "protocol_sha256": sha256_file(out / "protocol.md"),
        "answer_key_sha256": sha256_file(out / "answer_key.json"),
    }
    write_json(out / "selection.json", selection)
    print(json.dumps(selection, ensure_ascii=True, indent=2))
    return selection


def _estimate_tokens(messages: Sequence[Mapping[str, str]]) -> int:
    text = "".join(str(message.get("content", "")) for message in messages)
    return max(1, len(text) // 3)


def _projected_cost(messages: Sequence[Mapping[str, str]]) -> float:
    return _estimate_tokens(messages) * PRICE_INPUT + MAX_TOKEN * PRICE_OUTPUT


def _case_block(case: Mapping[str, Any]) -> str:
    lines = [f"### {case['id']}"]
    context = case.get("context") or []
    if context:
        lines.append("Contexte (non evalue) :")
        for pair in context:
            if not isinstance(pair, Mapping):
                continue
            lines.append(f"[ctx] SRC: {pair.get('source', '')}")
            lines.append(f"[ctx] TGT: {pair.get('target', '')}")
    lines.append("Case a evaluer :")
    lines.append(f"[{case['id']}] SRC: {case.get('source', '')}")
    lines.append(f"[{case['id']}] TGT: {case.get('target', '')}")
    return "\n".join(lines)


def build_messages(batch_cases: Sequence[Mapping[str, Any]]) -> list[dict[str, str]]:
    blocks = "\n\n".join(_case_block(case) for case in batch_cases)
    ids = ", ".join(str(case["id"]) for case in batch_cases)
    user = (
        "FENETRE DE CONTEXTE\n\n"
        f"{blocks}\n\n"
        f"CASES A EVALUER : {ids}\n\n"
        "Rends un verdict pour chaque case listee ci-dessus, et seulement pour "
        "celles-la. Le contexte voisin n'est pas evalue. Reponds uniquement avec "
        "l'objet JSON conforme au schema."
    )
    return [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": user},
    ]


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
                    "required": [
                        "id",
                        "major_defect",
                        "severity",
                        "category",
                        "decision",
                        "comment",
                    ],
                    "additionalProperties": False,
                },
            }
        },
        "required": ["cases"],
        "additionalProperties": False,
    }


def validate_answers(
    parsed: Mapping[str, Any], case_ids: Sequence[str]
) -> list[dict[str, str]]:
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
    ordered: list[dict[str, Any]] = []
    for case_id in case_ids:
        item = by_id[case_id]
        major = item["major_defect"] == "yes"
        severe = item["severity"] in ("critical", "major")
        repair = item["decision"] == "repair"
        ordered.append(
            {
                "id": case_id,
                "major_defect": item["major_defect"],
                "severity": item["severity"],
                "category": item["category"],
                "decision": item["decision"],
                "comment": item["comment"],
                "consistent": major == severe == repair,
            }
        )
    return ordered


def prepare(args: argparse.Namespace) -> dict[str, Any]:
    out = Path(args.out)
    packet_path = out / "blind_packet.json"
    protocol_path = out / "protocol.md"
    if not protocol_path.exists():
        raise AuditError("protocol.md is missing; pre-register before preparing calls")
    packet = read_json(packet_path)
    cases = packet.get("cases")
    if not isinstance(cases, list) or not cases:
        raise AuditError("packet has no cases")
    case_ids = [str(case.get("id")) for case in cases]
    if len(set(case_ids)) != len(case_ids):
        raise AuditError("duplicate opaque case ids")
    batches = [
        cases[start : start + BATCH_SIZE] for start in range(0, len(cases), BATCH_SIZE)
    ]
    payloads: list[dict[str, Any]] = []
    batch_rows: list[dict[str, Any]] = []
    total_projection = 0.0
    for index, batch_cases in enumerate(batches, 1):
        batch_ids = [str(case["id"]) for case in batch_cases]
        messages = build_messages(batch_cases)
        schema = build_schema(batch_ids)
        projection = _projected_cost(messages)
        total_projection += projection
        payloads.append(
            {
                "batch_id": f"B{index:02d}",
                "case_ids": batch_ids,
                "messages": messages,
                "schema": schema,
                "projected_input_tokens": _estimate_tokens(messages),
                "projected_worst_case_usd": round(projection, 6),
            }
        )
        batch_rows.append(
            {
                "batch_id": f"B{index:02d}",
                "case_ids": batch_ids,
                "source_sha256": sha256_text(
                    "\n".join(str(case.get("source", "")) for case in batch_cases)
                ),
                "target_sha256": sha256_text(
                    "\n".join(str(case.get("target", "")) for case in batch_cases)
                ),
            }
        )
    if total_projection > args.cap_usd:
        raise AuditError(
            f"projection {total_projection:.2f} USD exceeds cap {args.cap_usd:.2f}; "
            "reduce N or block"
        )
    write_jsonl(out / "payloads.jsonl", payloads)
    write_json(
        out / "batches.json", {"n_batches": len(batch_rows), "batches": batch_rows}
    )
    manifest = {
        "created_at": utcnow(),
        "unit": "eval-judge-production-positives",
        "model": MODEL,
        "provider": PROVIDER,
        "family": FAMILY,
        "seed": SEED,
        "batch_size": BATCH_SIZE,
        "n_cases": len(cases),
        "n_batches": len(batches),
        "cap_usd": args.cap_usd,
        "projected_worst_case_usd": round(total_projection, 6),
        "packet_sha256": sha256_file(packet_path),
        "protocol_sha256": sha256_file(protocol_path),
        "reasoning_effort": REASONING_EFFORT,
        "max_tokens": MAX_TOKEN,
        "temperature": None,
    }
    write_json(out / "manifest.json", manifest)
    print(json.dumps(manifest, ensure_ascii=True, indent=2))
    return manifest


def _post_json(
    url: str, payload: Mapping[str, Any], key: str, timeout: int
) -> dict[str, Any]:
    data = json.dumps(payload).encode("utf-8")
    request = urllib.request.Request(
        url,
        data=data,
        headers={
            "Authorization": f"Bearer {key}",
            "Content-Type": "application/json",
            "HTTP-Referer": "https://localhost/translation-factory-audit",
            "X-Title": "translation-factory-production-positives",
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


def _call_once(*, payload: Mapping[str, Any], key: str, timeout: int) -> dict[str, Any]:
    body = {
        "model": MODEL,
        "messages": payload["messages"],
        "max_tokens": MAX_TOKEN,
        "reasoning": {"effort": REASONING_EFFORT},
        "response_format": {
            "type": "json_schema",
            "json_schema": {
                "name": "opus_production_positives",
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
        value = (
            details.get("reasoning_tokens") if isinstance(details, Mapping) else None
        )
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


def _key_file() -> Path:
    path = Path(os.environ.get("TF_KEY_FILE", "/tmp/tf-positives/key"))
    if not path.exists():
        raise AuditError(f"missing key file {path}")
    mode = path.stat().st_mode & 0o777
    if mode & 0o077:
        raise AuditError(f"key file {path} must be mode 0600, got {oct(mode)}")
    return path


def run(args: argparse.Namespace) -> dict[str, Any]:
    out = Path(args.out)
    payloads = read_jsonl(out / "payloads.jsonl")
    key = _key_file().read_text(encoding="utf-8").strip()
    if not key:
        raise AuditError("empty key file")
    if args.cap_usd <= 0:
        raise AuditError("cap must be positive")
    worst_remaining = sum(
        float(payload["projected_worst_case_usd"]) for payload in payloads
    )
    if worst_remaining > args.cap_usd:
        raise AuditError(
            f"worst-case projection {worst_remaining:.2f} USD exceeds cap {args.cap_usd:.2f}"
        )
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
                f"budget cap would be exceeded: spent {spent:.4f} + worst case "
                f"{float(payload['projected_worst_case_usd']):.4f} > {args.cap_usd:.2f}"
            )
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
                "case_ids": payload["case_ids"],
                "status": "ok",
                "attempts": 1,
                "request": {
                    "model": MODEL,
                    "messages": payload["messages"],
                    "max_tokens": MAX_TOKEN,
                    "reasoning": {"effort": REASONING_EFFORT},
                    "response_format": {
                        "type": "json_schema",
                        "json_schema": {
                            "name": "opus_production_positives",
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
        except AuditError as exc:
            latency_ms = int((time.time() - call_started) * 1000)
            raw_rows.append(
                {
                    "batch_id": payload["batch_id"],
                    "case_ids": payload["case_ids"],
                    "status": "error",
                    "attempts": 1,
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
                    "latency_ms": latency_ms,
                    "created_at": utcnow(),
                    "error": str(exc),
                }
            )
            totals["errors"] += 1
        print(
            f"[{index}/{len(payloads)}] {payload['batch_id']} spent={spent:.4f} USD",
            file=sys.stderr,
        )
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
    (out / "responses.csv").write_text(
        "\n".join(csv_lines) + "\n", encoding="utf-8", newline="\n"
    )
    print(json.dumps(summary, ensure_ascii=True, indent=2))
    if totals["errors"]:
        print(
            f"WARNING: {totals['errors']} batch(es) failed; scoring will report missing cases",
            file=sys.stderr,
        )
    return summary


def _wilson_ci(
    successes: int, total: int, z: float = 1.959963984540054
) -> dict[str, float | None]:
    if total <= 0:
        return {"low": None, "high": None}
    phat = successes / total
    denominator = 1 + z * z / total
    centre = (phat + z * z / (2 * total)) / denominator
    margin = (
        z
        * ((phat * (1 - phat) / total + z * z / (4 * total * total)) ** 0.5)
        / denominator
    )
    return {
        "low": round(max(0.0, centre - margin), 6),
        "high": round(min(1.0, centre + margin), 6),
    }


def _opus_class(answer: Mapping[str, Any]) -> str:
    severity = str(answer.get("severity") or "none")
    if severity in ("critical", "major"):
        return "repair"
    if severity == "minor":
        return "flagged"
    return "accepted"


def _judge_class(record: Mapping[str, Any]) -> str:
    severity = str(record.get("judge_severity") or "none")
    if severity in ("critical", "major"):
        return "repair"
    if severity == "minor":
        return "flagged"
    return "accepted"


def _binary_metrics(pairs: Sequence[tuple[str, str]]) -> dict[str, Any]:
    tp = sum(1 for gold, pred in pairs if gold == "repair" and pred == "repair")
    fn = sum(1 for gold, pred in pairs if gold == "repair" and pred != "repair")
    fp = sum(1 for gold, pred in pairs if gold != "repair" and pred == "repair")
    tn = sum(1 for gold, pred in pairs if gold != "repair" and pred != "repair")
    n = len(pairs)

    def ratio(num: int, den: int) -> float | None:
        return num / den if den else None

    return {
        "tp": tp,
        "fn": fn,
        "fp": fp,
        "tn": tn,
        "n": n,
        "sensitivity": ratio(tp, tp + fn),
        "specificity": ratio(tn, tn + fp),
        "ppv": ratio(tp, tp + fp),
        "npv": ratio(tn, tn + fn),
        "accuracy": ratio(tp + tn, n),
    }


def _score_records(records: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    severe = [record for record in records if record["stratum"] == "severe"]
    minor = [record for record in records if record["stratum"] == "minor"]
    controls = [record for record in records if record["stratum"] == "control"]
    flagged = [*severe, *minor]

    severe_major = sum(1 for record in severe if record["opus_major"])
    control_repair = sum(1 for record in controls if record["opus_major"])
    flagged_major = sum(1 for record in flagged if record["opus_major"])
    minor_minor_or_worse = sum(
        1
        for record in minor
        if record["opus_severity"] in ("critical", "major", "minor")
    )

    binary_pairs = [(record["judge_class"], record["opus_class"]) for record in records]
    binary_major_pairs = [
        (
            "repair" if record["judge_major"] else "accepted",
            "repair" if record["opus_major"] else "accepted",
        )
        for record in records
    ]
    severity_pairs = [
        (record["judge_severity"], record["opus_severity"]) for record in records
    ]
    category_pairs = [
        (record["judge_primary_category"], record["opus_category"])
        for record in flagged
    ]
    severe_category_pairs = [
        (record["judge_primary_category"], record["opus_category"]) for record in severe
    ]

    false_positives = [
        {
            "opaque_id": record["opaque_id"],
            "judge_severity": record["judge_severity"],
            "judge_primary_category": record["judge_primary_category"],
            "opus_severity": record["opus_severity"],
            "opus_category": record["opus_category"],
            "opus_decision": record["opus_decision"],
            "comment": record["opus_comment"][:500],
        }
        for record in severe
        if not record["opus_major"]
    ]
    control_false_negatives = [
        {
            "opaque_id": record["opaque_id"],
            "opus_severity": record["opus_severity"],
            "opus_category": record["opus_category"],
            "opus_decision": record["opus_decision"],
            "comment": record["opus_comment"][:500],
        }
        for record in controls
        if record["opus_major"]
    ]
    control_flags = [
        {
            "opaque_id": record["opaque_id"],
            "opus_severity": record["opus_severity"],
            "opus_category": record["opus_category"],
            "opus_decision": record["opus_decision"],
        }
        for record in controls
        if record["opus_class"] == "flagged"
    ]

    return {
        "n_records": len(records),
        "n_inconsistent": sum(
            1 for record in records if not record.get("opus_consistent", True)
        ),
        "inconsistent_case_ids": [
            record["opaque_id"]
            for record in records
            if not record.get("opus_consistent", True)
        ],
        "strata": {
            "severe": len(severe),
            "minor": len(minor),
            "control": len(controls),
        },
        "primary_severe_ppv": {
            "n": len(severe),
            "opus_major": severe_major,
            "ppv": severe_major / len(severe) if severe else None,
            "wilson_95": _wilson_ci(severe_major, len(severe)),
            "opus_any_defect": sum(
                1
                for record in severe
                if record["opus_severity"] in ("critical", "major", "minor")
            ),
            "opus_any_defect_rate": (
                sum(
                    1
                    for record in severe
                    if record["opus_severity"] in ("critical", "major", "minor")
                )
                / len(severe)
                if severe
                else None
            ),
            "opus_any_defect_wilson_95": _wilson_ci(
                sum(
                    1
                    for record in severe
                    if record["opus_severity"] in ("critical", "major", "minor")
                ),
                len(severe),
            ),
            "opus_accept": sum(
                1 for record in severe if record["opus_class"] == "accepted"
            ),
            "opus_severity_counts": dict(
                Counter(record["opus_severity"] for record in severe)
            ),
            "opus_category_counts": dict(
                Counter(record["opus_category"] for record in severe)
            ),
        },
        "control_false_negative": {
            "n": len(controls),
            "opus_repair": control_repair,
            "false_negative_rate": control_repair / len(controls) if controls else None,
            "wilson_95": _wilson_ci(control_repair, len(controls)),
            "opus_any_defect": sum(
                1
                for record in controls
                if record["opus_severity"] in ("critical", "major", "minor")
            ),
            "opus_any_defect_rate": (
                sum(
                    1
                    for record in controls
                    if record["opus_severity"] in ("critical", "major", "minor")
                )
                / len(controls)
                if controls
                else None
            ),
            "opus_any_defect_wilson_95": _wilson_ci(
                sum(
                    1
                    for record in controls
                    if record["opus_severity"] in ("critical", "major", "minor")
                ),
                len(controls),
            ),
            "opus_flag": sum(
                1 for record in controls if record["opus_class"] == "flagged"
            ),
            "opus_accept": sum(
                1 for record in controls if record["opus_class"] == "accepted"
            ),
            "opus_severity_counts": dict(
                Counter(record["opus_severity"] for record in controls)
            ),
            "opus_category_counts": dict(
                Counter(record["opus_category"] for record in controls)
            ),
        },
        "broad_flagged_ppv": {
            "n": len(flagged),
            "opus_major": flagged_major,
            "ppv": flagged_major / len(flagged) if flagged else None,
            "wilson_95": _wilson_ci(flagged_major, len(flagged)),
        },
        "minor_calibration": {
            "n": len(minor),
            "opus_minor_or_worse": minor_minor_or_worse,
            "opus_repair": sum(1 for record in minor if record["opus_major"]),
            "opus_accept": sum(
                1 for record in minor if record["opus_class"] == "accepted"
            ),
            "opus_severity_counts": dict(
                Counter(record["opus_severity"] for record in minor)
            ),
        },
        "agreement": {
            "binary_major": {
                "metrics": _binary_metrics(binary_major_pairs),
                "kappa": cohen_kappa(
                    binary_major_pairs, classes=("accepted", "repair")
                ),
            },
            "three_class": {
                "kappa": cohen_kappa(binary_pairs, classes=JUDGE_CLASSES),
                "confusion": confusion_matrix(binary_pairs, classes=JUDGE_CLASSES),
                "accuracy": sum(1 for gold, pred in binary_pairs if gold == pred)
                / len(binary_pairs)
                if binary_pairs
                else None,
            },
            "severity": {
                "exact": sum(1 for gold, pred in severity_pairs if gold == pred)
                / len(severity_pairs)
                if severity_pairs
                else None,
                "kappa": cohen_kappa(severity_pairs, classes=SEVERITIES),
                "confusion": confusion_matrix(severity_pairs, classes=SEVERITIES),
            },
            "category_all_flagged": {
                "n": len(category_pairs),
                "exact": sum(1 for gold, pred in category_pairs if gold == pred)
                / len(category_pairs)
                if category_pairs
                else None,
                "pairs": category_pairs,
            },
            "category_severe": {
                "n": len(severe_category_pairs),
                "exact": sum(1 for gold, pred in severe_category_pairs if gold == pred)
                / len(severe_category_pairs)
                if severe_category_pairs
                else None,
                "pairs": severe_category_pairs,
            },
            "severity_severe": {
                "n": len(severe),
                "exact": sum(
                    1
                    for record in severe
                    if record["judge_severity"] == record["opus_severity"]
                )
                / len(severe)
                if severe
                else None,
                "pairs": [
                    (record["judge_severity"], record["opus_severity"])
                    for record in severe
                ],
            },
        },
        "false_positive_inventory": false_positives,
        "control_false_negative_inventory": control_false_negatives,
        "control_flag_inventory": control_flags,
    }


def score(args: argparse.Namespace) -> dict[str, Any]:
    out = Path(args.out)
    answer_key = read_json(out / "answer_key.json")
    key_cases = answer_key.get("cases")
    if not isinstance(key_cases, Mapping):
        raise AuditError("answer key has no cases object")
    response_rows = read_jsonl(out / "responses.jsonl")
    answers: dict[str, dict[str, Any]] = {}
    for row in response_rows:
        for answer in row.get("answers") or []:
            if isinstance(answer, dict) and isinstance(answer.get("id"), str):
                answers[answer["id"]] = answer
    records: list[dict[str, Any]] = []
    missing: list[str] = []
    for opaque_id, meta in key_cases.items():
        answer = answers.get(opaque_id)
        if answer is None:
            missing.append(opaque_id)
            continue
        judge_severity = str(meta.get("judge_severity") or "none")
        opus_severity = str(answer.get("severity") or "none")
        records.append(
            {
                "opaque_id": opaque_id,
                "stratum": str(meta.get("stratum") or "control"),
                "judge_severity": judge_severity,
                "judge_primary_category": str(
                    meta.get("judge_primary_category") or "none"
                ),
                "judge_major": judge_severity in ("critical", "major"),
                "judge_class": _judge_class(meta),
                "opus_severity": opus_severity,
                "opus_category": str(answer.get("category") or "none"),
                "opus_decision": str(answer.get("decision") or "accept"),
                "opus_class": _opus_class(answer),
                "opus_major": opus_severity in ("critical", "major"),
                "opus_consistent": bool(answer.get("consistent", True)),
                "opus_comment": str(answer.get("comment") or ""),
            }
        )
    result = {
        "created_at": utcnow(),
        "unit": "eval-judge-production-positives",
        "n_key_cases": len(key_cases),
        "n_scored": len(records),
        "missing_case_ids": missing,
        "case_control_only": True,
        "prevalence_note": (
            "Case-control design: the control:positive ratio is fixed by design, "
            "so PPV/agreement here are not population prevalence estimates."
        ),
        **_score_records(records),
    }
    write_json(out / "score.json", result)
    (out / "summary.md").write_text(
        _summary_markdown(result), encoding="utf-8", newline="\n"
    )
    print(
        json.dumps(
            {
                "n_key_cases": result["n_key_cases"],
                "n_scored": result["n_scored"],
                "missing_case_ids": result["missing_case_ids"],
                "primary_severe_ppv": result["primary_severe_ppv"],
                "control_false_negative": result["control_false_negative"],
                "broad_flagged_ppv": result["broad_flagged_ppv"],
                "minor_calibration": result["minor_calibration"],
                "agreement": result["agreement"],
                "false_positive_ids": [
                    item["opaque_id"] for item in result["false_positive_inventory"]
                ],
                "control_false_negative_ids": [
                    item["opaque_id"]
                    for item in result["control_false_negative_inventory"]
                ],
                "control_flag_ids": [
                    item["opaque_id"] for item in result["control_flag_inventory"]
                ],
            },
            ensure_ascii=True,
            indent=2,
        )
    )
    return result


def _summary_markdown(result: Mapping[str, Any]) -> str:
    severe = result["primary_severe_ppv"]
    control = result["control_false_negative"]
    broad = result["broad_flagged_ppv"]
    minor = result["minor_calibration"]
    agreement = result["agreement"]
    lines = [
        "# Production judge positives - blind audit summary",
        "",
        (
            f"Scored {result['n_scored']}/{result['n_key_cases']} cases; "
            f"missing {len(result['missing_case_ids'])}."
        ),
        "",
        "## Primary",
        "",
        "| stratum | n | Opus critical/major | rate | Wilson 95% |",
        "|---|---:|---:|---:|---|",
        (
            f"| severe judge positives | {severe['n']} | {severe['opus_major']} | "
            f"{_fmt(severe['ppv'])} | {_ci(severe['wilson_95'])} |"
        ),
        (
            f"| severe judge positives, any defect (minor+) | {severe['n']} | "
            f"{severe['opus_any_defect']} | {_fmt(severe['opus_any_defect_rate'])} | "
            f"{_ci(severe['opus_any_defect_wilson_95'])} |"
        ),
        (
            f"| judge-accepted controls | {control['n']} | {control['opus_repair']} | "
            f"{_fmt(control['false_negative_rate'])} | {_ci(control['wilson_95'])} |"
        ),
        (
            f"| judge-accepted controls, any defect (minor+) | {control['n']} | "
            f"{control['opus_any_defect']} | {_fmt(control['opus_any_defect_rate'])} | "
            f"{_ci(control['opus_any_defect_wilson_95'])} |"
        ),
        (
            f"| all judge-flagged (broad) | {broad['n']} | {broad['opus_major']} | "
            f"{_fmt(broad['ppv'])} | {_ci(broad['wilson_95'])} |"
        ),
        "",
        "## Secondary",
        "",
        (
            f"- Minor-only judge positives: n={minor['n']}, "
            f"Opus minor-or-worse={minor['opus_minor_or_worse']}, "
            f"Opus repair={minor['opus_repair']}, Opus accept={minor['opus_accept']}."
        ),
        (
            f"- Three-class agreement (accepted/flagged/repair): "
            f"kappa={_fmt(agreement['three_class']['kappa'])}, "
            f"accuracy={_fmt(agreement['three_class']['accuracy'])}."
        ),
        (
            f"- Binary major agreement: kappa={_fmt(agreement['binary_major']['kappa'])}, "
            f"accuracy={_fmt(agreement['binary_major']['metrics']['accuracy'])}."
        ),
        (
            f"- Severity exact={_fmt(agreement['severity']['exact'])}, "
            f"kappa={_fmt(agreement['severity']['kappa'])}."
        ),
        (
            f"- Category exact (all flagged)={_fmt(agreement['category_all_flagged']['exact'])}; "
            f"severe only={_fmt(agreement['category_severe']['exact'])}."
        ),
        (
            f"- Internally inconsistent answers: {result['n_inconsistent']} "
            f"({', '.join(result['inconsistent_case_ids']) or 'none'})."
        ),
        "",
        "## Inventories",
        "",
        (
            f"- Severe positives not confirmed at major/critical: "
            f"{len(result['false_positive_inventory'])} "
            f"({', '.join(item['opaque_id'] for item in result['false_positive_inventory']) or 'none'}); "
            f"Opus severity counts: {severe['opus_severity_counts']}."
        ),
        (
            f"- Control false negatives (Opus repair): "
            f"{len(result['control_false_negative_inventory'])} "
            f"({', '.join(item['opaque_id'] for item in result['control_false_negative_inventory']) or 'none'})."
        ),
        (
            f"- Control flags (Opus minor): {len(result['control_flag_inventory'])} "
            f"({', '.join(item['opaque_id'] for item in result['control_flag_inventory']) or 'none'})."
        ),
        "",
        "Case-control design only; no population prevalence is claimed.",
        "",
    ]
    return "\n".join(lines)


def _fmt(value: object) -> str:
    return f"{float(value):.3f}" if isinstance(value, (int, float)) else "n/a"


def _ci(value: Mapping[str, Any]) -> str:
    low, high = value.get("low"), value.get("high")
    if isinstance(low, (int, float)) and isinstance(high, (int, float)):
        return f"[{low:.3f}, {high:.3f}]"
    return "n/a"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    select_parser = sub.add_parser(
        "select", help="extract cases and build the blind packet"
    )
    select_parser.add_argument("--db", required=True)
    select_parser.add_argument("--out", required=True)
    select_parser.set_defaults(func=select)
    prepare_parser = sub.add_parser("prepare", help="build batches and project cost")
    prepare_parser.add_argument("--out", required=True)
    prepare_parser.add_argument("--cap-usd", type=float, default=CAP_USD)
    prepare_parser.set_defaults(func=prepare)
    run_parser = sub.add_parser("run", help="call OpenRouter once per batch")
    run_parser.add_argument("--out", required=True)
    run_parser.add_argument("--cap-usd", type=float, default=CAP_USD)
    run_parser.add_argument("--timeout", type=int, default=900)
    run_parser.set_defaults(func=run)
    score_parser = sub.add_parser("score", help="unblind and score the frozen answers")
    score_parser.add_argument("--out", required=True)
    score_parser.set_defaults(func=score)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        args.func(args)
    except AuditError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
