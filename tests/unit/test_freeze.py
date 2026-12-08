"""Tests du gel de bible (F.2) : journal append-only des manifests de run."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from factory.config import Settings
from factory.db.orm import Entity, Run, StyleGuide, TermDecision
from factory.db.orm import Work as WorkRow
from factory.llm.roles import ModelWindowLimits
from factory.models.ir import Work
from factory.prepass.pipeline import _bible_version, _freeze
from tests.helpers import default_models

REPO_ROOT = Path(__file__).resolve().parents[2]


def _settings() -> Settings:
    return Settings(prompts_dir=REPO_ROOT / "prompts", artifacts_dir=REPO_ROOT / "artifacts")


async def _seed_work(session: AsyncSession) -> None:
    """Ligne `works` (FK d'`entities`) — comme après ingestion en prod."""
    session.add(WorkRow(id="w1", title="T", source_language="zh-s", target_language="fr"))
    await session.flush()


async def test_freeze_writes_single_entry(session: AsyncSession) -> None:
    work = Work(id="w1", title="T")
    version, entry_id = await _freeze(
        session, work, _settings(), default_models(), "prepass-w1", _settings().prompts_version
    )
    await session.commit()
    assert version == 0, "aucune décision ni guide : version calculée 0"
    assert entry_id == "prepass-w1#1"
    runs = (await session.execute(select(Run))).scalars().all()
    assert len(runs) == 1
    assert runs[0].status == "frozen"
    assert runs[0].finished_at is not None


async def test_freeze_idempotent_same_manifest(session: AsyncSession) -> None:
    """Même manifeste → la même entrée est réutilisée (aucun doublon)."""
    work = Work(id="w1", title="T")
    _v1, e1 = await _freeze(
        session, work, _settings(), default_models(), "prepass-w1", _settings().prompts_version
    )
    _v2, e2 = await _freeze(
        session, work, _settings(), default_models(), "prepass-w1", _settings().prompts_version
    )
    await session.commit()
    assert e1 == e2
    runs = (await session.execute(select(Run))).scalars().all()
    assert len(runs) == 1, "re-jeu à manifeste identique : pas de doublon"


async def test_freeze_legacy_manifest_without_window_limits_is_idempotent(
    session: AsyncSession,
) -> None:
    """L'ajout de métadonnées au schéma ne crée pas de doublon au déploiement."""
    work = Work(id="w1", title="T")
    _v1, entry_id = await _freeze(
        session, work, _settings(), default_models(), "prepass-w1", _settings().prompts_version
    )
    row = await session.get(Run, entry_id)
    assert row is not None
    row.models = {
        role: {key: value for key, value in cfg.items() if key != "window_limits"}
        for role, cfg in row.models.items()
    }
    await session.flush()

    models = replace(
        default_models(),
        window_limits={"judge": ModelWindowLimits(context_window=65_536)},
    )
    _v2, replayed_id = await _freeze(
        session, work, _settings(), models, "prepass-w1", _settings().prompts_version
    )
    await session.commit()
    assert replayed_id == entry_id
    runs = (await session.execute(select(Run))).scalars().all()
    assert len(runs) == 1, "un manifeste historique reste identique après l'ajout du champ"


async def test_freeze_appends_on_manifest_change(session: AsyncSession) -> None:
    """Manifeste différent → entrée ajoutée, jamais d'écrasement (invariant 9)."""
    work = Work(id="w1", title="T")
    _v1, e1 = await _freeze(
        session, work, _settings(), default_models(), "prepass-w1", _settings().prompts_version
    )
    models2 = default_models()
    object.__setattr__(models2.roles["translator"], "model", "anthropic/claude-opus-4-2")
    _v2, e2 = await _freeze(session, work, _settings(), models2, "prepass-w1", _settings().prompts_version)
    await session.commit()
    assert e1 != e2
    assert e2 == "prepass-w1#2"
    runs = (await session.execute(select(Run).order_by(Run.id))).scalars().all()
    assert [r.id for r in runs] == ["prepass-w1#1", "prepass-w1#2"]
    # L'historique est conservé : le premier manifeste n'est pas écrasé.
    assert runs[0].models["translator"]["model"] == "anthropic/claude-opus-4-1"
    assert runs[1].models["translator"]["model"] == "anthropic/claude-opus-4-2"


async def test_freeze_manifest_is_not_upserted(session: AsyncSession) -> None:
    """Trois configs → trois entrées ; aucune mise à jour d'une entrée existante."""
    work = Work(id="w1", title="T")
    for label in ("a", "b", "c"):
        models = default_models()
        object.__setattr__(models.roles["translator"], "model", f"m/{label}")
        await _freeze(session, work, _settings(), models, "prepass-w1", _settings().prompts_version)
    await session.commit()
    runs = (await session.execute(select(Run).order_by(Run.id))).scalars().all()
    assert [r.id for r in runs] == ["prepass-w1#1", "prepass-w1#2", "prepass-w1#3"]
    assert [r.models["translator"]["model"] for r in runs] == ["m/a", "m/b", "m/c"]


async def test_bible_version_computed_from_data(session: AsyncSession) -> None:
    """La version du manifeste est calculée, pas codée en dur (invariant 6)."""
    await _seed_work(session)
    session.add(Entity(id="w1.e1", work_id="w1", type="character", canonical_form="甲"))
    session.add(
        TermDecision(entity_id="w1.e1", target_form="Jia", strategie="s", justification="j", version=1)
    )
    session.add(
        TermDecision(entity_id="w1.e1", target_form="Jia2", strategie="s", justification="j", version=2)
    )
    session.add(StyleGuide(work_id="w1", version=1, content={"voice": "x"}))
    await session.flush()
    assert await _bible_version(session, "w1") == 2, "max(décisions, guide)"


async def test_freeze_uses_computed_bible_version(session: AsyncSession) -> None:
    await _seed_work(session)
    session.add(Entity(id="w1.e1", work_id="w1", type="character", canonical_form="甲"))
    session.add(
        TermDecision(entity_id="w1.e1", target_form="Jia", strategie="s", justification="j", version=3)
    )
    await session.flush()
    work = Work(id="w1", title="T")
    version, _entry = await _freeze(
        session, work, _settings(), default_models(), "prepass-w1", _settings().prompts_version
    )
    await session.commit()
    assert version == 3
    runs = (await session.execute(select(Run))).scalars().all()
    assert runs[0].bible_version == 3


async def test_freeze_entry_id_never_reuses_suffix(session: AsyncSession) -> None:
    """La numérotation reprend au suffixe max + 1 (jamais de collision PK après un trou)."""
    session.add(Run(id="prepass-w1#1"))
    session.add(Run(id="prepass-w1#4"))
    await session.flush()
    work = Work(id="w1", title="T")
    _version, entry_id = await _freeze(
        session, work, _settings(), default_models(), "prepass-w1", _settings().prompts_version
    )
    await session.commit()
    assert entry_id == "prepass-w1#5"


async def test_bible_version_includes_fact_versions(session: AsyncSession) -> None:
    """Un fait enrichi fait bouger la version de bible (invalidation, invariant 6)."""
    from factory.db.orm import CharacterFact

    await _seed_work(session)
    session.add(Entity(id="w1.e1", work_id="w1", type="character", canonical_form="甲"))
    await session.flush()
    session.add(
        TermDecision(entity_id="w1.e1", target_form="Jia", strategie="s", justification="j", version=1)
    )
    session.add(CharacterFact(entity_id="w1.e1", fact="a", revealed_at_chapter=1, version=1))
    await session.flush()
    assert await _bible_version(session, "w1") == 1
    session.add(CharacterFact(entity_id="w1.e1", fact="b", revealed_at_chapter=2, version=2))
    await session.flush()
    assert await _bible_version(session, "w1") == 2
