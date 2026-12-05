"""Measure the naming ablations of plan section 7 on the annotated fixture.

Configurations (all measured on the same 108 fixture rows):

(a) identity fallback: the source form is kept, no rule, no LLM. This is the
    counterfactual baseline: the production pipeline never persists this form
    as a decision (invariant 2 / D-N1), so it is reported as an untraced
    fallback.
(b) mechanical only: the production deterministic engine
    (`factory.prepass.nomenclature.decide`) decides every entity, no LLM.
(c) mechanical + namer: the production namer (`prepass.naming.name_entities`)
    decides the fixture. Doctrine D-N2 says a mechanical form is indicative,
    never a decision, so the measurement disables the mechanical decision
    persistence step and gives the namer the whole perimeter. This now matches
    production (D-N11): the normal prepass never persists a mechanical decision
    and gives the namer every undecided entity; mechanical persistence remains
    only the visible degraded fallback when the namer prompt is absent.
(d) mechanical + namer + council: the production review
    (`prepass.review.review_decisions`) is applied to the (c) decisions. The
    reviewer relit tout, then the council arbitrates the risky points
    (disagreement, unconfirmed keep, low confidence, collision). Effective
    forms are (c) plus council corrections.

Scoring: the fixture verdict is the gold treatment. `should_translate` is
gold `translate`, `should_keep` is gold `keep`, `correct` takes the treatment
of the accepted published form, and `ambiguous` is an explicit non-decision
excluded from accuracy and reported separately. The treatment classifier is
deterministic and coarse: a form that adds semantic tokens beyond the source
romanization/mechanical form is `translate`, otherwise `keep`. Labels are
machine-generated (single proxy annotator), so accuracy measures agreement
with a proxy, not human truth.

No production default is changed. The script only reads the source database,
writes an ablation work namespace in the provided copy, and records calls in
`llm_calls`. It refuses the repository `pilot.db` and writes its output and
LLM payloads only under `artifacts/`.

Determinism: fixture rows are sorted by work, occurrences (desc), candidate
and entity id, so batching and scoring order are fixed. Provider sampling is
not seeded, but every call carries an idempotency key and successful payloads
are replayed from the artifacts tree, so a rerun on the same database and
artifacts directory reproduces the measured decisions.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import sys
import unicodedata
from collections import defaultdict
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncSession

from factory.config import Settings, get_settings
from factory.db import persist
from factory.db.engine import ensure_schema, make_engine, make_session_factory
from factory.db.orm import Alias, Entity, LlmCall, Segment, TermDecision
from factory.db.orm import Chapter as ChapterRow
from factory.db.orm import Work as WorkRow
from factory.llm.budget import BudgetExceeded
from factory.llm.client import LlmError, role_usage
from factory.llm.config_store import load_models_config
from factory.llm.factory import build_gateway
from factory.models.bible import EntityType
from factory.models.ir import Chapter, Work, segment_id, source_hash
from factory.models.ir import Segment as SegmentIR
from factory.prepass import naming as naming_mod
from factory.prepass import nomenclature
from factory.prepass import reduce as reduce_mod
from factory.prepass import review as review_mod
from factory.prepass.nomenclature import NomenclatureDecision, NomenclatureProposal
from factory.prepass.reduce import ResolvedEntity

REPO_ROOT = Path(__file__).resolve().parents[1]
FIXTURE = REPO_ROOT / "tests/fixtures/naming/zh-fr.jsonl"
RUN_ID = "naming-ablation"
WORK_SUFFIX = ".naming-ablation"
CATEGORIES = ("person", "place", "faction", "technique", "title", "other")
CONFIG_ORDER = ("a", "b", "c", "d")

#: French function words that do not make a form a semantic translation.
STOPWORDS = {
    "au",
    "aux",
    "d",
    "de",
    "des",
    "du",
    "et",
    "l",
    "la",
    "le",
    "les",
    "un",
    "une",
}

_TOKEN_RE = re.compile(r"[^\W\d_]+", re.UNICODE)


@dataclass(frozen=True)
class FixtureRow:
    work_id: str
    entity_id: str
    candidate: str
    canonical_form: str
    entity_type: EntityType
    category: str
    occurrences: int
    context: str
    published_target_form: str | None
    published_strategie: str | None
    verdict: str

    @property
    def key(self) -> str:
        return f"{self.work_id}|{self.entity_id}"


def _norm(text: str) -> str:
    return unicodedata.normalize("NFC", text).casefold().strip()


def _tokens(text: str) -> list[str]:
    return [token for token in _TOKEN_RE.findall(text.casefold()) if token]


def _pinyin_forms(source: str) -> set[str]:
    """Pinyin syllables and the joined form (empty for non-CJK)."""
    if not any("\u4e00" <= char <= "\u9fff" for char in source):
        return set()
    from pypinyin import Style, lazy_pinyin

    syllables = [part.casefold() for part in lazy_pinyin(source, style=Style.NORMAL)]
    forms = set(syllables)
    # Joining variants (given-name syllables written without a space) are
    # still romanization, not semantic translation.
    for index in range(len(syllables) - 1):
        forms.add(syllables[index] + syllables[index + 1])
    forms.add("".join(syllables))
    return forms


def treatment(target: str | None, source: str, mechanical: str | None) -> str:
    """Deterministic coarse treatment: `keep`, `translate`, or `none`.

    A form equal to the source or to the mechanical transliteration is a keep.
    A form that only uses source romanization tokens is a keep. Any additional
    semantic token (a French word outside the romanization/mechanical tokens)
    makes it a translation.
    """
    if target is None or not target.strip():
        return "none"
    normalized = _norm(target)
    if normalized == _norm(source):
        return "keep"
    if mechanical and normalized == _norm(mechanical):
        return "keep"
    target_tokens = set(_tokens(target))
    mechanical_tokens = set(_tokens(mechanical or ""))
    pinyin = _pinyin_forms(source)
    known = pinyin | mechanical_tokens | STOPWORDS
    extras = {
        token for token in target_tokens if token not in known and len(token) >= 2
    }
    if extras:
        return "translate"
    if not target_tokens & (pinyin | mechanical_tokens):
        return "translate"
    return "keep"


def declared_action(strategy: str | None, target: str | None) -> str:
    """Treatment declared by a production decision strategy.

    Mechanical `sémantique stable` and `pinyin + générique traduit` translate
    (or hybridize) a generic; plain pinyin/romanisation keeps. Namer strategies
    are explicit (`keep`, `transliterate`, `translate`, `hybrid`).
    """
    if target is None or not target.strip():
        return "none"
    bare = (strategy or "").removeprefix("namer : ").strip()
    if bare in {"translate", "hybrid", "sémantique stable", "pinyin + générique traduit"}:
        return "translate"
    if bare in {"keep", "transliterate"}:
        return "keep"
    return "keep"


def gold_treatment(row: FixtureRow, mechanical: str | None) -> str | None:
    if row.verdict == "ambiguous":
        return None
    if row.verdict == "should_translate":
        return "translate"
    if row.verdict == "should_keep":
        return "keep"
    if row.verdict == "correct":
        if row.published_strategie:
            return declared_action(row.published_strategie, row.published_target_form)
        return treatment(row.published_target_form, row.canonical_form, mechanical)
    return None


def load_fixture(path: Path) -> list[FixtureRow]:
    rows: list[FixtureRow] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        raw = json.loads(line)
        rows.append(
            FixtureRow(
                work_id=raw["work_id"],
                entity_id=raw["entity_id"],
                candidate=raw["candidate"],
                canonical_form=raw["canonical_form"],
                entity_type=EntityType(raw["entity_type"]),
                category=raw["category"],
                occurrences=int(raw["occurrences"]),
                context=raw["context"],
                published_target_form=raw["published_target_form"],
                published_strategie=raw.get("published_strategie"),
                verdict=raw["verdict"],
            )
        )
    rows.sort(key=lambda row: (row.work_id, -row.occurrences, row.candidate, row.entity_id))
    return rows


def _entity(row: FixtureRow) -> ResolvedEntity:
    return ResolvedEntity(
        canonical_form=row.canonical_form,
        type=row.entity_type,
        first_chapter=1,
        revealed_at_chapter=1,
        frequency=row.occurrences,
        chapters=[1],
        aliases={row.canonical_form: [1]},
    )


def _work(row_work_id: str, rows: list[FixtureRow]) -> Work:
    segments: list[SegmentIR] = []
    for index, row in enumerate(rows, start=1):
        text = row.context
        if row.canonical_form not in text:
            text = f"{row.canonical_form} {text}"
        segments.append(
            SegmentIR(
                id=segment_id(row_work_id, 1, index),
                chapter_index=1,
                index=index,
                source_text=text,
                source_hash=source_hash(text),
                char_count=len(text),
            )
        )
    return Work(
        id=row_work_id,
        title=f"naming-ablation {row_work_id}",
        source_language="zh-s",
        target_language="fr",
        chapters=[Chapter(index=1, char_count=sum(s.char_count for s in segments), segments=segments)],
    )


def _ablation_id(work_id: str) -> str:
    return f"{work_id}{WORK_SUFFIX}"


def _repository_pilot_paths() -> tuple[Path, ...]:
    root = Path(__file__).resolve().parents[1]
    candidates = [root / "pilot.db", Path.cwd() / "pilot.db"]
    if len(root.parents) >= 3:
        candidates.append(root.parents[2] / "pilot.db")
    unique: list[Path] = []
    for path in candidates:
        if path not in unique:
            unique.append(path)
    return tuple(unique)


def _refuse_repository_pilot(settings: Settings) -> None:
    """The harness writes llm_calls and an ablation namespace: never the
    repository pilot.db. Point --db/FACTORY_DB_URL at a copy instead."""
    database = make_url(settings.db_url).database
    if not database:
        return
    target = Path(database)
    message = (
        "refusing to write the repository pilot.db; copy it and point "
        "--db at the copy"
    )
    if target.name.lower() == "pilot.db":
        raise SystemExit(message)
    if not target.exists():
        return
    for original in _repository_pilot_paths():
        if not original.exists():
            continue
        try:
            same = target.samefile(original)
        except OSError:
            same = False
        if same:
            raise SystemExit(message)


def _require_under_artifacts(path: Path, label: str) -> Path:
    base = (REPO_ROOT / "artifacts").resolve()
    resolved = path.resolve()
    if not resolved.is_relative_to(base):
        raise SystemExit(f"{label} must be under {base}: {resolved}")
    return resolved


async def _reset(session: AsyncSession) -> None:
    work_ids = [f"{work_id}{WORK_SUFFIX}" for work_id in ("wpilot", "wwitness")]
    rows = (await session.execute(select(WorkRow.id).where(WorkRow.id.in_(work_ids)))).scalars().all()
    for work_id in rows:
        entity_ids = (
            (await session.execute(select(Entity.id).where(Entity.work_id == work_id)))
            .scalars()
            .all()
        )
        if entity_ids:
            await session.execute(delete(TermDecision).where(TermDecision.entity_id.in_(entity_ids)))
            await session.execute(delete(Alias).where(Alias.entity_id.in_(entity_ids)))
            await session.execute(delete(Entity).where(Entity.id.in_(entity_ids)))
        chapter_ids = (
            (await session.execute(select(ChapterRow.id).where(ChapterRow.work_id == work_id)))
            .scalars()
            .all()
        )
        if chapter_ids:
            await session.execute(delete(Segment).where(Segment.chapter_id.in_(chapter_ids)))
            await session.execute(delete(ChapterRow).where(ChapterRow.id.in_(chapter_ids)))
        await session.execute(delete(WorkRow).where(WorkRow.id == work_id))
    await session.execute(delete(LlmCall).where(LlmCall.run_id == RUN_ID))
    await session.commit()


async def _prepare_works(
    session: AsyncSession, rows: list[FixtureRow]
) -> dict[str, tuple[Work, list[ResolvedEntity], dict[str, FixtureRow]]]:
    by_work: dict[str, list[FixtureRow]] = defaultdict(list)
    for row in rows:
        by_work[row.work_id].append(row)
    prepared: dict[str, tuple[Work, list[ResolvedEntity], dict[str, FixtureRow]]] = {}
    for work_id, work_rows in sorted(by_work.items()):
        ablation_id = _ablation_id(work_id)
        work = _work(ablation_id, work_rows)
        await persist.save_work(session, work)
        entities = [_entity(row) for row in work_rows]
        await reduce_mod.persist_entities(session, work, entities)
        await session.commit()
        by_canonical = {row.canonical_form: row for row in work_rows}
        prepared[work_id] = (work, entities, by_canonical)
    return prepared


def _decision_maps(
    work: Work, decisions: list[NomenclatureDecision] | list[NomenclatureProposal]
) -> tuple[dict[str, str], dict[str, str]]:
    targets: dict[str, str] = {}
    actions: dict[str, str] = {}
    for decision in decisions:
        if decision.target_form is None:
            continue
        eid = reduce_mod.entity_id(work.id, decision.entity.canonical_form)
        targets[eid] = decision.target_form
        actions[eid] = declared_action(decision.strategie, decision.target_form)
    return targets, actions


def _score_config(
    config: str,
    label: str,
    rows: list[FixtureRow],
    work_ids: dict[str, str],
    predictions: dict[str, str],
    mechanical: dict[str, str],
    *,
    actions: dict[str, str] | None = None,
    untraced_identity: bool = False,
) -> dict[str, Any]:
    evaluated = 0
    correct = 0
    decided = 0
    wrong_decisions = 0
    ambiguous = 0
    untraced = 0
    per_category: dict[str, dict[str, int]] = {
        category: {"total": 0, "decided": 0, "correct": 0, "ambiguous": 0}
        for category in CATEGORIES
    }
    details: list[dict[str, Any]] = []
    confusion: dict[str, int] = {}
    evaluated_decided = 0
    for row in rows:
        work_id = work_ids[row.work_id]
        eid = reduce_mod.entity_id(work_id, row.canonical_form)
        mech = mechanical.get(eid)
        gold = gold_treatment(row, mech)
        category = row.category if row.category in per_category else "other"
        target = predictions.get(eid)
        if target is not None and target.strip():
            decided += 1
            per_category[category]["decided"] += 1
        if untraced_identity:
            untraced += 1
        if gold is None:
            ambiguous += 1
            per_category[category]["ambiguous"] += 1
            continue
        evaluated += 1
        per_category[category]["total"] += 1
        if target is None or not target.strip():
            confusion["none"] = confusion.get("none", 0) + 1
            details.append(
                {
                    "entity_id": row.entity_id,
                    "candidate": row.candidate,
                    "category": row.category,
                    "verdict": row.verdict,
                    "gold": gold,
                    "target": None,
                    "predicted": "none",
                    "match": False,
                }
            )
            continue
        evaluated_decided += 1
        predicted = (
            actions[eid]
            if actions is not None and eid in actions
            else treatment(target, row.canonical_form, mech)
        )
        cell = f"{gold}->{predicted}"
        confusion[cell] = confusion.get(cell, 0) + 1
        match = predicted == gold
        details.append(
            {
                "entity_id": row.entity_id,
                "candidate": row.candidate,
                "category": row.category,
                "verdict": row.verdict,
                "gold": gold,
                "target": target,
                "published": row.published_target_form,
                "predicted": predicted,
                "match": match,
            }
        )
        if match:
            correct += 1
            per_category[category]["correct"] += 1
        else:
            wrong_decisions += 1
    total_names = len(rows)
    return {
        "config": config,
        "label": label,
        "total": total_names,
        "evaluated": evaluated,
        "ambiguous": ambiguous,
        "decided": decided,
        "coverage": round(decided / total_names, 4) if total_names else 0.0,
        "coverage_evaluated": (
            round(evaluated_decided / evaluated, 4) if evaluated else 0.0
        ),
        "correct": correct,
        "accuracy": round(correct / evaluated, 4) if evaluated else 0.0,
        "incorrect_decision_rate": (
            round(wrong_decisions / evaluated_decided, 4) if evaluated_decided else 0.0
        ),
        "untraced_identity_fallbacks": untraced,
        "traced_identity_fallbacks": 0,
        "confusion": dict(sorted(confusion.items())),
        "per_category": {
            category: {
                **values,
                "accuracy": round(values["correct"] / values["total"], 4)
                if values["total"]
                else 0.0,
            }
            for category, values in per_category.items()
        },
        "details": details,
    }


async def _usage(session: AsyncSession, role: str) -> tuple[int, float]:
    return await role_usage(session, run_id=RUN_ID, role=role)


async def _measure(
    session: AsyncSession,
    session_factory: Any,
    settings: Settings,
    prepared: dict[str, tuple[Work, list[ResolvedEntity], dict[str, FixtureRow]]],
    rows: list[FixtureRow],
    models: Any,
    *,
    with_llm: bool,
    concurrency: int = 1,
    namer_model_override: str | None = None,
    reviewer_model_override: str | None = None,
    council_model_override: str | None = None,
) -> dict[str, Any]:
    work_ids = {work_id: work.id for work_id, (work, _entities, _rows) in prepared.items()}
    mechanical_by_entity: dict[str, NomenclatureDecision] = {}
    for _work_id, (work, entities, _rows) in prepared.items():
        for entity in entities:
            proposal = nomenclature.decide(entity, work.source_language)
            if isinstance(proposal, NomenclatureDecision):
                mechanical_by_entity[reduce_mod.entity_id(work.id, entity.canonical_form)] = proposal
    mechanical_forms = {eid: d.target_form for eid, d in mechanical_by_entity.items()}
    mechanical_actions = {
        eid: declared_action(d.strategie, d.target_form) for eid, d in mechanical_by_entity.items()
    }

    results: dict[str, Any] = {"rows": [row.__dict__ | {"key": row.key} for row in rows]}

    # (a) identity fallback: source form, no rule, no LLM. Not persisted as a
    # production decision; counted as an untraced fallback on every name.
    identity_map: dict[str, str] = {}
    for _work_id, (work, entities, _rows) in prepared.items():
        for entity in entities:
            identity_map[reduce_mod.entity_id(work.id, entity.canonical_form)] = entity.canonical_form
    results["a"] = _score_config(
        "a",
        "identity fallback (no rule, no LLM)",
        rows,
        work_ids,
        identity_map,
        mechanical_forms,
        actions={eid: "keep" for eid in identity_map},
        untraced_identity=True,
    )

    # (b) mechanical only.
    results["b"] = _score_config(
        "b",
        "mechanical only (production decide(), no LLM)",
        rows,
        work_ids,
        mechanical_forms,
        mechanical_forms,
        actions=mechanical_actions,
    )

    # Historical production-literal (c): before D-N11 the normal prepass
    # persisted mechanical decisions first, so the namer perimeter was empty for
    # zh-s and the result was identical to (b) with 0 namer calls
    # (`test_name_entities_never_calls_when_all_decided`). Since D-N11,
    # production gives the namer the whole perimeter (the measured (c) below);
    # mechanical persistence remains only the visible degraded fallback when
    # namer.md is absent. The `c_literal` counterfactual and its label are kept
    # unchanged so the 02/12/2026 measurements stay reproducible.
    results["c_literal"] = dict(results["b"])
    results["c_literal"].update(
        {
            "config": "c_literal",
            "label": "mechanical + namer, production perimeter (empty for zh-s, 0 calls)",
            "calls": 0,
            "cost_usd": 0.0,
            "roles": [],
        }
    )

    if not with_llm:
        return results

    # (c) namer on the whole fixture (mechanical decision step disabled).
    namer_role = "namer" if "namer" in models.roles else "analyst"
    if namer_model_override:
        models.roles[namer_role] = replace(
            models.roles[namer_role], model=namer_model_override
        )
    namer_model = models.get(namer_role).spec
    namer_prompt = naming_mod.namer_system_prompt(
        settings.prompts_dir, settings.prompts_version, "zh-s", "fr"
    )
    if namer_prompt is None:
        raise SystemExit(f"prompts/{settings.prompts_version} has no namer.md")
    gateway = build_gateway(settings, models, session_factory, run_id=RUN_ID)

    namer_decisions: dict[str, list[NomenclatureDecision]] = {}
    for _work_id, (work, entities, _rows) in prepared.items():
        decisions = await naming_mod.name_entities(
            gateway,
            session,
            work,
            entities,
            system_prompt=namer_prompt,
            prompt_version=settings.prompts_version,
            model=namer_model,
            role=namer_role,
            decided_ids=set(),
            session_factory=session_factory,
            concurrency=concurrency,
        )
        namer_decisions[work.id] = decisions
    namer_map: dict[str, str] = {}
    namer_actions: dict[str, str] = {}
    for _work_id, (work, _entities, _rows) in prepared.items():
        work_targets, work_actions = _decision_maps(work, namer_decisions.get(work.id, []))
        namer_map.update(work_targets)
        namer_actions.update(work_actions)
    results["c"] = _score_config(
        "c",
        "mechanical + namer (namer over all names, D-N2 indicative mechanics)",
        rows,
        work_ids,
        namer_map,
        mechanical_forms,
        actions=namer_actions,
    )
    c_calls, c_cost = await _usage(session, namer_role)
    results["c"]["calls"] = c_calls
    results["c"]["cost_usd"] = round(c_cost, 6)
    results["c"]["roles"] = [namer_role]

    # (d) production review (reviewer then council by risk) on the (c) decisions.
    reviewer_role = "reviewer" if "reviewer" in models.roles else "judge"
    if reviewer_model_override:
        models.roles[reviewer_role] = replace(
            models.roles[reviewer_role], model=reviewer_model_override
        )
    reviewer_model = models.get(reviewer_role).spec
    if council_model_override:
        models.roles["council"] = replace(
            models.roles["council"], model=council_model_override
        )
    council_model = models.get("council").spec
    effective_map: dict[str, str] = dict(namer_map)
    effective_actions: dict[str, str] = dict(namer_actions)
    corrections_total = 0
    for _work_id, (work, _entities, _rows) in prepared.items():
        decisions = namer_decisions.get(work.id, [])
        if not decisions:
            continue
        outcome = await review_mod.review_decisions(
            gateway,
            session,
            work,
            decisions,
            prompt_version=settings.prompts_version,
            reviewer_model=reviewer_model,
            reviewer_role=reviewer_role,
            council_model=council_model,
            max_decisions=settings.review_max_decisions,
            confidence_threshold=settings.naming_confidence_threshold,
            session_factory=session_factory,
            concurrency=concurrency,
        )
        corrections_total += len(outcome.corrections)
        by_canonical = {row.canonical_form: row for row in rows if row.work_id == _work_id}
        for correction in outcome.corrections:
            old = effective_map.get(correction.entity_id)
            effective_map[correction.entity_id] = correction.target_form
            row = None
            for candidate in by_canonical.values():
                if (
                    reduce_mod.entity_id(work.id, candidate.canonical_form)
                    == correction.entity_id
                ):
                    row = candidate
                    break
            if row is not None and correction.target_form != old:
                effective_actions[correction.entity_id] = treatment(
                    correction.target_form,
                    row.canonical_form,
                    mechanical_forms.get(correction.entity_id),
                )
        await session.commit()
    results["d"] = _score_config(
        "d",
        "mechanical + namer + council (production review, risk routing)",
        rows,
        work_ids,
        effective_map,
        mechanical_forms,
        actions=effective_actions,
    )
    reviewer_calls, reviewer_cost = await _usage(session, reviewer_role)
    council_calls, council_cost = await _usage(session, "council")
    results["d"]["calls"] = reviewer_calls + council_calls
    results["d"]["cost_usd"] = round(reviewer_cost + council_cost, 6)
    results["d"]["roles"] = [reviewer_role, "council"]
    results["d"]["corrections"] = corrections_total
    results["usage"] = {
        "run_id": RUN_ID,
        "namer": {"calls": c_calls, "cost_usd": round(c_cost, 6)},
        "reviewer": {"calls": reviewer_calls, "cost_usd": round(reviewer_cost, 6)},
        "council": {"calls": council_calls, "cost_usd": round(council_cost, 6)},
        "total_cost_usd": round(c_cost + reviewer_cost + council_cost, 6),
    }
    return results


def _print_table(results: dict[str, Any]) -> None:
    header = (
        "config | decided | eval | accuracy | incorrect | coverage | untraced | calls | cost_usd"
    )
    print(header)
    print("-" * len(header))
    for config in CONFIG_ORDER:
        row = results.get(config)
        if not row:
            continue
        print(
            f"{config} | {row['decided']} | {row['evaluated']} | {row['accuracy']:.3f} | "
            f"{row['incorrect_decision_rate']:.3f} | {row['coverage']:.3f} | "
            f"{row['untraced_identity_fallbacks']} | {row.get('calls', 0)} | "
            f"{row.get('cost_usd', 0.0):.6f}"
        )


async def run(args: argparse.Namespace) -> int:
    fixture_path = Path(args.fixture)
    rows = load_fixture(fixture_path)
    os.environ["FACTORY_DB_URL"] = args.db
    settings = get_settings()
    settings = settings.model_copy(
        update={
            "db_url": args.db,
            "budget_usd": float(args.budget_usd),
            "llm_timeout": float(args.timeout),
            "artifacts_dir": _require_under_artifacts(
                Path(args.artifacts_dir), "artifacts_dir"
            ),
        }
    )
    _refuse_repository_pilot(settings)
    out = _require_under_artifacts(Path(args.output), "output")
    engine = make_engine(settings)
    await ensure_schema(engine)
    sessions = make_session_factory(engine)
    try:
        async with sessions() as session:
            if args.reset:
                await _reset(session)
            prepared = await _prepare_works(session, rows)
            models = await load_models_config(session)
            results = await _measure(
                session,
                sessions,
                settings,
                prepared,
                rows,
                models,
                with_llm=not args.skip_llm,
                concurrency=args.concurrency,
                namer_model_override=args.namer_model,
                reviewer_model_override=args.reviewer_model,
                council_model_override=args.council_model,
            )
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(
            json.dumps(results, ensure_ascii=True, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
            newline="\n",
        )
        _print_table(results)
        print(f"wrote {out}")
        return 0
    except BudgetExceeded as exc:
        print(f"BUDGET STOP: {exc}", file=sys.stderr)
        return 2
    except LlmError as exc:
        message = str(exc)
        print(f"LLM STOP: {message}", file=sys.stderr)
        lowered = message.casefold()
        if any(token in lowered for token in ("auth", "quota", "insufficient", "401", "403")):
            return 3
        return 4
    finally:
        await engine.dispose()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fixture", default=str(FIXTURE))
    parser.add_argument(
        "--db",
        default=os.environ.get("FACTORY_DB_URL", "sqlite+aiosqlite:///./pilot-run.db"),
        help="copied database (never the repository pilot.db)",
    )
    parser.add_argument(
        "--output",
        default=str(REPO_ROOT / "artifacts/naming-ablation/results.json"),
    )
    parser.add_argument(
        "--artifacts-dir",
        default=str(REPO_ROOT / "artifacts/naming-ablation/llm"),
    )
    parser.add_argument("--budget-usd", type=float, default=6.0)
    parser.add_argument("--timeout", type=float, default=120.0)
    parser.add_argument(
        "--concurrency",
        type=int,
        default=1,
        help="parallel LLM units per phase (1 avoids provider rate limits)",
    )
    parser.add_argument(
        "--namer-model",
        default=None,
        help="measurement-only model override for the namer role (production config unchanged)",
    )
    parser.add_argument(
        "--reviewer-model",
        default=None,
        help="measurement-only model override for the reviewer role",
    )
    parser.add_argument(
        "--council-model",
        default=None,
        help="measurement-only model override for the council role",
    )
    parser.add_argument(
        "--reset",
        action="store_true",
        help="delete the ablation work namespace and calls before measuring",
    )
    parser.add_argument(
        "--skip-llm",
        action="store_true",
        help="measure (a) and (b) only, without any LLM call",
    )
    args = parser.parse_args()
    raise SystemExit(asyncio.run(run(args)))


if __name__ == "__main__":
    main()
