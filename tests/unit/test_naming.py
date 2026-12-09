"""Editorial naming (`namer` role, naming plan N2/D-N2): batches, mechanical
validation, safe degradations (never a lost entity), idempotency.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from factory.db import persist
from factory.db.orm import LlmCall, TermDecision
from factory.languages import get_profile
from factory.models.bible import EntityType
from factory.models.ir import Chapter, Segment, Work
from factory.models.prepass import NamingBatch, NamingDecision
from factory.prepass import naming as naming_mod
from factory.prepass import reduce as reduce_mod
from factory.prepass.nomenclature import NomenclatureDecision
from tests.helpers import build_stub_gateway, make_transport, never_called

REPO_ROOT = Path(__file__).resolve().parents[2]


def _seg(chapter: int, index: int, text: str) -> Segment:
    return Segment(
        id=f"w1.c{chapter:04d}.p{index:05d}",
        chapter_index=chapter,
        index=index,
        source_text=text,
        source_hash="h",
        char_count=len(text),
    )


def _entity(
    form: str,
    *,
    frequency: int = 1,
    first: int = 1,
    type_: EntityType = EntityType.CHARACTER,
) -> reduce_mod.ResolvedEntity:
    return reduce_mod.ResolvedEntity(
        canonical_form=form,
        type=type_,
        first_chapter=first,
        revealed_at_chapter=first,
        frequency=frequency,
        chapters=[first],
        aliases={form: [first]},
    )


def _naming_handler(payload_check: list[dict] | None = None):
    """Responds to the namer: one decision per entity in the batch, form = canonical."""

    def handler(model: str, body: dict) -> str:
        system = body["messages"][0]["content"]
        assert "namer" in system, "prompt système du namer attendu"
        user = body["messages"][1]["content"]
        payload = json.loads(user)
        if payload_check is not None:
            payload_check.append(payload)
        decisions = [
            {
                "entity_id": e["entity_id"],
                "strategie": "keep",
                "target_form": e["canonical_form"],
                "confidence": 0.9,
                "justification": "Forme conservée telle quelle.",
            }
            for e in payload["entites_a_trancher"]
        ]
        return json.dumps({"decisions": decisions}, ensure_ascii=False)

    return handler


def test_namer_system_prompt_formats_languages() -> None:
    """The v5 prompt embeds `namer.md`, formatted with the profile labels."""
    prompt = naming_mod.namer_system_prompt(REPO_ROOT / "prompts", "v5", "en", "fr")
    assert prompt is not None
    assert "anglais" in prompt and "français" in prompt
    assert "__SOURCE_LANGUAGE__" not in prompt and "__TARGET_LANGUAGE__" not in prompt


def test_namer_prompt_absent_returns_none() -> None:
    """A version without `namer.md` declines politely: the pipeline skips naming."""
    assert naming_mod.namer_system_prompt(REPO_ROOT / "prompts", "v1", "en", "fr") is None


def test_select_unnamed_excludes_decided_and_sorts() -> None:
    """Namer scope: without a decision, decreasing frequency then form."""
    entities = [
        _entity("Beta", frequency=2),
        _entity("Alpha", frequency=5),
        _entity("Gamma", frequency=3),
    ]
    decided = {reduce_mod.entity_id("w1", "Gamma")}
    unnamed = naming_mod.select_unnamed("w1", entities, decided)
    assert [e.canonical_form for e in unnamed] == ["Alpha", "Beta"]


def test_occurrences_first_segments_in_order() -> None:
    """Deterministic excerpts: first carrying segments, attached segment ID."""
    work = Work(
        id="w1",
        title="T",
        chapters=[
            Chapter(
                index=1,
                char_count=50,
                segments=[
                    _seg(1, 1, "The wind rises."),
                    _seg(1, 2, "Gareth rode through Aldervale."),
                    _seg(1, 3, "Gareth dismounted at Aldervale."),
                ],
            )
        ],
    )
    entity = _entity("Gareth", frequency=2)
    entity.aliases["Gareth"] = [1, 1]
    found = naming_mod._occurrences(work, [entity])
    eid = reduce_mod.entity_id("w1", "Gareth")
    assert [o["segment_id"] for o in found[eid]] == [
        "w1.c0001.p00002",
        "w1.c0001.p00003",
    ]


def test_validate_batch_drops_unknown_ids_and_collisions() -> None:
    """Mechanical validation: unknown ID discarded, intra-batch collision - the
    first entity by frequency order wins, never a lost entity."""
    a = _entity("Alderaan", frequency=5)
    b = _entity("Belmont", frequency=3)
    c = _entity("Cyril", frequency=1)
    batch = [a, b, c]
    result = NamingBatch(
        decisions=[
            NamingDecision(
                entity_id="inconnu",
                strategie="translate",
                target_form="X",
                confidence=0.5,
                justification="halluciné",
            ),
            NamingDecision(
                entity_id=reduce_mod.entity_id("w1", "Belmont"),
                strategie="keep",
                target_form="Même Forme",
                confidence=0.8,
                justification="ok",
            ),
            NamingDecision(
                entity_id=reduce_mod.entity_id("w1", "Cyril"),
                strategie="translate",
                target_form="Même Forme",  # intra-batch collision
                confidence=0.8,
                justification="ok",
            ),
        ]
    )
    validated = naming_mod._validate_batch("w1", batch, result, taken_forms=set())
    assert [e.canonical_form for e, _d in validated] == ["Belmont"], (
        "ID inconnu écarté ; la collision garde la mieux classée (Belmont > Cyril)"
    )


def test_validate_batch_respects_forms_already_taken() -> None:
    """An already decided form (mechanical, inherited, previous batch) is not reused."""
    a = _entity("Alderaan", frequency=5)
    result = NamingBatch(
        decisions=[
            NamingDecision(
                entity_id=reduce_mod.entity_id("w1", "Alderaan"),
                strategie="keep",
                target_form="Lin Daiyu",
                confidence=0.9,
                justification="ok",
            )
        ]
    )
    assert (
        naming_mod._validate_batch("w1", [a], result, taken_forms={"Lin Daiyu"}) == []
    )


def test_build_naming_payload_includes_mechanical_candidates() -> None:
    """Each entity carries the mechanical candidate, its strategy and the bounded list."""
    work = Work(id="w1", title="T", source_language="zh-s", target_language="fr")
    entity = _entity("林黛玉", frequency=2)
    payload = naming_mod.build_naming_payload(work, [entity], {})
    entry = payload["entites_a_trancher"][0]
    assert entry["forme_mecanique"] == "Lin Daiyu"
    assert entry["strategie_mecanique"], "stratégie mécanique fournie comme repère"
    assert entry["formes_mecaniques_candidates"][0] == "Lin Daiyu"
    assert entry["politique_de_traduction_des_noms"] == "auto"


def test_build_naming_payload_identity_has_no_mechanical_candidate() -> None:
    """Identity profile: null mechanical form and empty list (no rule)."""
    work = Work(id="w1", title="T", source_language="en", target_language="fr")
    entity = _entity("Gareth", frequency=2)
    payload = naming_mod.build_naming_payload(work, [entity], {})
    entry = payload["entites_a_trancher"][0]
    assert entry["forme_mecanique"] is None
    assert entry["strategie_mecanique"] is None
    assert entry["formes_mecaniques_candidates"] == []


def test_validate_batch_normalizes_transliterate_to_mechanical_candidate() -> None:
    """A transliteration outside the candidates is brought back to the default candidate,
    without losing the entity; the deviation is counted (observable validation)."""
    entity = _entity("林黛玉", frequency=1)
    result = NamingBatch(
        decisions=[
            NamingDecision(
                entity_id=reduce_mod.entity_id("w1", "林黛玉"),
                strategie="transliterate",
                target_form="Lin Daivy",
                confidence=0.8,
                justification="romanisation libre.",
            )
        ]
    )
    stats: dict[str, int] = {}
    validated = naming_mod._validate_batch(
        "w1",
        [entity],
        result,
        taken_forms=set(),
        source_language="zh-s",
        stats=stats,
    )
    assert [e.canonical_form for e, _d in validated] == ["林黛玉"]
    assert validated[0][1].target_form == "Lin Daiyu"
    assert validated[0][1].strategie == "transliterate"
    assert stats["transliteration_normalized"] == 1


def test_validate_batch_accepts_a_mechanical_candidate_verbatim() -> None:
    """A form copied from the candidates is not normalized."""
    entity = _entity("林黛玉", frequency=1)
    result = NamingBatch(
        decisions=[
            NamingDecision(
                entity_id=reduce_mod.entity_id("w1", "林黛玉"),
                strategie="transliterate",
                target_form="Daiyu Lin",
                confidence=0.8,
                justification="variante prénom d'abord.",
            )
        ]
    )
    stats: dict[str, int] = {}
    validated = naming_mod._validate_batch(
        "w1", [entity], result, taken_forms=set(), source_language="zh-s", stats=stats
    )
    assert validated[0][1].target_form == "Daiyu Lin"
    assert stats == {}


def test_validate_batch_forces_keep_policy_to_source_form() -> None:
    """`keep` policy: forced source strategy and form, deviation counted."""
    entity = _entity("Gareth", frequency=1)
    result = NamingBatch(
        decisions=[
            NamingDecision(
                entity_id=reduce_mod.entity_id("w1", "Gareth"),
                strategie="translate",
                target_form="Guérison",
                confidence=0.8,
                justification="traduction proposée.",
            )
        ]
    )
    stats: dict[str, int] = {}
    validated = naming_mod._validate_batch(
        "w1",
        [entity],
        result,
        taken_forms=set(),
        source_language="en",
        translation_policy={
            "characters": "keep",
            "organizations": "auto",
            "places": "auto",
        },
        stats=stats,
    )
    assert validated[0][1].strategie == "keep"
    assert validated[0][1].target_form == "Gareth"
    assert stats["policy_kept"] == 1


def test_validate_batch_does_not_enforce_translate_policy() -> None:
    """`translate` is not applied here: the review routes the violations."""
    entity = _entity("林黛玉", frequency=1)
    result = NamingBatch(
        decisions=[
            NamingDecision(
                entity_id=reduce_mod.entity_id("w1", "林黛玉"),
                strategie="transliterate",
                target_form="Lin Daiyu",
                confidence=0.8,
                justification="translittération.",
            )
        ]
    )
    validated = naming_mod._validate_batch(
        "w1",
        [entity],
        result,
        taken_forms=set(),
        source_language="zh-s",
        translation_policy={
            "characters": "translate",
            "organizations": "translate",
            "places": "translate",
        },
    )
    assert validated[0][1].strategie == "transliterate"
    assert validated[0][1].target_form == "Lin Daiyu"


def test_lot_digest_depends_on_mechanical_candidates() -> None:
    """The batch key changes with the mechanical candidates, without raw text."""
    entity = _entity("田中太郎", frequency=1)
    zh = naming_mod._lot_digest("w1", [entity], "zh-s")
    assert zh == naming_mod._lot_digest("w1", [entity], "zh-s"), "déterministe"
    ja = naming_mod._lot_digest("w1", [entity], "ja")
    assert zh != ja, "les candidats (pinyin vs Hepburn) entrent dans la clé"
    assert naming_mod.NAMING_INPUT_VERSION == 2


def test_decision_row_carries_confidence_and_short_form() -> None:
    """Confidence as data (N5: `term_decisions.confidence` column), short form
    only in the justification - no more "Confiance :" marker (N3 -> N5)."""
    entity = _entity("Gareth", frequency=1, type_=EntityType.CHARACTER)
    decision = NamingDecision(
        entity_id=reduce_mod.entity_id("w1", "Gareth"),
        strategie="hybrid",
        target_form="Gareth of Aldervale",
        short_form="Gareth",
        confidence=0.75,
        justification="Nom composé.",
    )
    row = naming_mod._decision_row(Work(id="w1", title="T"), entity, decision)
    assert isinstance(row, NomenclatureDecision)
    assert row.target_form == "Gareth of Aldervale"
    assert row.strategie == "namer : hybrid"
    assert row.confidence == 0.75, "la confiance voyage en donnée (routage N3)"
    assert row.mechanical_form is None, "une décision éditoriale n'a pas de forme mécanique"
    assert "Confiance" not in row.justification, (
        "N5 : la confiance vit en colonne, plus dans la justification"
    )
    assert "Short form: Gareth" in row.justification


def test_decision_row_ignores_short_form_outside_characters() -> None:
    entity = _entity("Aldervale", frequency=1, type_=EntityType.PLACE)
    decision = NamingDecision(
        entity_id=reduce_mod.entity_id("w1", "Aldervale"),
        strategie="translate",
        target_form="Val-d'Aulne",
        short_form="Val",
        confidence=0.9,
        justification="ok",
    )
    row = naming_mod._decision_row(Work(id="w1", title="T"), entity, decision)
    assert "Diminutif" not in row.justification


async def test_name_entities_persists_and_is_idempotent(
    session: AsyncSession, tmp_path: Path
) -> None:
    """The namer decides entities without a rule, persists `auteur="namer"`, and a
    replay pays nothing: IDs decided in the database leave the scope."""
    work = Work(id="w1", title="T", source_language="en", target_language="fr")
    await persist.save_work(session, work)
    entity = _entity("Gareth", frequency=2)
    await reduce_mod.persist_entities(session, work, [entity])
    await session.commit()

    payloads: list[dict] = []
    gateway = build_stub_gateway(
        session, make_transport(_naming_handler(payloads)), tmp_path, run_id="naming-w1"
    )
    system_prompt = naming_mod.namer_system_prompt(
        REPO_ROOT / "prompts", "v5", "en", "fr"
    )
    assert system_prompt is not None
    decisions = await naming_mod.name_entities(
        gateway,
        session,
        work,
        [entity],
        system_prompt=system_prompt,
        prompt_version="v5",
        model="m",
        role="analyst",
    )
    assert len(decisions) == 1
    assert decisions[0].target_form == "Gareth"

    rows = (await session.execute(select(TermDecision))).scalars().all()
    assert len(rows) == 1
    assert rows[0].auteur == "namer"
    assert rows[0].version == 1
    assert rows[0].target_form == "Gareth"
    assert rows[0].strategie == "namer : keep"
    assert rows[0].valid_from_chapter == 1
    assert rows[0].confidence == 0.9, (
        "N5 : la confiance déclarée vit en colonne, plus en justification"
    )
    assert "Confiance" not in (rows[0].justification or "")
    # Batch header: consistency goes through already settled decisions.
    assert payloads[0]["resume_oeuvre"] is None or isinstance(payloads[0]["resume_oeuvre"], str)
    assert [e["canonical_form"] for e in payloads[0]["entites_a_trancher"]] == ["Gareth"]

    # Replay: nothing to name, no LLM call.
    gateway2 = build_stub_gateway(session, never_called(), tmp_path, run_id="naming-w1")
    decisions2 = await naming_mod.name_entities(
        gateway2,
        session,
        work,
        [entity],
        system_prompt=system_prompt,
        prompt_version="v5",
        model="m",
        role="analyst",
    )
    # Resume: the persisted namer decision stays in the review scope.
    assert [d.entity.canonical_form for d in decisions2] == ["Gareth"]
    assert decisions2[0].target_form == "Gareth"
    assert decisions2[0].confidence == 0.9, (
        "confiance relue depuis la colonne (N5, migration 0020)"
    )
    rows2 = (await session.execute(select(TermDecision))).scalars().all()
    assert len(rows2) == 1, "idempotent : aucune ligne de plus"


async def test_stored_naming_decisions_read_column_first(
    session: AsyncSession,
) -> None:
    """N5: the read-back confidence comes from the column; the historical marker in
    the justification is only a fallback for rows from before the migration."""
    work = Work(id="w1", title="T", source_language="en", target_language="fr")
    await persist.save_work(session, work)
    entity = _entity("Gareth", frequency=2)
    await reduce_mod.persist_entities(session, work, [entity])
    gareth = reduce_mod.entity_id("w1", "Gareth")
    # Recent row: column carried, justification without marker.
    session.add(
        TermDecision(
            entity_id=gareth,
            target_form="Gareth",
            strategie="namer : keep",
            justification="Forme conservée telle quelle. Short form: Gareth.",
            version=1,
            auteur="namer",
            confidence=0.9,
        )
    )
    await session.commit()

    decisions = await naming_mod.stored_naming_decisions(session, work, [entity])
    assert [d.confidence for d in decisions] == [0.9]


async def test_stored_naming_decisions_legacy_marker_bridge(
    session: AsyncSession,
) -> None:
    """Row persisted before migration 0020 (`NULL` column, "Confiance : ..." marker
    in the justification): resume without re-deciding -
    the confidence is recovered, the routing by guard keeps its material (N5)."""
    work = Work(id="w1", title="T", source_language="en", target_language="fr")
    await persist.save_work(session, work)
    entity = _entity("Gareth", frequency=2)
    belmont = _entity("Belmont", frequency=1)
    # All entities are persisted **before** the decisions: the
    # re-derivation would prune the already written `namer` rows.
    await reduce_mod.persist_entities(session, work, [entity, belmont])
    gareth = reduce_mod.entity_id("w1", "Gareth")
    # Row from before 0020: no column (None), marker in the justification.
    session.add(
        TermDecision(
            entity_id=gareth,
            target_form="Gareth",
            strategie="namer : keep",
            justification="Forme conservée telle quelle. Confiance : 0.85.",
            version=1,
            auteur="namer",
        )
    )
    await session.commit()

    decisions = await naming_mod.stored_naming_decisions(session, work, [entity])
    assert [d.confidence for d in decisions] == [0.85]

    # Without marker and without column (`namer` author, unknown format): safe
    # degradation - `None`, never routed on confidence.
    session.add(
        TermDecision(
            entity_id=reduce_mod.entity_id("w1", "Belmont"),
            target_form="Belmont",
            strategie="namer : keep",
            justification="Note sans marqueur.",
            version=1,
            auteur="namer",
        )
    )
    await session.commit()
    both = await naming_mod.stored_naming_decisions(session, work, [entity, belmont])
    by_form = {d.entity.canonical_form: d.confidence for d in both}
    assert by_form == {"Gareth": 0.85, "Belmont": None}


async def test_name_entities_collision_across_batches(
    session: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two parallel batches proposing the same form: only the first batch wins."""
    monkeypatch.setattr(naming_mod, "NAMING_CHUNK", 1)

    def handler(model: str, body: dict) -> str:
        payload = json.loads(body["messages"][1]["content"])
        return json.dumps(
            {
                "decisions": [
                    {
                        "entity_id": e["entity_id"],
                        "strategie": "keep",
                        "target_form": "Même Forme",
                        "confidence": 0.9,
                        "justification": "collision inter-lots.",
                    }
                    for e in payload["entites_a_trancher"]
                ]
            },
            ensure_ascii=False,
        )

    work = Work(id="w1", title="T", source_language="en", target_language="fr")
    await persist.save_work(session, work)
    gareth = _entity("Gareth", frequency=5)
    belmont = _entity("Belmont", frequency=2)
    await reduce_mod.persist_entities(session, work, [gareth, belmont])
    await session.commit()

    gateway = build_stub_gateway(session, make_transport(handler), tmp_path, run_id="naming-w1")
    system_prompt = naming_mod.namer_system_prompt(REPO_ROOT / "prompts", "v5", "en", "fr")
    decisions = await naming_mod.name_entities(
        gateway,
        session,
        work,
        [gareth, belmont],
        system_prompt=system_prompt,
        prompt_version="v5",
        model="m",
        role="analyst",
    )
    assert [d.entity.canonical_form for d in decisions] == ["Gareth"]
    rows = (await session.execute(select(TermDecision))).scalars().all()
    assert {r.entity_id for r in rows} == {reduce_mod.entity_id("w1", "Gareth")}


async def test_name_entities_absent_entity_stays_undecided(
    session: AsyncSession, tmp_path: Path
) -> None:
    """An entity absent from the response stays undecided - never an implicit "keep"."""

    def handler(model: str, body: dict) -> str:
        return json.dumps({"decisions": []})

    work = Work(id="w1", title="T", source_language="en", target_language="fr")
    await persist.save_work(session, work)
    entity = _entity("Gareth", frequency=1)
    await reduce_mod.persist_entities(session, work, [entity])
    await session.commit()

    gateway = build_stub_gateway(session, make_transport(handler), tmp_path, run_id="naming-w1")
    system_prompt = naming_mod.namer_system_prompt(REPO_ROOT / "prompts", "v5", "en", "fr")
    assert system_prompt is not None
    decisions = await naming_mod.name_entities(
        gateway,
        session,
        work,
        [entity],
        system_prompt=system_prompt,
        prompt_version="v5",
        model="m",
        role="analyst",
    )
    assert decisions == []
    rows = (await session.execute(select(TermDecision))).scalars().all()
    assert rows == [], "l'entité reste explicitement non décidée"


async def test_name_entities_never_calls_when_all_decided(
    session: AsyncSession, tmp_path: Path
) -> None:
    """Everything is already decided (mechanical or inherited): no call, empty return."""
    work = Work(id="w1", title="T", source_language="zh-s", target_language="fr")
    await persist.save_work(session, work)
    entity = _entity("林黛玉", frequency=1)
    await reduce_mod.persist_entities(session, work, [entity])
    session.add(
        TermDecision(
            entity_id=reduce_mod.entity_id("w1", "林黛玉"),
            target_form="Lin Daiyu",
            strategie="pinyin (nom de famille d'abord)",
            justification="romanisation",
            version=1,
            auteur="nomenclature",
        )
    )
    await session.commit()

    gateway = build_stub_gateway(session, never_called(), tmp_path, run_id="naming-w1")
    decisions = await naming_mod.name_entities(
        gateway,
        session,
        work,
        [entity],
        system_prompt="prompt",
        prompt_version="v5",
        model="m",
        role="analyst",
        decided_ids={reduce_mod.entity_id("w1", "林黛玉")},
    )
    assert decisions == []


async def test_name_entities_collision_keeps_best_ranked_only(
    session: AsyncSession, tmp_path: Path
) -> None:
    """Two entities, one same target form: only the best ranked is decided,
    the other stays undecided (safe degradation, never a lost entity)."""

    def handler(model: str, body: dict) -> str:
        user = body["messages"][1]["content"]
        payload = json.loads(user)
        return json.dumps(
            {
                "decisions": [
                    {
                        "entity_id": e["entity_id"],
                        "strategie": "keep",
                        "target_form": "Même Forme",
                        "confidence": 0.9,
                        "justification": "collision délibérée.",
                    }
                    for e in payload["entites_a_trancher"]
                ]
            },
            ensure_ascii=False,
        )

    work = Work(id="w1", title="T", source_language="en", target_language="fr")
    await persist.save_work(session, work)
    gareth = _entity("Gareth", frequency=5)
    belmont = _entity("Belmont", frequency=2)
    await reduce_mod.persist_entities(session, work, [gareth, belmont])
    await session.commit()

    gateway = build_stub_gateway(session, make_transport(handler), tmp_path, run_id="naming-w1")
    system_prompt = naming_mod.namer_system_prompt(REPO_ROOT / "prompts", "v5", "en", "fr")
    decisions = await naming_mod.name_entities(
        gateway,
        session,
        work,
        [gareth, belmont],
        system_prompt=system_prompt,
        prompt_version="v5",
        model="m",
        role="analyst",
    )
    assert [d.entity.canonical_form for d in decisions] == ["Gareth"]
    rows = (await session.execute(select(TermDecision))).scalars().all()
    assert {r.entity_id for r in rows} == {reduce_mod.entity_id("w1", "Gareth")}


@pytest.mark.parametrize(
    "code,label",
    [("en", "anglais"), ("fr", "français"), ("ja", "japonais"), ("zh-s", "chinois simplifié")],
)
def test_format_namer_prompt_uses_profile_names(code: str, label: str) -> None:
    """Naming applies to any pair: profile labels, not hardcoded text."""
    text = "œuvre en __SOURCE_LANGUAGE__ vers __TARGET_LANGUAGE__."
    formatted = naming_mod.format_namer_prompt(text, code, "fr")
    assert label in formatted
    assert get_profile("fr").name in formatted


async def test_naming_context_and_key_include_translation_policy(
    session: AsyncSession, tmp_path: Path
) -> None:
    """The policy is in the prompt and the payload; a change replays the
    undecided entities, never an already persisted decision."""
    work = Work(
        id="w1",
        title="T",
        source_language="en",
        target_language="fr",
        translation_policy={
            "characters": "keep",
            "organizations": "translate",
            "places": "auto",
        },
    )
    await persist.save_work(session, work)
    entity = _entity("Gareth", frequency=2)
    await reduce_mod.persist_entities(session, work, [entity])
    await session.commit()

    payloads: list[dict] = []
    gateway = build_stub_gateway(
        session, make_transport(_naming_handler(payloads)), tmp_path, run_id="policy-w1"
    )
    system_prompt = naming_mod.namer_system_prompt(REPO_ROOT / "prompts", "v5", "en", "fr")
    assert system_prompt is not None
    await naming_mod.name_entities(
        gateway,
        session,
        work,
        [entity],
        system_prompt=system_prompt,
        prompt_version="v5",
        model="m",
        role="analyst",
    )
    assert payloads[0]["politique_de_traduction_des_noms"]["characters"] == "keep"
    assert payloads[0]["entites_a_trancher"][0]["politique_de_traduction_des_noms"] == "keep"

    keys = set((await session.execute(select(LlmCall.idempotency_key))).scalars().all())
    assert len(keys) == 1

    # A changing policy does not re-decide the already decided entity.
    work.translation_policy = {
        "characters": "translate",
        "organizations": "translate",
        "places": "auto",
    }
    await session.commit()
    never = build_stub_gateway(session, never_called(), tmp_path, run_id="policy-w1")
    await naming_mod.name_entities(
        never,
        session,
        work,
        [entity],
        system_prompt=system_prompt,
        prompt_version="v5",
        model="m",
        role="analyst",
    )

    # Entity still undecided: the new policy produces a distinct key.
    await session.execute(delete(TermDecision))
    await session.commit()
    payloads.clear()
    second = build_stub_gateway(
        session, make_transport(_naming_handler(payloads)), tmp_path, run_id="policy-w1"
    )
    await naming_mod.name_entities(
        second,
        session,
        work,
        [entity],
        system_prompt=system_prompt,
        prompt_version="v5",
        model="m",
        role="analyst",
    )
    assert payloads[0]["politique_de_traduction_des_noms"]["characters"] == "translate"
    all_keys = set(
        (await session.execute(select(LlmCall.idempotency_key))).scalars().all()
    )
    assert len(all_keys) == 2, "la politique entre dans la cle du nommage"


async def test_measurement_only_change_does_not_replay_naming(
    session: AsyncSession, tmp_path: Path
) -> None:
    """A measurement convention does not replay naming (names fingerprint only)."""
    work = Work(
        id="w1",
        title="T",
        source_language="en",
        target_language="fr",
        translation_policy={
            "characters": "keep",
            "organizations": "translate",
            "places": "auto",
        },
    )
    await persist.save_work(session, work)
    entity = _entity("Gareth", frequency=2)
    await reduce_mod.persist_entities(session, work, [entity])
    await session.commit()

    payloads: list[dict] = []
    gateway = build_stub_gateway(
        session, make_transport(_naming_handler(payloads)), tmp_path, run_id="meas-w1"
    )
    system_prompt = naming_mod.namer_system_prompt(REPO_ROOT / "prompts", "v5", "en", "fr")
    assert system_prompt is not None
    await naming_mod.name_entities(
        gateway,
        session,
        work,
        [entity],
        system_prompt=system_prompt,
        prompt_version="v5",
        model="m",
        role="analyst",
    )
    assert len(payloads) == 1
    keys = set((await session.execute(select(LlmCall.idempotency_key))).scalars().all())
    assert len(keys) == 1

    # Only the measurements change: same naming key, replay from cache.
    work.translation_policy = {
        "characters": "keep",
        "organizations": "translate",
        "places": "auto",
        "measurements": {"distance": "metric"},
    }
    await session.commit()
    await session.execute(delete(TermDecision))
    await session.commit()

    cached = build_stub_gateway(session, never_called(), tmp_path, run_id="meas-w1")
    await naming_mod.name_entities(
        cached,
        session,
        work,
        [entity],
        system_prompt=system_prompt,
        prompt_version="v5",
        model="m",
        role="analyst",
    )
    all_keys = set(
        (await session.execute(select(LlmCall.idempotency_key))).scalars().all()
    )
    assert len(all_keys) == 1, "la mesure ne doit pas creer de nouvelle cle de nommage"
