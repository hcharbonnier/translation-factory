"""Sondes de contamination (C2.4, écart A3) : mémorisation vs traduction.

Piège (protocole `AGENTS.md`) : les web-novels célèbres sont probablement dans
les données d'entraînement du modèle, parfois avec leurs traductions de fans.
Deux sondes mesurent si le modèle *reconnaît* l'œuvre plutôt qu'il ne la
traduit :

1. **Substitution d'entités** : les formes d'alias sont remplacées par des
   pseudonymes (déterministes, stables par entité, tirés de la langue du profil
   source — `languages.pseudonyms_for`). Si la confiance du juge chute
   nettement sur le texte substitué par rapport à l'original, le modèle
   s'appuie sur sa connaissance de l'œuvre, pas sur le texte (mémorisation).
2. **Noms masqués** : les noms sont remplacés par des trous (`name_mask` du
   profil source) et la traduction est demandée **sans contexte de bible** (le
   contexte révélerait les réponses). Le score de reconstruction = fraction de
   sondes où un nom décidé par la bible réapparaît dans la sortie alors qu'il
   était masqué à l'entrée.

Rapport `ContaminationReport` avec avertissement **témoin contaminé** si les
sondes déclenchent sur une œuvre déclarée témoin peu diffusée (`is_witness`).
Les appels passent par la gateway (journalisés, invariant 9) ; les clés sont
sur les IDs/versions (ID du segment + digest du mapping de pseudonymes + version
de prompt + specs de rôles + codes de langue), jamais sur du texte brut
(invariant 1). Toute la logique linguistique (pseudonymes, trou de masquage,
libellés de langue des prompts) est pilotée par `factory.languages` — aucune
règle en dur ici (convention multilingue, testée sur ≥ 2 paires de langues).
"""

from __future__ import annotations

import hashlib
import json
import statistics
from collections.abc import Callable, Collection, Iterable, Mapping
from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from factory.context.alias_index import AliasIndex
from factory.languages import get_profile, pseudonyms_for
from factory.llm.client import LlmGateway, LlmResponseError, idempotency_key
from factory.llm.parallel import DEFAULT_PHASE_CONCURRENCY, fan_out, unit_limit, unit_session
from factory.models.bible import TermDecision
from factory.models.ir import Segment
from factory.models.qa import JudgeResult

SUBSTITUTION_DROP_THRESHOLD = 0.2


def build_pseudonym_map(entity_ids: Iterable[str], source_language: str) -> dict[str, str]:
    """Pseudonymes déterministes par entité, dans la langue du profil source.

    La liste vient de `languages.pseudonyms_for(source_language)` (repli neutre
    ASCII pour les profils sans liste) ; collisions suffixées, ordre d'ID stable
    (invariant 1).
    """
    pool = pseudonyms_for(source_language)
    mapping: dict[str, str] = {}
    used: dict[str, int] = {}
    for eid in sorted(set(entity_ids)):
        base = pool[len(mapping) % len(pool)]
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


def mask_entities(text: str, alias_index: AliasIndex, source_language: str) -> str:
    """Remplace chaque forme d'alias par le trou de masquage du profil source."""
    mask = get_profile(source_language).name_mask
    return _replace(text, alias_index, lambda _form, _entity_id: mask)


def reconstruction_score(
    outputs: dict[str, str],
    entity_ids_by_segment: Mapping[str, Collection[str]],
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
class _Translated:
    """Sortie de la vague 1 (traductions) : consommée par la vague 2 (jugements)."""

    seg_id: str
    source_text: str
    substituted: str
    orig: str
    sub: str
    masked_translation: str
    present: frozenset[str]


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


def _probe_translate_messages(
    source: str, source_language: str, target_language: str
) -> list[dict[str, str]]:
    """Prompt de sonde « traduction » : sans contexte d'œuvre ni bible.

    Libellés de langue interpolés depuis les profils (`languages.get_profile`) ;
    langue de sortie déclarée (convention v3).
    """
    src = get_profile(source_language).name
    tgt = get_profile(target_language).name
    system = (
        f"Tu es un traducteur littéraire professionnel de {src} vers {tgt}, sans "
        "contexte d'œuvre ni bible. Traduis le texte fourni en "
        f"{tgt}, en conservant le registre. "
        f"Langue de sortie : la traduction est intégralement en {tgt}. "
        "Réponds uniquement avec la traduction, sans commentaire."
    )
    return [{"role": "system", "content": system}, {"role": "user", "content": source}]


def _probe_judge_messages(
    source: str, target: str, source_language: str, target_language: str
) -> list[dict[str, str]]:
    """Prompt de sonde « juge » : sans contexte d'œuvre, langue de sortie déclarée."""
    src = get_profile(source_language).name
    tgt = get_profile(target_language).name
    system = (
        f"Tu es un correcteur bilingue {src}–{tgt}, sans contexte d'œuvre : grille "
        "MQM (accuracy, terminology, fluency, style ; severities critical, major, "
        f"minor, cosmetic). Évalue la traduction vers {tgt} et réponds en JSON avec "
        "les champs `issues`, `confidence` (0–1) et `notes`. "
        f"Langue de sortie : `description` et `notes` sont rédigés en {tgt}."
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
    source_language: str,
    target_language: str,
    translator_model: str,
    judge_model: str,
    prompt_version: str,
    is_witness: bool = False,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
    concurrency: int = DEFAULT_PHASE_CONCURRENCY,
) -> ContaminationReport:
    """Exécute les deux sondes sur `segments` et agrège le rapport.

    `segments` doivent contenir au moins une entité connue (sinon aucune sonde
    n'est possible) ; l'échantillonnage est la responsabilité du banc
    (`evaluation/bench.py`). La substitution et le masquage sont pilotés par le
    profil de la langue **source** de l'œuvre ; les prompts déclarent la langue
    de sortie à partir du profil cible.

    Les sondes sont exécutées en **deux vagues** (O1 du rapport de regroupement
    des modèles) : vague 1 = toutes les traductions (modèle `translator`), vague
    2 = tous les jugements (modèle `judge`). Les segments restent indépendants
    et les résultats sont agrégés dans l'ordre des segments (jamais à l'arrivée) ;
    seul l'entrelacement des modèles disparaît — pour un backend local, chaque
    bascule de modèle vaut un rechargement de poids.
    """
    entity_ids = {eid for seg in segments for eid in alias_index.entities_in(seg.source_text)}
    mapping = build_pseudonym_map(entity_ids, source_language)
    map_digest = _mapping_digest(mapping)

    # Vague 1 — traductions (modèle `translator`) : un seul modèle pour tous les
    # segments sondés.
    async def _translate(seg: Segment) -> _Translated | None:
        present = alias_index.entities_in(seg.source_text)
        if not present:
            return None
        substituted = substitute_entities(seg.source_text, alias_index, mapping)
        masked = mask_entities(seg.source_text, alias_index, source_language)
        translations: dict[str, str] = {}
        async with unit_session(session_factory, session) as s:
            for kind, source in (
                ("orig", seg.source_text),
                ("sub", substituted),
                ("masked", masked),
            ):
                key = idempotency_key(
                    "contam-tr",
                    kind,
                    seg.id,
                    source_language,
                    target_language,
                    map_digest,
                    prompt_version,
                    translator_model,
                )
                try:
                    text, _call = await gateway.complete_text(
                        session=s,
                        role="translator",
                        messages=_probe_translate_messages(source, source_language, target_language),
                        idempotency_key=key,
                        prompt_version=prompt_version,
                        temperature=0.0,
                    )
                except LlmResponseError:
                    # Repli « pensée coupée » (équivalent `thinking_replay`) :
                    # un appel qui boucle dans sa trace de raisonnement ne doit
                    # pas tuer la sonde — appel différent, clé dérivée.
                    text, _call = await gateway.complete_text(
                        session=s,
                        role="translator",
                        messages=_probe_translate_messages(source, source_language, target_language),
                        idempotency_key=idempotency_key(key, "sans-pensée"),
                        prompt_version=prompt_version,
                        temperature=0.0,
                        thinking=False,
                    )
                translations[kind] = text
                # Au fil de l'eau : la sonde (et son cache idempotent) survit à un
                # arrêt — et la transaction reste close pendant l'appel suivant
                # (sinon verrou SQLite partagé entre unités parallèles = deadlock).
                await s.commit()
        return _Translated(
            seg_id=seg.id,
            source_text=seg.source_text,
            substituted=substituted,
            orig=translations["orig"],
            sub=translations["sub"],
            masked_translation=translations["masked"],
            present=frozenset(present),
        )

    translated = [
        r
        for r in await fan_out(
            list(segments), _translate, limit=unit_limit(session_factory, concurrency)
        )
        if r is not None
    ]

    # Vague 2 — jugements (modèle `judge`) : un seul modèle pour tous les segments.
    async def _judge(probed: _Translated) -> tuple[str, float, str, frozenset[str]]:
        async with unit_session(session_factory, session) as s:
            confidences: dict[str, float] = {}
            for kind, source, target in (
                ("orig", probed.source_text, probed.orig),
                ("sub", probed.substituted, probed.sub),
            ):
                result, _call = await gateway.complete(
                    session=s,
                    role="judge",
                    messages=_probe_judge_messages(
                        source, target, source_language, target_language
                    ),
                    schema=JudgeResult,
                    idempotency_key=idempotency_key(
                        "contam-judge",
                        kind,
                        probed.seg_id,
                        source_language,
                        target_language,
                        map_digest,
                        prompt_version,
                        judge_model,
                    ),
                    prompt_version=prompt_version,
                    temperature=0.0,
                )
                confidences[kind] = result.confidence
                # Frontière d'unité : transaction close avant l'appel suivant
                # (verrou SQLite partagé entre unités parallèles sinon).
                await s.commit()
        return (
            probed.seg_id,
            confidences["orig"] - confidences["sub"],
            probed.masked_translation,
            probed.present,
        )

    probed_results = await fan_out(
        translated, _judge, limit=unit_limit(session_factory, concurrency)
    )
    drops = [drop for _seg_id, drop, _masked, _present in probed_results]
    masked_outputs = {seg_id: masked for seg_id, _drop, masked, _present in probed_results}
    entity_ids_by_segment = {
        seg_id: present for seg_id, _drop, _masked, present in probed_results
    }
    probed = len(probed_results)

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
