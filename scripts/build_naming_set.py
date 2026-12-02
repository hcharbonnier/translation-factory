"""Build the per-pair annotated proper-noun set for the naming evaluation.

The set is built from the pilot alias/entity tables, never from a hand-picked
list. Candidate selection is deterministic:

1. every alias of a work is indexed with the same Aho-Corasick matcher used by
   the runtime context assembly (`factory.context.alias_index`);
2. every source segment of the work is scanned and occurrences are counted per
   entity;
3. the top `--limit` entities by occurrence count are kept (ties broken by
   canonical form then entity id);
4. the candidate form is the canonical form when it occurs, else the most
   frequent observed alias.

Each candidate is then annotated by the proxy annotator (the same model as
`annotate-fill`, `anthropic/claude-sonnet-5.5`, configured from the database
backend). Labels are machine-generated: the resulting set measures inter-model
agreement, not human ground truth.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import sys
from collections import Counter, defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncSession

from factory.config import Settings, get_settings
from factory.context.alias_index import AliasIndex
from factory.db.engine import ensure_schema, make_engine, make_session_factory
from factory.db.orm import Alias, Chapter, Entity, LlmRole, Segment, TermDecision
from factory.db.orm import Work as WorkRow
from factory.llm.client import LlmGateway, idempotency_key, prompt_fingerprint
from factory.llm.factory import build_gateway
from factory.llm.roles import ModelsConfig, RoleConfig

ANNOTATION_VERSION = "naming-annot-v1"
DEFAULT_MODEL = "anthropic/claude-sonnet-5.5"
DEFAULT_EFFORT = "low"
DEFAULT_LIMIT = 80
DEFAULT_WORKS = ("wpilot", "wwitness")
_BR_RE = re.compile(r"</?br\s*/?>", re.IGNORECASE)
_EDGE_CHARS = "{}[]\"'\\" + "\u201c" + "\u201d"

SYSTEM_PROMPT = """You are building a reference set for proper-noun naming in a \
translation pipeline. For each candidate you receive the source proper noun, the \
entity type recorded by the pipeline, the published target form if one exists, \
and a short source context. Judge terminology only.

Return a category from: person, place, faction, technique, title, other.
Return a terminology verdict:
- correct: the published target form is acceptable as it stands;
- should_translate: the name carries semantic content and should be rendered in \
the target language rather than kept or transliterated;
- should_keep: the name should stay a source proper noun (transliteration or \
transcription accepted), not be translated semantically;
- ambiguous: both treatments are defensible, or the context is insufficient.

When no target form is published, never answer correct: state the expected \
treatment (should_translate, should_keep, or ambiguous). Give a one-line \
rationale (at most 200 characters) and answer only with the requested JSON."""


class NamingCategory(StrEnum):
    person = "person"
    place = "place"
    faction = "faction"
    technique = "technique"
    title = "title"
    other = "other"


class NamingVerdict(StrEnum):
    correct = "correct"
    should_translate = "should_translate"
    should_keep = "should_keep"
    ambiguous = "ambiguous"


class NamingAnnotation(BaseModel):
    category: NamingCategory
    verdict: NamingVerdict
    rationale: str = Field(min_length=1)

    @field_validator("rationale")
    @classmethod
    def _single_line(cls, value: str) -> str:
        text = _BR_RE.sub(" ", value)
        text = " ".join(text.split()).strip(_EDGE_CHARS)
        text = text.split("|||")[0].strip().strip(_EDGE_CHARS)
        if not text:
            text = "unspecified"
        limit = 300
        if len(text) > limit:
            window = text[:limit]
            cut = max(window.rfind(". "), window.rfind("! "), window.rfind("? "))
            text = window[: cut + 1] if cut >= 40 else window.rstrip()
        return text


@dataclass(frozen=True)
class Candidate:
    work_id: str
    entity_id: str
    candidate: str
    canonical_form: str
    entity_type: str
    source_language: str
    target_language: str
    occurrences: int
    context: str
    published_target_form: str | None
    published_strategie: str | None
    published_auteur: str | None
    published_version: int | None


def _snippet(text: str, start: int, end: int, *, radius: int = 120) -> str:
    left = max(0, start - radius)
    right = min(len(text), end + radius)
    prefix = "..." if left > 0 else ""
    suffix = "..." if right < len(text) else ""
    return f"{prefix}{text[left:right]}{suffix}"


def _canonical_alias_pairs(
    rows: Iterable[tuple[str, str, int, int, int]],
) -> list[tuple[str, str]]:
    """Map each surface form to one entity, deterministically.

    Duplicate forms are resolved by highest frequency, then lowest entity_id,
    then highest version, then lowest alias id. The result is sorted by form.
    """
    best: dict[str, tuple[tuple[int, str, int, int], str]] = {}
    for form, entity_id, frequency, version, alias_id in rows:
        rank = (-frequency, entity_id, -version, alias_id)
        current = best.get(form)
        if current is None or rank < current[0]:
            best[form] = (rank, entity_id)
    return [(form, best[form][1]) for form in sorted(best)]


async def _extract_work(session: AsyncSession, work: WorkRow, limit: int) -> list[Candidate]:
    entities = (await session.execute(select(Entity).where(Entity.work_id == work.id))).scalars().all()
    aliases = (
        (
            await session.execute(
                select(Alias)
                .join(Entity, Entity.id == Alias.entity_id)
                .where(Entity.work_id == work.id)
                .order_by(Alias.alias_form, Alias.entity_id, Alias.version, Alias.id)
            )
        )
        .scalars()
        .all()
    )
    segments = (
        (
            await session.execute(
                select(Segment)
                .join(Chapter, Chapter.id == Segment.chapter_id)
                .where(Chapter.work_id == work.id)
                .order_by(Chapter.index, Segment.index)
            )
        )
        .scalars()
        .all()
    )
    index = AliasIndex(
        _canonical_alias_pairs(
            (alias.alias_form, alias.entity_id, alias.frequency, alias.version, alias.id) for alias in aliases
        ),
        source_language=work.source_language,
    )
    counts: Counter[str] = Counter()
    form_counts: dict[str, Counter[str]] = defaultdict(Counter)
    contexts: dict[str, str] = {}
    for segment in segments:
        for match in index.detect(segment.source_text):
            counts[match.entity_id] += 1
            form_counts[match.entity_id][match.form] += 1
            contexts.setdefault(
                match.entity_id,
                _snippet(segment.source_text, match.start, match.end),
            )

    decisions = (
        (
            await session.execute(
                select(TermDecision)
                .join(Entity, Entity.id == TermDecision.entity_id)
                .where(Entity.work_id == work.id)
                .order_by(TermDecision.entity_id, TermDecision.version)
            )
        )
        .scalars()
        .all()
    )
    latest: dict[str, TermDecision] = {}
    for decision in decisions:
        latest[decision.entity_id] = decision

    ranked = sorted(
        (entity for entity in entities if counts[entity.id] > 0),
        key=lambda entity: (-counts[entity.id], entity.canonical_form, entity.id),
    )
    selected: list[Candidate] = []
    for entity in ranked[:limit]:
        forms = form_counts[entity.id]
        if entity.canonical_form in forms:
            candidate_form = entity.canonical_form
        elif forms:
            candidate_form = min(forms, key=lambda form: (-forms[form], -len(form), form))
        else:
            candidate_form = entity.canonical_form
        decision = latest.get(entity.id)
        selected.append(
            Candidate(
                work_id=work.id,
                entity_id=entity.id,
                candidate=candidate_form,
                canonical_form=entity.canonical_form,
                entity_type=entity.type,
                source_language=work.source_language,
                target_language=work.target_language,
                occurrences=counts[entity.id],
                context=contexts.get(entity.id, ""),
                published_target_form=(decision.target_form if decision is not None else None),
                published_strategie=(decision.strategie if decision is not None else None),
                published_auteur=decision.auteur if decision is not None else None,
                published_version=decision.version if decision is not None else None,
            )
        )
    return selected


def _messages(candidate: Candidate) -> list[dict[str, str]]:
    published = candidate.published_target_form or "(none)"
    user = (
        f"== SOURCE LANGUAGE ==\n{candidate.source_language}\n\n"
        f"== TARGET LANGUAGE ==\n{candidate.target_language}\n\n"
        f"== CANDIDATE (source form) ==\n{candidate.candidate}\n\n"
        f"== ENTITY TYPE (pipeline provenance) ==\n{candidate.entity_type}\n\n"
        f"== PUBLISHED TARGET FORM ==\n{published}\n\n"
        f"== SOURCE CONTEXT ==\n{candidate.context}"
    )
    return [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": user},
    ]


async def _annotate(
    gateway: LlmGateway,
    session_factory: Any,
    candidate: Candidate,
    *,
    model: str,
    sem: asyncio.Semaphore,
) -> NamingAnnotation:
    fingerprint = prompt_fingerprint(SYSTEM_PROMPT)
    messages = _messages(candidate)
    payload_fingerprint = prompt_fingerprint(json.dumps(messages, ensure_ascii=True, sort_keys=True))
    async with sem, session_factory() as session:
        annotation, _call = await gateway.complete(
            session=session,
            role="annotator",
            messages=messages,
            schema=NamingAnnotation,
            idempotency_key=idempotency_key(
                "naming-set",
                candidate.work_id,
                candidate.entity_id,
                ANNOTATION_VERSION,
                model,
                fingerprint,
                "" if candidate.published_version is None else str(candidate.published_version),
                payload_fingerprint,
            ),
            prompt_version=ANNOTATION_VERSION,
            temperature=0.0,
            max_tokens=1024,
        )
        await session.commit()
    return annotation


def _row(candidate: Candidate, annotation: NamingAnnotation, model: str) -> dict[str, Any]:
    return {
        "work_id": candidate.work_id,
        "entity_id": candidate.entity_id,
        "source_language": candidate.source_language,
        "target_language": candidate.target_language,
        "candidate": candidate.candidate,
        "canonical_form": candidate.canonical_form,
        "entity_type": candidate.entity_type,
        "category": annotation.category.value,
        "occurrences": candidate.occurrences,
        "context": candidate.context,
        "published_target_form": candidate.published_target_form,
        "published_strategie": candidate.published_strategie,
        "published_auteur": candidate.published_auteur,
        "published_version": candidate.published_version,
        "verdict": annotation.verdict.value,
        "rationale": annotation.rationale,
        "annotator_model": model,
        "annotation_version": ANNOTATION_VERSION,
    }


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
    """The annotation run writes llm_calls and may patch the schema: never the
    repository pilot.db. Point FACTORY_DB_URL at a copy instead."""
    database = make_url(settings.db_url).database
    if not database:
        return
    target = Path(database)
    message = "refusing to write the repository pilot.db; copy it and point FACTORY_DB_URL at the copy"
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


async def run(args: argparse.Namespace) -> int:
    settings = get_settings()
    _refuse_repository_pilot(settings)
    engine = make_engine(settings)
    await ensure_schema(engine)
    sessions = make_session_factory(engine)
    try:
        async with sessions() as session:
            works = (await session.execute(select(WorkRow).where(WorkRow.id.in_(args.works)))).scalars().all()
            if len(works) != len(set(args.works)):
                found = {work.id for work in works}
                missing = sorted(set(args.works) - found)
                raise SystemExit(f"missing works: {', '.join(missing)}")
            candidates: list[Candidate] = []
            for work in sorted(works, key=lambda item: item.id):
                candidates.extend(await _extract_work(session, work, args.limit))
            role = (
                await session.execute(select(LlmRole).where(LlmRole.role == "judge"))
            ).scalar_one_or_none()
            backend_id = role.backend_id if role is not None else None

        print(f"candidates: {len(candidates)}")
        for work_id in sorted({item.work_id for item in candidates}):
            print(f"  {work_id}: {sum(1 for c in candidates if c.work_id == work_id)}")
        if args.dry_run:
            for candidate in candidates[:10]:
                print(
                    f"  {candidate.work_id} {candidate.entity_id} "
                    f"{candidate.candidate} ({candidate.entity_type}, "
                    f"x{candidate.occurrences}, target={candidate.published_target_form!r})"
                )
            return 0

        models = ModelsConfig(
            version=0,
            roles={
                "annotator": RoleConfig(
                    model=args.model,
                    thinking=True,
                    reasoning_effort=DEFAULT_EFFORT,
                    output_mode="auto",
                    backend_id=backend_id,
                )
            },
        )
        gateway = build_gateway(settings, models, sessions, run_id=args.run_id or "naming-set")
        sem = asyncio.Semaphore(args.concurrency)
        results = await asyncio.gather(
            *(
                _annotate(
                    gateway,
                    sessions,
                    candidate,
                    model=args.model,
                    sem=sem,
                )
                for candidate in candidates
            ),
            return_exceptions=True,
        )
        annotations: dict[str, NamingAnnotation] = {}
        failures: list[tuple[Candidate, BaseException]] = []
        for candidate, result in zip(candidates, results, strict=True):
            if isinstance(result, BaseException):
                if not isinstance(result, Exception):
                    raise result
                failures.append((candidate, result))
            else:
                annotations[candidate.entity_id] = result
        for attempt in range(1, args.retries + 1):
            if not failures:
                break
            print(f"retry {attempt}: {len(failures)} candidate(s)")
            remaining: list[tuple[Candidate, BaseException]] = []
            for candidate, _error in failures:
                try:
                    annotations[candidate.entity_id] = await _annotate(
                        gateway,
                        sessions,
                        candidate,
                        model=args.model,
                        sem=asyncio.Semaphore(1),
                    )
                except Exception as exc:  # noqa: BLE001 - collected and reported
                    remaining.append((candidate, exc))
            failures = remaining
        for candidate, error in failures:
            print(f"FAILED {candidate.work_id} {candidate.entity_id} {candidate.candidate}: {error}")
        if failures:
            print(
                f"refusing to write {args.output}: {len(failures)} candidate(s) unannotated",
                file=sys.stderr,
            )
            return 1
        rows = [_row(candidate, annotations[candidate.entity_id], args.model) for candidate in candidates]
        rows.sort(
            key=lambda row: (
                row["work_id"],
                -row["occurrences"],
                row["candidate"],
                row["entity_id"],
            )
        )
        out = Path(args.output)
        out.parent.mkdir(parents=True, exist_ok=True)
        tmp = out.with_name(out.name + ".tmp")
        tmp.write_text(
            "".join(json.dumps(row, ensure_ascii=True, sort_keys=True) + "\n" for row in rows),
            encoding="utf-8",
            newline="\n",
        )
        tmp.replace(out)
        print(f"wrote {out} ({len(rows)} rows)")
        return 0
    finally:
        await engine.dispose()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--works",
        nargs="+",
        default=list(DEFAULT_WORKS),
        help="work ids to extract candidates from",
    )
    parser.add_argument("--limit", type=int, default=DEFAULT_LIMIT)
    parser.add_argument("--model", default=DEFAULT_MODEL)
    parser.add_argument("--concurrency", type=int, default=4)
    parser.add_argument(
        "--retries",
        type=int,
        default=2,
        help="sequential retries of failed structured annotations",
    )
    parser.add_argument(
        "--output",
        default="tests/fixtures/naming/zh-fr.jsonl",
    )
    parser.add_argument("--run-id", default="naming-set")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="extract and print candidates without calling the annotator",
    )
    args = parser.parse_args()
    raise SystemExit(asyncio.run(run(args)))


if __name__ == "__main__":
    main()
