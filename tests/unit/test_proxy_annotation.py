"""Tests du remplissage proxy de la feuille (V-16, délégation opérateur du 29/10)."""

from __future__ import annotations

import json

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from factory.db.orm import Chapter, Segment, Translation
from factory.db.orm import Work as WorkRow
from factory.evaluation import proxy_annotation as proxy
from factory.evaluation.annotation import SheetRow
from factory.llm.roles import ModelsConfig, RoleConfig
from tests.helpers import build_stub_gateway, make_transport, never_called


async def _seed(session: AsyncSession) -> None:
    session.add(
        WorkRow(id="w1", title="Œuvre", source_language="zh-s", target_language="fr")
    )
    session.add(Chapter(id="w1.c0001", work_id="w1", index=1))
    await session.flush()
    for seg_index in (1, 2):
        seg_id = f"w1.c0001.p{seg_index:05d}"
        session.add(
            Segment(
                id=seg_id,
                chapter_id="w1.c0001",
                index=seg_index,
                source_text=f"source {seg_index}",
                source_hash="h" * 64,
                char_count=8,
                type="dialogue",
            )
        )
        session.add(
            Translation(
                segment_id=seg_id,
                attempt=1,
                texte=f"cible {seg_index}",
                context_hash="c" * 64,
                idempotency_key=f"k-{seg_id}",
                status="accepted",
            )
        )
    session.add(
        Segment(
            id="w1.c0001.p00099",
            chapter_id="w1.c0001",
            index=99,
            source_text="source muette",
            source_hash="h" * 64,
            char_count=8,
            type="narration",
        )
    )
    await session.flush()


def _row(seg_index: int, human: str | None = None) -> SheetRow:
    return SheetRow(
        segment_id=f"w1.c0001.p{seg_index:05d}",
        split="dev",
        segment_type="dialogue",
        source=f"source {seg_index}",
        target=f"cible {seg_index}",
        human=human,
    )


def _models() -> ModelsConfig:
    return ModelsConfig(
        version=0,
        roles={"annotator": RoleConfig(model="m/proxy", thinking=False)},
    )


@pytest.mark.parametrize(
    ("severities", "expected"),
    [
        ([], "accepted"),
        (["cosmetic"], "accepted"),
        (["minor"], "flagged"),
        (["minor", "cosmetic"], "flagged"),
        (["minor", "major"], "repair"),
        (["critical"], "repair"),
    ],
)
def test_human_decision_grid_is_mechanical(
    severities: list[str], expected: str
) -> None:
    issues = [
        proxy.ProxyIssue(category="accuracy", severity=s, description="x")
        for s in severities
    ]
    assert proxy.human_decision(issues) == expected


async def test_fill_sheet_proxy_annotates_blindly(
    session: AsyncSession,
    session_factory: async_sessionmaker[AsyncSession],
    tmp_path,
) -> None:
    await _seed(session)
    await session.commit()
    bodies: list[dict] = []

    def handler(model: str, body: dict) -> str:
        bodies.append(body)
        return json.dumps(
            {
                "issues": [
                    {
                        "category": "accuracy",
                        "severity": "major",
                        "description": "sens inversé",
                        "quote": "cible 1",
                    }
                ],
                "notes": "repérable",
            }
        )

    gateway = build_stub_gateway(
        session, make_transport(handler), tmp_path, models=_models()
    )
    rows = await proxy.fill_sheet_proxy(
        gateway,
        session_factory,
        [_row(1), _row(2)],
        source_language="zh-s",
        target_language="fr",
        model="m/proxy",
    )
    assert [r.human for r in rows] == ["repair", "repair"]
    assert rows[0].notes is not None and "sens inversé" in rows[0].notes
    assert len(bodies) == 2
    user = bodies[0]["messages"][-1]["content"]
    assert user == "== SOURCE ==\nsource 1\n\n== TRADUCTION ==\ncible 1"
    assert "confidence" not in json.dumps(bodies[0]), "aveugle : aucun signal machine"
    assert all(b["messages"][0]["role"] == "system" for b in bodies)


async def test_fill_sheet_proxy_unlimited_concurrency_does_not_block(
    session: AsyncSession,
    session_factory: async_sessionmaker[AsyncSession],
    tmp_path,
) -> None:
    """`concurrency=0` = illimité : toutes les lignes sont annotées, sans blocage."""
    await _seed(session)
    await session.commit()

    def handler(model: str, body: dict) -> str:
        return json.dumps({"issues": [], "notes": "ok"})

    gateway = build_stub_gateway(
        session, make_transport(handler), tmp_path, models=_models()
    )
    rows = await proxy.fill_sheet_proxy(
        gateway,
        session_factory,
        [_row(1), _row(2)],
        source_language="zh-s",
        target_language="fr",
        model="m/proxy",
        concurrency=0,
    )
    assert [r.human for r in rows] == ["accepted", "accepted"]


async def test_fill_keeps_rows_already_annotated(
    session: AsyncSession,
    session_factory: async_sessionmaker[AsyncSession],
    tmp_path,
) -> None:
    await _seed(session)
    await session.commit()
    gateway = build_stub_gateway(session, never_called(), tmp_path, models=_models())
    rows = await proxy.fill_sheet_proxy(
        gateway,
        session_factory,
        [_row(1, human="accepted")],
        source_language="zh-s",
        target_language="fr",
        model="m/proxy",
    )
    assert rows[0].human == "accepted", "jamais de repeinture d'une décision posée"


async def test_fill_refuses_unpublished_segment(
    session: AsyncSession,
    session_factory: async_sessionmaker[AsyncSession],
    tmp_path,
) -> None:
    await _seed(session)
    await session.commit()
    gateway = build_stub_gateway(session, never_called(), tmp_path, models=_models())
    with pytest.raises(proxy.ProxyAnnotationError, match="aucune ligne publiée"):
        await proxy.fill_sheet_proxy(
            gateway,
            session_factory,
            [_row(99)],
            source_language="zh-s",
            target_language="fr",
            model="m/proxy",
        )


async def test_fill_refuses_republished_text_and_keeps_partial_rows(
    session: AsyncSession,
    session_factory: async_sessionmaker[AsyncSession],
    tmp_path,
) -> None:
    await _seed(session)
    await session.commit()
    gateway = build_stub_gateway(session, never_called(), tmp_path, models=_models())
    kept = _row(1, human="accepted")
    stale = _row(2)
    with pytest.raises(proxy.ProxyAnnotationError) as info:
        await proxy.fill_sheet_proxy(
            gateway,
            session_factory,
            [kept, stale],
            source_language="zh-s",
            target_language="fr",
            model="m/proxy",
        )
    assert info.value.partial[0] == kept, "les lignes annotées survivent à l'échec"
    assert info.value.partial[1] == stale


@pytest.mark.parametrize(
    ("severities", "expected"),
    [
        ([], "accepted"),
        (["cosmetic"], "accepted"),
        (["minor", "minor"], "accepted"),
        (["major"], "repair"),
        (["minor", "major"], "repair"),
        (["critical"], "repair"),
    ],
)
def test_human_decision_major_bar_is_mechanical(
    severities: list[str], expected: str
) -> None:
    """Barre majeure (D-J8) : les mineurs sont informatifs, jamais décisifs."""
    issues = [
        proxy.ProxyIssue(category="accuracy", severity=s, description="x")
        for s in severities
    ]
    assert proxy.human_decision_major(issues) == expected
    assert proxy.DECISION_RULES["major"] is proxy.human_decision_major
    assert proxy.DECISION_RULES["e6"] is proxy.human_decision


async def test_fill_candidates_proxy_needs_no_published_row_and_keys_by_text(
    session: AsyncSession,
    session_factory: async_sessionmaker[AsyncSession],
    tmp_path,
) -> None:
    """Banc A/B : un candidat n'a pas de ligne publiée et sa clé porte son
    texte — rejeu idempotent par candidat, jamais de partage d'étiquette."""
    await _seed(session)
    await session.commit()
    bodies: list[dict] = []

    def handler(model: str, body: dict) -> str:
        bodies.append(body)
        return json.dumps({"issues": [], "notes": None})

    gateway = build_stub_gateway(session, make_transport(handler), tmp_path, models=_models())
    rows = [
        SheetRow(
            segment_id="w1.c0001.p00099",
            split="dev",
            segment_type="narration",
            source="source muette",
            target="candidat A",
        ),
        SheetRow(
            segment_id="w1.c0001.p00001",
            split="dev",
            segment_type="dialogue",
            source="source 1",
            target="candidat B",
        ),
    ]
    filled = await proxy.fill_candidates_proxy(
        gateway, session_factory, rows,
        source_language="zh-s", target_language="fr", model="m/proxy",
    )
    assert [r.human for r in filled] == ["accepted", "accepted"]
    assert len(bodies) == 2, "p00099 n'a aucune ligne publiée — le candidat n'en a pas besoin"
    # `gather` ne garantit pas l'ordre des appels : chaque candidat doit être
    # envoyé, jamais « le premier corps est la première ligne ».
    contents = [body["messages"][-1]["content"] for body in bodies]
    assert any("candidat A" in content for content in contents)
    assert any("candidat B" in content for content in contents)
    again = await proxy.fill_candidates_proxy(
        gateway, session_factory, rows,
        source_language="zh-s", target_language="fr", model="m/proxy",
    )
    assert [r.human for r in again] == ["accepted", "accepted"]
    assert len(bodies) == 2, "rejeu du cache d'idempotence"
    await proxy.fill_candidates_proxy(
        gateway,
        session_factory,
        [
            SheetRow(
                segment_id="w1.c0001.p00099",
                split="dev",
                segment_type="narration",
                source="source muette",
                target="candidat A bis",
            )
        ],
        source_language="zh-s",
        target_language="fr",
        model="m/proxy",
    )
    assert len(bodies) == 3, "texte candidat différent = clé différente = nouvel appel"
