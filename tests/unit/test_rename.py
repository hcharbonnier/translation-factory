"""Migration des bibles « identité » (plan nommage N7) : sélection dernière
version, namer v+1 append-only, revue ciblée, invalidation, idempotence."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from factory.bible import rename as rename_mod
from factory.config import Settings, get_settings
from factory.db import persist
from factory.db.orm import Alias as AliasRow
from factory.db.orm import Chapter as ChapterRow
from factory.db.orm import Entity as EntityRow
from factory.db.orm import TermDecision, Translation
from factory.models.bible import Bible, Entity, EntityType
from factory.models.bible import TermDecision as DecisionModel
from factory.models.ir import Chapter, Segment, Work, source_hash
from factory.orchestration.errors import NamingIncomplete
from factory.prepass import reduce as reduce_mod
from factory.prepass.reduce import entity_id
from tests.helpers import build_stub_gateway, make_transport, never_called

REPO_ROOT = Path(__file__).resolve().parents[2]

#: Justification historique des replis identité pré-N1 (`nomenclature.decide`).
_LEGACY_JUSTIFICATION = (
    "Romanisation non nécessaire : la forme source est conservée telle quelle."
)

_GARETH = "Gareth"
_ALDERVALE = "Aldervale"
_EID_GARETH = entity_id("w1", _GARETH)
_EID_ALDERVALE = entity_id("w1", _ALDERVALE)


def _settings() -> Settings:
    return get_settings().model_copy(update={"prompts_dir": REPO_ROOT / "prompts"})


def _seg(chapter: int, index: int, text: str) -> Segment:
    return Segment(
        id=f"w1.c{chapter:04d}.p{index:05d}",
        chapter_index=chapter,
        index=index,
        source_text=text,
        source_hash=source_hash(text),
        char_count=len(text),
    )


def _work(text: str = "Gareth rode through Aldervale.") -> Work:
    return Work(
        id="w1",
        title="T",
        source_language="en",
        target_language="fr",
        chapters=[
            Chapter(
                index=1,
                char_count=len(text),
                segments=[_seg(1, 0, text)],
            )
        ],
    )


def _resolved(form: str, *, type_: EntityType):
    return reduce_mod.ResolvedEntity(
        canonical_form=form,
        type=type_,
        first_chapter=1,
        revealed_at_chapter=1,
        frequency=1,
        chapters=[1],
        aliases={form: [1]},
    )


async def _seed_roles(session: AsyncSession) -> None:
    """Affecte le rôle `translator` : `rename_preview` résout la config en base."""
    from factory.llm import config_store as cs

    backend = await cs.create_backend(
        session, name="b-test", provider="openai", base_url="https://test.invalid/v1", bump=False
    )
    await cs.save_role(
        session, "translator", backend_id=backend.id, model="m/translator", bump=False
    )
    await session.commit()


async def _seed_legacy(
    session: AsyncSession,
    *,
    extras: list[tuple[str, EntityType]] | None = None,
) -> Work:
    """Œuvre + entités + replis « identité » v1 pour Gareth et Aldervale.

    Les entités sont persistées **avant** les décisions : la re-dérivation
    élaguerait des lignes `term_decisions` FK orphelines sinon (handover N5).
    `extras` : entités persistées **sans** décision (le test ajoute les siennes).
    """
    work = _work()
    entities = [
        _resolved(_GARETH, type_=EntityType.CHARACTER),
        _resolved(_ALDERVALE, type_=EntityType.PLACE),
    ]
    for form, type_ in extras or []:
        entities.append(_resolved(form, type_=type_))
    await persist.save_work(session, work)
    await reduce_mod.persist_entities(session, work, entities)
    for form in (_GARETH, _ALDERVALE):
        session.add(
            TermDecision(
                entity_id=entity_id("w1", form),
                target_form=form,
                strategie="identité",
                justification=_LEGACY_JUSTIFICATION,
                version=1,
                auteur="nomenclature",
            )
        )
    await session.commit()
    return work


def _identity_row(form: str) -> TermDecision:
    """Repli « identité » v1 tel que la pré-passe pré-N1 l'écrivait."""
    return TermDecision(
        entity_id=entity_id("w1", form),
        target_form=form,
        strategie="identité",
        justification=_LEGACY_JUSTIFICATION,
        version=1,
        auteur="nomenclature",
    )


def _translation(key: str) -> Translation:
    """Traduction finale d'un chapitre, empreinte figée pré-re-nommage."""
    return Translation(
        segment_id="w1.c0001.p00000",
        attempt=1,
        texte="Gareth traversa le vallon.",
        context_hash="hash-au-bol",
        idempotency_key=key,
        model="m",
        prompt_version="v5",
        bible_version=2,
        status="accepted",
    )


class _Stubs:
    """Transport unique : route namer / relecteur / conseil sur leurs marqueurs."""

    def __init__(
        self,
        *,
        payloads: list[dict] | None = None,
        namer_targets: dict[str, str] | None = None,
        council_targets: dict[str, str] | None = None,
        reviewer_verdicts: str = '{"verdicts": []}',
    ) -> None:
        self.payloads = payloads if payloads is not None else []
        self.calls: dict[str, int] = {"namer": 0, "reviewer": 0, "council": 0}
        self._namer_targets = namer_targets
        self._council_targets = council_targets
        self._reviewer_verdicts = reviewer_verdicts

    def handler(self, model: str, body: dict) -> str:
        system = body["messages"][0]["content"]
        user = body["messages"][1]["content"]
        if "nommeur" in system:
            self.calls["namer"] += 1
            payload = json.loads(user)
            self.payloads.append(payload)
            targets = self._namer_targets or {}
            return json.dumps(
                {
                    "decisions": [
                        {
                            "entity_id": e["entity_id"],
                            "strategie": "keep",
                            "target_form": targets.get(e["canonical_form"], e["canonical_form"]),
                            "confidence": 0.9,
                            "justification": "Forme conservée telle quelle.",
                        }
                        for e in payload["entites_a_trancher"]
                    ]
                },
                ensure_ascii=False,
            )
        if "Décisions à relire :\n" in user:
            self.calls["reviewer"] += 1
            return self._reviewer_verdicts
        if "Points à trancher :\n" in user:
            self.calls["council"] += 1
            batch = json.loads(user.split("Points à trancher :\n", 1)[1])
            targets = self._council_targets or {}
            return json.dumps(
                {
                    "decisions": [
                        {
                            "entity_id": item["entity_id"],
                            "target_form": targets.get(item["entity_id"], item["entity_id"]),
                            "strategie": "translate",
                            "confidence": 0.9,
                            "justification": "Choix du conseil.",
                        }
                        for item in batch
                    ]
                },
                ensure_ascii=False,
            )
        raise AssertionError(f"appel LLM inattendu : {model}")


def _dec(
    d_id: str,
    eid: str,
    *,
    auteur: str = "nomenclature",
    strategie: str = "identité",
    version: int = 1,
    target_form: str = "X",
) -> DecisionModel:
    return DecisionModel(
        id=d_id,
        entity_id=eid,
        target_form=target_form,
        strategie=strategie,
        justification=_LEGACY_JUSTIFICATION,
        version=version,
        auteur=auteur,
    )


async def _rows_by_entity(session: AsyncSession) -> dict[str, list[TermDecision]]:
    out: dict[str, list[TermDecision]] = {}
    for row in (await session.execute(select(TermDecision))).scalars().all():
        out.setdefault(row.entity_id, []).append(row)
    return out


# ---------------------------------------------------------------- sélection


def test_identity_selection_latest_decision_only() -> None:
    """La sélection ne retient que les replis identité **courants** (N7.1).

    `load_bible` expose la dernière version par entité : une correction
    `human`, une décision `namer` ou un héritage plus récent exclut l'entité —
    jamais re-tranchée (D-N8). Une décision mécanique (`pinyin`) n'est pas une
    non-décision : jamais sélectionnée.
    """
    bible = Bible(
        work_id="w1",
        version=1,
        entities=[
            Entity(
                id=f"e{i}",
                work_id="w1",
                type=EntityType.CHARACTER,
                canonical_form=chr(0x7531 + i),
            )
            for i in range(1, 6)
        ],
        decisions=[
            _dec("d1", "e1"),
            _dec("d2", "e2", version=2, auteur="human", target_form="Jia"),
            _dec("d3", "e3", strategie="pinyin (nom de famille d'abord)", target_form="Bing"),
            _dec("d4", "e4", auteur="inherited"),
            _dec("d5", "e5", version=2, auteur="namer", strategie="namer : keep"),
        ],
    )
    selection = rename_mod.identity_selection(bible)
    assert [d.entity_id for d, _ in selection] == ["e1"]
    assert [e.canonical_form for _, e in selection] == ["甲"]


# ------------------------------------------------------------------ aperçu


async def test_rename_preview_counts_selection_and_upper_bound(session: AsyncSession) -> None:
    """Aperçu sans écriture : périmètre affiché, impact en borne haute (N7.4)."""
    await _seed_legacy(session)
    await _seed_roles(session)
    session.add(_translation("k-t1"))
    await session.commit()

    preview = await rename_mod.rename_preview(session, "w1", _settings())
    assert preview is not None
    assert preview.selected == 2
    assert {item["canonical_form"] for item in preview.entities} == {_GARETH, _ALDERVALE}
    assert preview.stale_chapters == [1], "borne haute : la v+1 fait bifurquer l'empreinte"
    assert preview.chapter_count == 1
    assert preview.segment_count == 1
    rows = (await session.execute(select(TermDecision))).scalars().all()
    assert len(rows) == 2, "aucune écriture : les replis identité sont intacts"


async def test_rename_preview_empty_without_legacy_identity(session: AsyncSession) -> None:
    """Bible saine (décision mécanique) : rien à re-trancher, impact nul."""
    work = _work()
    await persist.save_work(session, work)
    await reduce_mod.persist_entities(session, work, [_resolved("甲", type_=EntityType.CHARACTER)])
    session.add(
        TermDecision(
            entity_id=entity_id("w1", "甲"),
            target_form="Jia",
            strategie="pinyin (nom de famille d'abord)",
            justification="romanisation",
            version=1,
            auteur="nomenclature",
        )
    )
    await session.commit()
    await _seed_roles(session)

    preview = await rename_mod.rename_preview(session, "w1", _settings())
    assert preview is not None
    assert preview.selected == 0
    assert preview.entities == []
    assert preview.stale_chapters == []


async def test_rename_preview_work_missing_returns_none(session: AsyncSession) -> None:
    """Œuvre inconnue : `None`, sans lever (l'appelant tranche l'exit/404)."""
    assert await rename_mod.rename_preview(session, "w-absente", _settings()) is None


# ------------------------------------------------- run : namer + revue ciblée


async def test_run_rename_writes_v2_and_targeted_review(
    session: AsyncSession, tmp_path: Path
) -> None:
    """Namer v+1 append-only, revue ciblée : le lieu `keep` passe au conseil (N3)."""
    work = await _seed_legacy(session)
    stubs = _Stubs(council_targets={_EID_ALDERVALE: "Le Vallon d'Aulne"})
    gateway = build_stub_gateway(
        session, make_transport(stubs.handler), tmp_path, run_id="rename-w1"
    )

    result = await rename_mod.run_rename(
        session, None, work, gateway, _settings(), gateway.models
    )
    await session.commit()

    assert result.selected == 2
    assert result.renamed == 2
    assert result.corrections == 1, "keep non confirmé sur un lieu : le conseil tranche"
    assert result.remaining_collisions == 0
    assert result.remaining_composite_issues == 0
    assert result.stale_chapters == [], "aucune traduction finale : rien à invalider"
    assert stubs.calls == {"namer": 1, "reviewer": 1, "council": 1}

    rows = await _rows_by_entity(session)
    assert sorted((r.version, r.auteur, r.target_form) for r in rows[_EID_GARETH]) == [
        (1, "nomenclature", "Gareth"),
        (2, "namer", "Gareth"),
    ]
    # v1 conservée (provenance, invariant 9) ; v2 namer ; v3 correction du conseil.
    assert sorted((r.version, r.auteur, r.target_form) for r in rows[_EID_ALDERVALE]) == [
        (1, "nomenclature", "Aldervale"),
        (2, "namer", "Aldervale"),
        (3, "council", "Le Vallon d'Aulne"),
    ]
    # La décision courante est la correction du conseil.
    bible = await persist.load_bible(session, "w1")
    assert bible is not None
    current = {d.entity_id: d for d in bible.decisions}
    assert current[_EID_ALDERVALE].target_form == "Le Vallon d'Aulne"
    assert current[_EID_GARETH].target_form == "Gareth"
    assert result.bible_version == bible.version == 3


async def test_run_rename_idempotent_second_run_never_calls(
    session: AsyncSession, tmp_path: Path
) -> None:
    """Re-jeu : les entités re-tranchées sortent de la sélection, aucun appel LLM."""
    work = await _seed_legacy(session)
    stubs = _Stubs(council_targets={_EID_ALDERVALE: "Le Vallon d'Aulne"})
    gateway = build_stub_gateway(
        session, make_transport(stubs.handler), tmp_path, run_id="rename-w1"
    )
    first = await rename_mod.run_rename(
        session, None, work, gateway, _settings(), gateway.models
    )
    await session.commit()
    assert first.renamed == 2

    before = (await session.execute(select(TermDecision))).scalars().all()
    silent = build_stub_gateway(session, never_called(), tmp_path, run_id="rename-w1")
    second = await rename_mod.run_rename(
        session, None, work, gateway=silent, settings=_settings(), models=silent.models
    )
    assert second.selected == 0
    assert second.renamed == 0
    assert second.corrections == 0
    after = (await session.execute(select(TermDecision))).scalars().all()
    assert len(before) == len(after), "aucune ligne de plus (append-only, idempotent)"


async def test_run_rename_never_retranches_newer_authors(
    session: AsyncSession, tmp_path: Path
) -> None:
    """Human/inherited/namer plus récents : hors périmètre, jamais re-tranchés (D-N8)."""
    work = await _seed_legacy(
        session, extras=[("Lin", EntityType.CHARACTER), ("Mei", EntityType.CHARACTER)]
    )
    lin = entity_id("w1", "Lin")
    mei = entity_id("w1", "Mei")
    session.add(_identity_row("Lin"))
    session.add(_identity_row("Mei"))
    session.add(
        TermDecision(
            entity_id=lin,
            target_form="Forêt",
            strategie="édition humaine",
            justification="Choix humain.",
            version=2,
            auteur="human",
        )
    )
    session.add(
        TermDecision(
            entity_id=mei,
            target_form="Mei",
            strategie="namer : keep",
            justification="Forme conservée telle quelle.",
            version=2,
            auteur="namer",
            confidence=0.9,
        )
    )
    await session.commit()

    stubs = _Stubs(council_targets={_EID_ALDERVALE: "Le Vallon d'Aulne"})
    gateway = build_stub_gateway(
        session, make_transport(stubs.handler), tmp_path, run_id="rename-w1"
    )
    result = await rename_mod.run_rename(
        session, None, work, gateway, _settings(), gateway.models
    )
    await session.commit()

    assert result.selected == 2, "seuls Gareth et Aldervale sont des replis identité courants"
    asked = {e["entity_id"] for p in stubs.payloads for e in p["entites_a_trancher"]}
    assert asked == {_EID_GARETH, _EID_ALDERVALE}
    rows = await _rows_by_entity(session)
    assert [r.version for r in sorted(rows[lin], key=lambda r: r.version)] == [1, 2]
    assert {r.auteur for r in rows[mei]} == {"nomenclature", "namer"}, (
        "la décision namer existante n'est pas re-tranchée"
    )
    assert {r.auteur for r in rows[lin]} == {"nomenclature", "human"}


async def test_run_rename_collision_leaves_identity_for_next_run(
    session: AsyncSession, tmp_path: Path
) -> None:
    """Une forme déjà prise par une autre entité est écartée : le repli identité
    reste la décision courante et l'entité est re-sélectionnée au re-jeu."""
    work = await _seed_legacy(session, extras=[("Lin", EntityType.CHARACTER)])
    session.add(
        TermDecision(
            entity_id=entity_id("w1", "Lin"),
            target_form="Lin Daiyu",
            strategie="pinyin (nom de famille d'abord)",
            justification="romanisation",
            version=1,
            auteur="nomenclature",
        )
    )
    await session.commit()

    stubs = _Stubs(
        namer_targets={_GARETH: "Lin Daiyu"},
        council_targets={_EID_ALDERVALE: "Le Vallon d'Aulne"},
    )
    gateway = build_stub_gateway(
        session, make_transport(stubs.handler), tmp_path, run_id="rename-w1"
    )
    result = await rename_mod.run_rename(
        session, None, work, gateway, _settings(), gateway.models
    )
    await session.commit()

    assert result.renamed == 1
    assert result.not_renamed == 1
    assert result.degradations, "le silence du namer est un bilan visible (A-8)"
    rows = [
        (r.entity_id, r.version, r.auteur, r.target_form)
        for r in (await session.execute(select(TermDecision))).scalars().all()
    ]
    assert (_EID_GARETH, 1, "nomenclature", "Gareth") in rows, (
        "la collision laisse le repli en place (jamais d'entité perdue)"
    )
    assert (_EID_GARETH, 2, "namer", "Lin Daiyu") not in rows
    bible = await persist.load_bible(session, "w1")
    assert bible is not None
    assert [d.entity_id for d, _ in rename_mod.identity_selection(bible)] == [_EID_GARETH]


async def test_run_rename_header_excludes_scope_identity_forms(
    session: AsyncSession, tmp_path: Path
) -> None:
    """D-N5 : la justification identité du périmètre n'est jamais annoncée au
    namer (biais d'acquiescence) — seules les formes hors périmètre le sont."""
    work = await _seed_legacy(session, extras=[("Lin", EntityType.CHARACTER)])
    session.add(
        TermDecision(
            entity_id=entity_id("w1", "Lin"),
            target_form="Lin Daiyu",
            strategie="pinyin (nom de famille d'abord)",
            justification="romanisation",
            version=1,
            auteur="nomenclature",
        )
    )
    await session.commit()

    stubs = _Stubs(council_targets={_EID_ALDERVALE: "Le Vallon d'Aulne"})
    gateway = build_stub_gateway(
        session, make_transport(stubs.handler), tmp_path, run_id="rename-w1"
    )
    await rename_mod.run_rename(session, None, work, gateway, _settings(), gateway.models)

    assert len(stubs.payloads) == 1
    header = stubs.payloads[0]["decisions_deja_arrettees"]
    assert header == [
        {"target_form": "Lin Daiyu", "strategie": "pinyin (nom de famille d'abord)"}
    ], "hors périmètre annoncé, périmètre absent (les formes re-tranchées ne comptent pas)"


async def test_run_rename_degrades_without_namer_prompt(
    session: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Version de prompts sans `namer.md` : dégradation visible, aucune écriture."""
    monkeypatch.setattr(Settings, "prompts_version", property(lambda self: "v1"))
    work = await _seed_legacy(session)
    settings = _settings()
    assert settings.prompts_version == "v1"

    gateway = build_stub_gateway(session, never_called(), tmp_path, run_id="rename-w1")
    result = await rename_mod.run_rename(
        session, None, work, gateway, settings, gateway.models
    )
    assert result.selected == 2
    assert result.renamed == 0
    assert result.not_renamed == 0
    assert len(result.degradations) == 1
    assert "namer" in result.degradations[0]
    rows = (await session.execute(select(TermDecision))).scalars().all()
    assert all(r.version == 1 for r in rows), "rien n'est écrit sans le namer"


async def test_run_rename_invalidates_stale_chapters(
    session: AsyncSession, tmp_path: Path
) -> None:
    """Invariant 6 : les chapitres traduits passent `stale` après le re-nommage."""
    work = await _seed_legacy(session)
    session.add(_translation("k-t2"))
    await session.commit()
    stubs = _Stubs(council_targets={_EID_ALDERVALE: "Le Vallon d'Aulne"})
    gateway = build_stub_gateway(
        session, make_transport(stubs.handler), tmp_path, run_id="rename-w1"
    )
    result = await rename_mod.run_rename(
        session, None, work, gateway, _settings(), gateway.models
    )
    await session.commit()

    assert result.renamed == 2
    assert result.stale_chapters == [1]
    assert result.segment_count == 1
    translation = (await session.execute(select(Translation))).scalars().one()
    assert translation.status == "stale"
    chapter_status = dict(
        (await session.execute(select(ChapterRow.index, ChapterRow.status))).all()
    )
    assert chapter_status == {1: "stale"}


async def test_run_rename_without_invalidate_leaves_translations(
    session: AsyncSession, tmp_path: Path
) -> None:
    """`invalidate=False` : le re-nommage écrit, les traductions restent publiées."""
    work = await _seed_legacy(session)
    session.add(_translation("k-t3"))
    await session.commit()
    stubs = _Stubs(council_targets={_EID_ALDERVALE: "Le Vallon d'Aulne"})
    gateway = build_stub_gateway(
        session, make_transport(stubs.handler), tmp_path, run_id="rename-w1"
    )
    result = await rename_mod.run_rename(
        session, None, work, gateway, _settings(), gateway.models, invalidate=False
    )
    await session.commit()

    assert result.renamed == 2
    assert result.stale_chapters == []
    translation = (await session.execute(select(Translation))).scalars().one()
    assert translation.status == "accepted"


async def test_run_rename_invalidates_even_when_review_fails(
    session: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Revue en échec après l'écriture des v+1 : l'invalidation a lieu quand même
    (une entité re-tranchée n'est jamais re-sélectionnée) et l'erreur se propage."""
    work = await _seed_legacy(session)
    session.add(_translation("k-t4"))
    await session.commit()
    stubs = _Stubs()
    gateway = build_stub_gateway(
        session, make_transport(stubs.handler), tmp_path, run_id="rename-w1"
    )

    async def _boom(*args, **kwargs):
        raise RuntimeError("revue en échec")

    monkeypatch.setattr(rename_mod.review_mod, "review_decisions", _boom)
    with pytest.raises(RuntimeError, match="revue en échec"):
        await rename_mod.run_rename(
            session, None, work, gateway, _settings(), gateway.models
        )

    translation = (await session.execute(select(Translation))).scalars().one()
    assert translation.status == "stale"


async def test_run_rename_empty_selection_recovers_missed_invalidation(
    session: AsyncSession, tmp_path: Path
) -> None:
    """Reprise : un run précédent sans invalidation laisse une sélection vide ;
    le re-jeu invalide sans aucun appel LLM."""
    work = await _seed_legacy(session)
    session.add(_translation("k-t5"))
    await session.commit()
    stubs = _Stubs(council_targets={_EID_ALDERVALE: "Le Vallon d'Aulne"})
    gateway = build_stub_gateway(
        session, make_transport(stubs.handler), tmp_path, run_id="rename-w1"
    )
    await rename_mod.run_rename(
        session, None, work, gateway, _settings(), gateway.models, invalidate=False
    )
    await session.commit()
    assert (await session.execute(select(Translation))).scalars().one().status == "accepted"

    silent = build_stub_gateway(session, never_called(), tmp_path, run_id="rename-w1")
    second = await rename_mod.run_rename(
        session, None, work, silent, _settings(), silent.models
    )
    await session.commit()
    assert second.selected == 0
    assert second.stale_chapters == [1]
    assert (await session.execute(select(Translation))).scalars().one().status == "stale"


# ------------------------------------------------- N6 : périmètre « non décidées »


def test_undecided_selection_excludes_decided_entities() -> None:
    """Seules les entités **sans décision courante** sont sélectionnées (N6).

    `load_bible` expose la dernière version par entité : un repli identité
    (décidé, migré par N7 au besoin), une décision `human`, `inherited` ou
    `namer` excluent l'entité — elle n'entre jamais dans le périmètre (D-N8).
    """
    bible = Bible(
        work_id="w1",
        version=2,
        entities=[
            Entity(
                id=f"e{i}",
                work_id="w1",
                type=EntityType.CHARACTER,
                canonical_form=chr(0x7531 + i),
            )
            for i in range(1, 6)
        ],
        decisions=[
            _dec("d1", "e1"),
            _dec("d2", "e2", version=2, auteur="human", target_form="Jia"),
            _dec("d3", "e3", auteur="inherited"),
            _dec("d4", "e4", version=2, auteur="namer", strategie="namer : keep"),
        ],
    )
    assert [e.id for e in rename_mod.undecided_selection(bible)] == ["e5"]

    # Une bible entièrement décidée : périmètre vide, tri stable par ID.
    decided = bible.model_copy(deep=True)
    decided.decisions.append(_dec("d5", "e5"))
    assert rename_mod.undecided_selection(decided) == []


def test_scope_selection_rejects_unknown_scope() -> None:
    """Un périmètre inconnu ne retombe jamais silencieusement sur `identity`."""
    bible = Bible(work_id="w1", version=0)
    with pytest.raises(ValueError, match="périmètre de re-nommage inconnu"):
        rename_mod.scope_selection(bible, "bogus")


def test_simulated_bible_undecided_adds_placeholder_v1() -> None:
    """Simulation `undecided` : v1 de placeholder, ref `v: 0 → 1` au rendu.

    La version de bible ne monte qu'à `max(version, 1)` : nommer une entité
    non décidée ne dépasse jamais le max des décisions vivantes.
    """
    bible = Bible(
        work_id="w1",
        version=3,
        entities=[
            Entity(id="e1", work_id="w1", type=EntityType.PLACE, canonical_form="甲"),
            Entity(id="e2", work_id="w1", type=EntityType.PLACE, canonical_form="乙"),
        ],
        decisions=[_dec("d1", "e1", version=3, auteur="human", target_form="Jia")],
    )
    modified = rename_mod._simulated_bible(
        bible, rename_mod.scope_selection(bible, "undecided")
    )
    assert [d.entity_id for d in modified.decisions if d.version == 1] == ["e2"]
    assert modified.decisions[-1].entity_id == "e2"
    assert modified.decisions[-1].auteur == "namer", "placeholder de simulation"
    assert modified.version == 3, "une v1 ne dépasse pas le max des versions vivantes"

    vierge = Bible(
        work_id="w1",
        version=0,
        entities=[Entity(id="e1", work_id="w1", type=EntityType.PLACE, canonical_form="甲")],
    )
    modified = rename_mod._simulated_bible(
        vierge, rename_mod.scope_selection(vierge, "undecided")
    )
    assert modified.version == 1, "première décision d'une bible vierge : 0 → 1"


async def test_rename_preview_undecided_counts_only_undecided(
    session: AsyncSession,
) -> None:
    """Aperçu `undecided` : entités sans décision seules, forme cible inconnue
    (`target_form=None`), **sans écriture** (N6)."""
    await _seed_legacy(session, extras=[("Suzhou", EntityType.PLACE)])
    await _seed_roles(session)
    session.add(_translation("k-u1"))
    await session.commit()

    preview = await rename_mod.rename_preview(
        session, "w1", _settings(), scope="undecided"
    )
    assert preview is not None
    assert preview.selected == 1
    assert [item["canonical_form"] for item in preview.entities] == ["Suzhou"]
    assert preview.entities[0]["target_form"] is None
    assert preview.entities[0]["version"] == 0
    assert preview.stale_chapters == [1], "empreinte stockée périmée : borne haute"
    rows = (await session.execute(select(TermDecision))).scalars().all()
    assert len(rows) == 2, "aucune écriture : les replis identité sont intacts"

    # Le périmètre `identity` reste inchangé : les replis ne sont pas « non décidés ».
    identity = await rename_mod.rename_preview(session, "w1", _settings())
    assert identity is not None
    assert identity.selected == 2


async def test_run_rename_undecided_names_reviews_and_invalidates(
    session: AsyncSession, tmp_path: Path
) -> None:
    """`scope=undecided` : namer v1 append-only, revue ciblée (le conseil
    corrige le `keep` du lieu), invalidation — les décisions existantes
    (replis identité compris) ne sont jamais touchées (D-N8)."""
    work = await _seed_legacy(session, extras=[("Suzhou", EntityType.PLACE)])
    session.add(_translation("k-u2"))
    await session.commit()
    stubs = _Stubs(
        namer_targets={"Suzhou": "Suzhou-sur-Rivière"},
        council_targets={entity_id("w1", "Suzhou"): "La Belle Suzhou"},
    )
    gateway = build_stub_gateway(
        session, make_transport(stubs.handler), tmp_path, run_id="rename-w1"
    )

    result = await rename_mod.run_rename(
        session, None, work, gateway, _settings(), gateway.models, scope="undecided"
    )
    await session.commit()

    assert result.selected == 1
    assert result.renamed == 1
    assert result.not_renamed == 0
    assert result.corrections == 1, "keep non confirmé sur un lieu : le conseil tranche"
    assert result.degradations == []
    assert result.stale_chapters == [1]
    assert result.segment_count == 1
    assert stubs.calls == {"namer": 1, "reviewer": 1, "council": 1}
    suzhou = entity_id("w1", "Suzhou")
    asked = {e["entity_id"] for p in stubs.payloads for e in p["entites_a_trancher"]}
    assert asked == {suzhou}, "seule l'entité non décidée est soumise au namer"

    rows = await _rows_by_entity(session)
    # L'entité non décidée reçoit sa v1 namer puis la correction du conseil.
    assert sorted((r.version, r.auteur, r.target_form) for r in rows[suzhou]) == [
        (1, "namer", "Suzhou-sur-Rivière"),
        (2, "council", "La Belle Suzhou"),
    ]
    # Les replis identité (décidés) ne sont ni re-tranchés ni supprimés.
    for eid in (_EID_GARETH, _EID_ALDERVALE):
        assert [(r.version, r.auteur) for r in rows[eid]] == [(1, "nomenclature")]
    bible = await persist.load_bible(session, "w1")
    assert bible is not None
    assert result.bible_version == bible.version == 2
    translation = (await session.execute(select(Translation))).scalars().one()
    assert translation.status == "stale"


async def test_run_rename_undecided_idempotent_second_run_never_calls(
    session: AsyncSession, tmp_path: Path
) -> None:
    """Re-jeu `undecided` : l'entité nommée est décidée, plus aucun appel LLM,
    plus aucune ligne — la file de re-traduction garde son contenu."""
    work = await _seed_legacy(session, extras=[("Suzhou", EntityType.PLACE)])
    session.add(_translation("k-u3"))
    await session.commit()
    stubs = _Stubs(
        namer_targets={"Suzhou": "Suzhou-sur-Rivière"},
        council_targets={entity_id("w1", "Suzhou"): "La Belle Suzhou"},
    )
    gateway = build_stub_gateway(
        session, make_transport(stubs.handler), tmp_path, run_id="rename-w1"
    )
    first = await rename_mod.run_rename(
        session, None, work, gateway, _settings(), gateway.models, scope="undecided"
    )
    await session.commit()
    assert first.renamed == 1

    before = (await session.execute(select(TermDecision))).scalars().all()
    silent = build_stub_gateway(session, never_called(), tmp_path, run_id="rename-w1")
    second = await rename_mod.run_rename(
        session, None, work, silent, _settings(), silent.models, scope="undecided"
    )
    await session.commit()
    assert second.selected == 0
    assert second.renamed == 0
    after = (await session.execute(select(TermDecision))).scalars().all()
    assert len(before) == len(after), "aucune ligne de plus (append-only, idempotent)"
    assert second.stale_chapters == [], "déjà stale au premier run : plus rien à invalider"
    translation = (await session.execute(select(Translation))).scalars().one()
    assert translation.status == "stale", "la file de re-traduction est intacte"


async def _seed_entity(
    session: AsyncSession,
    form: str,
    *,
    author: str,
    type_: EntityType = EntityType.PLACE,
    decided: str | None = None,
) -> str:
    """Entité + alias avec provenance, et décision optionnelle (append-only)."""
    eid = entity_id("w1", form)
    session.add(
        EntityRow(
            id=eid,
            work_id="w1",
            type=type_.value,
            canonical_form=form,
            first_chapter=1,
            revealed_at_chapter=1,
        )
    )
    session.add(
        AliasRow(
            entity_id=eid,
            alias_form=form,
            from_chapter=1,
            frequency=1,
            version=1,
            auteur=author,
        )
    )
    if decided is not None:
        session.add(
            TermDecision(
                entity_id=eid,
                target_form=form,
                strategie="inherited" if decided == "inherited" else "édition humaine",
                justification="décision existante",
                version=1,
                auteur=decided,
            )
        )
    return eid


async def test_name_delta_entities_names_only_delta_undecided(
    session: AsyncSession, tmp_path: Path
) -> None:
    """Routage automatique : seules les entités delta non décidées sont tranchées."""
    work = _work()
    await persist.save_work(session, work)
    suzhou = await _seed_entity(session, "Suzhou", author="delta")
    lin = await _seed_entity(session, "Lin", author="prepass")
    mei = await _seed_entity(session, "Mei", author="delta", decided="inherited")
    await session.commit()

    stubs = _Stubs(
        namer_targets={"Suzhou": "Suzhou-sur-Rivière"},
        council_targets={suzhou: "La Belle Suzhou"},
    )
    gateway = build_stub_gateway(
        session, make_transport(stubs.handler), tmp_path, run_id="audit-w1"
    )

    result = await rename_mod.name_delta_entities(
        session, None, work, gateway, _settings(), gateway.models
    )
    await session.commit()

    assert result.selected == 1
    assert result.renamed == 1
    asked = {e["entity_id"] for p in stubs.payloads for e in p["entites_a_trancher"]}
    assert asked == {suzhou}, "les entités non-delta ou déjà décidées sont exclues"
    rows = await _rows_by_entity(session)
    assert lin not in rows, "aucune décision n'est écrite pour une entité non-delta"
    assert [(r.auteur, r.target_form) for r in rows[mei]] == [("inherited", "Mei")]
    assert rows[suzhou][-1].auteur in {"namer", "council"}
    assert all(r.auteur != "nomenclature" for r in rows[suzhou]), (
        "aucun repli identité n'est persisté"
    )


async def test_name_delta_entities_idempotent_second_run_never_calls(
    session: AsyncSession, tmp_path: Path
) -> None:
    """Re-jeu : plus aucune entité delta non décidée, aucun appel LLM."""
    work = _work()
    await persist.save_work(session, work)
    suzhou = await _seed_entity(session, "Suzhou", author="delta")
    await session.commit()
    stubs = _Stubs(
        namer_targets={"Suzhou": "Suzhou-sur-Rivière"},
        council_targets={suzhou: "La Belle Suzhou"},
    )
    gateway = build_stub_gateway(
        session, make_transport(stubs.handler), tmp_path, run_id="audit-w1"
    )
    first = await rename_mod.name_delta_entities(
        session, None, work, gateway, _settings(), gateway.models
    )
    await session.commit()
    assert first.renamed == 1
    before = (await session.execute(select(TermDecision))).scalars().all()

    silent = build_stub_gateway(session, never_called(), tmp_path, run_id="audit-w1")
    second = await rename_mod.name_delta_entities(
        session, None, work, silent, _settings(), silent.models
    )
    await session.commit()
    assert second.selected == 0
    assert second.renamed == 0
    after = (await session.execute(select(TermDecision))).scalars().all()
    assert len(before) == len(after), "aucune décision supplémentaire"


async def test_name_delta_entities_empty_delta_never_calls(
    session: AsyncSession, tmp_path: Path
) -> None:
    """Delta vide : le routage ne construit aucun appel."""
    work = _work()
    await persist.save_work(session, work)
    await session.commit()
    gateway = build_stub_gateway(
        session, never_called(), tmp_path, run_id="audit-w1"
    )
    result = await rename_mod.name_delta_entities(
        session, None, work, gateway, _settings(), gateway.models
    )
    assert result.selected == 0
    assert result.renamed == 0


async def test_name_delta_entities_raises_when_namer_stays_silent(
    session: AsyncSession, tmp_path: Path
) -> None:
    """Namer muet : échec explicite, jamais un silence sur des entités non décidées."""
    work = _work()
    await persist.save_work(session, work)
    await _seed_entity(session, "Suzhou", author="delta")
    await session.commit()

    def handler(model: str, body: dict) -> str:
        if "nommeur" in body["messages"][0]["content"]:
            return '{"decisions": []}'
        raise AssertionError(f"appel LLM inattendu : {model}")

    gateway = build_stub_gateway(
        session, make_transport(handler), tmp_path, run_id="audit-w1"
    )
    with pytest.raises(NamingIncomplete, match="non décidée"):
        await rename_mod.name_delta_entities(
            session, None, work, gateway, _settings(), gateway.models
        )


async def test_rename_stage_rejects_unknown_scope() -> None:
    """`params.scope` inconnu : refusé **avant** toute session/passerelle."""
    from factory.orchestration.stages import REGISTRY, StageContext

    async def _forbidden_gateway(_run_id: str):
        raise AssertionError("la passerelle ne doit jamais être construite")

    ctx = StageContext(
        work_id="w1",
        params={"scope": "bogus"},
        session_factory=None,  # type: ignore[arg-type]
        settings=_settings(),
        gateway_factory=_forbidden_gateway,
    )
    with pytest.raises(ValueError, match="périmètre de re-nommage inconnu"):
        await REGISTRY["rename"](ctx)


# ------------------------------------------------------------- orchestration


def test_naming_incomplete_is_non_retryable_in_temporal() -> None:
    """Un namer muet est un état explicite, pas un retry infini d'activité."""
    from factory.temporal.activities.audit import RETRY_POLICY

    assert "NamingIncomplete" in RETRY_POLICY.non_retryable_error_types


def test_rename_stage_booleans_and_locking() -> None:
    """Le job `rename` est une étape LLM pleine, verrouillée comme la pré-passe."""
    from factory.orchestration.guards import LLM_STAGES
    from factory.orchestration.manager import STAGE_CONFLICTS, STAGES

    assert "rename" in STAGES
    assert "rename" in LLM_STAGES
    for other in (
        "ingest",
        "prepass",
        "rename",
        "translate",
        "audit",
        "export",
        "bench",
        "pipeline",
    ):
        assert other in STAGE_CONFLICTS["rename"]
    # G-1 : l'audit fermé invalide et re-traduit des segments — il n'est plus
    # une lecture seule et se verrouille comme `translate`.
    for other in ("ingest", "prepass", "rename", "translate", "export", "bench", "pipeline"):
        assert "rename" in STAGE_CONFLICTS[other]
    assert "rename" in STAGE_CONFLICTS["audit"]
    assert STAGE_CONFLICTS["audit"] == frozenset(
        {"ingest", "prepass", "rename", "translate", "audit", "export", "bench", "pipeline"}
    )


# ------------------------------------- routage delta : collisions (w003)


def _work_zh(text: str = "小明和肖明来了。") -> Work:
    return Work(
        id="w1",
        title="T",
        source_language="zh-s",
        target_language="fr",
        chapters=[Chapter(index=1, segments=[_seg(1, 0, text)])],
    )


async def test_name_delta_entities_resolves_target_collision(
    session: AsyncSession, tmp_path: Path
) -> None:
    """w003 : une collision de forme cible ne laisse plus d'entité non décidée.

    Le namer rend la même forme pour deux entités distinctes ; avant le
    correctif la seconde restait non décidée et `NamingIncomplete` interrompait
    l'audit. Désormais les deux décisions sont conservées, le rang est marqué
    dans la justification, et la revue route la collision au conseil.
    """
    work = _work_zh()
    await persist.save_work(session, work)
    first = await _seed_entity(session, "小明", author="delta", type_=EntityType.CHARACTER)
    second = await _seed_entity(session, "肖明", author="delta", type_=EntityType.CHARACTER)
    await session.commit()

    def handler(model: str, body: dict) -> str:
        system = body["messages"][0]["content"]
        user = body["messages"][1]["content"]
        if "nommeur" in system:
            payload = json.loads(user)
            return json.dumps(
                {
                    "decisions": [
                        {
                            "entity_id": entity["entity_id"],
                            "strategie": "translate",
                            "target_form": "Xiao Ming",
                            "confidence": 0.9,
                            "justification": "Deux homophones, même forme cible.",
                        }
                        for entity in payload["entites_a_trancher"]
                    ]
                },
                ensure_ascii=False,
            )
        if "Décisions à relire :\n" in user:
            return '{"verdicts": []}'
        if "Points à trancher :\n" in user:
            calls["council"] += 1
            return '{"decisions": []}'
        raise AssertionError(f"appel LLM inattendu : {model}")

    calls = {"council": 0}
    gateway = build_stub_gateway(
        session, make_transport(handler), tmp_path, run_id="audit-w1"
    )
    result = await rename_mod.name_delta_entities(
        session, None, work, gateway, _settings(), gateway.models
    )
    await session.commit()
    assert result.selected == 2
    assert result.renamed == 2
    assert result.not_renamed == 0
    assert calls["council"] > 0, "la collision est bien routée au conseil"

    rows = await _rows_by_entity(session)
    for eid in (first, second):
        assert [(r.auteur, r.target_form) for r in rows[eid]] == [("namer", "Xiao Ming")]
        justification = rows[eid][-1].justification
        assert "collision de forme cible" in justification
        assert "rang " in justification
    ranks = {rows[eid][-1].justification for eid in (first, second)}
    assert any("rang 1/2" in note for note in ranks)
    assert any("rang 2/2" in note for note in ranks)

    # Idempotence du routage : plus aucune entité delta non décidée, aucun appel.
    silent = build_stub_gateway(session, never_called(), tmp_path, run_id="audit-w1")
    second_run = await rename_mod.name_delta_entities(
        session, None, work, silent, _settings(), silent.models
    )
    assert second_run.selected == 0
    assert second_run.renamed == 0


async def test_name_delta_entities_resolves_collision_across_batches(
    session: AsyncSession, tmp_path: Path, monkeypatch
) -> None:
    """Collision inter-lots : rang global, sans la confondre avec une décision existante."""
    from factory.prepass import naming as naming_mod

    monkeypatch.setattr(naming_mod, "NAMING_CHUNK", 1)
    work = _work_zh()
    await persist.save_work(session, work)
    first = await _seed_entity(session, "小明", author="delta", type_=EntityType.CHARACTER)
    second = await _seed_entity(session, "肖明", author="delta", type_=EntityType.CHARACTER)
    await session.commit()

    def handler(model: str, body: dict) -> str:
        system = body["messages"][0]["content"]
        user = body["messages"][1]["content"]
        if "nommeur" in system:
            payload = json.loads(user)
            return json.dumps(
                {
                    "decisions": [
                        {
                            "entity_id": entity["entity_id"],
                            "strategie": "translate",
                            "target_form": "Xiao Ming",
                            "confidence": 0.9,
                            "justification": "Deux homophones, même forme cible.",
                        }
                        for entity in payload["entites_a_trancher"]
                    ]
                },
                ensure_ascii=False,
            )
        if "Décisions à relire :\n" in user:
            return '{"verdicts": []}'
        if "Points à trancher :\n" in user:
            return '{"decisions": []}'
        raise AssertionError(f"appel LLM inattendu : {model}")

    gateway = build_stub_gateway(
        session, make_transport(handler), tmp_path, run_id="audit-w1"
    )
    result = await rename_mod.name_delta_entities(
        session, None, work, gateway, _settings(), gateway.models
    )
    await session.commit()
    assert result.renamed == 2
    assert result.not_renamed == 0

    rows = await _rows_by_entity(session)
    for eid, rank in ((first, "rang 1/2"), (second, "rang 2/2")):
        justification = rows[eid][-1].justification
        assert justification.startswith("Deux homophones, même forme cible.")
        assert "collision de forme cible" in justification
        assert rank in justification
        assert "décision existante" not in justification


async def test_name_delta_entities_never_overwrites_existing_decision(
    session: AsyncSession, tmp_path: Path
) -> None:
    """Collision avec une décision hors périmètre : l'existante reste intacte."""
    work = _work_zh("Suzhou和Sūzhōu是同一个地方。")
    await persist.save_work(session, work)
    existing = await _seed_entity(
        session, "Suzhou", author="prepass", decided="human"
    )
    delta = await _seed_entity(session, "Sūzhōu", author="delta")
    await session.commit()

    def handler(model: str, body: dict) -> str:
        system = body["messages"][0]["content"]
        user = body["messages"][1]["content"]
        if "nommeur" in system:
            payload = json.loads(user)
            return json.dumps(
                {
                    "decisions": [
                        {
                            "entity_id": entity["entity_id"],
                            "strategie": "translate",
                            "target_form": "Suzhou",
                            "confidence": 0.9,
                            "justification": "Même lieu, forme déjà décidée.",
                        }
                        for entity in payload["entites_a_trancher"]
                    ]
                },
                ensure_ascii=False,
            )
        if "Décisions à relire :\n" in user:
            return '{"verdicts": []}'
        if "Points à trancher :\n" in user:
            return '{"decisions": []}'
        raise AssertionError(f"appel LLM inattendu : {model}")

    gateway = build_stub_gateway(
        session, make_transport(handler), tmp_path, run_id="audit-w1"
    )
    result = await rename_mod.name_delta_entities(
        session, None, work, gateway, _settings(), gateway.models
    )
    await session.commit()
    assert result.renamed == 1

    rows = await _rows_by_entity(session)
    assert [(r.auteur, r.target_form) for r in rows[existing]] == [
        ("human", "Suzhou")
    ], "la décision existante n'est jamais écrasée"
    assert rows[delta][-1].auteur == "namer"
    assert rows[delta][-1].target_form == "Suzhou"
    assert "avec une décision existante" in rows[delta][-1].justification
