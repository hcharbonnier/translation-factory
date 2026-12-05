"""Nommage éditorial (rôle `namer`, plan nommage N2/D-N2) : lots, validation
mécanique, dégradations sûres (jamais d'entité perdue), idempotence.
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
    """Répond au namer : une décision par entité du lot, forme = canonique."""

    def handler(model: str, body: dict) -> str:
        system = body["messages"][0]["content"]
        assert "nommeur" in system, "prompt système du namer attendu"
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
    """Le prompt v5 embarque `namer.md`, formaté avec les libellés des profils."""
    prompt = naming_mod.namer_system_prompt(REPO_ROOT / "prompts", "v5", "en", "fr")
    assert prompt is not None
    assert "anglais" in prompt and "français" in prompt
    assert "__SOURCE_LANGUAGE__" not in prompt and "__TARGET_LANGUAGE__" not in prompt


def test_namer_prompt_absent_returns_none() -> None:
    """Une version sans `namer.md` refuse poliment : le pipeline saute le nommage."""
    assert naming_mod.namer_system_prompt(REPO_ROOT / "prompts", "v1", "en", "fr") is None


def test_select_unnamed_excludes_decided_and_sorts() -> None:
    """Périmètre du namer : sans décision, fréquence décroissante puis forme."""
    entities = [
        _entity("Beta", frequency=2),
        _entity("Alpha", frequency=5),
        _entity("Gamma", frequency=3),
    ]
    decided = {reduce_mod.entity_id("w1", "Gamma")}
    unnamed = naming_mod.select_unnamed("w1", entities, decided)
    assert [e.canonical_form for e in unnamed] == ["Alpha", "Beta"]


def test_occurrences_first_segments_in_order() -> None:
    """Extraits déterministes : premiers segments porteurs, ID de segment attaché."""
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
    """Validation mécanique : ID inconnu écarté, collision intra-lot — la
    première entité par ordre de fréquence l'emporte, jamais d'entité perdue."""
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
                target_form="Même Forme",  # collision intra-lot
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
    """Une forme déjà tranchée (mécanique, héritée, lot précédent) n'est pas réutilisée."""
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
    """Chaque entité porte le candidat mécanique, sa stratégie et la liste bornée."""
    work = Work(id="w1", title="T", source_language="zh-s", target_language="fr")
    entity = _entity("林黛玉", frequency=2)
    payload = naming_mod.build_naming_payload(work, [entity], {})
    entry = payload["entites_a_trancher"][0]
    assert entry["forme_mecanique"] == "Lin Daiyu"
    assert entry["strategie_mecanique"], "stratégie mécanique fournie comme repère"
    assert entry["formes_mecaniques_candidates"][0] == "Lin Daiyu"
    assert entry["politique_de_traduction_des_noms"] == "auto"


def test_build_naming_payload_identity_has_no_mechanical_candidate() -> None:
    """Profil identité : forme mécanique nulle et liste vide (aucune règle)."""
    work = Work(id="w1", title="T", source_language="en", target_language="fr")
    entity = _entity("Gareth", frequency=2)
    payload = naming_mod.build_naming_payload(work, [entity], {})
    entry = payload["entites_a_trancher"][0]
    assert entry["forme_mecanique"] is None
    assert entry["strategie_mecanique"] is None
    assert entry["formes_mecaniques_candidates"] == []


def test_validate_batch_normalizes_transliterate_to_mechanical_candidate() -> None:
    """Une translittération hors candidats est ramenée au candidat par défaut,
    sans perdre l'entité ; l'écart est compté (validation observable)."""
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
    """Une forme recopiée depuis les candidats n'est pas normalisée."""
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
    """Politique `keep` : stratégie et forme source forcées, écart compté."""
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
    """`translate` n'est pas appliquée ici : la revue route les violations."""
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
    """La clé du lot change avec les candidats mécaniques, sans texte brut."""
    entity = _entity("田中太郎", frequency=1)
    zh = naming_mod._lot_digest("w1", [entity], "zh-s")
    assert zh == naming_mod._lot_digest("w1", [entity], "zh-s"), "déterministe"
    ja = naming_mod._lot_digest("w1", [entity], "ja")
    assert zh != ja, "les candidats (pinyin vs Hepburn) entrent dans la clé"
    assert naming_mod.NAMING_INPUT_VERSION == 2


def test_decision_row_carries_confidence_and_short_form() -> None:
    """Confiance en donnée (N5 : colonne `term_decisions.confidence`), diminutif
    seul dans la justification — plus de marqueur « Confiance : » (N3 → N5)."""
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
    assert "Diminutif : Gareth" in row.justification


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
    """Le namer tranche les entités sans règle, persiste `auteur="namer"`, et un
    re-jeu ne re-paie rien : les IDs décidés en base sortent du périmètre."""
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
    # En-tête du lot : la cohérence passe par les décisions déjà arrêtées.
    assert payloads[0]["resume_oeuvre"] is None or isinstance(payloads[0]["resume_oeuvre"], str)
    assert [e["canonical_form"] for e in payloads[0]["entites_a_trancher"]] == ["Gareth"]

    # Re-jeu : rien à nommer, aucun appel LLM.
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
    # Reprise : la décision du namer persistée reste dans le périmètre de revue.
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
    """N5 : la confiance relue vient de la colonne ; le marqueur historique de
    la justification n'est qu'un repli pour les lignes d'avant la migration."""
    work = Work(id="w1", title="T", source_language="en", target_language="fr")
    await persist.save_work(session, work)
    entity = _entity("Gareth", frequency=2)
    await reduce_mod.persist_entities(session, work, [entity])
    gareth = reduce_mod.entity_id("w1", "Gareth")
    # Ligne récente : colonne portée, justification sans marqueur.
    session.add(
        TermDecision(
            entity_id=gareth,
            target_form="Gareth",
            strategie="namer : keep",
            justification="Forme conservée telle quelle. Diminutif : Gareth.",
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
    """Ligne persistée avant la migration 0020 (colonne `NULL`, marqueur
    « Confiance : … » dans la justification) : reprise sans re-tranchement —
    la confiance est recouvrée, le routage par garde sa matière (N5)."""
    work = Work(id="w1", title="T", source_language="en", target_language="fr")
    await persist.save_work(session, work)
    entity = _entity("Gareth", frequency=2)
    belmont = _entity("Belmont", frequency=1)
    # Toutes les entités sont persistées **avant** les décisions : la
    # re-dérivation élaguerait les lignes `namer` déjà écrites.
    await reduce_mod.persist_entities(session, work, [entity, belmont])
    gareth = reduce_mod.entity_id("w1", "Gareth")
    # Ligne d'avant 0020 : pas de colonne (None), marqueur dans la justification.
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

    # Sans marqueur et sans colonne (auteur `namer`, format inconnu) : dégradation
    # sûre — `None`, jamais routée sur la confiance.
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
    """Deux lots parallèles proposant la même forme : seul le premier lot l'emporte."""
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
    """Une entité absente de la réponse reste non décidée — jamais de « keep » implicite."""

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
    """Tout est déjà tranché (mécanique ou hérité) : aucun appel, retour vide."""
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
    """Deux entités, une même forme cible : seule la mieux classée est tranchée,
    l'autre reste non décidée (dégradation sûre, jamais d'entité perdue)."""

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
    """Le nommage s'applique à toute paire : libellés du profil, pas du texte en dur."""
    text = "œuvre en __SOURCE_LANGUAGE__ vers __TARGET_LANGUAGE__."
    formatted = naming_mod.format_namer_prompt(text, code, "fr")
    assert label in formatted
    assert get_profile("fr").name in formatted


async def test_naming_context_and_key_include_translation_policy(
    session: AsyncSession, tmp_path: Path
) -> None:
    """La politique est dans le prompt et le payload ; un changement rejoue les
    entites non decidees, jamais une decision deja persistee."""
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

    # Une politique qui change ne re-tranche pas l'entite deja decidee.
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

    # Entite encore non decidee : la nouvelle politique produit une cle distincte.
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
    """Une convention de mesure ne rejoue pas le nommage (empreinte noms seule)."""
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

    # Seules les mesures changent : meme cle de nommage, rejeu depuis le cache.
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
