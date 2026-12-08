"""S12.1 : contexte de serie dans l'extraction (lecture a travers, jamais copie).

Couvre les profils `sequel` / `same_universe` / `prequel`, la degradation
« resume de l'oeuvre de reference absent », l'invalidation par version de
prompt / empreinte de prompt / version de resume, et l'absence d'effet sur les
prompts de traduction.
"""

from __future__ import annotations

import json
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from factory.config import Settings
from factory.db.orm import LlmCall
from factory.db.orm import Summary as SummaryRow
from factory.db.orm import Work as WorkRow
from factory.db.orm import WorkRelation as WorkRelationRow
from factory.llm.client import idempotency_key, prompt_fingerprint
from factory.models.ir import Chapter, Segment, SegmentType, chapter_hash, source_hash
from factory.models.ir import Work as WorkIR
from factory.models.relations import RelationKind
from factory.prepass import map as map_mod
from tests.helpers import build_stub_gateway, make_transport

REPO_ROOT = Path(__file__).resolve().parents[2]
PROMPTS_DIR = REPO_ROOT / "prompts"

PARENT = "w0"
CHILD = "w1"
PARENT_SUMMARY = "Tome 1 : Lin Daiyu entre a Luoyang et rejoint la secte Qingyun."


def _settings() -> Settings:
    return Settings(prompts_dir=PROMPTS_DIR, artifacts_dir=REPO_ROOT / "artifacts")


def _series(kind: RelationKind = RelationKind.SEQUEL, version: int = 1) -> map_mod.SeriesContext:
    return map_mod.SeriesContext(
        ref_id=PARENT,
        version=version,
        kind=kind,
        text=PARENT_SUMMARY,
    )


def _chapter(index: int = 1) -> Chapter:
    text = "Lin Daiyu revient a Luoyang."
    segment = Segment(
        id=f"{CHILD}.c{index:04d}.p00001",
        chapter_index=index,
        index=1,
        source_text=text,
        source_hash=source_hash(text),
        char_count=len(text),
        type=SegmentType.NARRATION,
    )
    return Chapter(index=index, char_count=len(text), segments=[segment])


def _work() -> WorkIR:
    return WorkIR(id=CHILD, title="Tome 2", source_language="zh-s", target_language="fr")


# --- Prompt : bloc de lecture a travers ---------------------------------------


def test_sequel_prompt_injects_summary_as_read_only_context() -> None:
    text = map_mod.load_extract_prompt(PROMPTS_DIR, map_mod.EXTRACT_PROMPT_VERSION)
    assert text is not None
    prompt = map_mod.format_extract_prompt(text, "zh-s", "fr", series_context=_series(RelationKind.SEQUEL))
    assert "__PRIOR_SERIES_CONTEXT__" not in prompt
    assert "RESUME DE L'OEUVRE PRECEDENTE" in prompt
    assert PARENT_SUMMARY in prompt
    assert "lecture seule" in prompt


def test_same_universe_prompt_uses_universe_label() -> None:
    text = map_mod.load_extract_prompt(PROMPTS_DIR, map_mod.EXTRACT_PROMPT_VERSION)
    assert text is not None
    prompt = map_mod.format_extract_prompt(
        text, "zh-s", "fr", series_context=_series(RelationKind.SAME_UNIVERSE)
    )
    assert "CONTEXTE DU MEME UNIVERS" in prompt
    assert "RESUME DE L'OEUVRE PRECEDENTE" not in prompt


def test_no_series_leaves_no_series_section() -> None:
    text = map_mod.load_extract_prompt(PROMPTS_DIR, map_mod.EXTRACT_PROMPT_VERSION)
    assert text is not None
    prompt = map_mod.format_extract_prompt(text, "zh-s", "fr", series_context=None)
    assert "__PRIOR_SERIES_CONTEXT__" not in prompt
    assert "Contexte de serie" not in prompt


def test_series_summary_is_truncated_by_head() -> None:
    long_text = "Debut lointain. " * 500 + "Etat final du tome."
    series = map_mod.SeriesContext(ref_id=PARENT, version=1, kind=RelationKind.SEQUEL, text=long_text)
    block = map_mod._series_context_block(series)
    assert "Etat final du tome." in block
    assert len(block) < len(long_text)


def test_system_prompt_for_v6_contains_series_context() -> None:
    prompt = map_mod.system_prompt_for(
        PROMPTS_DIR,
        map_mod.EXTRACT_PROMPT_VERSION,
        "zh-s",
        "fr",
        series_context=_series(),
    )
    assert "extracteur" in prompt
    assert PARENT_SUMMARY in prompt


def test_series_context_appended_when_prompt_has_no_placeholder() -> None:
    """Robustesse : un prompt anterieur (sans placeholder) ne perd pas la serie."""
    legacy = (PROMPTS_DIR / "v5" / "extract.md").read_text(encoding="utf-8")
    prompt = map_mod.format_extract_prompt(legacy, "zh-s", "fr", series_context=_series())
    assert PARENT_SUMMARY in prompt


# --- Cle d'idempotence : IDs/versions, jamais de texte brut -------------------


def test_map_key_changes_with_series_and_version() -> None:
    work, chapter = _work(), _chapter()
    base = map_mod._map_key(work, chapter, "v5", "m/x", system_prompt="P")
    with_series = map_mod._map_key(work, chapter, "v6", "m/x", system_prompt="P", series=_series())
    assert base != with_series
    assert with_series == map_mod._map_key(work, chapter, "v6", "m/x", system_prompt="P", series=_series())
    assert with_series != map_mod._map_key(
        work, chapter, "v6", "m/x", system_prompt="P", series=_series(version=2)
    )
    assert with_series != map_mod._map_key(
        work,
        chapter,
        "v6",
        "m/x",
        system_prompt="P",
        series=_series(RelationKind.SAME_UNIVERSE),
    )
    # Aucun texte brut du resume dans la cle : uniquement un digest.
    assert PARENT_SUMMARY not in with_series


def test_map_key_non_series_is_unchanged() -> None:
    """Hors serie, la cle reste exactement celle d'avant S12.1 (aucun rejeu)."""
    work, chapter = _work(), _chapter()
    expected = idempotency_key(
        "map",
        work.id,
        f"c{chapter.index:04d}",
        chapter_hash(chapter),
        f"in{map_mod.MAP_INPUT_VERSION}",
        "v5",
        "m/x",
        prompt_fingerprint("P"),
    )
    assert map_mod._map_key(work, chapter, "v5", "m/x", system_prompt="P") == expected


def test_prompt_fingerprint_covers_series_text() -> None:
    text = map_mod.load_extract_prompt(PROMPTS_DIR, map_mod.EXTRACT_PROMPT_VERSION)
    assert text is not None
    first = map_mod.format_extract_prompt(text, "zh-s", "fr", series_context=_series())
    other = map_mod.format_extract_prompt(
        text,
        "zh-s",
        "fr",
        series_context=map_mod.SeriesContext(
            ref_id=PARENT, version=1, kind=RelationKind.SEQUEL, text="autre resume"
        ),
    )
    assert prompt_fingerprint(first) != prompt_fingerprint(other)


# --- Lecture a travers en base ------------------------------------------------


async def _seed_relation(
    session: AsyncSession,
    kind: RelationKind,
    *,
    parent_summary: str | None = PARENT_SUMMARY,
) -> None:
    session.add(WorkRow(id=PARENT, title="Tome 1", source_language="zh-s", target_language="fr"))
    session.add(WorkRow(id=CHILD, title="Tome 2", source_language="zh-s", target_language="fr"))
    await session.flush()
    if parent_summary is not None:
        session.add(SummaryRow(work_id=PARENT, scope="work", ref_id=PARENT, text=parent_summary, version=1))
    session.add(WorkRelationRow(work_id=CHILD, related_work_id=PARENT, kind=kind.value))
    await session.flush()


async def test_load_series_context_sequel(session: AsyncSession) -> None:
    await _seed_relation(session, RelationKind.SEQUEL)
    state = await map_mod.load_series_context(session, CHILD)
    assert state.missing_related_work_id is None
    assert state.context is not None
    assert state.context.ref_id == PARENT
    assert state.context.version == 1
    assert state.context.kind is RelationKind.SEQUEL
    assert state.context.text == PARENT_SUMMARY


async def test_load_series_context_same_universe(session: AsyncSession) -> None:
    await _seed_relation(session, RelationKind.SAME_UNIVERSE)
    state = await map_mod.load_series_context(session, CHILD)
    assert state.context is not None
    assert state.context.kind is RelationKind.SAME_UNIVERSE


async def test_load_series_context_prequel_serves_no_summary(session: AsyncSession) -> None:
    await _seed_relation(session, RelationKind.PREQUEL)
    state = await map_mod.load_series_context(session, CHILD)
    assert state.context is None
    assert state.missing_related_work_id is None, "prequelle : resume anachronique, pas une degradation"


async def test_prequel_does_not_enter_idempotency_key(session: AsyncSession) -> None:
    await _seed_relation(session, RelationKind.PREQUEL)
    state = await map_mod.load_series_context(session, CHILD)
    work, chapter = _work(), _chapter()
    plain = map_mod._map_key(work, chapter, "v5", "m/x", system_prompt="P")
    prequel = map_mod._map_key(
        work, chapter, "v5", "m/x", system_prompt="P", series=state.context
    )
    assert prequel == plain, "prequelle : aucun contexte, aucune invalidation de cle"


async def test_load_series_context_missing_parent_summary_is_visible(session: AsyncSession) -> None:
    await _seed_relation(session, RelationKind.SEQUEL, parent_summary=None)
    state = await map_mod.load_series_context(session, CHILD)
    assert state.context is None
    assert state.missing_related_work_id == PARENT
    assert state.degradation == "absent"


async def test_load_series_context_empty_summary_is_degraded(session: AsyncSession) -> None:
    await _seed_relation(session, RelationKind.SEQUEL, parent_summary="  \n\t ")
    state = await map_mod.load_series_context(session, CHILD)
    assert state.context is None, "un resume vide n'est pas un contexte exploitable"
    assert state.missing_related_work_id == PARENT
    assert state.degradation == "empty"


async def test_load_series_context_uses_latest_summary_version(session: AsyncSession) -> None:
    await _seed_relation(session, RelationKind.SEQUEL)
    session.add(SummaryRow(work_id=PARENT, scope="work", ref_id=PARENT, text="Resume v2.", version=2))
    await session.flush()
    state = await map_mod.load_series_context(session, CHILD)
    assert state.context is not None
    assert state.context.version == 2, "une version plus recente n'est jamais ignoree (stale)"
    assert state.context.text == "Resume v2."


async def test_load_series_context_prequel_plus_same_universe(session: AsyncSession) -> None:
    other = "w0b"
    session.add(WorkRow(id=PARENT, title="T1", source_language="zh-s", target_language="fr"))
    session.add(WorkRow(id=other, title="T2", source_language="zh-s", target_language="fr"))
    session.add(WorkRow(id=CHILD, title="T3", source_language="zh-s", target_language="fr"))
    await session.flush()
    session.add(SummaryRow(work_id=PARENT, scope="work", ref_id=PARENT, text="prequel", version=1))
    session.add(SummaryRow(work_id=other, scope="work", ref_id=other, text="univers", version=1))
    session.add(WorkRelationRow(work_id=CHILD, related_work_id=PARENT, kind=RelationKind.PREQUEL.value))
    session.add(WorkRelationRow(work_id=CHILD, related_work_id=other, kind=RelationKind.SAME_UNIVERSE.value))
    await session.flush()
    state = await map_mod.load_series_context(session, CHILD)
    assert state.context is not None
    assert state.context.ref_id == other
    assert state.context.kind is RelationKind.SAME_UNIVERSE, "prequelle ignoree, same_universe retenu"


async def test_load_series_context_does_not_copy_summary(session: AsyncSession) -> None:
    await _seed_relation(session, RelationKind.SEQUEL)
    await map_mod.load_series_context(session, CHILD)
    child_rows = (
        (await session.execute(select(SummaryRow).where(SummaryRow.work_id == CHILD))).scalars().all()
    )
    parent_rows = (
        (await session.execute(select(SummaryRow).where(SummaryRow.work_id == PARENT))).scalars().all()
    )
    assert child_rows == [], "lecture a travers : aucun resume copie dans l'oeuvre enfant"
    assert len(parent_rows) == 1 and parent_rows[0].text == PARENT_SUMMARY


# --- Map : le prompt effectif et la provenance suivent la serie ----------------


async def _run_map_chapter(
    session: AsyncSession,
    tmp_path: Path,
    *,
    series: map_mod.SeriesContext | None,
    version: str,
) -> tuple[str, str | None]:
    captured: dict[str, str] = {}

    def handler(model: str, body: dict) -> str:
        system = body["messages"][0]["content"]
        captured["system"] = system
        assert "extracteur" in system
        return json.dumps(
            {
                "entities": [],
                "register": {"dominant": "mixed", "notes": ""},
                "summary": "Resume du chapitre.",
                "risks": [],
            },
            ensure_ascii=False,
        )

    gateway = build_stub_gateway(session, make_transport(handler), tmp_path / "art", run_id="series-map")
    chapter = _chapter()
    await map_mod.map_chapter(
        gateway,
        session,
        _work(),
        chapter,
        prompt_version=version,
        model="m/x",
        system_prompt=map_mod.system_prompt_for(PROMPTS_DIR, version, "zh-s", "fr", series_context=series),
        series=series,
    )
    await session.flush()
    summaries = (await session.execute(select(SummaryRow).where(SummaryRow.work_id == CHILD))).scalars().all()
    assert summaries, "le resume de chapitre est stocke"
    row = (await session.execute(select(LlmCall))).scalars().first()
    return captured["system"], (row.prompt_version if row is not None else None)


async def test_map_chapter_uses_v6_and_series_prompt(session: AsyncSession, tmp_path: Path) -> None:
    await _seed_relation(session, RelationKind.SEQUEL)
    system, prompt_version = await _run_map_chapter(
        session, tmp_path, series=_series(), version=map_mod.EXTRACT_PROMPT_VERSION
    )
    assert PARENT_SUMMARY in system
    assert prompt_version == map_mod.EXTRACT_PROMPT_VERSION


async def test_map_chapter_non_series_keeps_base_prompt_version(
    session: AsyncSession, tmp_path: Path
) -> None:
    session.add(WorkRow(id=CHILD, title="T2", source_language="zh-s", target_language="fr"))
    await session.flush()
    base = _settings().prompts_version
    system, prompt_version = await _run_map_chapter(session, tmp_path, series=None, version=base)
    assert prompt_version == base, "hors serie : aucun label v6 ne fuit dans les appels"
    assert PARENT_SUMMARY not in system
    assert "Contexte de serie" not in system


# --- Prompts de traduction inchanges ------------------------------------------


def test_translation_prompt_version_is_untouched() -> None:
    settings = _settings()
    assert settings.prompts_version != map_mod.EXTRACT_PROMPT_VERSION
    assert not (PROMPTS_DIR / map_mod.EXTRACT_PROMPT_VERSION / "translate.md").exists(), (
        "la nouvelle version est dediee a l'extraction : aucun prompt de traduction n'y est cree"
    )
    assert (PROMPTS_DIR / settings.prompts_version / "translate.md").exists()


def test_manifest_records_series_context_and_fingerprint() -> None:
    from factory.prepass.pipeline import _manifest_fields
    from tests.helpers import default_models

    settings = _settings()
    models = default_models()
    work = _work()
    plain = _manifest_fields(models, settings, 1, work, settings.prompts_version)
    config = plain["config"]
    assert "extract_prompt_version" not in config
    assert "series_context" not in config
    assert "series_degradation" not in config
    assert "extract_prompt_fingerprint" not in config

    series = _manifest_fields(
        models,
        settings,
        1,
        work,
        map_mod.EXTRACT_PROMPT_VERSION,
        series_state=map_mod.SeriesContextState(context=_series(RelationKind.SAME_UNIVERSE, version=3)),
        extract_prompt_fingerprint="fp-123",
    )
    config = series["config"]
    assert config["extract_prompt_version"] == map_mod.EXTRACT_PROMPT_VERSION
    assert config["series_context"] == {
        "ref_id": PARENT,
        "version": 3,
        "kind": RelationKind.SAME_UNIVERSE.value,
    }
    assert config["extract_prompt_fingerprint"] == "fp-123"

    degraded = _manifest_fields(
        models,
        settings,
        1,
        work,
        settings.prompts_version,
        series_state=map_mod.SeriesContextState(missing_related_work_id=PARENT, degradation="empty"),
    )
    assert degraded["config"]["series_degradation"] == {
        "related_work_id": PARENT,
        "reason": "empty",
    }
