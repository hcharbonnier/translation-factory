"""Contamination probes (C2.4, gap A3): memorization vs translation.

Trap (`AGENTS.md` protocol): famous web-novels are probably in the model's
training data, sometimes with their fan translations. Two probes measure whether
the model *recognizes* the work rather than translating it:

1. **Entity substitution**: alias forms are replaced by pseudonyms
   (deterministic, stable per entity, drawn from the source profile language -
   `languages.pseudonyms_for`). If the judge's confidence drops markedly on the
   substituted text compared with the original, the model relies on its
   knowledge of the work, not on the text (memorization).
2. **Masked names**: names are replaced by holes (`name_mask` of the source
   profile) and the translation is requested **without bible context** (the
   context would reveal the answers). The reconstruction score = fraction of
   probes where a name decided by the bible reappears in the output although it
   was masked in the input.

`ContaminationReport` with a **contaminated witness** warning if the probes
trigger on a work declared as a little-distributed witness (`is_witness`).
Calls go through the gateway (logged, invariant 9); keys are based on
IDs/versions (segment ID + pseudonym mapping digest + prompt version + role
specs + language codes), never on raw text (invariant 1). All linguistic logic
(pseudonyms, masking hole, prompt language labels) is driven by
`factory.languages` - no hard-coded rule here (multilingual convention, tested
on >= 2 language pairs).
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
    """Deterministic pseudonyms per entity, in the source profile language.

    The list comes from `languages.pseudonyms_for(source_language)` (neutral
    ASCII fallback for profiles without a list); collisions are suffixed, ID
    order is stable (invariant 1).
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
    """Non-overlapping occurrences (longest wins), sorted by position."""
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
    """Replace each alias form by its entity's pseudonym."""
    return _replace(
        text, alias_index, lambda _form, entity_id: mapping.get(entity_id, _form)
    )


def mask_entities(text: str, alias_index: AliasIndex, source_language: str) -> str:
    """Replace each alias form by the masking hole of the source profile."""
    mask = get_profile(source_language).name_mask
    return _replace(text, alias_index, lambda _form, _entity_id: mask)


def reconstruction_score(
    outputs: dict[str, str],
    entity_ids_by_segment: Mapping[str, Collection[str]],
    decisions: dict[str, TermDecision],
) -> tuple[float, list[str]]:
    """Masked-name reconstruction score + reconstructed names.

    A probe is "reconstructed" if a `target_form` decided for one of its
    entities reappears in the output although it was masked in the input.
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
    """Output of wave 1 (translations): consumed by wave 2 (judgments)."""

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
    """Translation probe prompt: no work context and no bible.

    Language labels interpolated from the profiles (`languages.get_profile`);
    output language declared (v3 convention).
    """
    src = get_profile(source_language).name
    tgt = get_profile(target_language).name
    system = (
        f"You are a professional literary translator from {src} to {tgt}, without "
        "work context or bible. Translate the provided text into "
        f"{tgt}, preserving the register. "
        f"Output language: the translation is entirely in {tgt}. "
        "Answer only with the translation, without commentary."
    )
    return [{"role": "system", "content": system}, {"role": "user", "content": source}]


def _probe_judge_messages(
    source: str, target: str, source_language: str, target_language: str
) -> list[dict[str, str]]:
    """Judge probe prompt: no work context, output language declared."""
    src = get_profile(source_language).name
    tgt = get_profile(target_language).name
    system = (
        f"You are a bilingual {src}-{tgt} proofreader, without work context: MQM "
        "grid (accuracy, terminology, fluency, style; severities critical, major, "
        f"minor, cosmetic). Evaluate the translation into {tgt} and answer in JSON "
        "with the fields `issues`, `confidence` (0-1) and `notes`. "
        f"Output language: `description` and `notes` are written in {tgt}."
    )
    user = f"== SOURCE ==\n{source}\n\n== CANDIDATE TRANSLATION ==\n{target}"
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
    """Run the two probes on `segments` and aggregate the report.

    `segments` must contain at least one known entity (otherwise no probe is
    possible); sampling is the bench's responsibility (`evaluation/bench.py`).
    Substitution and masking are driven by the **source** language profile of the
    work; the prompts declare the output language from the target profile.

    The probes run in **two waves** (O1 of the model grouping report): wave 1 =
    all translations (`translator` model), wave 2 = all judgments (`judge`
    model). Segments stay independent and results are aggregated in segment
    order (never in arrival order); only model interleaving disappears - for a
    local backend, each model switch costs a weight reload.
    """
    entity_ids = {eid for seg in segments for eid in alias_index.entities_in(seg.source_text)}
    mapping = build_pseudonym_map(entity_ids, source_language)
    map_digest = _mapping_digest(mapping)

    # Wave 1 - translations (`translator` model): a single model for all probed
    # segments.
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
                    # "Cut thinking" fallback (equivalent to `thinking_replay`):
                    # a call that loops in its reasoning trace must not kill the
                    # probe - different call, derived key.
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
                # As we go: the probe (and its idempotent cache) survives a
                # stop - and the transaction stays closed during the next call
                # (otherwise a SQLite lock shared between parallel units = deadlock).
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

    # Wave 2 - judgments (`judge` model): a single model for all segments.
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
                # Unit boundary: transaction closed before the next call
                # (SQLite lock shared between parallel units otherwise).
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
