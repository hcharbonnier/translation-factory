"""Tests de l'échantillonnage du guide de style (R15) et de ses clés (invariant 6)."""

from __future__ import annotations

import json
from pathlib import Path

from sqlalchemy.ext.asyncio import AsyncSession

from factory.models.ir import Work
from factory.models.prepass import ChapterExtraction
from factory.prepass import style_guide as style_mod
from tests.helpers import build_stub_gateway, make_transport


def _extraction(dominant: str, summary: str) -> ChapterExtraction:
    return ChapterExtraction.model_validate(
        {
            "entities": [],
            "relations": [],
            "facts": [],
            "address_forms": [],
            "register": {"dominant": dominant},
            "summary": summary,
            "risks": [],
        }
    )


def _extractions(n: int) -> dict[int, ChapterExtraction]:
    registers = ("formal", "familiar", "martial")
    return {i: _extraction(registers[i % 3], f"résumé {i}") for i in range(1, n + 1)}


# --- R15 : échantillon stratifié et réparti -----------------------------------


def test_sample_chapters_spreads_across_work() -> None:
    """Pas seulement les 3 premiers chapitres : début, milieu et fin sont couverts."""
    picked = style_mod.sample_chapters(_extractions(30))
    assert 1 in picked, "le début de l'œuvre est échantillonné"
    assert 30 in picked, "la fin de l'œuvre est échantillonné"
    assert any(10 <= idx <= 20 for idx in picked), "le milieu de l'œuvre est échantillonné"
    assert len(picked) > 3, "plus que les 3 extraits historiques"


def test_sample_chapters_is_stratified_and_capped() -> None:
    extractions = _extractions(30)
    picked = style_mod.sample_chapters(extractions, limit=6)
    assert len(picked) <= 6
    assert picked == sorted(picked), "ordre croissant (déterminisme)"
    seen_registers = {extractions[i].register_info.dominant for i in picked}
    assert len(seen_registers) == 3, "chaque registre dominant est représenté"


def test_sample_chapters_is_deterministic() -> None:
    extractions = _extractions(25)
    assert style_mod.sample_chapters(extractions) == style_mod.sample_chapters(extractions)


def test_sample_chapters_empty() -> None:
    assert style_mod.sample_chapters({}) == []


def test_build_style_messages_uses_sample() -> None:
    work = Work(id="w1", title="T")
    messages = style_mod.build_style_messages(work, _extractions(30))
    user = messages[1]["content"]
    assert "Chapitre 30" in user or "Chapitre 29" in user
    assert user.count("Chapitre") > 3


# --- invariant 6 : le format d'entrée entre dans la clé ------------------------


async def test_style_guide_key_covers_input_version(
    session: AsyncSession, tmp_path: Path, monkeypatch
) -> None:
    """Changer l'échantillonnage re-rédige le guide (jamais servi du cache)."""
    payload = json.dumps(
        {
            "voice": "v",
            "tense": "t",
            "register_by_scene": {"dialogue": "vivant"},
            "chengyu": "",
            "poetry": "",
            "onomatopoeia": "",
            "system_messages": "",
        }
    )
    calls = 0

    def handler(model: str, body: dict) -> str:
        nonlocal calls
        calls += 1
        return payload

    gateway = build_stub_gateway(session, make_transport(handler), tmp_path)
    from factory.db.orm import Work as WorkRow

    session.add(WorkRow(id="w1", title="T", source_language="zh-s", target_language="fr"))
    await session.flush()
    work = Work(id="w1", title="T")
    extractions = _extractions(6)
    await style_mod.build_style_guide(
        gateway, session, work, extractions, prompt_version="v1", model="m/a"
    )
    await style_mod.build_style_guide(
        gateway, session, work, extractions, prompt_version="v1", model="m/a"
    )
    assert calls == 1, "même format d'entrée → cache d'idempotence"
    monkeypatch.setattr(style_mod, "STYLE_INPUT_VERSION", style_mod.STYLE_INPUT_VERSION + 1)
    await style_mod.build_style_guide(
        gateway, session, work, extractions, prompt_version="v1", model="m/a"
    )
    assert calls == 2, "format d'entrée différent → nouvel appel (invariant 6)"


# --- D-6 : extraits source stratifiés et libellés neutres --------------------


def test_source_excerpts_carry_segment_id_and_are_capped() -> None:
    """D-6 : 3–6 extraits source stratifiés, datés par `segment_id`."""
    from factory.models.ir import Chapter, Segment

    def chapter(index: int) -> Chapter:
        segments = [
            Segment(
                id=f"w1.c{index:04d}.p00001",
                chapter_index=index,
                index=1,
                source_text=f"texte représentatif du chapitre {index}",
                source_hash="h",
                char_count=32,
            )
        ]
        return Chapter(index=index, char_count=32, segments=segments)

    work = Work(id="w1", title="T", chapters=[chapter(i) for i in range(1, 31)])
    extractions = _extractions(30)
    excerpts = style_mod.source_excerpts(work, extractions)
    assert 3 <= len(excerpts) <= 6
    assert all(line.startswith("[w1.c") for line in excerpts), "segment_id daté"
    assert excerpts == style_mod.source_excerpts(work, extractions), "déterministe"


def test_build_style_messages_include_source_excerpts() -> None:
    """D-6 : les extraits source s'ajoutent aux résumés échantillonnés."""
    from factory.models.ir import Chapter, Segment

    segment = Segment(
        id="w1.c0001.p00001",
        chapter_index=1,
        index=1,
        source_text="黛玉 revint au manoir.",
        source_hash="h",
        char_count=12,
    )
    work = Work(
        id="w1",
        title="T",
        chapters=[Chapter(index=1, char_count=12, segments=[segment])],
    )
    messages = style_mod.build_style_messages(work, _extractions(6))
    user = messages[1]["content"]
    assert "Extraits source (segment_id)" in user
    assert "[w1.c0001.p00001]" in user


def test_system_prompt_is_neutral_and_names_new_fields() -> None:
    """D-6 : rendu neutre — pas de règle linguistique en dur, champs nommés."""
    prompt = style_mod.build_system_prompt("zh-s", "fr")
    assert "chengyu" not in prompt, "libellé zh-specific levé"
    assert "idioms_fixed_expressions" in prompt
    assert "address_and_names" in prompt
