"""Pre-pass, editorial naming: the `namer` role (naming plan N2, D-N2).

The `namer` settles **all** the still undecided entities (D-N1/D-N2), not only
those that no mechanical rule settled: the mechanical form (pinyin, Hepburn) is
a **candidate** provided to the model, never a persisted decision. Already
persisted decisions (human, inherited from a series, previous batches) remain
out of scope and are never re-settled (D-N8).

The `namer` decides per batch, with the persistence conventions of the
nomenclature (`TermDecision`, `auteur="namer"`, `version=1`, append-only,
idempotent per entity). Safe degradations (never a lost entity):
- an entity absent from the batch response remains **undecided**;
- a target form in exact collision (within the batch or with an already settled
  form) is discarded, the entity remains undecided;
- an unknown `entity_id` or an empty form is discarded (mechanical validation);
- a transliteration outside the candidates is brought back to the default
  candidate (observable normalization), never lost;
- a `keep` policy forces the source form (traced choice, D-N10). The
  `translate` policy is not applied here: the review routes the violations.

Idempotency: one key per (work, batch ID fingerprint, mechanical candidate
fingerprint, prompt version, model, input format version) -- never raw text as
a key (invariant 1). The key changes with the mechanical candidates.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from factory.context.alias_index import AliasIndex
from factory.db.orm import Entity, StyleGuide, Summary, TermDecision
from factory.languages import get_profile
from factory.llm.client import CallPlan, LlmGateway, idempotency_key, prompt_fingerprint
from factory.llm.parallel import DEFAULT_PHASE_CONCURRENCY, fan_out, unit_limit, unit_session
from factory.models.ir import Work
from factory.models.prepass import NamingBatch
from factory.orchestration.progress import counter, progress_event
from factory.prepass.nomenclature import (
    MECHANICAL_CANDIDATE_VERSION,
    NomenclatureDecision,
    collision_rank_note,
    decide,
    mechanical_candidates,
)
from factory.prepass.reduce import ResolvedEntity, entity_id
from factory.translation_policy import (
    PolicyValue,
    entity_dimension,
    name_policy_fingerprint,
    normalize_policy,
    policy_block,
    policy_payload,
    value_for_entity,
)

logger = logging.getLogger(__name__)

NAMING_PROMPT_FILE = "namer.md"

#: Version of the naming input format: enters the idempotency key.
#: Changing the **form** of the input replays the naming (invariant 1). Version 2:
#: each entity carries the mechanical form, its strategy and the bounded list of
#: candidates (D-N2), and the key includes the fingerprint of these candidates.
NAMING_INPUT_VERSION = 2

#: Entities per batch: bounds the namer output (one decision + justification per
#: entity, so 30 entities stay far from gateway timeouts).
NAMING_CHUNK = 30

#: Occurrence excerpts per entity in the batch (the first of the corpus).
NAMING_EXCERPTS = 2

#: Confidence marker of the **historical** justification (namer decisions
#: persisted before the dedicated column, N5 / migration `0020`): re-read on
#: resume when the column is `NULL`, never rewritten.
_CONFIDENCE_RE = re.compile(r"Confiance : (\d+(?:\.\d+)?)")


def _confidence_from_justification(justification: str | None) -> float | None:
    """Confidence re-read from the **historical** justification of the namer (N5).

    Resume bridge: decisions persisted before the `term_decisions.confidence`
    column (migration `0020`) carry their confidence as a marker
    "Confiance : 0.75." -- never re-settled, they keep their risk routing. A row
    without a marker (other author, recent format) returns `None`: the decision
    is then never routed on confidence (N3: safe degradation).
    """
    if not justification:
        return None
    match = _CONFIDENCE_RE.search(justification)
    return float(match.group(1)) if match is not None else None

#: Maximum length of an excerpt (characters): a cue, not the chapter.
NAMING_EXCERPT_CHARS = 200

#: Already settled decisions announced to the namer (batch consistency): bounded,
#: most frequent first.
NAMING_PRIOR_DECISIONS = 200

Checkpoint = Callable[[], Awaitable[None]]
# Standard progress (W6): `{phase, current, total, message}`.
NamingProgressFn = Callable[[dict[str, Any]], Awaitable[None]]


def load_namer_prompt(prompts_dir: str | Path, version: str) -> str | None:
    """System naming prompt from `prompts/{version}/namer.md` (None if absent).

    Versioned like all prompts: the version label enters the idempotency keys
    (invariant 6).
    """
    path = Path(prompts_dir) / version / NAMING_PROMPT_FILE
    return path.read_text(encoding="utf-8") if path.is_file() else None


def format_namer_prompt(
    prompt_text: str, source_language: str = "zh-s", target_language: str = "fr"
) -> str:
    """Format the naming prompt: language profile labels."""
    src = get_profile(source_language).name
    tgt = get_profile(target_language).name
    return prompt_text.replace("__SOURCE_LANGUAGE__", src).replace("__TARGET_LANGUAGE__", tgt)


def namer_system_prompt(
    prompts_dir: str | Path,
    version: str,
    source_language: str = "zh-s",
    target_language: str = "fr",
) -> str | None:
    """System prompt of the namer, or `None` if the version does not embed `namer.md`."""
    prompt_text = load_namer_prompt(prompts_dir, version)
    if prompt_text is None:
        return None
    return format_namer_prompt(prompt_text, source_language, target_language)


async def decided_entity_ids(session: AsyncSession, work_id: str) -> set[str]:
    """Entities of the work already settled, whatever the author.

    D-N8: a decision inherited from a series or corrected by a human is **never**
    re-settled; a pre-pass resume does not pay again for already completed naming
    batches either. Scoping by work follows the `entities` join (the entity ID
    embeds the work, the rows inherited from a series are copied **into** the
    child work -- scoping preserved).
    """
    rows = (
        await session.execute(
            select(TermDecision.entity_id)
            .join(Entity, Entity.id == TermDecision.entity_id)
            .where(Entity.work_id == work_id)
        )
    ).scalars().all()
    return set(rows)


def select_unnamed(
    work_id: str, entities: list[ResolvedEntity], decided_ids: set[str]
) -> list[ResolvedEntity]:
    """Entities without a decision (decreasing frequency) -- the namer's scope.

    The `(-frequency, canonical form)` sort guarantees deterministic batches
    whatever the arrival order of the reduction (invariant 1).
    """
    unnamed = [
        e
        for e in entities
        if entity_id(work_id, e.canonical_form) not in decided_ids
    ]
    return sorted(unnamed, key=lambda e: (-e.frequency, e.canonical_form))


def _occurrences(
    work: Work, entities: list[ResolvedEntity]
) -> dict[str, list[dict[str, str]]]:
    """First excerpts per entity: one scan of the corpus, deterministic.

    Aho-Corasick on the canonical forms and aliases of the batch entities
    (invariant 3: exact matching, no vector search); chapters in order, segments
    in order -- only the first `NAMING_EXCERPTS` occurrences. The excerpts carry
    the segment ID (stable cue, never raw text as a key).
    """
    wanted = {entity_id(work.id, e.canonical_form): e for e in entities}
    index = AliasIndex(
        [
            (alias, eid)
            for eid, e in wanted.items()
            for alias in (e.canonical_form, *e.aliases)
        ]
    )
    found: dict[str, list[dict[str, str]]] = {eid: [] for eid in wanted}
    remaining = len(wanted) * NAMING_EXCERPTS
    if remaining == 0:
        return found
    for chapter in sorted(work.chapters, key=lambda c: c.index):
        for seg in sorted(chapter.segments, key=lambda s: s.index):
            if remaining <= 0:
                return found
            for eid in sorted(index.entities_in(seg.source_text)):
                if len(found[eid]) < NAMING_EXCERPTS:
                    found[eid].append(
                        {
                            "segment_id": seg.id,
                            "excerpt": seg.source_text[:NAMING_EXCERPT_CHARS],
                        }
                    )
                    remaining -= 1
    return found


def build_naming_payload(
    work: Work,
    batch: list[ResolvedEntity],
    occurrences: dict[str, list[dict[str, str]]],
    *,
    work_summary: str | None = None,
    style_guide: dict[str, Any] | None = None,
    prior_decisions: list[dict[str, str]] | None = None,
    translation_policy: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Body of the user message for a naming batch.

    Header (editorial consistency): work summary, style guide, already settled
    target forms (inherited from a series, previous batches). Then one entry per
    entity of the batch: the excerpts provide the material for the decisions; an
    entity without an excerpt (form hallucinated by extraction) is still
    presented: the namer decides on the form alone.

    Each entity also carries the default mechanical form (`forme_mecanique`), its
    strategy (`strategie_mecanique`) and the bounded list of deterministic
    candidates (`formes_mecaniques_candidates`, default form first): these are
    **candidates** (D-N2), never decisions. Profiles without transliteration
    return `None` and an empty list.

    The name policy of the work is attached to each entity: one constraint per
    category (characters, organizations, places) accompanies the form, so that
    the namer never applies it to the wrong type.
    """
    policy = normalize_policy(
        translation_policy if translation_policy is not None else work.translation_policy
    )
    entities_payload = []
    for e in batch:
        dimension = entity_dimension(e.type)
        candidates = mechanical_candidates(e, work.source_language)
        default_form = candidates[0] if candidates else None
        strategy = decide(e, work.source_language).strategie if default_form is not None else None
        entities_payload.append(
            {
                "entity_id": entity_id(work.id, e.canonical_form),
                "canonical_form": e.canonical_form,
                "type": e.type.value,
                "frequency": e.frequency,
                "first_chapter": e.first_chapter,
                "aliases": sorted(e.aliases),
                "occurrences": occurrences.get(entity_id(work.id, e.canonical_form), []),
                "politique_de_traduction_des_noms": (
                    policy[dimension.value] if dimension is not None else "auto"
                ),
                "forme_mecanique": default_form,
                "strategie_mecanique": strategy,
                "formes_mecaniques_candidates": candidates,
            }
        )
    return {
        "oeuvre": work.title,
        "source": get_profile(work.source_language).name,
        "cible": get_profile(work.target_language).name,
        "resume_oeuvre": work_summary,
        "guide_de_style": style_guide,
        "decisions_deja_arrettees": prior_decisions or [],
        "politique_de_traduction_des_noms": policy_payload(policy),
        "entites_a_trancher": entities_payload,
    }


def _lot_digest(
    work_id: str, batch: list[ResolvedEntity], source_language: str = "zh-s"
) -> str:
    """Fingerprint of the batch IDs and mechanical candidates (sorted).

    The key never carries raw text: only fingerprints are concatenated by
    `idempotency_key`. The candidate fingerprint changes as soon as a candidate
    (form or order) changes, which replays the naming (D-N2, invariant 6).
    """
    entries = [
        {
            "entity_id": entity_id(work_id, e.canonical_form),
            "candidates": mechanical_candidates(e, source_language),
        }
        for e in sorted(batch, key=lambda item: entity_id(work_id, item.canonical_form))
    ]
    payload = json.dumps(
        {
            "v": NAMING_INPUT_VERSION,
            "candidate_version": MECHANICAL_CANDIDATE_VERSION,
            "entities": entries,
        },
        ensure_ascii=False,
        sort_keys=True,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _with_collision_note(decision: Any, note: str) -> Any:
    """Add an internal collision marker to the justification of a decision."""
    justification = (decision.justification or "").strip()
    separator = " ; " if justification else ""
    return decision.model_copy(
        update={"justification": f"{justification}{separator}{note}"}
    )


def _validate_batch(
    work_id: str,
    batch: list[ResolvedEntity],
    result: NamingBatch,
    taken_forms: set[str],
    *,
    source_language: str = "zh-s",
    translation_policy: dict[str, Any] | None = None,
    stats: dict[str, int] | None = None,
    resolve_collisions: bool = False,
    existing_forms: set[str] | None = None,
) -> list[tuple[ResolvedEntity, Any]]:
    """Mechanical validation of a namer response (never a lost entity).

    - unknown `entity_id`: discarded;
    - empty `target_form`: discarded (the schema already requires it, the
      validation is **deliberately** redundant: the schema is the LLM boundary,
      the mechanics is the system boundary);
    - `transliterate` outside the candidates: the form is brought back to the
      default candidate (empty list: no constraint), the entity is never
      discarded; the `transliteration_normalized` counter and a log make the gap
      visible;
    - `keep` policy applicable to the type: the strategy and the source form are
      forced (explicit choice, D-N10), counter `policy_kept`;
    - exact collision within the batch: the first entity by frequency order wins,
      the following ones remain undecided;
    - collision with an already settled form (`taken_forms`): discarded;
    - `short_form` outside character: ignored.

    `resolve_collisions` (automatic routing of `delta` entities, w003): a
    collision no longer discards the decision. The form remains unchanged, the
    justification carries the deterministic rank (within scope, computed after
    validation) or the mention of an existing decision (out of scope, never
    modified). The namer therefore always finishes on its scope; the targeted
    review then routes the collisions to the council.

    `existing_forms`: already decided forms **out of scope** (to distinguish, in
    the marking, a collision with an existing decision from a collision with a
    decision of the current run accepted in a previous batch).

    The `translate` policy is **not** applied here: the review routes the
    violations; `meaningful`/`auto` constrain nothing.

    Returns the validated (entity, decision) pairs, in batch order.
    """
    by_id = {entity_id(work_id, e.canonical_form): e for e in batch}
    policy = normalize_policy(translation_policy)
    existing_forms = existing_forms or set()
    seen_forms: set[str] = set()
    validated: list[tuple[ResolvedEntity, Any]] = []
    for decision in result.decisions:
        entity = by_id.get(decision.entity_id)
        if entity is None:
            continue
        if value_for_entity(policy, entity.type) == PolicyValue.KEEP:
            forced = decision.strategie != "keep" or (
                decision.target_form.strip() != entity.canonical_form
            )
            if forced and stats is not None:
                stats["policy_kept"] = stats.get("policy_kept", 0) + 1
            decision = decision.model_copy(
                update={"strategie": "keep", "target_form": entity.canonical_form}
            )
        form = decision.target_form.strip()
        if not form:
            continue
        if decision.strategie == "transliterate":
            candidates = mechanical_candidates(entity, source_language)
            if candidates and form not in candidates:
                default = candidates[0]
                if stats is not None:
                    stats["transliteration_normalized"] = (
                        stats.get("transliteration_normalized", 0) + 1
                    )
                logger.warning(
                    "transliteration namer normalisée vers le candidat mécanique "
                    "par défaut",
                    extra={
                        "entity_id": decision.entity_id,
                        "returned_form": form,
                        "candidate": default,
                    },
                )
                decision = decision.model_copy(update={"target_form": default})
                form = default
        if form in seen_forms or form in taken_forms:
            if not resolve_collisions:
                continue
            if form in existing_forms and form not in seen_forms:
                decision = _with_collision_note(
                    decision,
                    f"collision de forme cible « {form} » avec une décision "
                    "existante ; marquage interne (décision existante conservée)",
                )
        seen_forms.add(form)
        validated.append((entity, decision))
    return validated


def _decision_row(
    work: Work, entity: ResolvedEntity, decision: Any
) -> NomenclatureDecision:
    """Equivalent nomenclature decision (shared review and persistence).

    `confidence` travels as data (risk routing of the review, N3) and lives in a
    column at persistence (N5, migration `0020`) -- no more marker in the
    justification, which remains the reasoning alone; `mechanical_form` remains
    `None` -- an editorial decision has no mechanical form (D-N2 level 1).
    """
    parts = [decision.justification.strip()]
    if decision.short_form and entity.type.value == "character":
        parts.append(f"Short form: {decision.short_form}.")
    return NomenclatureDecision(
        entity=entity,
        target_form=decision.target_form.strip(),
        strategie=f"namer : {decision.strategie}",
        justification=" ".join(parts),
        mechanical_form=None,
        confidence=decision.confidence,
    )


async def _persist_naming_decisions(
    session: AsyncSession, work: Work, decisions: list[NomenclatureDecision]
) -> None:
    """Persist the namer decisions (`version=1`, append-only, idempotent).

    Same conventions as `nomenclature.persist_decisions`: an entity already
    settled (whatever the author) is never re-settled here.
    """
    for d in decisions:
        eid = entity_id(work.id, d.entity.canonical_form)
        existing = (
            (
                await session.execute(
                    select(TermDecision).where(
                        TermDecision.entity_id == eid, TermDecision.version == 1
                    )
                )
            )
            .scalars()
            .first()
        )
        if existing is not None:
            continue
        session.add(
            TermDecision(
                entity_id=eid,
                target_form=d.target_form,
                strategie=d.strategie,
                justification=d.justification,
                valid_from_chapter=d.entity.first_chapter,
                version=1,
                auteur="namer",
                confidence=d.confidence,
            )
        )
    await session.flush()


def _annotate_collision_ranks(
    work_id: str,
    validated_batches: list[list[tuple[ResolvedEntity, Any]]],
) -> list[list[tuple[ResolvedEntity, Any]]]:
    """Mark the within-scope target form collisions (w003).

    The rank is computed over the whole validated scope, not batch by batch:
    the order is `-frequency`, then canonical form -- the same as
    `nomenclature.disambiguate_collisions`. The target form is never modified;
    only the justification carries the internal marking.
    """
    entries: list[tuple[str, int, str, str]] = []
    for validated in validated_batches:
        for entity, decision in validated:
            entries.append(
                (
                    entity_id(work_id, entity.canonical_form),
                    entity.frequency,
                    entity.canonical_form,
                    decision.target_form.strip(),
                )
            )
    by_form: dict[str, list[tuple[str, int, str, str]]] = {}
    for entry in entries:
        by_form.setdefault(entry[3], []).append(entry)
    notes: dict[tuple[str, str], str] = {}
    for form, group in by_form.items():
        if len(group) < 2:
            continue
        ordered = sorted(group, key=lambda item: (-item[1], item[2]))
        total = len(ordered)
        for rank, (eid, _frequency, _canonical, _form) in enumerate(ordered, start=1):
            notes[(eid, form)] = collision_rank_note(form, rank, total)
    if not notes:
        return validated_batches
    annotated: list[list[tuple[ResolvedEntity, Any]]] = []
    for validated in validated_batches:
        annotated.append(
            [
                (
                    entity,
                    _with_collision_note(
                        decision,
                        notes[
                            (
                                entity_id(work_id, entity.canonical_form),
                                decision.target_form.strip(),
                            )
                        ],
                    )
                    if (
                        entity_id(work_id, entity.canonical_form),
                        decision.target_form.strip(),
                    )
                    in notes
                    else decision,
                )
                for entity, decision in validated
            ]
        )
    return annotated


async def _work_summary(session: AsyncSession, work_id: str) -> str | None:
    """Most recent work summary (`scope="work"`), if any."""
    row = (
        (
            await session.execute(
                select(Summary)
                .where(
                    Summary.work_id == work_id,
                    Summary.scope == "work",
                )
                .order_by(Summary.version.desc())
                .limit(1)
            )
        )
        .scalars()
        .first()
    )
    return row.text if row is not None else None


async def _style_guide(session: AsyncSession, work_id: str) -> dict[str, Any] | None:
    """Most recent style guide, if any (necessarily: naming comes after the style
    guide stage in the pre-pass chain)."""
    row = (
        (
            await session.execute(
                select(StyleGuide)
                .where(StyleGuide.work_id == work_id)
                .order_by(StyleGuide.version.desc())
                .limit(1)
            )
        )
        .scalars()
        .first()
    )
    return row.content if row is not None else None


async def name_entities(
    gateway: LlmGateway,
    session: AsyncSession,
    work: Work,
    entities: list[ResolvedEntity],
    *,
    system_prompt: str,
    prompt_version: str,
    model: str,
    role: str = "namer",
    decided_ids: set[str] | None = None,
    checkpoint: Checkpoint | None = None,
    progress: NamingProgressFn | None = None,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
    concurrency: int = DEFAULT_PHASE_CONCURRENCY,
) -> list[NomenclatureDecision]:
    """Name the still undecided entities (role `namer`, plan N2).

    Since D-N2, the scope is **all** entities without a decision, not only those
    that no mechanical rule settled: the mechanical form is a candidate provided
    in the payload, never a persisted decision.

    `role`: `namer` if configured, `analyst` fallback (the pipeline decides); the
    effective `model` enters the idempotency key (invariant 6).
    `decided_ids`: entities already settled **outside the database** (decisions
    of a previous call of the run) -- the decisions in the database are read here
    (D-N8). The batches are independent: they run in parallel (one session per
    batch), the validated decisions are aggregated in batch order, never in
    arrival order.

    Return: **all** the namer decisions in the database for these entities (those
    of the current run and those of an earlier resume), wrapped in
    `NomenclatureDecision` (review and persistence share the nomenclature
    conventions). Inter-batch consistency is held by sequential validation in
    batch order: already settled forms, then those accepted by previous batches,
    are excluded from collisions.
    """
    if decided_ids is None:
        decided_ids = set()
    decided_ids = decided_ids | await decided_entity_ids(session, work.id)
    unnamed = select_unnamed(work.id, entities, decided_ids)
    if not unnamed:
        return await stored_naming_decisions(session, work, entities)
    batches = [
        unnamed[i : i + NAMING_CHUNK] for i in range(0, len(unnamed), NAMING_CHUNK)
    ]
    await _naming_report(
        progress, 0, len(batches), "nommage des entités non décidées"
    )
    # Batch headers: work summary and style guide already exist at this stage of
    # the chain; the already settled forms bound the consistency (all versions
    # combined -- an unused form is safer than a reused form).
    work_summary = await _work_summary(session, work.id)
    style_guide = await _style_guide(session, work.id)
    # Name policy: explicit system block + copy in each entity of the batch. The
    # fingerprint enters the key: a policy change replays the naming of the
    # entities **still undecided**, never the decisions already made.
    policy = normalize_policy(work.translation_policy)
    system_with_policy = f"{system_prompt}\n\n{policy_block(policy)}"
    policy_print = name_policy_fingerprint(policy)
    decided_rows = (
        (
            await session.execute(
                select(TermDecision)
                .join(Entity, Entity.id == TermDecision.entity_id)
                .where(Entity.work_id == work.id)
                .order_by(TermDecision.entity_id)
            )
        )
        .scalars()
        .all()
    )
    all_decided_forms: dict[str, str] = {
        d.target_form: d.strategie or "" for d in decided_rows
    }
    done = 0

    async def _one(indexed: tuple[int, list[ResolvedEntity]]) -> NamingBatch:
        nonlocal done
        lot, batch = indexed
        if checkpoint is not None:
            await checkpoint()
        payload = build_naming_payload(
            work,
            batch,
            _occurrences(work, batch),
            work_summary=work_summary,
            style_guide=style_guide,
            prior_decisions=[
                {"target_form": form, "strategie": strategie}
                for form, strategie in sorted(all_decided_forms.items())[
                    :NAMING_PRIOR_DECISIONS
                ]
            ],
            translation_policy=policy,
        )
        user = json.dumps(payload, ensure_ascii=False)
        key = idempotency_key(
            "naming",
            work.id,
            f"b{lot}.{_lot_digest(work.id, batch, work.source_language)}",
            prompt_version,
            model,
            prompt_fingerprint(system_with_policy),
            policy_print,
        )
        plan = CallPlan(
            role=role,
            messages=[
                {"role": "system", "content": system_with_policy},
                {"role": "user", "content": user},
            ],
            key=key,
        )
        # Repair of an unusable response (reasoning loop, truncated output):
        # tightened request + mention of the failure -- different call, own key
        # (invariant 6, folding pattern).
        repair_messages = [dict(message) for message in plan.messages]
        repair_messages[-1]["content"] += (
            "\n\nTa réponse précédente était inutilisable (trop longue ou tronquée). "
            "Réponds brièvement et directement avec le JSON du schéma demandé, "
            "sans commentaire ni détour."
        )
        repair = CallPlan(
            role=role,
            messages=repair_messages,
            key=idempotency_key(key, "repair"),
            thinking=False,
        )
        async with unit_session(session_factory, session) as s:
            result, _call = await gateway.complete_resilient(
                session=s,
                plan=plan,
                schema=NamingBatch,
                prompt_version=prompt_version,
                replays=[repair],
            )
            await s.commit()
        done += 1
        await _naming_report(progress, done, len(batches), f"lot {lot + 1}/{len(batches)}")
        return result

    # The LLM calls of the batches are parallel; **validation and persistence**
    # are sequential, in batch order: the accepted forms of a batch feed
    # `taken_forms` for the following ones, so two entities of different batches
    # never receive the same target form, and the winner is deterministic (batch
    # order, never arrival order).
    results = await fan_out(
        list(enumerate(batches)), _one, limit=unit_limit(session_factory, concurrency)
    )
    taken_forms = set(all_decided_forms)
    validation_stats: dict[str, int] = {}
    for batch, result in zip(batches, results, strict=True):
        validated = _validate_batch(
            work.id,
            batch,
            result,
            taken_forms,
            source_language=work.source_language,
            translation_policy=policy,
            stats=validation_stats,
        )
        lot_decisions = [_decision_row(work, e, d) for e, d in validated]
        await _persist_naming_decisions(session, work, lot_decisions)
        await session.commit()
        taken_forms.update(d.target_form for d in lot_decisions)
    return await stored_naming_decisions(session, work, entities)


async def _persist_rename_decisions(
    session: AsyncSession, work: Work, decisions: list[NomenclatureDecision]
) -> None:
    """Persist the rename decisions: **v+1** per entity, append-only.

    Unlike the pre-pass (`_persist_naming_decisions`, version 1), the migration
    writes a new version **above** the history: the original "identity" decision
    remains consultable (full provenance, invariant 9). The upstream selection
    guarantees that no more recent row exists -- a replay never re-selects an
    entity already re-settled (idempotent, naming plan N7).
    """
    for d in decisions:
        eid = entity_id(work.id, d.entity.canonical_form)
        max_version = (
            (
                await session.execute(
                    select(func.max(TermDecision.version)).where(
                        TermDecision.entity_id == eid
                    )
                )
            ).scalar_one()
        )
        session.add(
            TermDecision(
                entity_id=eid,
                target_form=d.target_form,
                strategie=d.strategie,
                justification=d.justification,
                valid_from_chapter=d.entity.first_chapter,
                version=int(max_version or 0) + 1,
                auteur="namer",
                confidence=d.confidence,
            )
        )
    await session.flush()


async def rename_entities(
    gateway: LlmGateway,
    session: AsyncSession,
    work: Work,
    scope: list[ResolvedEntity],
    *,
    system_prompt: str,
    prompt_version: str,
    model: str,
    role: str = "namer",
    taken_forms: dict[str, str] | None = None,
    checkpoint: Checkpoint | None = None,
    progress: NamingProgressFn | None = None,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
    concurrency: int = DEFAULT_PHASE_CONCURRENCY,
    progress_message: str = "re-nommage des décisions identité héritées",
    resolve_collisions: bool = False,
) -> list[NomenclatureDecision]:
    """Re-settle a **fixed** scope (migration N7): the namer writes a v+1.

    Same batch, same payload, same mechanical validation as `name_entities`
    (whatever the author of the replaced decision) -- only three differences:
    - the scope is **given** (the fallback "identity" decisions selected by
      `bible.rename`), not derived from the entities without a decision;
    - `taken_forms` comes from the caller: the target forms already taken by the
      entities **out of scope** (mechanical, inherited, human) -- the forms of
      the scope are replaced, they do not count as taken;
    - persistence writes a **v+1** append-only (the history remains, D-N8).

    The "already settled decisions" header only announces the out-of-scope
    forms: presenting the "identity" fallback justification to the namer would
    reintroduce the acquiescence bias that N1/D-N1 removed.

    Safe degradation: an entity absent from the response, an empty form, an
    unknown ID or a colliding form **keeps its current decision** (never a lost
    entity, never an empty form) -- the next run re-selects it.
    `resolve_collisions` (delta routing, w003): a collision no longer discards
    the decision, it is kept and marked in its justification (deterministic rank
    within scope, or existing out-of-scope decision never modified); the namer
    always finishes, the review routes to the council.
    A batch response is cached by its key (invariant 6): a replay of the same
    content does not pay for the batch again.

    Return: the re-settled decisions, wrapped in `NomenclatureDecision` (material
    for the targeted review, same conventions as the pre-pass).
    """
    ordered = sorted(scope, key=lambda e: (-e.frequency, e.canonical_form))
    if not ordered:
        return []
    retained = dict(taken_forms or {})
    batches = [
        ordered[i : i + NAMING_CHUNK] for i in range(0, len(ordered), NAMING_CHUNK)
    ]
    await _naming_report(progress, 0, len(batches), progress_message)
    work_summary = await _work_summary(session, work.id)
    style_guide = await _style_guide(session, work.id)
    policy = normalize_policy(work.translation_policy)
    system_with_policy = f"{system_prompt}\n\n{policy_block(policy)}"
    policy_print = name_policy_fingerprint(policy)
    done = 0

    async def _one(indexed: tuple[int, list[ResolvedEntity]]) -> NamingBatch:
        nonlocal done
        lot, batch = indexed
        if checkpoint is not None:
            await checkpoint()
        payload = build_naming_payload(
            work,
            batch,
            _occurrences(work, batch),
            work_summary=work_summary,
            style_guide=style_guide,
            prior_decisions=[
                {"target_form": form, "strategie": strategie}
                for form, strategie in sorted(retained.items())[:NAMING_PRIOR_DECISIONS]
            ],
            translation_policy=policy,
        )
        user = json.dumps(payload, ensure_ascii=False)
        key = idempotency_key(
            "naming",
            work.id,
            f"b{lot}.{_lot_digest(work.id, batch, work.source_language)}",
            prompt_version,
            model,
            prompt_fingerprint(system_with_policy),
            policy_print,
        )
        plan = CallPlan(
            role=role,
            messages=[
                {"role": "system", "content": system_with_policy},
                {"role": "user", "content": user},
            ],
            key=key,
        )
        # Repair of an unusable response (reasoning loop, truncated output):
        # tightened request + mention of the failure -- different call, own key
        # (invariant 6, folding pattern).
        repair_messages = [dict(message) for message in plan.messages]
        repair_messages[-1]["content"] += (
            "\n\nTa réponse précédente était inutilisable (trop longue ou tronquée). "
            "Réponds brièvement et directement avec le JSON du schéma demandé, "
            "sans commentaire ni détour."
        )
        repair = CallPlan(
            role=role,
            messages=repair_messages,
            key=idempotency_key(key, "repair"),
            thinking=False,
        )
        async with unit_session(session_factory, session) as s:
            result, _call = await gateway.complete_resilient(
                session=s,
                plan=plan,
                schema=NamingBatch,
                prompt_version=prompt_version,
                replays=[repair],
            )
            await s.commit()
        done += 1
        await _naming_report(progress, done, len(batches), f"lot {lot + 1}/{len(batches)}")
        return result

    results = await fan_out(
        list(enumerate(batches)), _one, limit=unit_limit(session_factory, concurrency)
    )
    taken = set(retained)
    renamed: list[NomenclatureDecision] = []
    validation_stats: dict[str, int] = {}
    validated_batches: list[list[tuple[ResolvedEntity, Any]]] = []
    for batch, result in zip(batches, results, strict=True):
        validated = _validate_batch(
            work.id,
            batch,
            result,
            taken,
            source_language=work.source_language,
            translation_policy=policy,
            stats=validation_stats,
            resolve_collisions=resolve_collisions,
            existing_forms=set(retained),
        )
        validated_batches.append(validated)
        taken.update(decision.target_form.strip() for _entity, decision in validated)
    if resolve_collisions:
        validated_batches = _annotate_collision_ranks(work.id, validated_batches)
    for validated in validated_batches:
        lot_decisions = [_decision_row(work, e, d) for e, d in validated]
        await _persist_rename_decisions(session, work, lot_decisions)
        await session.commit()
        renamed.extend(lot_decisions)
    return renamed


async def stored_naming_decisions(
    session: AsyncSession, work: Work, entities: list[ResolvedEntity]
) -> list[NomenclatureDecision]:
    """Namer decisions **in the database** (`auteur="namer"`, `version=1`) for these entities.

    Source of truth of the review scope: after a resume (batches already
    committed before a crash), the namer decisions persisted by a previous run
    must be re-read as those of the current run. Deterministic order
    `(-frequency, canonical form)`.
    """
    rows = (
        (
            await session.execute(
                select(TermDecision)
                .join(Entity, Entity.id == TermDecision.entity_id)
                .where(
                    Entity.work_id == work.id,
                    TermDecision.auteur == "namer",
                    TermDecision.version == 1,
                )
            )
        )
        .scalars()
        .all()
    )
    by_entity_id = {entity_id(work.id, e.canonical_form): e for e in entities}
    out: list[NomenclatureDecision] = []
    for row in rows:
        entity = by_entity_id.get(row.entity_id)
        if entity is None:
            continue
        out.append(
            NomenclatureDecision(
                entity=entity,
                target_form=row.target_form,
                strategie=row.strategie or "namer",
                justification=row.justification or "",
                mechanical_form=None,
                # Column first (N5, migration 0020); historical marker as a
                # fallback for rows persisted before the column -- never a
                # re-settling, risk routing keeps its material.
                confidence=(
                    row.confidence
                    if row.confidence is not None
                    else _confidence_from_justification(row.justification)
                ),
            )
        )
    return sorted(out, key=lambda d: (-d.entity.frequency, d.entity.canonical_form))


async def _naming_report(
    progress: NamingProgressFn | None, current: int, total: int, message: str
) -> None:
    """Naming progress segment: restarts from zero per batch."""
    if progress is not None:
        await progress(
            progress_event(
                "nommage",
                current,
                total,
                message,
                task=counter(current, total, "calls", "naming"),
            )
        )
