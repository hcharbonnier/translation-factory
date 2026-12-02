"""Dry planning: enumerate production translation windows and eligible SC windows."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import sys
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.engine import make_url

from factory.config import get_settings
from factory.context.alias_index import AliasIndex
from factory.context.assembler import Window
from factory.db import persist
from factory.db.engine import ensure_schema, make_engine, make_session_factory
from factory.db.orm import Translation
from factory.llm.config_store import effective_models, effective_settings
from factory.translation import pipeline as translation_pipeline
from factory.translation import translator as translator_mod

WORKS = ("wpilot", "wwitness")
TARGET = {"wpilot": 20, "wwitness": 8}


def refuse_repository_pilot(db_url: str) -> None:
    """Never read or patch the repository pilot.db: measurement works on a copy."""
    database = make_url(db_url).database
    if not database:
        return
    target = Path(database).resolve()
    repository_pilot = (Path(__file__).resolve().parents[1] / "pilot.db").resolve()
    if target.name.lower() == "pilot.db" or target == repository_pilot:
        raise SystemExit(
            "refusing the repository pilot.db; point FACTORY_DB_URL at the "
            "measurement copy (pilot-run.db)"
        )


async def published_rows(session, segment_ids):
    rows = (
        await session.execute(
            select(Translation)
            .where(Translation.segment_id.in_(segment_ids))
            .where(Translation.status.in_(persist.OPEN_STATUSES))
            .order_by(Translation.segment_id, Translation.attempt, Translation.id)
        )
    ).scalars().all()
    return {r.segment_id: r for r in rows}


async def main() -> None:
    settings = get_settings()
    refuse_repository_pilot(settings.db_url)
    engine = make_engine(settings)
    await ensure_schema(engine)
    sessions = make_session_factory(engine)
    out = {}
    try:
        async with sessions() as session:
            settings = await effective_settings(session, settings)
            models = await effective_models(session)
            for work_id in WORKS:
                work = await persist.load_work(session, work_id)
                if work is None:
                    raise SystemExit(f"missing work {work_id}")
                bible = await persist.load_bible(session, work_id)
                translator_cfg = models.get("translator")
                from factory.llm.config_store import resolve_model_window_limits

                limits = await resolve_model_window_limits(session, translator_cfg)
                rows = []
                for chapter in work.chapters:
                    chapter_window = Window(
                        work_id=work.id,
                        chapter_index=chapter.index,
                        segments=tuple(chapter.segments),
                    )
                    eff_cfg, _ = translation_pipeline.effective_translator(
                        translator_cfg, chapter_window, bible
                    )
                    units = translator_mod.plan_translation_windows(
                        chapter.segments, role=eff_cfg, limits=limits
                    )
                    for unit in units:
                        ids = [s.id for s in unit]
                        pub = await published_rows(session, ids)
                        flagged = [i for i in ids if (pub.get(i) and pub[i].status == "flagged")]
                        rows.append(
                            {
                                "work": work_id,
                                "chapter": chapter.index,
                                "segments": ids,
                                "n": len(ids),
                                "flagged": flagged,
                                "eligible": bool(flagged),
                            }
                        )
                out[work_id] = rows
    finally:
        await engine.dispose()
    for work_id, rows in out.items():
        elig = [r for r in rows if r["eligible"]]
        print(
            f"{work_id}: windows={len(rows)} eligible={len(elig)} "
            f"flagged_segments={sum(len(r['flagged']) for r in elig)}"
        )
        for r in elig:
            digest = hashlib.sha256(
                f"{r['work']}|{r['chapter']:03d}|{r['segments'][0]}".encode()
            ).hexdigest()
            r["digest"] = digest
        sel = sorted(elig, key=lambda r: r["digest"])[: TARGET[work_id]]
        print("  selected (digest order):")
        for r in sorted(sel, key=lambda r: r["digest"]):
            print(
                f"   c{r['chapter']:03d} n={r['n']} flagged={len(r['flagged'])} "
                f"first={r['segments'][0]} digest={r['digest'][:12]}"
            )
        with open(f"artifacts/sc-gate-plan-{work_id}.json", "w", encoding="utf-8") as fh:
            json.dump(
                {
                    "source_db": os.environ.get("FACTORY_DB_URL"),
                    "work": work_id,
                    "policy": "eligible windows (>=1 flagged current segment) sorted by "
                    "sha256(work|chapter|first_segment), first N",
                    "target": TARGET[work_id],
                    "eligible_total": len(elig),
                    "selected": [
                        {
                            "chapter": r["chapter"],
                            "segments": r["segments"],
                            "flagged": r["flagged"],
                            "digest": r["digest"],
                        }
                        for r in sorted(sel, key=lambda r: r["digest"])
                    ],
                },
                fh,
                ensure_ascii=True,
                indent=2,
            )


if __name__ == "__main__":
    asyncio.run(main())
