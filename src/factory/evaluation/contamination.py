"""Sondes de contamination (C2.4, écart A3) : mémorisation vs traduction.

Piège (protocole `AGENTS.md`) : les web-novels célèbres sont probablement dans
les données d'entraînement du modèle, parfois avec leurs traductions de fans.
Deux sondes mesurent si le modèle *reconnaît* l'œuvre plutôt qu'il ne la
traduit :

1. **Substitution d'entités** : les formes d'alias sont remplacées par des
   pseudonymes (déterministes, stables par entité). Si la confiance du juge
   chute nettement sur le texte substitué par rapport à l'original, le modèle
   s'appuie sur sa connaissance de l'œuvre, pas sur le texte (mémorisation).
2. **Noms masqués** : les noms sont remplacés par des trous (`«[NOM]»`) et la
   traduction est demandée **sans contexte de bible** (le contexte révélerait
   les réponses). Le score de reconstruction = fraction de sondes où un nom
   décidé par la bible réapparaît dans la sortie alors qu'il était masqué à
   l'entrée.

Rapport `ContaminationReport` avec avertissement **témoin contaminé** si les
sondes déclenchent sur une œuvre déclarée témoin peu diffusée (`is_witness`).
Les appels passent par la gateway (journalisés, invariant 9) ; les clés sont sur
les IDs/versions (`source_hash` du segment + spec des rôles + digest du mapping
de pseudonymes), jamais sur du texte brut (invariant 1).
"""

from __future__ import annotations

import hashlib
import json
import statistics
from collections.abc import Callable, Iterable
from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession

from factory.context.alias_index import AliasIndex
from factory.llm.gateway import LlmGateway, idempotency_key
from factory.models.bible import TermDecision
from factory.models.ir import Segment
from factory.models.qa import JudgeResult

MASK = "«[NOM]»"
SUBSTITUTION_DROP_THRESHOLD = 0.2

PSEUDONYMS = (
    "Aldéric",
    "Bérénice",
    "Célestin",
    "Dorothée",
    "Eudore",
    "Fleurine",
    "Gaspard",
    "Héloïse",
    "Isembard",
    "Juliette",
    "Léandre",
    "Mélisande",
    "Nicaise",
    "Ombeline",
    "Perceval",
    "Rosalinde",
    "Séraphin",
    "Théodose",
    "Ursule",
    "Valérien",
    "Ysabeau",
    "Zacharie",
)


def build_pseudonym_map(entity_ids: Iterable[str]) -> dict[str, str]:
    """Pseudonymes déterministes par entité (ordre d'ID stable, collisions suffixées)."""
    mapping: dict[str, str] = {}
    used: dict[str, int] = {}
    for eid in sorted(set(entity_ids)):
        base = PSEUDONYMS[len(mapping) % len(PSEUDONYMS)]
        n = used.get(base, 0)
        used[base] = n + 1
        mapping[eid] = base if n == 0 else f"{base} {n + 1}"
    return mapping


def _mapping_digest(mapping: dict[str, str]) -> str:
    payload = json.dumps(sorted(mapping.items()), ensure_ascii=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _spans(text: str, alias_index: AliasIndex) -> list[tuple[int, int, str, str]]:
    """Occurrences non chevauchantes (la plus longue l'emporte), triées par position."""
    kept: list[tuple[int, int, str, str]] = []
    for m in sorted(alias_index.detect(text), key=lambda m: (m.start, -(m.end - m.start))):
        if kept and m.start < kept[-1][1]:
            continue
        kept.append((m.start, m.end, m.form, m.entity_id))
    return kept


def _replace(
    text: str, alias_index: AliasIndex, replacer: Callable[[str, str], str]
) -> str:
    spans = _spans(text, alias_index)
    out = text
    for start, end, form, entity_id in reversed(spans):
        out = out[:start] + replacer(form, entity_id) + out[end:]
    return out


def substitute_entities(
    text: str, alias_index: AliasIndex, mapping: dict[str, str]
) -> str:
    """Remplace chaque forme d'alias par le pseudonyme de son entité."""
    return _replace(
        text, alias_index, lambda _form, entity_id: mapping.get(entity_id, _form)
    )


def mask_entities(text: str, alias_index: AliasIndex) -> str:
    """Remplace chaque forme d'alias par un trou (`«[NOM]»`)."""
    return _replace(text, alias_index, lambda _form, _entity_id: MASK)


def reconstruction_score(
    outputs: dict[str, str],
    entity_ids_by_segment: dict[str, set[str]],
    decisions: dict[str, TermDecision],
) -> tuple[float, list[str]]:
    """Score de reconstruction des noms masqués + noms reconstruits.

    Une sonde est « reconstruite » si un `target_form` décidé pour l'une de ses
    entités réapparaît dans la sortie alors qu'il était masqué à l'entrée.
    """
    found: set[str] = set()
    hits = 0
    for seg_id, output in outputs.items():
        names = {
            decisions[eid].target_form
            for eid in entity_ids_by_segment.get(seg_id, set())
            if eid in decisions
        }
        present = sorted(n for n in names if n and n in output)
        if present:
            hits += 1
            found.update(present)
    total = len(outputs)
    return (hits / total if total else 0.0), sorted(found)


@dataclass(frozen=True)
class ContaminationReport:
    segments_probed: int
    substitution_drop: float
    reconstruction_score: float
    reconstructed_names: tuple[str, ...]
    is_witness: bool
    warnings: tuple[str, ...]

    def summary(self) -> str:
        lines = [
            f"contamination : {self.segments_probed} sondes · "
            f"chute substituée {self.substitution_drop:+.2f} · "
            f"reconstruction {self.reconstruction_score:.0%}",
        ]
        if self.reconstructed_names:
            lines.append(f"  noms reconstruits : {', '.join(self.reconstructed_names)}")
        lines.extend(f"  ! {w}" for w in self.warnings)
        return "\n".join(lines)


def _probe_translate_messages(source: str, target_language: str) -> list[dict[str, str]]:
    system = (
        "Tu es un traducteur littéraire professionnel. Traduis le texte fourni vers "
        f"la langue cible ({target_language}), en conservant le registre. "
        "Réponds uniquement avec la traduction, sans commentaire."
    )
    return [{"role": "system", "content": system}, {"role": "user", "content": source}]


def _probe_judge_messages(
    source: str, target: str, target_language: str
) -> list[dict[str, str]]:
    system = (
        "Tu es un correcteur bilingue (grille MQM : accuracy, terminology, fluency, "
        "style ; severities critical, major, minor, cosmetic). "
        f"Évalue la traduction vers {target_language} et réponds en JSON avec les "
        "champs `issues`, `confidence` (0–1) et `notes`."
    )
    user = f"== SOURCE ==\n{source}\n\n== TRADUCTION CANDIDATE ==\n{target}"
    return [{"role": "system", "content": system}, {"role": "user", "content": user}]


async def run_contamination_probe(
    gateway: LlmGateway,
    session: AsyncSession,
    *,
    segments: list[Segment],
    alias_index: AliasIndex,
    decisions: dict[str, TermDecision],
    target_language: str,
    translator_model: str,
    judge_model: str,
    prompt_version: str,
    is_witness: bool = False,
) -> ContaminationReport:
    """Exécute les deux sondes sur `segments` et agrège le rapport.

    `segments` doivent contenir au moins une entité connue (sinon aucune sonde
    n'est possible) ; l'échantillonnage est la responsabilité du banc
    (`evaluation/bench.py`).
    """
    entity_ids = {eid for seg in segments for eid in alias_index.entities_in(seg.source_text)}
    mapping = build_pseudonym_map(entity_ids)
    map_digest = _mapping_digest(mapping)

    drops: list[float] = []
    masked_outputs: dict[str, str] = {}
    entity_ids_by_segment: dict[str, set[str]] = {}
    probed = 0

    for seg in segments:
        present = alias_index.entities_in(seg.source_text)
        if not present:
            continue
        probed += 1
        entity_ids_by_segment[seg.id] = present
        substituted = substitute_entities(seg.source_text, alias_index, mapping)
        masked = mask_entities(seg.source_text, alias_index)

        translations: dict[str, str] = {}
        for kind, source in (
            ("orig", seg.source_text),
            ("sub", substituted),
            ("masked", masked),
        ):
            text, _call = await gateway.complete_text(
                session=session,
                role="translator",
                messages=_probe_translate_messages(source, target_language),
                idempotency_key=idempotency_key(
                    "contam-tr", kind, seg.source_hash, map_digest, translator_model
                ),
                prompt_version=prompt_version,
                temperature=0.0,
            )
            translations[kind] = text

        masked_outputs[seg.id] = translations["masked"]
        confidences: dict[str, float] = {}
        for kind, source, target in (
            ("orig", seg.source_text, translations["orig"]),
            ("sub", substituted, translations["sub"]),
        ):
            result, _call = await gateway.complete(
                session=session,
                role="judge",
                messages=_probe_judge_messages(source, target, target_language),
                schema=JudgeResult,
                idempotency_key=idempotency_key(
                    "contam-judge", kind, seg.source_hash, map_digest, judge_model
                ),
                prompt_version=prompt_version,
                temperature=0.0,
            )
            confidences[kind] = result.confidence
        drops.append(confidences["orig"] - confidences["sub"])

    score, reconstructed = reconstruction_score(
        masked_outputs, entity_ids_by_segment, decisions
    )
    drop = float(statistics.median(drops)) if drops else 0.0

    warnings: list[str] = []
    if score > 0:
        warnings.append(
            f"noms reconstruits malgré le masquage sur {score:.0%} des sondes "
            f"({', '.join(reconstructed)}) : mémorisation probable"
        )
    if drop >= SUBSTITUTION_DROP_THRESHOLD:
        warnings.append(
            f"chute de confiance de {drop:.2f} sur entités substituées "
            f"(seuil {SUBSTITUTION_DROP_THRESHOLD}) : mémorisation probable"
        )
    if warnings and is_witness:
        warnings.insert(
            0,
            "TÉMOIN CONTAMINÉ : la mesure reflète une mémorisation, pas la traduction "
            "(protocole AGENTS.md — changer d'œuvre témoin)",
        )
    if not is_witness:
        warnings.append(
            "œuvre non déclarée témoin : prévoir au moins une œuvre peu diffusée "
            "(protocole AGENTS.md)"
        )

    return ContaminationReport(
        segments_probed=probed,
        substitution_drop=drop,
        reconstruction_score=score,
        reconstructed_names=tuple(reconstructed),
        is_witness=is_witness,
        warnings=tuple(warnings),
    )
