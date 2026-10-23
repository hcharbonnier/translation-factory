"""Statistiques de traduction publiée : flaggés, traducteur, seconde chance.

`GET /works` et `GET /works/{id}` exposent `translations` (ablation,
`docs/rapport.md` §6) : taux de signalés global, taux du modèle traducteur, et
part des flaggés originaux réparés par le modèle de seconde chance.
"""

from __future__ import annotations

import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import async_sessionmaker

from factory.db import persist
from factory.db.orm import LlmCall, Translation
from factory.models.ir import Arc, Chapter, Segment, SegmentType, Work, source_hash
from tests.web.conftest import login

SEG_IDS = tuple(f"w1.c0001.p{i:05d}" for i in range(1, 6))


@pytest_asyncio.fixture
async def seeded(engine) -> None:
    """Une œuvre aux producteurs mixtes : traducteur, seconde chance, humain."""
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    work = Work(
        id="w1",
        title="Test",
        chapters=[
            Chapter(
                index=1,
                segments=[
                    Segment(
                        id=seg_id,
                        chapter_index=1,
                        index=i,
                        source_text=f"s{i}",
                        source_hash=source_hash(f"s{i}"),
                        char_count=2,
                        type=SegmentType.NARRATION,
                    )
                    for i, seg_id in enumerate(SEG_IDS)
                ],
            )
        ],
        arcs=[Arc(index=0, chapter_start=1, chapter_end=1)],
    )
    async with session_factory() as session:
        await persist.save_work(session, work)
        published = [
            (SEG_IDS[0], "m/t", "accepted"),
            (SEG_IDS[1], "m/t", "flagged"),
            (SEG_IDS[2], "m/sc|thinking:on", "accepted"),
            (SEG_IDS[3], "m/sc|thinking:on", "flagged"),
            (SEG_IDS[4], "human", "accepted"),
        ]
        for i, (seg_id, model, status) in enumerate(published):
            session.add(
                Translation(
                    segment_id=seg_id,
                    attempt=1,
                    texte=f"t{i}",
                    context_hash="h",
                    idempotency_key=f"k{i}",
                    model=model,
                    status=status,
                )
            )
        # Ligne supplantée : jamais comptée (périmètre = publication courante).
        session.add(
            Translation(
                segment_id=SEG_IDS[1],
                attempt=2,
                texte="ancienne",
                context_hash="h",
                idempotency_key="k-superseded",
                model="m/t",
                status="superseded",
            )
        )
        # Specs de seconde chance connues via les appels journalisés (rôle dédié).
        session.add(
            LlmCall(
                run_id="translate-w1",
                role="second_chance_translator",
                model="m/sc",
                idempotency_key="sc-1",
            )
        )
        # Appel de seconde chance d'une AUTRE œuvre, sur le modèle du traducteur :
        # jamais classant pour `w1` (les specs sont scopées aux runs de l'œuvre) —
        # sans quoi `m/t` basculerait en seconde chance et `translator_performed`
        # tomberait à 0.
        session.add(
            LlmCall(
                run_id="translate-w2",
                role="second_chance_translator",
                model="m/t",
                idempotency_key="sc-2",
            )
        )
        await session.commit()


async def test_works_report_translation_stats(seeded, client) -> None:
    del seeded
    await login(client, "admin", "admin")
    works = (await client.get("/api/works")).json()
    stats = next(w for w in works if w["id"] == "w1")["translations"]
    assert stats["performed"] == 5
    assert stats["flagged"] == 2
    assert stats["flagged_pct"] == pytest.approx(40.0)
    assert stats["translator_performed"] == 2
    assert stats["translator_flagged"] == 1
    assert stats["translator_flagged_pct"] == pytest.approx(50.0)
    # Specs avec suffixes (`|thinking:on`) rattachées à la seconde chance via
    # les appels journalisés ; « flaggés originaux » = traducteur flaggé + sc —
    # dénominateur servi par l'API (`flagged_original`), jamais redéfini client.
    assert stats["second_chance_used"] == 2
    assert stats["second_chance_repaired"] == 1
    assert stats["flagged_original"] == 3
    assert stats["second_chance_repair_pct"] == pytest.approx(100 / 3)

    detail = (await client.get("/api/works/w1")).json()
    assert detail["translations"] == stats
