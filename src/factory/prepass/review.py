"""Pre-pass, cross review (2nd family) + council.

The `reviewer` role re-reads **all** the transmitted decisions (full coverage,
naming plan N3 -- no more implicit cap), in decreasing frequency order, in
batches of `JUDGE_CHUNK`. Risk-based routing (`needs_council`, D-N6) invokes the
`council` role beyond mere disagreement: unconfirmed keeping (`keep`) on a common
type, declared confidence below the threshold, target form collision, composite
entity inconsistency (N4/D-N7, detected mechanically by
`prepass/composition.py`), violation of the explicit name policy of the work
(D-N10) -- even if the reviewer agrees. Collisions are **resolved** (residual
B5): the council receives them as points to settle; `remaining_collisions` keeps
only the identities that the council deliberately leaves identical (justified).

The review is carried by a role **distinct from `judge`**: the judge is a small
model dedicated to translation (high volume, window QA), while the bible review
concerns *terminology* decisions and deserves the most capable model
(AGENTS.md: "the pre-pass deserves the largest QA investment"). Corrections are
persisted as new versions (append-only). M1 criterion: collisions resolved,
decisions justified.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field, replace
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from factory.config import Settings
from factory.db.orm import Entity, LlmCall, TermDecision
from factory.languages import get_profile
from factory.llm.client import CallPlan, LlmGateway, idempotency_key, thinking_replay
from factory.llm.parallel import DEFAULT_PHASE_CONCURRENCY, fan_out, unit_limit, unit_session
from factory.models.bible import EntityType
from factory.models.ir import Work
from factory.models.prepass import CouncilBatchDecision, CouncilVerdict, ReviewResult, ReviewVerdict
from factory.orchestration.progress import counter, progress_event
from factory.prepass import composition
from factory.prepass.nomenclature import NomenclatureDecision
from factory.prepass.reduce import entity_id
from factory.translation_policy import (
    PolicyValue,
    name_policy_fingerprint,
    normalize_policy,
    policy_block,
    value_for_entity,
)

# Review batch size: bounds the judge output (verdicts + reasoning) to stay under
# the gateway timeout -- beyond a single batch, the generation exceeded 20 min
# and the call timed out.
JUDGE_CHUNK = 40
# Council arbitration batch size: one call per disagreement represented 84% of
# the project output tokens (225 calls, ~1,900 output tokens for ~540 input); per
# batch, the same work costs ~1/15 of the calls.
COUNCIL_CHUNK = 15

#: Strategy prefix persisted by the namer (`namer : keep`).
NAMER_STRATEGY_PREFIX = "namer : "

#: Strategy prefix persisted by the council (`council : keep`): same traceability
#: regime as the namer (strategie, justification, auteur).
COUNCIL_STRATEGY_PREFIX = "council : "

#: Confidence carried by a correction from the reviewer proposal when the
#: council is silent and the source decision declares none. The council rendered
#: no confidence: the lowest honest value (0.0) marks the absence of declaration
#: without inventing certainty.
COUNCIL_FALLBACK_CONFIDENCE = 0.0

#: "Common" types (D-N6): a keeping (`keep`) on these types is a warning signal
#: -- the reviewer must confirm it explicitly (`confirm_keep`), otherwise the
#: council settles even in case of agreement. A character is not part of it:
#: keeping a person name is the default convention.
RISKY_KEEP_TYPES: frozenset[EntityType] = frozenset(
    {
        EntityType.FACTION,
        EntityType.TECHNIQUE,
        EntityType.ITEM,
        EntityType.TITLE,
        EntityType.PLACE,
    }
)

# Review progress step: `{phase, current, total, message}` event.
ReviewProgressFn = Callable[[dict[str, Any]], Awaitable[None]]


async def _review_report(
    progress: ReviewProgressFn | None, current: int, total: int, message: str
) -> None:
    """Review progress segment: restarts from zero per request type."""
    if progress is not None:
        await progress(
            progress_event(
                "revue",
                current,
                total,
                message,
                task=counter(current, total, "calls", "review"),
            )
        )


def _judge_system_prompt(
    source_language: str = "zh-s",
    target_language: str = "fr",
    translation_policy: dict[str, Any] | None = None,
) -> str:
    """Reviewer system prompt -- explicit criteria (N3), any language pair.

    The prompt lives in the code and remains versioned by `prompt_version` in the
    idempotency keys (N9); any change of the input rendering (enriched payload)
    replays the review (invariant 6). The name policy of the work is added as a
    block: a keeping (`keep`) required by the policy is not a warning signal, a
    `keep` contrary to the policy is one.
    """
    profile = get_profile(source_language)
    src = profile.name
    tgt = get_profile(target_language).name
    hepburn_note = ""
    if profile.nomenclature == "hepburn":
        hepburn_note = (
            " Les formes cibles sont des romanisations Hepburn automatiques : vérifie en "
            "particulier la lecture des noms propres (lectures arbitraires fréquentes en "
            "japonais) et corrige celles qui sont manifestement erronées."
        )
    return (
        f"Tu es un relecteur indépendant (famille de modèles différente du traducteur) d'une "
        f"bible de terminologie pour une œuvre en {src} traduite en {tgt}. Relis chaque "
        f"décision ; indique si tu es d'accord, sinon propose une forme cible meilleure et "
        "justifie. Critères, pour toute paire de langues : "
        "(a) une conservation (stratégie « keep ») sur un nom commun — faction, technique, "
        "objet, titre, lieu descriptif — est un signal d'alerte : interroge-la ; si elle est "
        "néanmoins justifiée (nom propre sans équivalent, usage établi dans la langue "
        "cible), confirme-la explicitement avec confirm_keep=true ; "
        "(b) vérifie la cohérence entre entités composées partageant une racine : leurs "
        "formes cibles doivent rester compatibles ; "
        "(c) signale les collisions (plusieurs entités avec la même forme cible) ; "
        "(d) vérifie la cohérence de la forme courte quand elle existe ; "
        "(e) quand une forme mécanique (romanisation automatique du profil source) est "
        "fournie, vérifie-la. "
        f"Output language: les justifications et raisons sont rédigées en {tgt}."
        f"{hepburn_note} Réponds UNIQUEMENT en JSON conforme au schéma."
        f"\n\n{policy_block(translation_policy)}"
    )


def _council_batch_system_prompt(
    source_language: str = "zh-s",
    target_language: str = "fr",
    translation_policy: dict[str, Any] | None = None,
) -> str:
    """Council system prompt for a **batch** of points to settle."""
    src = get_profile(source_language).name
    tgt = get_profile(target_language).name
    return (
        f"Tu es un conseil de traduction. Plusieurs points de la bible demandent une décision "
        f"définitive : désaccords du relecteur, conservations (« keep ») non confirmées, "
        f"confiances déclarées basses, collisions de forme cible, incohérences d'entités "
        f"composées (œuvre en {src}, cible {tgt}). "
        f"Tranche **chaque** point de manière définitive et justifie ; dans une collision, "
        f"propose des formes cibles distinctes par entité, sauf identité délibérée — et alors "
        f"justifiée ; dans une incohérence d'entités composées, propose une forme cible qui "
        f"rétablit la cohérence : la composante doit se retrouver dans le composé. "
        f"Pour chaque point, déclare aussi `strategie` (une valeur parmi keep, translate, "
        f"transliterate, hybrid) et `confidence` (nombre entre 0 et 1) : aucune décision "
        f"du conseil n'est admise sans ces deux champs. "
        f"Output language: les justifications sont rédigées en {tgt}. Réponds "
        "UNIQUEMENT en JSON conforme au schéma : une décision par point, avec le même "
        "`entity_id` que celui du point."
        f"\n\n{policy_block(translation_policy)}"
    )


def bare_strategy(strategie: str) -> str:
    """Bare strategy part of a persisted `strategie` (`namer : keep` -> `keep`)."""
    for prefix in (NAMER_STRATEGY_PREFIX, COUNCIL_STRATEGY_PREFIX):
        if strategie.startswith(prefix):
            return strategie[len(prefix) :]
    return strategie


def _resolved_threshold(threshold: float | None) -> float:
    """Effective confidence threshold: explicit parameter, otherwise `Settings`."""
    if threshold is None:
        return Settings().naming_confidence_threshold
    return threshold


def _policy_reasons(
    decision: NomenclatureDecision, policy: Mapping[str, Any]
) -> list[str]:
    """Objective reasons from the name policy of the work (D-N10).

    An explicit policy makes the decision measurable: `keep` requires the bare
    strategy `keep` **and** the source form as target form (traced choice,
    invariant 2); `translate` requires a `translate` or `hybrid` strategy (`keep`
    and `transliterate` contradict the choice). `meaningful` requires an
    arbitration as soon as the decision does not settle the meaning: a
    transliteration, a hybrid or a keeping on a constrainable category
    (characters, organizations, places) leaves open the question "does the name
    carry a meaning?" -- it is a judgment, the council settles. A decision
    already `translate` has nothing to arbitrate; `auto` constrains nothing. The
    types outside the three categories remain without a policy
    (`value_for_entity` returns `auto`).
    """
    value = value_for_entity(policy, decision.entity.type)
    strategy = bare_strategy(decision.strategie)
    if value is PolicyValue.KEEP:
        if strategy != "keep" or decision.target_form != decision.entity.canonical_form:
            return ["politique de noms : conservation exigée"]
    elif value is PolicyValue.TRANSLATE and strategy not in {"translate", "hybrid"}:
        return ["politique de noms : traduction exigée"]
    elif value is PolicyValue.MEANINGFUL and strategy in {"keep", "transliterate", "hybrid"}:
        return ["politique de noms : sens du nom à arbitrer"]
    return []


def _council_reasons(
    verdict: ReviewVerdict,
    decision: NomenclatureDecision,
    *,
    in_collision: bool,
    threshold: float,
    in_composite: bool = False,
    policy: Mapping[str, Any] | None = None,
) -> list[str]:
    """Council routing reasons (D-N6), each evaluated independently.

    (i) reviewer disagreement **with** a proposed form;
    (ii) keeping (`keep`) on a common type that the reviewer did not confirm
    explicitly (`confirm_keep`);
    (iii) declared confidence below the threshold -- a mechanical decision
    (confidence `None`) never routes on this reason;
    (iv) target form collision;
    (v) composite entity inconsistency (N4/D-N7: mechanical signal of
    `prepass/composition.py`, on the **enclosing entity** -- its target form must
    contain that of the component);
    (vi) violation of the explicit name policy of the work (D-N10): additive,
    even when the reviewer agrees.

    `policy` normalized (`normalize_policy`); `None` adds no constraint. The
    historical reasons remain independent and in the same order; the policy
    reasons are added at the end.
    """
    reasons: list[str] = []
    if (not verdict.agree) and verdict.proposed_target_form:
        reasons.append("désaccord du relecteur")
    if (
        bare_strategy(decision.strategie) == "keep"
        and decision.entity.type in RISKY_KEEP_TYPES
        and not verdict.confirm_keep
    ):
        reasons.append("conservation non confirmée (keep)")
    if decision.confidence is not None and decision.confidence < threshold:
        reasons.append(
            f"confiance déclarée basse ({decision.confidence:.2f} < {threshold:.2f})"
        )
    if in_collision:
        reasons.append("collision de forme cible")
    if in_composite:
        reasons.append("incohérence d'entité composée")
    if policy is not None:
        reasons.extend(_policy_reasons(decision, policy))
    return reasons


def needs_council(
    verdict: ReviewVerdict,
    decision: NomenclatureDecision,
    *,
    in_collision: bool = False,
    threshold: float | None = None,
    in_composite: bool = False,
    policy: Mapping[str, Any] | None = None,
) -> bool:
    """Truth table of risk-based routing (pure, D-N6/N3).

    The council is invoked if **at least one** reason holds (see
    `_council_reasons`) -- including when the reviewer agrees. `threshold`:
    confidence threshold, read from `Settings.naming_confidence_threshold` by
    default. `policy`: normalized name policy (D-N10), `None` = no constraint
    (historical behavior).
    """
    reasons = _council_reasons(
        verdict,
        decision,
        in_collision=in_collision,
        threshold=_resolved_threshold(threshold),
        in_composite=in_composite,
        policy=policy,
    )
    return bool(reasons)


@dataclass(frozen=True)
class Collision:
    target_form: str
    entity_ids: list[str]
    #: Council justification when the form identity is **deliberate** (group
    #: entirely re-settled toward the same form); `None` otherwise (collision
    #: left as-is, never silently resolved).
    justification: str | None = None


@dataclass(frozen=True)
class Correction:
    """Council correction, aligned with the traceability of a namer decision.

    `strategie` (prefixed `council : `), `confidence`, `valid_from_chapter` and
    the provenance fields are persisted as-is: a council decision is never
    written with a null strategy or without confidence.
    """

    entity_id: str
    target_form: str
    justification: str
    auteur: str
    strategie: str | None = None
    confidence: float | None = None
    valid_from_chapter: int | None = None
    valid_to_chapter: int | None = None
    origin_work_id: str | None = None
    origin_ref_id: str | None = None


@dataclass(frozen=True)
class DecisionReview:
    """**Report-only** verdict on a decision (webui preview, D-N8).

    No decision is written: the reviewer (and the council if invoked) only
    produce an opinion. `council_target_form`/`council_justification` remain
    `None` when the council is not invoked or does not settle. `reviewer_model`/
    `llm_call_id` carry the provenance of the review.
    """

    entity_id: str
    agree: bool
    proposed_target_form: str | None
    reason: str | None
    confirm_keep: bool
    council_target_form: str | None
    council_justification: str | None
    reviewer_model: str
    llm_call_id: int | None


@dataclass(frozen=True)
class Arbitration:
    """Point submitted to the council: disagreement or risky decision (D-N6)."""

    verdict: ReviewVerdict
    decision: NomenclatureDecision | None
    motifs: list[str]
    #: Canonical forms of the other entities sharing the target form.
    collision_with: list[str] = field(default_factory=list)
    #: Composite entity inconsistencies where the entity is the **enclosing** one
    #: (N4/D-N7): component (ID, canonical form, target form) and aliases
    #: involved -- the council settles on the material, not on an identifier.
    composite_with: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class ReviewOutcome:
    verdicts: list[ReviewVerdict] = field(default_factory=list)
    corrections: list[Correction] = field(default_factory=list)
    remaining_collisions: list[Collision] = field(default_factory=list)
    #: Composite entity inconsistencies left as-is (N4): mechanical signal, never
    #: an automatic correction -- the next run submits them to the council as
    #: long as they persist.
    remaining_composite_issues: list[composition.CompositeIssue] = field(default_factory=list)


def detect_collisions(work_id: str, decisions: list[NomenclatureDecision]) -> list[Collision]:
    by_fr: dict[str, list[str]] = {}
    for d in decisions:
        eid = entity_id(work_id, d.entity.canonical_form)
        by_fr.setdefault(d.target_form, []).append(eid)
    return [
        Collision(target_form=fr, entity_ids=sorted(eids))
        for fr, eids in sorted(by_fr.items())
        if len(eids) > 1
    ]


def _decisions_payload(work_id: str, decisions: list[NomenclatureDecision]) -> list[dict[str, Any]]:
    """Reviewer payload (N3): the complete decision, not only the form.

    `strategie`, `confidence` and `mechanical_form` join the rendering -- the
    reviewer challenges keepings, checks the mechanical form when it exists. The
    justifications remain provided: those of the namer are real reasoning (no
    more fallback justification since N1/D-N1).
    """
    return [
        {
            "entity_id": entity_id(work_id, d.entity.canonical_form),
            "canonical_form": d.entity.canonical_form,
            "type": d.entity.type.value,
            "target_form": d.target_form,
            "strategie": d.strategie,
            "confidence": d.confidence,
            "mechanical_form": d.mechanical_form,
            "justification": d.justification,
        }
        for d in decisions
    ]


def _decisions_digest(work_id: str, decisions: list[NomenclatureDecision]) -> str:
    payload = json.dumps(_decisions_payload(work_id, decisions), ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _collision_with_forms(
    collisions: list[Collision], by_eid: dict[str, NomenclatureDecision]
) -> dict[str, list[str]]:
    """Per colliding entity, the canonical forms of the competing entities."""
    with_forms: dict[str, list[str]] = {}
    for collision in collisions:
        for eid in collision.entity_ids:
            decision = by_eid.get(eid)
            if decision is None:
                continue
            others = sorted(
                by_eid[other].entity.canonical_form
                for other in collision.entity_ids
                if other != eid and other in by_eid
            )
            with_forms[eid] = others
    return with_forms


def _bible_aliases(by_eid: dict[str, NomenclatureDecision]) -> list[tuple[str, str]]:
    """Alias table of the reviewed scope: canonical forms and aliases per entity.

    Same material as the naming index (`naming._occurrences`, invariant 3: exact
    matching on the alias table) -- composite entities are detected there by
    containment, never by vector search.
    """
    return [
        (form, eid)
        for eid, decision in by_eid.items()
        for form in (decision.entity.canonical_form, *decision.entity.aliases)
    ]


def _composite_with_forms(
    issues: list[composition.CompositeIssue], by_eid: dict[str, NomenclatureDecision]
) -> dict[str, list[dict[str, Any]]]:
    """Per inconsistent enclosing entity, its components with their forms.

    The council settles on the material: component ID, canonical form, target
    form and aliases involved -- never an identifier alone (D-N3).
    """
    by_long: dict[str, list[dict[str, Any]]] = {}
    for issue in issues:
        source = by_eid.get(issue.entity_short)
        by_long.setdefault(issue.entity_long, []).append(
            {
                "entity_id": issue.entity_short,
                "canonical_form": source.entity.canonical_form if source else "",
                "forme_cible": issue.target_short,
                "alias_long": issue.alias_long,
                "alias_court": issue.alias_short,
            }
        )
    return {
        eid: sorted(items, key=lambda item: str(item["entity_id"]))
        for eid, items in by_long.items()
    }


def _composite_digest(issues: list[composition.CompositeIssue]) -> str:
    """Fingerprint of the composition inconsistencies injected into a batch.

    The inconsistencies depend on the **alias table**, absent from the decisions
    fingerprint: they enter the idempotency key so that an alias change replays
    the review (invariant 6). The format version covers the rendering
    (`COMPOSITE_INPUT_VERSION`); a batch without inconsistency receives the
    constant fingerprint of emptiness.
    """
    payload = json.dumps(
        {
            "v": composition.COMPOSITE_INPUT_VERSION,
            "issues": composition.issues_payload(issues),
        },
        ensure_ascii=False,
        sort_keys=True,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


def _collisions_digest(collisions: list[Collision]) -> str:
    """Fingerprint of the collision table injected to the reviewer.

    The collisions are computed on **all** the reviewed decisions, not only on
    the current batch: they therefore enter the idempotency key so that a change
    of collision (or a partial table in preview) replays the review instead of
    serving a verdict rendered in another context (invariant 6).
    """
    payload = json.dumps(
        [
            {"target_form": collision.target_form, "entity_ids": collision.entity_ids}
            for collision in collisions
        ],
        ensure_ascii=False,
        sort_keys=True,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


def _corrections_for(
    chunk: list[Arbitration], council: dict[str, CouncilVerdict]
) -> list[Correction]:
    """Corrections of a batch: the council decision prevails.

    Failing a council decision: the reviewer proposal on a disagreement
    (historical behavior). A routed point without a council decision **and**
    without a proposal remains as-is; a point without a source decision (verdict
    outside the transmitted scope) is never corrected -- safe degradation, never
    an empty form, never an untraced `council` decision.

    Every correction carries the traceability of a namer decision (strategy,
    confidence, validity, provenance): the council declares its strategy and its
    confidence; when it is silent, the reviewer proposal inherits the strategy
    and the confidence of the source decision (confidence 0.0 if the source
    declared none -- never `None`, invariant 2).
    """
    out: list[Correction] = []
    for item in chunk:
        verdict = item.verdict
        source = item.decision
        decided = council.get(verdict.entity_id)
        valid_from = source.entity.first_chapter if source is not None else None
        if decided is not None and decided.target_form.strip():
            out.append(
                Correction(
                    entity_id=verdict.entity_id,
                    target_form=decided.target_form.strip(),
                    justification=(
                        decided.justification or verdict.reason or "tranché par le conseil"
                    ),
                    auteur="council",
                    strategie=f"{COUNCIL_STRATEGY_PREFIX}{decided.strategie}",
                    confidence=decided.confidence,
                    valid_from_chapter=valid_from,
                )
            )
        elif (not verdict.agree) and verdict.proposed_target_form:
            # Without a source decision (verdict outside the transmitted scope),
            # no strategy is derivable: the point remains as-is rather than
            # writing an untraced `council` correction (invariant 2).
            if source is None:
                continue
            out.append(
                Correction(
                    entity_id=verdict.entity_id,
                    target_form=verdict.proposed_target_form,
                    justification=verdict.reason
                    or "silence du conseil : proposition du relecteur retenue",
                    auteur="council",
                    strategie=f"{COUNCIL_STRATEGY_PREFIX}{bare_strategy(source.strategie)}",
                    confidence=(
                        source.confidence
                        if source.confidence is not None
                        else COUNCIL_FALLBACK_CONFIDENCE
                    ),
                    valid_from_chapter=valid_from,
                )
            )
    return out


def _justified_collisions(
    collisions: list[Collision], corrected: dict[str, Correction]
) -> list[Collision]:
    """Qualify the residual collisions (N3/residual B5).

    A group that the council re-settled **entirely** toward the same form is a
    deliberate identity: the council justification is attached. A group left
    as-is (missing decision, uncorrected entity) remains anonymous -- it will be
    submitted again on the next run.
    """
    out: list[Collision] = []
    for collision in collisions:
        entries = [corrected.get(eid) for eid in collision.entity_ids]
        if all(entries) and all(
            entry.target_form == collision.target_form for entry in entries if entry is not None
        ):
            justification = " ; ".join(
                sorted(entry.justification for entry in entries if entry is not None)
            )
            out.append(replace(collision, justification=justification))
        else:
            out.append(collision)
    return out


async def review_decisions(
    gateway: LlmGateway,
    session: AsyncSession,
    work: Work,
    decisions: list[NomenclatureDecision],
    *,
    prompt_version: str,
    reviewer_model: str,
    council_model: str,
    reviewer_role: str = "judge",
    max_decisions: int | None = None,
    confidence_threshold: float | None = None,
    progress: ReviewProgressFn | None = None,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
    concurrency: int = DEFAULT_PHASE_CONCURRENCY,
) -> ReviewOutcome:
    """Cross review at full coverage + council arbitration.

    Coverage (N3/D-N6): **all** transmitted decisions are re-read, in decreasing
    frequency order (deterministic sort `(-frequency, form)`), in batches of
    `JUDGE_CHUNK` -- no more implicit cap. `max_decisions`
    (`Settings.review_max_decisions`, unlimited by default) bounds the cost: only
    the most frequent decisions are re-read, the bound is displayed in the
    progress.

    Risk-based routing: the council arbitrates disagreements **and** risky
    decisions (unconfirmed keeping, confidence below `confidence_threshold` --
    default `Settings.naming_confidence_threshold` --, collision, composite
    entity inconsistency on the enclosing entity, violation of the explicit name
    policy of the work, D-N10), even if the reviewer agrees. Collisions are
    resolved: `remaining_collisions` keeps only the identities that the council
    deliberately leaves; the composite entity inconsistencies left as-is are
    returned in `remaining_composite_issues` (N4: never an automatic correction).

    `reviewer_role`: gateway role for the review -- `reviewer` in the target
    configuration (the most capable model, outside the small `judge` dedicated to
    translation); `judge` fallback for configurations that do not define this
    role. `reviewer_model`: the effective spec of the role, which enters the
    idempotency key (invariant 6) -- a model change replays the review.
    """
    ordered = sorted(
        decisions, key=lambda d: (-d.entity.frequency, d.entity.canonical_form)
    )
    label = "relecture des décisions"
    if max_decisions is not None and len(ordered) > max_decisions:
        ordered = ordered[:max_decisions]
        label = (
            f"relecture plafonnée à {max_decisions} décision(s) "
            "(review_max_decisions)"
        )
    collisions = detect_collisions(work.id, ordered)

    # Composite entity consistency (N4/D-N7): mechanical signal, computed on the
    # alias table of the reviewed scope -- never an automatic correction, the
    # inconsistencies are injected by ID to the reviewer then routed to the
    # council as points to settle.
    by_eid = {entity_id(work.id, d.entity.canonical_form): d for d in ordered}
    links = composition.find_composites(
        _bible_aliases(by_eid), source_language=work.source_language
    )
    issues = composition.check_composite_consistency(
        links,
        {eid: d.target_form for eid, d in by_eid.items()},
        target_language=work.target_language,
    )

    result = await _review(
        gateway, session, work, ordered, collisions, prompt_version, reviewer_model,
        role=reviewer_role, label=label, composite_issues=issues,
        progress=progress, session_factory=session_factory, concurrency=concurrency,
    )

    collision_with = _collision_with_forms(collisions, by_eid)
    collision_eids = {eid for collision in collisions for eid in collision.entity_ids}
    composite_eids = {issue.entity_long for issue in issues}
    composite_with = _composite_with_forms(issues, by_eid)
    threshold = _resolved_threshold(confidence_threshold)
    # Name policy normalized once: objective constraint of the routing, never
    # re-normalized in the loop (D-N10).
    policy = normalize_policy(work.translation_policy)
    routed: list[Arbitration] = []
    # A reviewer who omits a decision does not remove it from routing: the
    # deterministic reasons (collision, low confidence, unconfirmed keep,
    # composite inconsistency) do not depend on the verdict -- a neutral verdict
    # ("agree", without confirmation) is synthesized for each decision without a
    # verdict.
    seen = {v.entity_id for v in result.verdicts}
    verdicts = list(result.verdicts) + [
        ReviewVerdict(entity_id=eid, agree=True) for eid in by_eid if eid not in seen
    ]
    for verdict in verdicts:
        decision = by_eid.get(verdict.entity_id)
        if decision is None:
            # Verdict outside the transmitted scope: only the historical
            # disagreement is arbitrated -- without decision context, no other
            # reason is evaluable.
            if (not verdict.agree) and verdict.proposed_target_form:
                routed.append(Arbitration(verdict, None, ["désaccord du relecteur"]))
            continue
        if needs_council(
            verdict,
            decision,
            in_collision=verdict.entity_id in collision_eids,
            threshold=threshold,
            in_composite=verdict.entity_id in composite_eids,
            policy=policy,
        ):
            routed.append(
                Arbitration(
                    verdict,
                    decision,
                    _council_reasons(
                        verdict,
                        decision,
                        in_collision=verdict.entity_id in collision_eids,
                        threshold=threshold,
                        in_composite=verdict.entity_id in composite_eids,
                        policy=policy,
                    ),
                    collision_with.get(verdict.entity_id, []),
                    composite_with.get(verdict.entity_id, []),
                )
            )

    await _review_report(progress, 0, len(routed), "arbitrage du conseil")
    done = 0

    # Batch arbitration: one call per point cost 84% of the project output
    # tokens (225 measured calls, ~1,900 output tokens for ~540 input). The
    # council now settles COUNCIL_CHUNK points per call; the decision is attached
    # to its point by `entity_id`, never by appearance order.
    async def _one(indexed: tuple[int, list[Arbitration]]) -> list[Correction]:
        nonlocal done
        lot, chunk = indexed
        async with unit_session(session_factory, session) as s:
            decisions_by_id = await _council_batch(
                gateway, s, work, chunk, prompt_version, council_model
            )
            await s.commit()
        done += 1
        await _review_report(
            progress, done, len(routed), f"lot {lot + 1}/{len(chunks)} — {len(chunk)} point(s)"
        )
        return _corrections_for(chunk, decisions_by_id)

    chunks = [routed[i : i + COUNCIL_CHUNK] for i in range(0, len(routed), COUNCIL_CHUNK)]
    # Independent points: parallel arbitration, corrections returned in the order
    # of the routed points (never in arrival order).
    grouped = await fan_out(
        list(enumerate(chunks)), _one, limit=unit_limit(session_factory, concurrency)
    )
    corrections: list[Correction] = []
    for chunk_corrections in grouped:
        corrections.extend(chunk_corrections)

    await _review_report(progress, 0, 1, "persistance des corrections")
    await persist_corrections(session, work, corrections)
    # Commit **before** the progress report: `jobs.progress` is written on
    # another connection. As long as the corrected `term_decisions` are not
    # committed, SQLite holds the write lock and this second connection waits
    # then fails with `database is locked` (self-deadlock).
    await session.commit()
    await _review_report(progress, 1, 1, "persistance des corrections")

    # Residual collisions after corrections (the corrected entities change
    # translation); the mechanical form and the confidence follow the original
    # decision, only the target form changes.
    corrected = {c.entity_id: c.target_form for c in corrections}
    effective = [
        NomenclatureDecision(
            entity=d.entity,
            target_form=corrected.get(entity_id(work.id, d.entity.canonical_form), d.target_form),
            strategie=d.strategie,
            justification=d.justification,
            mechanical_form=d.mechanical_form,
            confidence=d.confidence,
        )
        for d in ordered
    ]
    remaining = _justified_collisions(
        detect_collisions(work.id, effective), {c.entity_id: c for c in corrections}
    )
    # Residual composite entity inconsistencies after corrections: same material
    # (links), effective target forms. Those that the council leaves as-is remain
    # visible (N4): a next run submits them again.
    remaining_issues = composition.check_composite_consistency(
        links,
        {entity_id(work.id, d.entity.canonical_form): d.target_form for d in effective},
        target_language=work.target_language,
    )
    return ReviewOutcome(
        verdicts=result.verdicts,
        corrections=corrections,
        remaining_collisions=remaining,
        remaining_composite_issues=remaining_issues,
    )


async def _review(
    gateway: LlmGateway,
    session: AsyncSession,
    work: Work,
    decisions: list[NomenclatureDecision],
    collisions: list[Collision],
    prompt_version: str,
    model: str,
    *,
    role: str = "judge",
    label: str = "relecture des décisions",
    composite_issues: list[composition.CompositeIssue] | None = None,
    progress: ReviewProgressFn | None = None,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
    concurrency: int = DEFAULT_PHASE_CONCURRENCY,
) -> ReviewResult:
    """Review in batches of `JUDGE_CHUNK` decisions (bounded output).

    A single batch of several hundred decisions exceeded the gateway timeout: the
    reviewer output (verdicts + reasoning) counted in tens of thousands of tokens
    and both attempts timed out. Each batch carries its idempotency key: the
    resume only replays the unfinished batches (invariant 6). The batches are
    independent: they run in parallel, the verdicts are aggregated in batch order
    (never in arrival order).

    `composite_issues` (N4/D-N7): composite entity inconsistencies to inject to
    the reviewer -- only those touching an entity of the batch (enclosing or
    component). Their fingerprint enters the batch key (invariant 6).
    """
    chunks = [decisions[i : i + JUDGE_CHUNK] for i in range(0, len(decisions), JUDGE_CHUNK)]
    await _review_report(progress, 0, len(chunks), label)
    policy = normalize_policy(work.translation_policy)
    policy_print = name_policy_fingerprint(policy)
    judge_prompt = _judge_system_prompt(
        work.source_language, work.target_language, policy
    )
    done = 0

    async def _one(indexed: tuple[int, list[NomenclatureDecision]]) -> list[ReviewVerdict]:
        nonlocal done
        lot, chunk = indexed
        payload = _decisions_payload(work.id, chunk)
        chunk_eids = {entity_id(work.id, d.entity.canonical_form) for d in chunk}
        chunk_issues = [
            issue
            for issue in (composite_issues or [])
            if issue.entity_long in chunk_eids or issue.entity_short in chunk_eids
        ]
        sections = [
            "Collisions détectées : "
            + json.dumps(
                [{"forme_cible": c.target_form, "entites": c.entity_ids} for c in collisions],
                ensure_ascii=False,
            )
        ]
        if chunk_issues:
            sections.append(
                "Incohérences d'entités composées détectées : "
                + json.dumps(composition.issues_payload(chunk_issues), ensure_ascii=False)
            )
        user = (
            "\n".join(sections)
            + "\n"
            + f"Décisions à relire :\n{json.dumps(payload, ensure_ascii=False)}"
        )
        key = idempotency_key(
            "review-judge",
            work.id,
            f"b{lot}.{_decisions_digest(work.id, chunk)}.{_collisions_digest(collisions)}."
            f"{_composite_digest(chunk_issues)}",
            prompt_version,
            model,
            policy_print,
        )
        plan = CallPlan(
            role=role,
            messages=[
                {
                    "role": "system",
                    "content": judge_prompt,
                },
                {"role": "user", "content": user},
            ],
            key=key,
        )
        async with unit_session(session_factory, session) as s:
            result, _call = await gateway.complete_resilient(
                session=s,
                plan=plan,
                schema=ReviewResult,
                prompt_version=prompt_version,
                replays=[thinking_replay(plan)],
            )
            await s.commit()
        done += 1
        await _review_report(
            progress, done, len(chunks), f"lot {lot + 1}/{len(chunks)} — {len(chunk)} décision(s)"
        )
        return result.verdicts

    grouped = await fan_out(
        list(enumerate(chunks)), _one, limit=unit_limit(session_factory, concurrency)
    )
    verdicts: list[ReviewVerdict] = []
    for chunk_verdicts in grouped:
        verdicts.extend(chunk_verdicts)
    return ReviewResult(verdicts=verdicts)


async def _council_batch(
    gateway: LlmGateway,
    session: AsyncSession,
    work: Work,
    items: list[Arbitration],
    prompt_version: str,
    model: str,
) -> dict[str, CouncilVerdict]:
    """Arbitrate a batch of points in one call; return the decisions by `entity_id`.

    Each point is described by its decision (source canonical form, type, target
    form, strategy, confidence), the reviewer position, its **routing reasons**
    and, where applicable, the competing canonical forms of the collision or the
    **components** of the composite entity inconsistencies (N4) -- the council
    settles on the material, not on a hashed identifier. A point without a
    decision in the response receives none: a disagreement falls back to the
    reviewer proposal, a risky point remains as-is (safe degradation, never a
    lost entity).
    """
    payload: list[dict[str, Any]] = []
    for item in items:
        source = item.decision
        payload.append(
            {
                "entity_id": item.verdict.entity_id,
                "canonical_form": source.entity.canonical_form if source else "",
                "type": source.entity.type.value if source else "",
                "nomenclature_target_form": source.target_form if source else "",
                "strategie": source.strategie if source else None,
                "confidence": source.confidence if source else None,
                "proposed_target_form": item.verdict.proposed_target_form,
                "reason": item.verdict.reason,
                "motifs": item.motifs,
                "collision_with": item.collision_with,
                "composite_with": item.composite_with,
            }
        )
    user = f"Points à trancher :\n{json.dumps(payload, ensure_ascii=False)}"
    digest = hashlib.sha256(
        json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
    ).hexdigest()
    policy = normalize_policy(work.translation_policy)
    key = idempotency_key(
        "review-council", work.id, digest, prompt_version, model, name_policy_fingerprint(policy)
    )
    plan = CallPlan(
        role="council",
        messages=[
            {
                "role": "system",
                "content": _council_batch_system_prompt(
                    work.source_language, work.target_language, policy
                ),
            },
            {"role": "user", "content": user},
        ],
        key=key,
    )
    batch, _call = await gateway.complete_resilient(
        session=session,
        plan=plan,
        schema=CouncilBatchDecision,
        prompt_version=prompt_version,
        replays=[thinking_replay(plan)],
    )
    return {d.entity_id: d for d in batch.decisions}


async def _review_single(
    gateway: LlmGateway,
    session: AsyncSession,
    work: Work,
    decision: NomenclatureDecision,
    collisions: list[Collision],
    composite_issues: list[composition.CompositeIssue],
    prompt_version: str,
    model: str,
    *,
    role: str = "judge",
    session_factory: async_sessionmaker[AsyncSession] | None = None,
) -> tuple[ReviewVerdict, LlmCall]:
    """Re-read **one** decision with the same mechanics as a batch of `_review`.

    The rendering, the prompt and the idempotency key are identical to the batch
    review (`b0` of a one-decision batch) **for the same collision table**: a
    verdict rendered in another collision context is never served. Returns the
    entity verdict (or a neutral agreement if the reviewer omits it, same safe
    degradation as the full review) and the `llm_calls` row of the call.
    """
    eid = entity_id(work.id, decision.entity.canonical_form)
    policy = normalize_policy(work.translation_policy)
    judge_prompt = _judge_system_prompt(
        work.source_language, work.target_language, policy
    )
    payload = _decisions_payload(work.id, [decision])
    chunk_issues = [
        issue
        for issue in composite_issues
        if issue.entity_long == eid or issue.entity_short == eid
    ]
    sections = [
        "Collisions détectées : "
        + json.dumps(
            [{"forme_cible": c.target_form, "entites": c.entity_ids} for c in collisions],
            ensure_ascii=False,
        )
    ]
    if chunk_issues:
        sections.append(
            "Incohérences d'entités composées détectées : "
            + json.dumps(composition.issues_payload(chunk_issues), ensure_ascii=False)
        )
    user = (
        "\n".join(sections)
        + "\n"
        + f"Décisions à relire :\n{json.dumps(payload, ensure_ascii=False)}"
    )
    key = idempotency_key(
        "review-judge",
        work.id,
        f"b0.{_decisions_digest(work.id, [decision])}.{_collisions_digest(collisions)}."
        f"{_composite_digest(chunk_issues)}",
        prompt_version,
        model,
        name_policy_fingerprint(policy),
    )
    plan = CallPlan(
        role=role,
        messages=[
            {"role": "system", "content": judge_prompt},
            {"role": "user", "content": user},
        ],
        key=key,
    )
    async with unit_session(session_factory, session) as s:
        result, call = await gateway.complete_resilient(
            session=s,
            plan=plan,
            schema=ReviewResult,
            prompt_version=prompt_version,
            replays=[thinking_replay(plan)],
        )
        await s.commit()
    verdict = next(
        (v for v in result.verdicts if v.entity_id == eid),
        ReviewVerdict(entity_id=eid, agree=True),
    )
    return verdict, call


async def review_decision(
    gateway: LlmGateway,
    session: AsyncSession,
    work: Work,
    decision: NomenclatureDecision,
    *,
    all_decisions: list[NomenclatureDecision] | None = None,
    prompt_version: str,
    reviewer_model: str,
    council_model: str | None = None,
    reviewer_role: str = "judge",
    confidence_threshold: float | None = None,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
) -> DecisionReview:
    """**Report-only** review of a modified decision (webui preview, D-N8).

    Same reviewer and same risk-based routing as `review_decisions`, but:
    - no correction is persisted (never `persist_corrections`): a human edit is
      not re-decided by the machine;
    - `all_decisions` carries **the whole** table of current target forms of the
      bible: the collision is detected against the whole bible, not only against
      the transmitted decision (the targeted review of the renaming sees only its
      batch);
    - the bounded verdict includes the council decision when it is invoked.
    """
    eid = entity_id(work.id, decision.entity.canonical_form)
    # Complete bible table, the reviewed decision replacing its current version
    # (a collision with itself does not exist).
    targets = [
        d
        for d in (all_decisions or [])
        if entity_id(work.id, d.entity.canonical_form) != eid
    ]
    targets.append(decision)
    by_eid = {entity_id(work.id, d.entity.canonical_form): d for d in targets}
    collisions = detect_collisions(work.id, targets)
    links = composition.find_composites(
        _bible_aliases(by_eid), source_language=work.source_language
    )
    issues = composition.check_composite_consistency(
        links,
        {key: d.target_form for key, d in by_eid.items()},
        target_language=work.target_language,
    )
    collision_eids = {x for collision in collisions for x in collision.entity_ids}
    composite_eids = {issue.entity_long for issue in issues}

    verdict, call = await _review_single(
        gateway,
        session,
        work,
        decision,
        collisions,
        issues,
        prompt_version,
        reviewer_model,
        role=reviewer_role,
        session_factory=session_factory,
    )

    threshold = _resolved_threshold(confidence_threshold)
    policy = normalize_policy(work.translation_policy)
    reasons = _council_reasons(
        verdict,
        decision,
        in_collision=eid in collision_eids,
        threshold=threshold,
        in_composite=eid in composite_eids,
        policy=policy,
    )
    council_target: str | None = None
    council_justification: str | None = None
    if reasons and council_model is not None:
        arbitration = Arbitration(
            verdict,
            decision,
            reasons,
            _collision_with_forms(collisions, by_eid).get(eid, []),
            _composite_with_forms(issues, by_eid).get(eid, []),
        )
        async with unit_session(session_factory, session) as s:
            council = await _council_batch(
                gateway, s, work, [arbitration], prompt_version, council_model
            )
            await s.commit()
        decided = council.get(eid)
        if decided is not None and decided.target_form.strip():
            council_target = decided.target_form.strip()
            council_justification = decided.justification

    return DecisionReview(
        entity_id=eid,
        agree=verdict.agree,
        proposed_target_form=verdict.proposed_target_form,
        reason=verdict.reason,
        confirm_keep=verdict.confirm_keep,
        council_target_form=council_target,
        council_justification=council_justification,
        reviewer_model=reviewer_model,
        llm_call_id=call.id,
    )


async def persist_corrections(
    session: AsyncSession, work: Work, corrections: list[Correction]
) -> None:
    """Persist the corrections as new versions (append-only, idempotent).

    A `council` correction must carry a strategy and a confidence
    (invariant 2): the validation fails before any write rather than persisting
    an untraced decision (the 60 w002 rows with a null strategy came from here).
    `valid_from_chapter` is inherited from the entity when the routed point did
    not carry one (verdict outside the transmitted scope).
    """
    # Validate everything before the first write: an invalid correction must
    # never leave a batch partially added to the session.
    for c in corrections:
        _validate_correction(c)
    for c in corrections:
        existing = (
            (
                await session.execute(
                    select(TermDecision).where(
                        TermDecision.entity_id == c.entity_id,
                        TermDecision.auteur == c.auteur,
                        TermDecision.target_form == c.target_form,
                    )
                )
            )
            .scalars()
            .all()
        )
        if existing:
            continue
        max_version = (
            await session.execute(
                select(func.max(TermDecision.version)).where(TermDecision.entity_id == c.entity_id)
            )
        ).scalar_one()
        valid_from = c.valid_from_chapter
        if valid_from is None:
            valid_from = (
                await session.execute(
                    select(Entity.first_chapter).where(Entity.id == c.entity_id)
                )
            ).scalar_one_or_none()
        session.add(
            TermDecision(
                entity_id=c.entity_id,
                target_form=c.target_form,
                strategie=c.strategie,
                justification=c.justification,
                valid_from_chapter=valid_from,
                valid_to_chapter=c.valid_to_chapter,
                version=(max_version or 0) + 1,
                auteur=c.auteur,
                confidence=c.confidence,
                origin_work_id=c.origin_work_id,
                origin_ref_id=c.origin_ref_id,
            )
        )
    await session.flush()


def _validate_correction(c: Correction) -> None:
    """Refuse a council decision without strategy or confidence.

    The council schema already requires these fields; this barrier also protects
    the direct calls to `persist_corrections` (resume, scripts) and prevents any
    untraced `council` decision from entering the database (invariant 2).
    """
    if c.auteur != "council":
        return
    strategie = (c.strategie or "").strip()
    confidence = c.confidence
    if not strategie or confidence is None or not (0.0 <= confidence <= 1.0):
        raise ValueError(
            "décision council sans stratégie ni confiance : "
            f"entity_id={c.entity_id!r}, strategie={c.strategie!r}, "
            f"confidence={c.confidence!r}"
        )
