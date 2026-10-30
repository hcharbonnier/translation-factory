"""V-16 — constitution du jeu annoté (J1, plan Annexe E.6) : feuille aveugle + fusion.

Deux temps, **jamais mélangeés** (relecture en aveugle, plan §2.1) :

1. `export_sheet` — feuille d'annotation **aveugle** : échantillon stratifié par
   type de segment (`dialogue` / `narration` / `poem` / `system`), découpage
   **dev/test fixé à l'export** (`sha256(chapter_id) mod 2`, avant de regarder
   aucune sortie du juge), source + traduction publiée et **rien d'autre** :
   aucune issue du juge, aucun contrôle, aucun verdict machine — l'annotateur ne
   peut pas être biaisé. Échantillonnage déterministe (rang par
   `sha256(segment_id)`), reproductible d'un export à l'autre.
2. `merge_annotations` — fusion des décisions humaines (feuille remplie) avec la
   sortie machine **réellement persistée** (issues/confiance du juge, contrôles
   déterministes de la ligne publiée) au format exact de
   `calibration.load_annotations`, en deux fichiers `dev` / `test` — la
   séparation est celle de l'export, jamais re-décidée à la fusion.

Schéma de la feuille (JSONL, une ligne par segment) :

    {"segment_id": "w1.c0001.p00001", "split": "dev", "segment_type": "dialogue",
     "source": "...", "target": "...", "human": null, "notes": null}

`human` (à remplir par l'annotateur) = `accepted` / `flagged` / `repair` — la
décision humaine par segment, même grille que le juge (MQM). `notes` est libre
(aide de travail) : il n'a pas de place dans le schéma de `calibrate` et n'est
**pas** fusionné. Toute colonne inconnue est **refusée** à la fusion : jamais de
verdict machine glissé dans une feuille censée être aveugle.

Seules les lignes **publiées** (`accepted` / `flagged`, `persist.FINAL_STATUSES`)
sont annotables ; un segment sans ligne publiée n'entre jamais dans la feuille.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from factory.db import persist
from factory.db.orm import Chapter, Segment, Translation

#: Types annotables : les strates de l'échantillonnage (AGENTS.md : dialogues,
#: narration (action/lore), poésie, messages système) — `author_note` exclue.
ANNOTATABLE_TYPES: tuple[str, ...] = ("dialogue", "narration", "poem", "system")

#: Colonnes autorisées dans la feuille : toute autre clé est refusée (garde
#: d'aveuglement — jamais un signal machine dans la feuille).
SHEET_FIELDS: frozenset[str] = frozenset(
    {"segment_id", "split", "segment_type", "source", "target", "human", "notes"}
)

#: Décisions humaines acceptées (grille commune humain/machine, plan §7).
HUMAN_DECISIONS: frozenset[str] = frozenset({"accepted", "flagged", "repair"})


class AnnotationError(ValueError):
    """Feuille illisible, décision humaine invalide ou ligne non annotable."""


def split_for(chapter_id: str) -> Literal["dev", "test"]:
    """Découpage dev/test **par chapitre**, fixé avant toute annotation.

    `sha256(chapter_id) mod 2` : déterministe, indépendant de toute sortie du
    juge, et uniforme sur les chapitres. Les segments d'un même chapitre vont
    au même pli (jamais de fuite intra-chapitre entre dev et test).
    """
    digest = hashlib.sha256(chapter_id.encode("utf-8")).hexdigest()
    return "dev" if int(digest, 16) % 2 == 0 else "test"


def _rank(segment_id: str) -> str:
    """Ordre d'échantillonnage déterministe (jamais de RNG : reproductible)."""
    return hashlib.sha256(segment_id.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class SheetRow:
    """Ligne de la feuille d'annotation (aveugle : aucun signal machine)."""

    segment_id: str
    split: Literal["dev", "test"]
    segment_type: str
    source: str
    target: str
    human: str | None = None
    notes: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "segment_id": self.segment_id,
            "split": self.split,
            "segment_type": self.segment_type,
            "source": self.source,
            "target": self.target,
            "human": self.human,
            "notes": self.notes,
        }


def write_sheet(rows: list[SheetRow], path: str | Path) -> Path:
    """Écrit la feuille en JSONL (UTF-8, une ligne par segment, LF)."""
    out = Path(path)
    out.parent.mkdir(parents=True, exist_ok=True)
    text = "".join(json.dumps(r.to_dict(), ensure_ascii=False) + "\n" for r in rows)
    out.write_text(text, encoding="utf-8", newline="\n")
    return out


def loads_sheet(text: str, *, source: str = "<texte>") -> list[SheetRow]:
    """Parse une feuille JSONL — **stricte** : toute colonne inconnue est refusée."""
    rows: list[SheetRow] = []
    for lineno, line in enumerate(text.splitlines(), 1):
        line = line.strip()
        if not line:
            continue
        try:
            raw = json.loads(line)
        except json.JSONDecodeError as exc:
            raise AnnotationError(f"{source}:{lineno} : ligne illisible ({exc})") from exc
        if not isinstance(raw, dict):
            raise AnnotationError(f"{source}:{lineno} : objet JSON attendu")
        unknown = set(raw) - SHEET_FIELDS
        if unknown:
            raise AnnotationError(
                f"{source}:{lineno} : colonne(s) inconnue(s) {sorted(unknown)} "
                "(la feuille reste aveugle : aucun signal machine)"
            )
        if "segment_id" not in raw:
            raise AnnotationError(f"{source}:{lineno} : segment_id absent")
        split = raw.get("split")
        if split not in ("dev", "test"):
            raise AnnotationError(f"{source}:{lineno} : split dev/test attendu (reçu {split!r})")
        human = raw.get("human")
        notes = raw.get("notes")
        if human is not None and not isinstance(human, str):
            raise AnnotationError(
                f"{source}:{lineno} : `human` chaîne ou null attendu (reçu {type(human).__name__})"
            )
        if notes is not None and not isinstance(notes, str):
            raise AnnotationError(
                f"{source}:{lineno} : `notes` chaîne ou null attendu (reçu {type(notes).__name__})"
            )
        rows.append(
            SheetRow(
                segment_id=str(raw["segment_id"]),
                split=split,
                segment_type=str(raw.get("segment_type", "")),
                source=str(raw.get("source", "")),
                target=str(raw.get("target", "")),
                human=human,
                notes=notes,
            )
        )
    return rows


def load_sheet(path: str | Path) -> list[SheetRow]:
    return loads_sheet(Path(path).read_text(encoding="utf-8"), source=str(path))


async def export_sheet(
    session: AsyncSession, work_id: str, sample_size: int = 60
) -> list[SheetRow]:
    """Feuille aveugle : échantillon stratifié déterministe depuis les lignes publiées.

    Strates = types annotables présents ; tirage **tour par tour** dans chaque
    strate (ordre des types fixé, rang par `sha256(segment_id)`) jusqu'à
    `sample_size` — chaque strate reste représentée. Le découpage dev/test est
    fixé ici (`split_for`), jamais re-décidé plus tard.
    """
    if sample_size < 1:
        raise AnnotationError(f"sample_size doit être >= 1 (reçu {sample_size})")
    rows = (
        (
            await session.execute(
                select(Segment, Translation, Chapter)
                .join(Translation, Translation.segment_id == Segment.id)
                .join(Chapter, Segment.chapter_id == Chapter.id)
                .where(Chapter.work_id == work_id)
                .where(Translation.status.in_(persist.FINAL_STATUSES))
                .where(Segment.type.in_(ANNOTATABLE_TYPES))
                .order_by(Segment.id, Translation.id)
            )
        )
        .all()
    )
    # Une seule ligne publiée par segment (invariant 9) ; au doute, la dernière l'emporte.
    published: dict[str, tuple[Segment, Translation, Chapter]] = {
        seg.id: (seg, tr, ch) for seg, tr, ch in rows
    }
    strata: dict[str, list[tuple[Segment, Translation, Chapter]]] = {}
    for entry in published.values():
        strata.setdefault(entry[0].type, []).append(entry)
    for entries in strata.values():
        entries.sort(key=lambda e: _rank(e[0].id))

    ordered_types = [t for t in ANNOTATABLE_TYPES if t in strata]
    picked: list[tuple[Segment, Translation, Chapter]] = []
    index = 0
    while len(picked) < sample_size:
        progressed = False
        for seg_type in ordered_types:
            entries = strata[seg_type]
            if index < len(entries):
                picked.append(entries[index])
                progressed = True
                if len(picked) >= sample_size:
                    break
        if not progressed:
            break
        index += 1
    picked.sort(key=lambda e: e[0].id)
    return [
        SheetRow(
            segment_id=seg.id,
            split=split_for(ch.id),
            segment_type=seg.type,
            source=seg.source_text,
            target=tr.texte,
        )
        for seg, tr, ch in picked
    ]


async def merge_annotations(
    session: AsyncSession, work_id: str, rows: list[SheetRow]
) -> dict[str, list[dict[str, Any]]]:
    """Fusionne la feuille remplie avec la sortie machine persistée → format `calibrate`.

    Retourne les lignes JSONL par pli (`dev` / `test`) :
    `{"segment_id", "human", "issues", "confidence", "notes", "checks"}` — le
    schéma exact de `calibration.load_annotations`. La QA est résolue par
    `persist.qa_rows_for_translation` (BF-10 : une paire par fenêtre, ancrée sur
    la première ligne publiée, résolue par `context_hash`), puis restreinte au
    **segment** (B-3) : ses propres issues du juge, les contrôles qui le
    concernent (suspects nommés ou fenêtre entière), la confiance et les notes
    de l'enveloppe partagée, et — V-8 — ses votes par passe (`issue_keys`
    restreints au segment, `None` pour une passe pré-V-8a : jamais supposée).
    Les lignes sans `human` sont ignorées (comptées par
    l'appelant via `len`); une décision hors grille, un pli contredit par
    `sha256(chapter_id) mod 2` ou un texte publié différent de la feuille
    (republication entre export et fusion) est refusé (jamais de re-découpage ni
    de ré-appariement à la fusion). Le champ `notes` de la feuille (aide humaine)
    n'a pas de place dans le schéma et n'est pas fusionné — c'est le `notes` du
    **juge** qui porte ce champ.
    """
    segment_ids = [r.segment_id for r in rows if r.human]
    by_id = {r.segment_id: r for r in rows if r.human}
    if not segment_ids:
        raise AnnotationError("feuille sans décision humaine (colonne `human` vide)")
    db_rows = (
        (
            await session.execute(
                select(Segment, Translation, Chapter)
                .join(Translation, Translation.segment_id == Segment.id)
                .join(Chapter, Segment.chapter_id == Chapter.id)
                .where(Chapter.work_id == work_id)
                .where(Segment.id.in_(segment_ids))
                .where(Translation.status.in_(persist.FINAL_STATUSES))
                .order_by(Segment.id, Translation.id)
            )
        )
        .all()
    )
    published: dict[str, tuple[Segment, Translation, Chapter]] = {
        seg.id: (seg, tr, ch) for seg, tr, ch in db_rows
    }
    result: dict[str, list[dict[str, Any]]] = {"dev": [], "test": []}
    for segment_id in sorted(by_id):
        row = by_id[segment_id]
        if row.human not in HUMAN_DECISIONS:
            raise AnnotationError(
                f"{segment_id} : décision humaine invalide (reçu {row.human!r}, "
                f"attendu {sorted(HUMAN_DECISIONS)})"
            )
        entry = published.get(segment_id)
        if entry is None:
            raise AnnotationError(
                f"{segment_id} : aucune ligne publiée (accepted/flagged) — non annotable"
            )
        seg, tr, ch = entry
        expected = split_for(ch.id)
        if row.split != expected:
            raise AnnotationError(
                f"{segment_id} : pli {row.split!r} contredit par le découpage d'export "
                f"({expected}) — jamais de re-découpage à la fusion"
            )
        if tr.texte != row.target:
            raise AnnotationError(
                f"{segment_id} : la traduction publiée a changé depuis l'export "
                "(texte différent de la feuille) — ré-exporter la feuille, "
                "jamais de ré-appariement à la fusion"
            )
        qa_rows = await persist.qa_rows_for_translation(session, tr)
        issues: list[dict[str, Any]] = []
        confidence = 0.0
        judge_notes: str | None = None
        checks: list[dict[str, Any]] = []
        passes: list[dict[str, Any]] = []
        for qa in qa_rows:
            payload = _decode_payload(qa.checks)
            if qa.kind == "judge" and isinstance(payload, dict):
                # B-3 : les issues de l'enveloppe de fenêtre sont restreintes à
                # celles localisées sur ce segment — « ses propres issues ». Une
                # issue sans `segment_id` (payload ancien) vaut pour la fenêtre
                # entière et reste portée, comme un contrôle sans suspect nommé.
                # La confiance et les notes restent celles de l'enveloppe.
                issues = [
                    issue
                    for issue in (payload.get("issues") or [])
                    if not issue.get("segment_id")
                    or issue["segment_id"] == segment_id
                ]
                confidence = float(payload.get("confidence") or 0.0)
                judge_notes = payload.get("notes")
                # V-8 (H14) : votes par passe, restreints au segment (même
                # périmètre B-3 : une clé sans `segment_id` vaut pour la
                # fenêtre entière). `issue_keys` absent = passe pré-V-8a :
                # `None` explicite, jamais supposée.
                passes = [
                    {
                        "batch_index": int(p.get("batch_index") or 0),
                        "issue_keys": (
                            [
                                list(key)
                                for key in (p.get("issue_keys") or [])
                                if len(key) == 3 and (not key[0] or key[0] == segment_id)
                            ]
                            if "issue_keys" in p
                            else None
                        ),
                    }
                    for p in (payload.get("passes") or [])
                ]
            elif qa.kind == "deterministic" and isinstance(payload, list):
                # Périmètre du segment (B-3) : un contrôle qui ne suspecte que
                # d'autres segments ne doute pas de celui-ci ; un contrôle sans
                # suspect nommé flagge la fenêtre entière et reste porté.
                checks = [
                    check
                    for check in payload
                    if not check.get("segment_ids")
                    or segment_id in check["segment_ids"]
                ]
        result[row.split].append(
            {
                "segment_id": segment_id,
                "human": row.human,
                "issues": issues,
                "confidence": confidence,
                "notes": judge_notes,
                "checks": checks,
                "passes": passes,
            }
        )
    return result


def write_calibrate(
    merged: dict[str, list[dict[str, Any]]], output_dir: str | Path, name: str
) -> tuple[Path, Path]:
    """Écrit `<name>.dev.jsonl` et `<name>.test.jsonl` (format `calibrate`)."""
    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    for split in ("dev", "test"):
        path = out / f"{name}.{split}.jsonl"
        text = "".join(
            json.dumps(row, ensure_ascii=False) + "\n" for row in merged.get(split, [])
        )
        path.write_text(text, encoding="utf-8", newline="\n")
        written.append(path)
    return written[0], written[1]


def _decode_payload(raw: Any) -> Any:
    """Décode `qa_results.checks` (stockage double-encodé, format applicatif).

    Même convention que `scripts/pilot_report.py` : `json.loads` puis, si le
    résultat est encore une chaîne, un second `json.loads` — le double encodage
    est le format historique, normaliser un jour (plan §7 / handover).
    """
    data = json.loads(raw) if isinstance(raw, str) else raw
    if isinstance(data, str):
        data = json.loads(data)
    return data


__all__ = [
    "ANNOTATABLE_TYPES",
    "AnnotationError",
    "HUMAN_DECISIONS",
    "SheetRow",
    "export_sheet",
    "load_sheet",
    "loads_sheet",
    "merge_annotations",
    "split_for",
    "write_calibrate",
    "write_sheet",
]
