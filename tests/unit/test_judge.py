"""Multi-pass judge tests (C2.1): seeds, per-pass keys, aggregation."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from factory.context.alias_index import AliasIndex
from factory.context.assembler import (
    ArcSummary,
    AssembledContext,
    Continuity,
    Window,
    assemble_context,
    slice_context,
)
from factory.db.orm import LlmCall
from factory.llm.client import CallContext, LlmSchemaError, LlmTruncatedError
from factory.llm.structured import strict_json_schema
from factory.models.bible import Bible, Summary
from factory.models.ir import Arc, Segment
from factory.models.qa import JudgeResult, QaCategory, QaIssue, QaSeverity
from factory.models.translation import SceneAnalysis, Speaker
from factory.qa import judge as judge_mod
from tests.helpers import build_stub_gateway, make_transport


def _context(translation_policy: dict[str, object] | None = None) -> AssembledContext:
    seg = Segment(
        id="w1.c0002.p00001",
        chapter_index=2,
        index=1,
        source_text="林黛玉说话。",
        source_hash="h" * 64,
        char_count=6,
    )
    window = Window(work_id="w1", chapter_index=2, segments=(seg,))
    return assemble_context(
        window=window,
        bible=Bible(work_id="w1", version=1),
        alias_index=AliasIndex([]),
        arc=None,
        arc_summary=None,
        continuity=Continuity(),
        translator_model="m/translator",
        prompt_version="v1",
        translation_policy=translation_policy,
    )


def _mk_issue(
    description: str,
    *,
    seg_id: str = "w1.c0002.p00001",
    category: QaCategory = QaCategory.ACCURACY,
    severity: QaSeverity = QaSeverity.MAJOR,
) -> QaIssue:
    return QaIssue(
        segment_id=seg_id, category=category, severity=severity, description=description
    )


def _issue_payload(description: str) -> dict:
    return {
        "segment_id": "w1.c0002.p00001",
        "category": "accuracy",
        "severity": "major",
        "description": description,
    }


def test_judge_messages_carry_distinct_seeds() -> None:
    """C2.1: each pass receives a distinct seed (rotating angle)."""
    ctx = _context()
    contents = [
        judge_mod.build_judge_messages(ctx, {"s": "x"}, "PROMPT", pass_index=i, passes=3)[1][
            "content"
        ]
        for i in range(3)
    ]
    assert len(set(contents)) == 3, "amorces distinctes par passe"
    assert "(pass 1/3)" in contents[0] and "(pass 3/3)" in contents[2]


def test_judge_messages_include_measurement_conventions() -> None:
    """A conversion required by the policy is not an accuracy error."""
    ctx = _context({"measurements": {"distance": "metric"}})
    user = judge_mod.build_judge_messages(ctx, {"s": "x"}, "PROMPT")[1]["content"]
    assert "UNIT CONVENTIONS" in user
    assert "metric system" in user

    default_user = judge_mod.build_judge_messages(_context(), {"s": "x"}, "PROMPT")[1]["content"]
    assert "UNIT CONVENTIONS" not in default_user


def test_confirmation_messages_include_measurement_conventions() -> None:
    ctx = _context({"measurements": {"distance": "metric"}})
    messages = judge_mod.build_confirmation_messages(
        ctx, {"w1.c0002.p00001": "x"}, _mk_issue("unite"), "CONFIRM"
    )
    assert messages is not None
    assert "UNIT CONVENTIONS" in messages[1]["content"]
    assert "metric system" in messages[1]["content"]


def test_judge_key_per_pass_and_model() -> None:
    """C2.1: idempotence key per pass; the judge spec enters it (invariant 6)."""
    ctx = _context()
    translations = {"w1.c0002.p00001": "trad"}
    k0 = judge_mod.judge_key(ctx, translations, "m/judge", 0, judge_prompt="PROMPT")
    k1 = judge_mod.judge_key(ctx, translations, "m/judge", 1, judge_prompt="PROMPT")
    assert k0 != k1, "une clé par passe"
    assert k0 != judge_mod.judge_key(ctx, translations, "m/judge-2", 0, judge_prompt="PROMPT"), (
        "spec épinglé"
    )
    assert k0 != judge_mod.judge_key(
        ctx, {"w1.c0002.p00001": "autre"}, "m/judge", 0, judge_prompt="PROMPT"
    )


def test_judge_key_tracks_prompt_content() -> None:
    """Editing `judge.md` in place re-judges: the content fingerprint enters the key.

    Section 6.1 of the quality plan (arbitration of 27/10): the key does not
    carry only the version **name** (`v5`), otherwise a silent edit would serve
    the old verdicts from the cache (invariant 6).
    """
    ctx = _context()
    translations = {"w1.c0002.p00001": "trad"}
    k_old = judge_mod.judge_key(ctx, translations, "m/judge", 0, judge_prompt="ancien prompt")
    k_new = judge_mod.judge_key(ctx, translations, "m/judge", 0, judge_prompt="nouveau prompt")
    assert k_old != k_new, "l'édition du prompt doit re-juger, pas rejouer le cache"
    assert k_old == judge_mod.judge_key(
        ctx, translations, "m/judge", 0, judge_prompt="ancien prompt"
    ), "clé stable à prompt égal"


def test_judge_result_coerces_stringified_issues() -> None:
    """D-J15: `qwen3.8-omni-flash` sometimes returns `issues` serialized as a
    string (`list_type`, thinking on or off) - the schema re-parses the list,
    content unchanged (structure coercion, invariant 4); a non-JSON string is
    still refused (never an empty verdict, the judge is retried)."""
    result = JudgeResult.model_validate(
        {"issues": json.dumps([_issue_payload("omission de X")]), "confidence": 0.7}
    )
    assert [i.description for i in result.issues] == ["omission de X"]
    assert result.issues[0].severity == QaSeverity.MAJOR
    assert JudgeResult.model_validate({"issues": "[]", "confidence": 0.1}).issues == []
    with pytest.raises(ValidationError):
        JudgeResult.model_validate({"issues": "pas du json", "confidence": 0.1})


def test_judge_result_rejects_deep_nesting_as_validation_error() -> None:
    """A pathological `issues` string (nesting bomb) triggers
    `RecursionError` in `json.loads` - outside pydantic's `ValueError` contract.
    The validator turns it back into a `ValidationError` (-> `LlmSchemaError` ->
    retry / batch split), never into an infrastructure error (`LlmError`)."""
    with pytest.raises(ValidationError):
        JudgeResult.model_validate({"issues": "[" * 5000 + "]" * 5000, "confidence": 0.1})


def test_judge_result_drops_explicit_non_defects() -> None:
    """Structural hygiene: `is_defect=false` is removed, never by sentence.

    Compatibility: an earlier payload without the field stays a defect
    (`True` by default); an explicit `true` is kept; a mix keeps only the real
    defects - whatever the language of the description.
    """
    legacy = JudgeResult.model_validate(
        {"issues": [_issue_payload("legacy omission")], "confidence": 0.7}
    )
    assert [i.description for i in legacy.issues] == ["legacy omission"]
    assert legacy.issues[0].is_defect is True

    explicit_true = JudgeResult.model_validate(
        {"issues": [{**_issue_payload("vrai défaut"), "is_defect": True}], "confidence": 0.7}
    )
    assert [i.description for i in explicit_true.issues] == ["vrai défaut"]

    dropped = JudgeResult.model_validate(
        {
            "issues": [
                {**_issue_payload("Pas de défaut, acceptable"), "is_defect": False},
                {**_issue_payload("omission réelle"), "is_defect": True},
            ],
            "confidence": 0.8,
        }
    )
    assert [i.description for i in dropped.issues] == ["omission réelle"]


def test_judge_strict_schema_exposes_is_defect_with_default() -> None:
    """The judge strict schema carries `is_defect` with a `True` default.

    The schemas of this repository force all properties to `required` (guided
    decoder contract): a v5 pass therefore always emits the field. Compatibility
    of **historical payloads** that omit it is ensured at parsing by the default
    (`missing -> True`, tested above), not by the schema.
    """
    issue_schema = strict_json_schema(JudgeResult)["properties"]["issues"]["items"]
    assert issue_schema["properties"]["is_defect"]["default"] is True
    assert "is_defect" in issue_schema["required"]


async def test_judge_window_empty_pass_is_unavailable_not_clean(
    session: AsyncSession, tmp_path: Path
) -> None:
    """A pass with confidence 0.0 and no issue does not vote and does not pull confidence.

    It is marked `unavailable="empty"` in the provenance; the aggregation keeps
    only usable passes (median over those).
    """

    def handler(model: str, body: dict) -> str:
        del model
        user = body["messages"][1]["content"]
        if "(pass 2/3)" in user:
            return json.dumps({"issues": [], "confidence": 0.0, "notes": "vide"})
        return json.dumps(
            {"issues": [_issue_payload("omission de X")], "confidence": 0.8, "notes": "ok"}
        )

    gateway = build_stub_gateway(session, make_transport(handler), tmp_path)
    outcome = await judge_mod.judge_window(
        gateway,
        session,
        _context(),
        {"w1.c0002.p00001": "trad"},
        judge_prompt="PROMPT",
        confirm_prompt="CONFIRM",
        prompt_version="v1",
        judge_model="m/judge",
        passes=3,
    )
    assert [p.unavailable for p in outcome.passes] == [None, "empty", None]
    assert len(outcome.result.issues) == 1, "la passe vide n'empêche pas la majorité"
    assert outcome.result.confidence == pytest.approx(0.8), "médiane des passes disponibles"


async def test_judge_window_all_empty_passes_is_unavailable(
    session: AsyncSession, tmp_path: Path
) -> None:
    """All passes empty: bounded unavailable, never a "zero defect"."""
    gateway = build_stub_gateway(
        session,
        make_transport(lambda m, b: json.dumps({"issues": [], "confidence": 0.0})),
        tmp_path,
    )
    with pytest.raises(judge_mod.JudgeUnavailableError) as excinfo:
        await judge_mod.judge_window(
            gateway,
            session,
            _context(),
            {"w1.c0002.p00001": "trad"},
            judge_prompt="PROMPT",
            confirm_prompt="CONFIRM",
            prompt_version="v1",
            judge_model="m/judge",
            passes=3,
        )
    assert excinfo.value.reason == "empty"


def test_aggregate_majority_and_median() -> None:
    """Strict majority of issues, description of the first pass, median."""
    results = [
        JudgeResult(issues=[_mk_issue("omission de X")], confidence=0.9, notes="passe A"),
        JudgeResult(issues=[_mk_issue("X absent")], confidence=0.8, notes="passe B"),
        JudgeResult(
            issues=[
                _mk_issue("style plat", category=QaCategory.STYLE, severity=QaSeverity.MINOR)
            ],
            confidence=0.2,
            notes="passe C",
        ),
    ]
    agg = judge_mod.aggregate_judge_results(results)
    # Same (segment, category, severity) = same issue for the vote: 2 passes out of 3
    # flag it (different descriptions), the third pass flags another issue on its
    # own -> it falls.
    assert len(agg.issues) == 1
    assert agg.issues[0].description == "omission de X", "description de la 1re passe signante"
    assert agg.confidence == pytest.approx(0.8), "médiane des confiances"
    assert agg.notes == "passe A; passe B; passe C"


def test_aggregate_single_pass_passthrough() -> None:
    issue = _mk_issue("d")
    agg = judge_mod.aggregate_judge_results([JudgeResult(issues=[issue], confidence=0.5)])
    assert agg.issues == [issue] and agg.confidence == 0.5


async def test_judge_window_multipass(session: AsyncSession, tmp_path: Path) -> None:
    """N real passes: majority votes, per-pass provenance, distinct keys."""
    responses = [
        json.dumps({"issues": [_issue_payload("omission de X")], "confidence": 0.9, "notes": "A"}),
        json.dumps({"issues": [_issue_payload("X absent")], "confidence": 0.8, "notes": "B"}),
        json.dumps(
            {
                "issues": [
                    {
                        "segment_id": "w1.c0002.p00001",
                        "category": "style",
                        "severity": "minor",
                        "description": "style plat",
                    }
                ],
                "confidence": 0.2,
                "notes": "C",
            }
        ),
    ]
    bodies: list[dict] = []

    def handler(model: str, body: dict) -> str:
        bodies.append(body)
        return responses[len(bodies) - 1]

    gateway = build_stub_gateway(session, make_transport(handler), tmp_path)
    outcome = await judge_mod.judge_window(
        gateway,
        session,
        _context(),
        {"w1.c0002.p00001": "trad"},
        judge_prompt="PROMPT",
        confirm_prompt="CONFIRM",
        prompt_version="v1",
        judge_model="m/judge",
        passes=3,
    )
    assert len(bodies) == 3, "une passe = un appel (clé par passe)"
    assert len({b["messages"][1]["content"] for b in bodies}) == 3, "amorces distinctes"
    assert len(outcome.result.issues) == 1, "l'issue minoritaire (1 passe) est écartée"
    assert outcome.result.issues[0].description == "omission de X"
    assert outcome.result.confidence == pytest.approx(0.8)
    assert [p.index for p in outcome.passes] == [0, 1, 2]
    assert {p.judge_model for p in outcome.passes} == {"m/judge"}, "modèle épinglé par passe"
    assert len({p.idempotency_key for p in outcome.passes}) == 3, "clé par passe"
    assert [p.confidence for p in outcome.passes] == [0.9, 0.8, 0.2]


async def test_judge_window_journals_pass_provenance(
    session: AsyncSession, tmp_path: Path
) -> None:
    """Each judge pass journals the pass index, the pass total and the batch.

    The work-unit provenance (job, chapter, window) and the hard-window reason
    come from the received context; the judge only adds the pass fields,
    without mutating the shared context.
    """
    gateway = build_stub_gateway(
        session,
        make_transport(
            lambda m, b: json.dumps({"issues": [], "confidence": 0.9, "notes": "ok"})
        ),
        tmp_path,
    )
    context = CallContext(
        job_id=42,
        chapter_id="w1.c0002",
        window_id="w1.c0002.w00001-00001",
        hard_window_reason="hard_window",
    )
    outcome = await judge_mod.judge_window(
        gateway,
        session,
        _context(),
        {"w1.c0002.p00001": "trad"},
        judge_prompt="PROMPT",
        confirm_prompt="CONFIRM",
        prompt_version="v1",
        judge_model="m/judge",
        passes=3,
        call_context=context,
    )
    assert [p.index for p in outcome.passes] == [0, 1, 2]
    rows = (
        (await session.execute(select(LlmCall).order_by(LlmCall.id)))
        .scalars()
        .all()
    )
    assert len(rows) == 3
    assert [row.pass_index for row in rows] == [0, 1, 2]
    assert {row.judge_passes for row in rows} == {3}
    assert {row.batch_index for row in rows} == {0}
    assert {row.job_id for row in rows} == {42}
    assert {row.chapter_id for row in rows} == {"w1.c0002"}
    assert {row.window_id for row in rows} == {"w1.c0002.w00001-00001"}
    assert {row.hard_window_reason for row in rows} == {"hard_window"}


async def test_judge_window_default_passes_have_no_hard_reason(
    session: AsyncSession, tmp_path: Path
) -> None:
    """Default mode: passes and batches filled, no reinforcement reason."""
    gateway = build_stub_gateway(
        session,
        make_transport(
            lambda m, b: json.dumps({"issues": [], "confidence": 0.9, "notes": "ok"})
        ),
        tmp_path,
    )
    await judge_mod.judge_window(
        gateway,
        session,
        _context(),
        {"w1.c0002.p00001": "trad"},
        judge_prompt="PROMPT",
        confirm_prompt="CONFIRM",
        prompt_version="v1",
        judge_model="m/judge",
        passes=3,
        call_context=CallContext(job_id=43, chapter_id="w1.c0002"),
    )
    rows = (
        (await session.execute(select(LlmCall).order_by(LlmCall.id)))
        .scalars()
        .all()
    )
    assert [row.pass_index for row in rows] == [0, 1, 2]
    assert {row.judge_passes for row in rows} == {3}
    assert {row.batch_index for row in rows} == {0}
    assert {row.hard_window_reason for row in rows} == {None}


async def test_judge_window_default_three_passes(session: AsyncSession, tmp_path: Path) -> None:
    calls = {"n": 0}

    def handler(model: str, body: dict) -> str:
        calls["n"] += 1
        return json.dumps({"issues": [], "confidence": 0.9, "notes": "ok"})

    gateway = build_stub_gateway(session, make_transport(handler), tmp_path)
    outcome = await judge_mod.judge_window(
        gateway,
        session,
        _context(),
        {"w1.c0002.p00001": "trad"},
        judge_prompt="PROMPT",
        confirm_prompt="CONFIRM",
        prompt_version="v1",
        judge_model="m/judge",
    )
    assert calls["n"] == judge_mod.JUDGE_PASSES_DEFAULT == 3
    assert len(outcome.passes) == 3


async def test_judge_window_rejects_zero_passes(session: AsyncSession, tmp_path: Path) -> None:
    gateway = build_stub_gateway(session, make_transport(lambda m, b: "{}"), tmp_path)
    with pytest.raises(ValueError):
        await judge_mod.judge_window(
            gateway,
            session,
            _context(),
            {"s": "t"},
            judge_prompt="PROMPT",
            confirm_prompt="CONFIRM",
            prompt_version="v1",
            judge_model="m/judge",
            passes=0,
        )


def test_aggregate_one_vote_per_key_per_pass() -> None:
    """One pass = one vote per key: duplicates of the same pass carry no weight.

    3 passes, only one flags (the same issue twice) -> 1 vote < strict majority
    (1.5) -> the issue falls. Two distinct passes flag -> kept.
    """
    dup = _mk_issue("X manquant")
    agg = judge_mod.aggregate_judge_results(
        [
            JudgeResult(issues=[dup, _mk_issue("X absent")], confidence=0.9),
            JudgeResult(confidence=0.5),
            JudgeResult(confidence=0.5),
        ]
    )
    assert agg.issues == [], "une seule passe signante, même en double, ne fait pas majorité"

    agg2 = judge_mod.aggregate_judge_results(
        [
            JudgeResult(issues=[_mk_issue("a")], confidence=0.9),
            JudgeResult(issues=[_mk_issue("b")], confidence=0.5),
            JudgeResult(confidence=0.5),
        ]
    )
    assert len(agg2.issues) == 1, "2 passes signantes sur 3 → majorité stricte"
    assert agg2.issues[0].description == "a", "description de la première passe signante"


def test_aggregate_vote_key_without_severity_takes_max() -> None:
    """B-4: vote key `(segment_id, category)`, retained severity = max of the passes.

    Two passes that rate the same defect differently (`major`, `critical`)
    voted under two distinct keys and each fell below the majority -
    "lossless aggregation" (D-Q3): a single key, the most severe level wins.
    Here the `critical` comes from only one pass: the max severity is kept but
    **arbitrated** (local review: a level escalation carried by a minority never
    rewrites without confirmation).
    """
    agg = judge_mod.aggregate_judge_results(
        [
            JudgeResult(issues=[_mk_issue("X manquant", severity=QaSeverity.MAJOR)], confidence=0.9),
            JudgeResult(
                issues=[_mk_issue("phrase omise", severity=QaSeverity.CRITICAL)], confidence=0.8
            ),
            JudgeResult(issues=[_mk_issue("oublie X", severity=QaSeverity.MINOR)], confidence=0.7),
        ]
    )
    assert len(agg.issues) == 1, "même (segment, category) = une seule issue"
    assert agg.issues[0].severity == QaSeverity.CRITICAL, "sévérité = max des passes"
    assert agg.issues[0].description == "X manquant", "description de la 1re passe signante"
    assert agg.issues[0].needs_confirmation is True, (
        "critical porté par 1 passe sur 3 : à confirmer avant réparation"
    )

    unanimous = judge_mod.aggregate_judge_results(
        [
            JudgeResult(issues=[_mk_issue("a", severity=QaSeverity.MAJOR)], confidence=0.9),
            JudgeResult(issues=[_mk_issue("b", severity=QaSeverity.MAJOR)], confidence=0.8),
            JudgeResult(issues=[_mk_issue("c", severity=QaSeverity.MINOR)], confidence=0.7),
        ]
    )
    assert unanimous.issues[0].severity == QaSeverity.MAJOR
    assert unanimous.issues[0].needs_confirmation is False, (
        "major porté par 2 passes sur 3 (majorité de niveau) : pas d'arbitrage"
    )


def test_aggregate_minority_severity_escalation_is_confirmed() -> None:
    """Local review (judge.py): the key survives the majority, but the
    `critical`/`major` escalation is carried by a minority -> `needs_confirmation`
    before repair (section 9: "confirmation limited to critical/major with a
    minority of passes"). Two `minor` and one `critical` could no longer rewrite
    correct text on their own opinion."""
    agg = judge_mod.aggregate_judge_results(
        [
            JudgeResult(issues=[_mk_issue("léger", severity=QaSeverity.MINOR)], confidence=0.9),
            JudgeResult(issues=[_mk_issue("léger aussi", severity=QaSeverity.MINOR)], confidence=0.8),
            JudgeResult(issues=[_mk_issue("contresens", severity=QaSeverity.CRITICAL)], confidence=0.7),
        ]
    )
    assert len(agg.issues) == 1
    assert agg.issues[0].severity == QaSeverity.CRITICAL, "max conservé (B-4)"
    assert agg.issues[0].needs_confirmation is True, "escalade minoritaire : arbitrée"
    assert agg.issues[0].fallback_severity == QaSeverity.MINOR, (
        "repli = sévérité soutenue par la majorité (2 passes sur 3) — jamais de "
        "perte d'un défaut que la majorité a vu si l'escalade est infirmée"
    )

    majority_critical = judge_mod.aggregate_judge_results(
        [
            JudgeResult(issues=[_mk_issue("a", severity=QaSeverity.CRITICAL)], confidence=0.9),
            JudgeResult(issues=[_mk_issue("b", severity=QaSeverity.CRITICAL)], confidence=0.8),
            JudgeResult(issues=[_mk_issue("c", severity=QaSeverity.MINOR)], confidence=0.7),
        ]
    )
    assert majority_critical.issues[0].needs_confirmation is False, (
        "critical porté par 2 passes sur 3 : majorité de niveau, pas d'arbitrage"
    )
    assert majority_critical.issues[0].fallback_severity is None, (
        "sévérité retenue elle-même majoritaire : pas de repli"
    )

    floor_only = judge_mod.aggregate_judge_results(
        [
            JudgeResult(issues=[_mk_issue("seul", severity=QaSeverity.CRITICAL)], confidence=0.9),
            JudgeResult(confidence=0.5),
            JudgeResult(confidence=0.5),
        ]
    )
    assert floor_only.issues[0].fallback_severity is None, (
        "survie par le plancher seul : aucune sévérité majoritaire — "
        "l'infirmation écarte le défaut"
    )


def test_aggregate_critical_floor_conserved_and_marked() -> None:
    """B-4: a `critical` seen by 1 pass (default) survives, marked `needs_confirmation`."""
    agg = judge_mod.aggregate_judge_results(
        [
            JudgeResult(issues=[_mk_issue("contresens", severity=QaSeverity.CRITICAL)], confidence=0.9),
            JudgeResult(confidence=0.5),
            JudgeResult(confidence=0.5),
        ]
    )
    assert len(agg.issues) == 1, "plancher : le critical minoritaire n'est jamais perdu (Q5)"
    assert agg.issues[0].needs_confirmation is True, "conservé pour la confirmation dédiée"

    major = judge_mod.aggregate_judge_results(
        [
            JudgeResult(issues=[_mk_issue("terme violé", severity=QaSeverity.MAJOR)], confidence=0.9),
            JudgeResult(confidence=0.5),
            JudgeResult(confidence=0.5),
        ]
    )
    assert major.issues == [], "le plancher ne vaut que pour critical (B-4) : major à minorité tombe"

    minor = judge_mod.aggregate_judge_results(
        [
            JudgeResult(issues=[_mk_issue("style plat", severity=QaSeverity.MINOR)], confidence=0.9),
            JudgeResult(confidence=0.5),
            JudgeResult(confidence=0.5),
        ]
    )
    assert minor.issues == [], "minor/cosmetic à minorité tombent"


def test_aggregate_critical_floor_rises_in_reinforced_mode() -> None:
    """Reinforced mode (10 passes): floor at 2 votes - an isolated pass is noise."""
    one_vote = judge_mod.aggregate_judge_results(
        [
            JudgeResult(issues=[_mk_issue("contresens", severity=QaSeverity.CRITICAL)], confidence=0.9),
            *[JudgeResult(confidence=0.5) for _ in range(9)],
        ]
    )
    assert one_vote.issues == [], "1 vote sur 10 passes < plancher renforcé (2)"

    two_votes = judge_mod.aggregate_judge_results(
        [
            JudgeResult(issues=[_mk_issue("a", severity=QaSeverity.CRITICAL)], confidence=0.9),
            JudgeResult(issues=[_mk_issue("b", severity=QaSeverity.CRITICAL)], confidence=0.8),
            *[JudgeResult(confidence=0.5) for _ in range(8)],
        ]
    )
    assert len(two_votes.issues) == 1, "2 votes sur 10 passes ≥ plancher renforcé"
    assert two_votes.issues[0].needs_confirmation is True


def test_confirm_key_is_content_addressed_and_textless() -> None:
    """B-4 idempotence: (segment, category, version, model) + fingerprint of the effective prompt.

    Never the raw text: the defect and the segment only enter the key as a
    digest (`prompt_fingerprint`) - editing the prompt or changing the text
    re-confirms, the stability of rewordings is that of the digest.
    """
    common = {
        "prompt_version": "v5",
        "judge_model": "m/judge",
        "confirm_prompt": "CONFIRME",
    }
    k1 = judge_mod.judge_confirm_key(
        "s1", QaCategory.ACCURACY, user_message="défaut A sur texte T", **common
    )
    k1_again = judge_mod.judge_confirm_key(
        "s1", QaCategory.ACCURACY, user_message="défaut A sur texte T", **common
    )
    assert k1 == k1_again, "clé stable à contenu égal"
    assert len(k1) == 64 and all(c in "0123456789abcdef" for c in k1), "digest, jamais le texte"
    assert "défaut" not in k1 and "texte" not in k1
    assert (
        judge_mod.judge_confirm_key(
            "s1", QaCategory.ACCURACY, user_message="autre défaut sur autre texte", **common
        )
        != k1
    ), "l'empreinte du prompt effectif (défaut + segment) doit re-confirmer"
    assert (
        judge_mod.judge_confirm_key(
            "s2", QaCategory.ACCURACY, user_message="défaut A sur texte T", **common
        )
        != k1
    )
    assert (
        judge_mod.judge_confirm_key(
            "s1", QaCategory.TERMINOLOGY, user_message="défaut A sur texte T", **common
        )
        != k1
    )
    assert (
        judge_mod.judge_confirm_key(
            "s1",
            QaCategory.ACCURACY,
            prompt_version="v5",
            judge_model="m/autre",
            confirm_prompt="CONFIRME",
            user_message="défaut A sur texte T",
        )
        != k1
    ), "modèle épinglé"
    assert (
        judge_mod.judge_confirm_key(
            "s1",
            QaCategory.ACCURACY,
            prompt_version="v5",
            judge_model="m/judge",
            confirm_prompt="CONFIRME MODIFIÉ",
            user_message="défaut A sur texte T",
        )
        != k1
    ), "éditer judge_confirm.md re-confirme (§6.1)"


def test_judge_seeds_default_three_cover_pairs() -> None:
    """B-4: the 3 seeds of the default mode cover accuracy+completeness,
    terminology+names, residues+fluency (finding A5: residues played on the
    12th pass, never in default mode)."""
    first3 = " ".join(judge_mod._JUDGE_SEEDS[:3]).lower()
    for token in ("accuracy", "completeness", "terminology", "names", "residuals", "fluency"):
        assert token in first3, f"{token} hors des 3 premières amorces"
    assert "residuals" in judge_mod._JUDGE_SEEDS[2].lower(), "residuals dès la 3e amorce"
    assert len(judge_mod._JUDGE_SEEDS) >= judge_mod.JUDGE_PASSES_REINFORCED, (
        "au moins une amorce par passe du mode renforcé"
    )
    assert len(set(judge_mod._JUDGE_SEEDS)) == len(judge_mod._JUDGE_SEEDS), "amorces distinctes"


def test_judge_key_includes_passes_total_and_seeds(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The pass count and the seeds enter the key (invariant 6)."""
    ctx = _context()
    translations = {"w1.c0002.p00001": "trad"}
    k3 = judge_mod.judge_key(ctx, translations, "m/judge", 0, passes=3, judge_prompt="PROMPT")
    assert k3 != judge_mod.judge_key(
        ctx, translations, "m/judge", 0, passes=10, judge_prompt="PROMPT"
    ), (
        "changer `judge_passes` 3↔10 doit re-juger, pas rejouer le cache"
    )
    monkeypatch.setattr(
        judge_mod, "_JUDGE_SEEDS", (*judge_mod._JUDGE_SEEDS, "Nouvel angle d'inspection.")
    )
    assert judge_mod.judge_key(ctx, translations, "m/judge", 0, passes=3, judge_prompt="PROMPT") != k3, (
        "éditer la table d'amorces doit re-juger"
    )


def _context_with_work_summary() -> AssembledContext:
    seg = Segment(
        id="w1.c0002.p00001",
        chapter_index=2,
        index=1,
        source_text="林黛玉说话。",
        source_hash="h" * 64,
        char_count=6,
    )
    window = Window(work_id="w1", chapter_index=2, segments=(seg,))
    bible = Bible(
        work_id="w1",
        version=1,
        summaries=[
            Summary(work_id="w1", scope="work", ref_id="w1", text="résumé global", version=1)
        ],
    )
    return assemble_context(
        window=window,
        bible=bible,
        alias_index=AliasIndex([]),
        arc=None,
        arc_summary=None,
        continuity=Continuity(),
        translator_model="m/translator",
        prompt_version="v1",
    )


def test_judge_messages_carry_work_summary() -> None:
    """The judge receives the work summary: it rates diegetic coherence."""
    user = judge_mod.build_judge_messages(_context_with_work_summary(), {"s": "x"}, "PROMPT")[1][
        "content"
    ]
    assert "WORK SUMMARY" in user
    assert "résumé global" in user
    # Without a summary: no section (message unchanged, judge cache preserved).
    user_bare = judge_mod.build_judge_messages(_context(), {"s": "x"}, "PROMPT")[1]["content"]
    assert "WORK SUMMARY" not in user_bare


def test_judge_seeds_distinct_for_reinforced_mode() -> None:
    """Reinforced mode: the 10 passes receive 10 distinct seeds (no modulo 4)."""
    ctx = _context()
    contents = [
        judge_mod.build_judge_messages(
            ctx, {"s": "x"}, "PROMPT", pass_index=i, passes=judge_mod.JUDGE_PASSES_REINFORCED
        )[1]["content"]
        for i in range(judge_mod.JUDGE_PASSES_REINFORCED)
    ]
    assert len(set(contents)) == judge_mod.JUDGE_PASSES_REINFORCED


async def test_judge_window_rejects_more_passes_than_seeds(
    session: AsyncSession, tmp_path: Path
) -> None:
    """Beyond the number of seeds: explicit failure, never a twin pass."""
    gateway = build_stub_gateway(session, make_transport(lambda m, b: "{}"), tmp_path)
    with pytest.raises(ValueError):
        await judge_mod.judge_window(
            gateway,
            session,
            _context(),
            {"s": "t"},
            judge_prompt="PROMPT",
            confirm_prompt="CONFIRM",
            prompt_version="v1",
            judge_model="m/judge",
            passes=len(judge_mod._JUDGE_SEEDS) + 1,
        )


def test_judge_pass_counts_single_source() -> None:
    """A single definition of the pass counts: the constants of `qa.judge`.

    `config.Settings` imports them as defaults (no more duplicated value).
    """
    from factory.config import Settings

    assert judge_mod.JUDGE_PASSES_DEFAULT == 3
    assert judge_mod.JUDGE_PASSES_REINFORCED == 10
    assert Settings.model_fields["judge_passes"].default == judge_mod.JUDGE_PASSES_DEFAULT
    assert (
        Settings.model_fields["judge_passes_reinforced"].default
        == judge_mod.JUDGE_PASSES_REINFORCED
    )


@pytest.mark.parametrize("target_language,expected", [("fr", "français"), ("en", "anglais")])
def test_judge_messages_declare_output_language(target_language: str, expected: str) -> None:
    """The Python messages of the judge declare the output language (v3 convention)."""
    ctx = _context()
    user = judge_mod.build_judge_messages(
        ctx, {"s": "x"}, "PROMPT", target_language=target_language
    )[1]["content"]
    assert "Output language" in user
    assert expected in user, "libellé du profil cible interpolé"


async def test_judge_window_parallel_passes_aggregate_in_pass_order(
    session: AsyncSession, session_factory, tmp_path: Path
) -> None:
    """Parallel passes (dedicated session per pass): aggregation in pass order.

    The stub answers by pass number (insensitive to arrival order): provenance
    and median are those of sequential mode. Each pass commits its `llm_calls`
    journal on its own session.
    """
    import re

    from sqlalchemy import select

    from factory.db.orm import LlmCall

    confidences = {"1": 0.9, "2": 0.8, "3": 0.2}

    def handler(model: str, body: dict) -> str:
        user = body["messages"][1]["content"]
        match = re.search(r"\(pass (\d+)/\d+\)", user)
        assert match is not None, "amorce de passe absente"
        n = match.group(1)
        return json.dumps(
            {"issues": [], "confidence": confidences[n], "notes": f"passe {n}"}
        )

    gateway = build_stub_gateway(session, make_transport(handler), tmp_path)
    outcome = await judge_mod.judge_window(
        gateway,
        session,
        _context(),
        {"w1.c0002.p00001": "trad"},
        judge_prompt="PROMPT",
        confirm_prompt="CONFIRM",
        prompt_version="v1",
        judge_model="m/judge",
        passes=3,
        session_factory=session_factory,
    )
    assert [p.index for p in outcome.passes] == [0, 1, 2]
    assert [p.confidence for p in outcome.passes] == [0.9, 0.8, 0.2], "ordre des passes"
    assert outcome.result.confidence == pytest.approx(0.8), "médiane inchangée"
    rows = (await session.execute(select(LlmCall))).scalars().all()
    assert len(rows) == 3, "chaque passe journalisée sur sa session dédiée (commit)"


async def test_judge_window_unlimited_concurrency_does_not_block(
    session: AsyncSession, session_factory, tmp_path: Path
) -> None:
    """`concurrency=0` = unlimited: all passes start, no semaphore at 0."""

    def handler(model: str, body: dict) -> str:
        return json.dumps({"issues": [], "confidence": 0.8, "notes": "ok"})

    gateway = build_stub_gateway(session, make_transport(handler), tmp_path)
    outcome = await judge_mod.judge_window(
        gateway,
        session,
        _context(),
        {"w1.c0002.p00001": "trad"},
        judge_prompt="PROMPT",
        confirm_prompt="CONFIRM",
        prompt_version="v1",
        judge_model="m/judge",
        passes=3,
        session_factory=session_factory,
        concurrency=0,
    )
    assert [p.index for p in outcome.passes] == [0, 1, 2]


def _critical_payload() -> dict:
    return {
        "segment_id": "w1.c0002.p00001",
        "category": "accuracy",
        "severity": "critical",
        "description": "contresens net sur l'acceptation",
        "quote": "il accepta",
    }


async def test_judge_window_confirms_floor_critical_before_return(
    session: AsyncSession, tmp_path: Path
) -> None:
    """B-4: the `critical` kept by the floor is arbitrated by a dedicated
    confirmation pass (same `judge` role) - refuted -> discarded."""
    bodies: list[dict] = []

    def handler(model: str, body: dict) -> str:
        bodies.append(body)
        user = body["messages"][1]["content"]
        if "(pass" in user:
            if len(bodies) == 1:
                return json.dumps({"issues": [_critical_payload()], "confidence": 0.9, "notes": "A"})
            return json.dumps({"issues": [], "confidence": 0.5, "notes": ""})
        assert "Check this specific defect" in user, "message de confirmation"
        return json.dumps({"confirmed": False, "quote": "il refusa", "rationale": "sens préservé"})

    gateway = build_stub_gateway(session, make_transport(handler), tmp_path)
    outcome = await judge_mod.judge_window(
        gateway,
        session,
        _context(),
        {"w1.c0002.p00001": "trad"},
        judge_prompt="PROMPT",
        confirm_prompt="CONFIRM",
        prompt_version="v1",
        judge_model="m/judge",
        passes=3,
    )
    assert len(bodies) == 4, "3 passes + 1 confirmation"
    assert outcome.result.issues == [], "confirmation infirmée : défaut écarté avant réparation"
    assert outcome.result.notes is not None and "1 infirmé" in outcome.result.notes
    assert len(outcome.passes) == 3, "la confirmation n'est pas une passe de juge"


async def test_judge_window_confirmed_floor_critical_is_kept_marked(
    session: AsyncSession, tmp_path: Path
) -> None:
    """Positive confirmation: the defect is kept, the mark remains (provenance)."""
    bodies: list[dict] = []

    def handler(model: str, body: dict) -> str:
        bodies.append(body)
        user = body["messages"][1]["content"]
        if "(pass" in user:
            if len(bodies) == 1:
                return json.dumps({"issues": [_critical_payload()], "confidence": 0.9, "notes": ""})
            return json.dumps({"issues": [], "confidence": 0.5, "notes": ""})
        return json.dumps({"confirmed": True, "quote": "il accepta", "rationale": "contresens net"})

    gateway = build_stub_gateway(session, make_transport(handler), tmp_path)
    outcome = await judge_mod.judge_window(
        gateway,
        session,
        _context(),
        {"w1.c0002.p00001": "trad"},
        judge_prompt="PROMPT",
        confirm_prompt="CONFIRM",
        prompt_version="v1",
        judge_model="m/judge",
        passes=3,
    )
    assert len(bodies) == 4
    assert len(outcome.result.issues) == 1
    assert outcome.result.issues[0].severity == QaSeverity.CRITICAL
    assert outcome.result.issues[0].needs_confirmation is True, "conservé hors majorité et confirmé"
    assert outcome.result.notes is not None and "1 confirmé" in outcome.result.notes


async def test_judge_window_confirmation_truncation_retries_once_without_thinking(
    session: AsyncSession, tmp_path: Path
) -> None:
    """Truncated confirmation: a single "cut thinking" fallback, then keeping
    the defect; the resume is not billed again for the nominal call or the fallback."""
    bodies: list[dict] = []

    def handler(model: str, body: dict) -> str:
        bodies.append(body)
        user = body["messages"][1]["content"]
        if "(pass" in user:
            if "(pass 1/3)" in user:
                return json.dumps({"issues": [_critical_payload()], "confidence": 0.9, "notes": ""})
            return json.dumps({"issues": [], "confidence": 0.5, "notes": ""})
        assert "Check this specific defect" in user, "message de confirmation"
        if body.get("thinking") != {"type": "disabled"}:
            raise LlmTruncatedError("sortie tronquée")
        return json.dumps({"confirmed": True, "quote": "il accepta", "rationale": "contresens"})

    gateway = build_stub_gateway(session, make_transport(handler), tmp_path)
    for _ in range(2):
        outcome = await judge_mod.judge_window(
            gateway,
            session,
            _context(),
            {"w1.c0002.p00001": "trad"},
            judge_prompt="PROMPT",
            confirm_prompt="CONFIRM",
            prompt_version="v1",
            judge_model="m/judge",
            passes=3,
        )
        assert len(outcome.result.issues) == 1
        assert outcome.result.issues[0].needs_confirmation is True
    # 3 passes + nominal confirmation + fallback, only once; the resume is
    # served by the caches (passes and fallback), no extra call.
    assert len(bodies) == 5
    confirmation_bodies = [b for b in bodies if "Check this specific defect" in b["messages"][1]["content"]]
    assert len(confirmation_bodies) == 2
    assert confirmation_bodies[0].get("thinking") != {"type": "disabled"}
    assert confirmation_bodies[1].get("thinking") == {"type": "disabled"}


async def test_judge_window_confirmation_schema_error_keeps_defect(
    session: AsyncSession, tmp_path: Path
) -> None:
    """Confirmation under schema degradation: defect kept, no fallback,
    never blocking (advisory opinion)."""
    bodies: list[dict] = []

    def handler(model: str, body: dict) -> str:
        bodies.append(body)
        user = body["messages"][1]["content"]
        if "(pass" in user:
            if "(pass 1/3)" in user:
                return json.dumps({"issues": [_critical_payload()], "confidence": 0.9, "notes": ""})
            return json.dumps({"issues": [], "confidence": 0.5, "notes": ""})
        raise LlmSchemaError("sortie de confirmation non conforme")

    gateway = build_stub_gateway(session, make_transport(handler), tmp_path)
    outcome = await judge_mod.judge_window(
        gateway,
        session,
        _context(),
        {"w1.c0002.p00001": "trad"},
        judge_prompt="PROMPT",
        confirm_prompt="CONFIRM",
        prompt_version="v1",
        judge_model="m/judge",
        passes=3,
    )
    assert len(bodies) == 4, "3 passes + 1 confirmation (aucun repli pour un schéma)"
    assert len(outcome.result.issues) == 1
    assert outcome.result.issues[0].needs_confirmation is True


async def test_judge_window_confirms_minority_severity_escalation(
    session: AsyncSession, tmp_path: Path
) -> None:
    """Local review: majority key but minority `critical` -> the confirmation
    pass runs (1 call); refuted, the defect **stays** at the level the majority
    supported (`fallback_severity`), never removed."""
    bodies: list[dict] = []

    def handler(model: str, body: dict) -> str:
        bodies.append(body)
        user = body["messages"][1]["content"]
        if "(pass" in user:
            severity = "minor" if len(bodies) < 3 else "critical"
            return json.dumps(
                {
                    "issues": [_critical_payload() | {"severity": severity}],
                    "confidence": 0.5,
                    "notes": "",
                }
            )
        return json.dumps({"confirmed": False, "quote": "il refusa", "rationale": "sens préservé"})

    gateway = build_stub_gateway(session, make_transport(handler), tmp_path)
    outcome = await judge_mod.judge_window(
        gateway,
        session,
        _context(),
        {"w1.c0002.p00001": "trad"},
        judge_prompt="PROMPT",
        confirm_prompt="CONFIRM",
        prompt_version="v1",
        judge_model="m/judge",
        passes=3,
    )
    assert len(bodies) == 4, "3 passes + 1 confirmation (escalade minoritaire)"
    assert len(outcome.result.issues) == 1, "le défaut majoritaire n'est jamais perdu"
    assert outcome.result.issues[0].severity == QaSeverity.MINOR, (
        "escalade infirmée : repli sur la sévérité soutenue par 2 passes sur 3"
    )
    assert outcome.result.issues[0].needs_confirmation is False
    assert outcome.result.notes is not None
    assert "1 infirmé" in outcome.result.notes
    assert "replié" in outcome.result.notes


async def test_judge_window_without_confirm_prompt_keeps_floor_critical(
    session: AsyncSession, tmp_path: Path) -> None:
    """Prompts older than `judge_confirm.md`: kept without arbitration, never discarded."""
    calls = {"n": 0}

    def handler(model: str, body: dict) -> str:
        calls["n"] += 1
        if calls["n"] == 1:
            return json.dumps({"issues": [_critical_payload()], "confidence": 0.9, "notes": ""})
        return json.dumps({"issues": [], "confidence": 0.5, "notes": ""})

    gateway = build_stub_gateway(session, make_transport(handler), tmp_path)
    outcome = await judge_mod.judge_window(
        gateway,
        session,
        _context(),
        {"w1.c0002.p00001": "trad"},
        judge_prompt="PROMPT",
        confirm_prompt=None,
        prompt_version="v1",
        judge_model="m/judge",
        passes=3,
    )
    assert calls["n"] == 3, "aucun appel de confirmation sans prompt"
    assert len(outcome.result.issues) == 1, "jamais écarté par défaut"
    assert outcome.result.issues[0].needs_confirmation is True


def _pass(
    index: int,
    keys: tuple[tuple[str, str, str], ...] | None,
    *,
    batch_index: int = 0,
    unavailable: str | None = None,
) -> judge_mod.JudgePass:
    return judge_mod.JudgePass(
        index=index,
        judge_model="m/judge",
        idempotency_key=f"k{batch_index}.{index}",
        confidence=0.9,
        issue_count=len(keys or ()),
        batch_index=batch_index,
        issue_keys=keys,
        unavailable=unavailable,
    )


def test_interpass_disagreement_unanimous_absence_is_zero() -> None:
    assert judge_mod.interpass_disagreement([_pass(i, ()) for i in range(3)]) == 0.0


def test_interpass_disagreement_unanimous_presence_is_zero() -> None:
    keys = (("s1", "accuracy", "major"),)
    assert judge_mod.interpass_disagreement([_pass(i, keys) for i in range(3)]) == 0.0


def test_interpass_disagreement_minority_major_plus_reaches_threshold() -> None:
    """1 pass out of 3 flags a `major+`: dissent 1/3 = default threshold (re-judge)."""
    keys = (("s1", "accuracy", "major"),)
    passes = [_pass(0, keys), _pass(1, ()), _pass(2, ())]
    assert judge_mod.interpass_disagreement(passes) == pytest.approx(1 / 3)
    assert judge_mod.interpass_disagreement(passes) >= judge_mod.JUDGE_DISAGREEMENT_REJUDGE_DEFAULT


def test_interpass_disagreement_ignores_minor_only() -> None:
    keys = (("s1", "fluency", "minor"),)
    passes = [_pass(0, keys), _pass(1, ()), _pass(2, ())]
    assert judge_mod.interpass_disagreement(passes) == 0.0, (
        "seuillé sur la présence d'un défaut major+ seulement"
    )


def test_interpass_disagreement_mixed_severity_votes_once() -> None:
    passes = [
        _pass(0, (("s1", "accuracy", "major"),)),
        _pass(1, (("s1", "accuracy", "minor"),)),
        _pass(2, ()),
    ]
    assert judge_mod.interpass_disagreement(passes) == pytest.approx(1 / 3)


def test_interpass_disagreement_isolates_batches() -> None:
    """A segment belongs to only one batch: dissent is counted per batch."""
    passes = [
        _pass(0, (("s1", "accuracy", "major"),), batch_index=0),
        _pass(1, (("s1", "accuracy", "major"),), batch_index=0),
        _pass(0, (("s2", "accuracy", "major"),), batch_index=1),
        _pass(1, (), batch_index=1),
    ]
    assert judge_mod.interpass_disagreement(passes) == pytest.approx(0.5)


def test_interpass_disagreement_pre_v8a_is_not_guessed() -> None:
    keys = (("s1", "accuracy", "major"),)
    passes = [_pass(0, keys), _pass(1, None), _pass(2, ())]
    assert judge_mod.interpass_disagreement(passes) == 0.0, (
        "issue_keys absent (pré V-8a) : désaccord non calculable, jamais supposé"
    )


def test_interpass_disagreement_single_pass_batch() -> None:
    assert (
        judge_mod.interpass_disagreement([_pass(0, (("s1", "accuracy", "major"),))]) == 0.0
    )


def test_interpass_disagreement_ignores_unavailable_pass() -> None:
    """An empty pass (`unavailable`) votes neither for nor against a defect."""
    key = ("s1", "accuracy", "major")
    passes = [
        _pass(0, (key,)),
        _pass(1, (key,)),
        _pass(2, (), unavailable="empty"),
    ]
    assert judge_mod.interpass_disagreement(passes) == 0.0


# --- B-7: extended context (arc, continuity, compact scene) ------------------


def _context_extended(n_segments: int = 2, chapter_index: int = 2) -> AssembledContext:
    segments = tuple(
        Segment(
            id=f"w1.c{chapter_index:04d}.p{i:05d}",
            chapter_index=chapter_index,
            index=i,
            source_text=f"林黛玉说话{i}。",
            source_hash=f"{i:064d}",
            char_count=6,
        )
        for i in range(n_segments)
    )
    window = Window(work_id="w1", chapter_index=chapter_index, segments=segments)
    return assemble_context(
        window=window,
        bible=Bible(work_id="w1", version=1),
        alias_index=AliasIndex([]),
        arc=Arc(index=1, chapter_start=1, chapter_end=10),
        arc_summary=ArcSummary(ref="w1.a00", version=1, text="Résumé de l'arc du palladium."),
        continuity=Continuity(
            prev_summary_text="Résumé du chapitre précédent.",
            last_translated=(("w1.c0001.p00003", "Dernière ligne traduite.", True),),
        ),
        translator_model="m/translator",
        prompt_version="v1",
    )


def _scene(*speakers: Speaker, register: str = "") -> SceneAnalysis:
    return SceneAnalysis(speakers=list(speakers), register_info=register)


def test_judge_messages_carry_arc_continuity_and_scene() -> None:
    """B-7: the judge sees arc, continuity and compact scene, at the head, before the candidate."""
    ctx = _context_extended()
    scene = _scene(
        Speaker(
            segment_id="w1.c0002.p00000",
            entity="林黛玉",
            addressed_to="贾母",
            politeness="respectueux",
        ),
        register="solennel, récit à la troisième personne",
    )
    user = judge_mod.build_judge_messages(ctx, {"s": "x"}, "PROMPT", scene=scene)[1]["content"]
    assert "== ARC ==" in user
    assert "Résumé de l'arc du palladium." in user
    assert "== CONTINUITY ==" in user
    assert "Résumé du chapitre précédent." in user
    assert "Dernière ligne traduite." in user
    assert "== SCENE ANALYSIS (compact) ==" in user
    assert "Register: solennel, récit à la troisième personne" in user
    assert "→ 贾母 (respectueux)" in user, "locuteur du lot rendu (adresse + politesse)"
    order = [
        user.index("== ARC =="),
        user.index("== PRESENT ENTITIES"),
        user.index("== CONTINUITY =="),
        user.index("== SCENE ANALYSIS"),
        user.index("== SOURCE WINDOW"),
        user.index("== CANDIDATE TRANSLATION =="),
    ]
    assert order == sorted(order), "arc → entités → continuity → scène → fenêtre → candidat"


def test_judge_messages_mute_scene_omits_block() -> None:
    """Silent scene (empty or `None`): no scene block, identical message."""
    ctx = _context_extended()
    user_empty = judge_mod.build_judge_messages(
        ctx, {"s": "x"}, "PROMPT", scene=SceneAnalysis()
    )[1]["content"]
    assert "SCENE ANALYSIS" not in user_empty
    user_none = judge_mod.build_judge_messages(ctx, {"s": "x"}, "PROMPT")[1]["content"]
    assert user_empty == user_none, "une scène vide et une scène absente rendent le même message"


def test_judge_scene_block_restricts_speakers_to_lot() -> None:
    """`slice_context` keeps the head extended per batch; the scene keeps only the batch speakers."""
    ctx = _context_extended()
    scene = _scene(
        Speaker(segment_id="w1.c0002.p00000", entity="林黛玉", politeness="respectueux"),
        Speaker(segment_id="w1.c0002.p00001", entity="贾宝玉", politeness="familier"),
        register="dialogue vif",
    )
    lot = slice_context(ctx, ["w1.c0002.p00001"])
    user = judge_mod.build_judge_messages(lot, {"s": "x"}, "PROMPT", scene=scene)[1]["content"]
    assert "[w1.c0002.p00001]" in user
    assert "[w1.c0002.p00000]" not in user, "le lot ne voit que ses locuteurs"
    assert "Register: dialogue vif" in user, "registre global conservé par lot"
    assert "== ARC ==" in user and "== CONTINUITY ==" in user, "tête étendue gardée par lot"


def test_judge_key_tracks_scene() -> None:
    """Invariant 6: changing the scene re-judges, never a verdict served under another scene."""
    ctx = _context_extended()
    translations = {"w1.c0002.p00000": "trad"}
    base = judge_mod.judge_key(ctx, translations, "m/judge", 0, judge_prompt="PROMPT")
    with_scene = judge_mod.judge_key(
        ctx,
        translations,
        "m/judge",
        0,
        judge_prompt="PROMPT",
        scene=_scene(register="solennel"),
    )
    assert base != with_scene, "l'ajout du bloc scène change la clé"
    changed = judge_mod.judge_key(
        ctx,
        translations,
        "m/judge",
        0,
        judge_prompt="PROMPT",
        scene=_scene(register="familier"),
    )
    assert with_scene != changed, "deux scènes différentes, deux clés"
    assert with_scene == judge_mod.judge_key(
        ctx,
        translations,
        "m/judge",
        0,
        judge_prompt="PROMPT",
        scene=_scene(register="solennel"),
    ), "clé stable à scène égale"
    assert base == judge_mod.judge_key(
        ctx,
        translations,
        "m/judge",
        0,
        judge_prompt="PROMPT",
        scene=SceneAnalysis(),
    ), "scène muette ≡ absence de scène (message identique)"


def test_judge_key_tracks_message_format_version(monkeypatch: pytest.MonkeyPatch) -> None:
    """Invariant 6: bumping `JUDGE_MESSAGE_VERSION` re-judges all cached passes."""
    ctx = _context_extended()
    translations = {"w1.c0002.p00000": "trad"}
    key_before = judge_mod.judge_key(ctx, translations, "m/judge", 0, judge_prompt="PROMPT")
    monkeypatch.setattr(
        judge_mod, "JUDGE_MESSAGE_VERSION", judge_mod.JUDGE_MESSAGE_VERSION + 1
    )
    key_after = judge_mod.judge_key(ctx, translations, "m/judge", 0, judge_prompt="PROMPT")
    assert key_before != key_after, "un verdict de l'ancien format de message n'est jamais rejoué"


async def test_judge_window_renders_scene_in_pass_messages(
    session: AsyncSession, tmp_path: Path
) -> None:
    """`judge_window` plumbs the scene down to the messages of each pass."""
    ctx = _context_extended()
    translations = {"w1.c0002.p00000": "trad", "w1.c0002.p00001": "trad"}
    scene = _scene(
        Speaker(segment_id="w1.c0002.p00000", entity="林黛玉", politeness="respectueux"),
        register="solennel",
    )
    captured: list[str] = []

    def handler(model: str, body: dict) -> str:
        captured.append(body["messages"][1]["content"])
        return json.dumps({"issues": [], "confidence": 0.5, "notes": None})

    gateway = build_stub_gateway(session, make_transport(handler), tmp_path)
    outcome = await judge_mod.judge_window(
        gateway,
        session,
        ctx,
        translations,
        judge_prompt="PROMPT",
        confirm_prompt="CONFIRM",
        prompt_version="v1",
        judge_model="m/judge",
        passes=judge_mod.JUDGE_PASSES_DEFAULT,
        scene=scene,
    )
    assert len(captured) == judge_mod.JUDGE_PASSES_DEFAULT
    assert all("== SCENE ANALYSIS (compact) ==" in user for user in captured)
    assert all("Résumé de l'arc du palladium." in user for user in captured)
    assert all("== CONTINUITY ==" in user for user in captured)
    assert outcome.result.confidence == pytest.approx(0.5)
