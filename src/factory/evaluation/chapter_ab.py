"""Whole-chapter bench (D-CH1): free-form chapter translation + extraction.

Comparison with the segmented bench (`translator_ab`): **same** production
context (prefix, arc, entities, continuity, scene analysis) and **same**
strategic prompt section, but the chapter is translated **in a single free-text
output** - no imposed segmentation, no JSON schema - and the per-segment
translations are **extracted** afterwards by monotone alignment with m-n
transitions (`alignment`): two paragraphs merged into one translation (2-1) or
the reverse (1-2) are groups, whose source segments are **merged** to form a
1-1 pair.

Measurement discipline: alignment quality (transition types, coverage) is
reported **separately** from translation quality - a bad extraction must never
read as a bad translation. Pairs are labelled and scored as in `translator_ab`
(blind E.6 proxy, blind 0-10 judge), both sides (merged published vs extracted)
**in the same run**.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from factory.config import Settings
from factory.context.alias_index import AliasIndex
from factory.context.assembler import Window
from factory.db import persist
from factory.db.orm import Translation
from factory.evaluation import annotation, proxy_annotation
from factory.evaluation.alignment import (
    MERGE_JOIN,
    AlignmentResult,
    align_paragraphs,
    split_paragraphs,
)
from factory.evaluation.translator_ab import (
    ANNOTATOR_MODEL,
    MAJOR_LABEL,
    load_variant_prompt,
    run_llm_usage,
    score_context_block,
    score_texts,
)
from factory.languages import get_profile
from factory.llm.client import LlmGateway, idempotency_key, prompt_fingerprint
from factory.llm.roles import ModelsConfig
from factory.models.ir import Work
from factory.translation import pipeline as translation_pipeline
from factory.translation import scene as scene_mod
from factory.translation import translator as translator_mod

#: Side suffix in synthetic pair IDs (labelling/scoring).
_PUB_SUFFIX = "|pub"
_CAND_SUFFIX = "|cand"


@dataclass(frozen=True)
class ChapterPair:
    """1-1 pair of an aligned group: merged published vs extracted translation."""

    group_id: str
    source_ids: tuple[str, ...]
    kind: str
    human_published: str
    human_candidate: str
    judge_published: float | None = None
    judge_candidate: float | None = None

    @property
    def published_major(self) -> bool:
        return self.human_published == MAJOR_LABEL

    @property
    def candidate_major(self) -> bool:
        return self.human_candidate == MAJOR_LABEL

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "group_id": self.group_id,
            "source_ids": list(self.source_ids),
            "kind": self.kind,
            "human_published": self.human_published,
            "human_candidate": self.human_candidate,
        }
        if self.judge_published is not None:
            out["judge_published"] = self.judge_published
        if self.judge_candidate is not None:
            out["judge_candidate"] = self.judge_candidate
        return out


@dataclass(frozen=True)
class ChapterReport:
    """Chapter bench result - 1-1 pairs per group, alignment reported apart."""

    translator_model: str
    n: int
    published_majors: int
    candidate_majors: int
    major_improved: int
    major_degraded: int
    published_rejected: int
    candidate_rejected: int
    pairs: tuple[ChapterPair, ...]
    #: Transition types over **all** groups of the translated chapters.
    alignment_kinds: dict[str, int] = field(default_factory=dict)
    #: Transition types over only the groups covering segments of the game.
    alignment_kinds_game: dict[str, int] = field(default_factory=dict)
    source_segments: int = 0
    judge_n: int = 0
    judge_published_mean: float = 0.0
    judge_candidate_mean: float = 0.0
    judge_delta_mean: float = 0.0
    judge_wins: int = 0
    judge_losses: int = 0
    judge_ties: int = 0
    chapter_errors: list[str] = field(default_factory=list)
    config: dict[str, Any] = field(default_factory=dict)
    usage: dict[str, dict[str, Any]] = field(default_factory=dict)

    @classmethod
    def from_pairs(
        cls,
        translator_model: str,
        pairs: tuple[ChapterPair, ...],
        *,
        alignment_kinds: dict[str, int],
        alignment_kinds_game: dict[str, int],
        source_segments: int,
        config: dict[str, Any] | None = None,
        usage: dict[str, dict[str, Any]] | None = None,
        chapter_errors: list[str] | None = None,
    ) -> ChapterReport:
        scored: list[tuple[float, float]] = []
        for p in pairs:
            published_score, candidate_score = p.judge_published, p.judge_candidate
            if published_score is not None and candidate_score is not None:
                scored.append((published_score, candidate_score))
        n_scored = len(scored)
        return cls(
            translator_model=translator_model,
            n=len(pairs),
            published_majors=sum(1 for p in pairs if p.published_major),
            candidate_majors=sum(1 for p in pairs if p.candidate_major),
            major_improved=sum(1 for p in pairs if p.published_major and not p.candidate_major),
            major_degraded=sum(1 for p in pairs if not p.published_major and p.candidate_major),
            published_rejected=sum(1 for p in pairs if p.human_published != "accepted"),
            candidate_rejected=sum(1 for p in pairs if p.human_candidate != "accepted"),
            pairs=pairs,
            alignment_kinds=dict(alignment_kinds),
            alignment_kinds_game=dict(alignment_kinds_game),
            source_segments=source_segments,
            judge_n=n_scored,
            judge_published_mean=(
                sum(p for p, _ in scored) / n_scored if n_scored else 0.0
            ),
            judge_candidate_mean=(
                sum(c for _, c in scored) / n_scored if n_scored else 0.0
            ),
            judge_delta_mean=(
                sum(c - p for p, c in scored) / n_scored if n_scored else 0.0
            ),
            judge_wins=sum(1 for p, c in scored if c > p),
            judge_losses=sum(1 for p, c in scored if c < p),
            judge_ties=sum(1 for p, c in scored if c == p),
            chapter_errors=list(chapter_errors or []),
            config=dict(config or {}),
            usage=dict(usage or {}),
        )

    @property
    def candidate_major_rate(self) -> float:
        return self.candidate_majors / self.n if self.n else 0.0

    @property
    def published_major_rate(self) -> float:
        return self.published_majors / self.n if self.n else 0.0

    @property
    def candidate_rejection_rate(self) -> float:
        return self.candidate_rejected / self.n if self.n else 0.0

    @property
    def published_rejection_rate(self) -> float:
        return self.published_rejected / self.n if self.n else 0.0

    def as_dict(self) -> dict[str, Any]:
        return {
            "translator_model": self.translator_model,
            "n": self.n,
            "published_majors": self.published_majors,
            "candidate_majors": self.candidate_majors,
            "published_major_rate": round(self.published_major_rate, 4),
            "candidate_major_rate": round(self.candidate_major_rate, 4),
            "major_improved": self.major_improved,
            "major_degraded": self.major_degraded,
            "published_rejected": self.published_rejected,
            "candidate_rejected": self.candidate_rejected,
            "published_rejection_rate": round(self.published_rejection_rate, 4),
            "candidate_rejection_rate": round(self.candidate_rejection_rate, 4),
            "judge_n": self.judge_n,
            "judge_published_mean": self.judge_published_mean,
            "judge_candidate_mean": self.judge_candidate_mean,
            "judge_delta_mean": self.judge_delta_mean,
            "judge_wins": self.judge_wins,
            "judge_losses": self.judge_losses,
            "judge_ties": self.judge_ties,
            "alignment_kinds": self.alignment_kinds,
            "alignment_kinds_game": self.alignment_kinds_game,
            "source_segments": self.source_segments,
            "chapter_errors": self.chapter_errors,
            "config": self.config,
            "usage": self.usage,
            "pairs": [p.to_dict() for p in self.pairs],
        }


def build_chapter_messages(
    context: Any,
    scene: Any,
    chapter_prompt: str,
    target_language: str,
) -> list[dict[str, str]]:
    """Messages of the chapter route: full context, **continuous** source.

    Same prefix/context as the segmented route (blocks 0-3 + scene analysis),
    but the source block is not indexed: the model translates a continuous text,
    with no split constraint and no output schema.
    """
    tgt = get_profile(target_language).name
    source_block = "== SOURCE TEXT ==\n" + MERGE_JOIN.join(
        seg.source_text for seg in context.window.segments
    )
    user = (
        f"{context.stable_prefix}\n\n"
        f"{context.blocks[1]}\n\n{context.blocks[2]}\n\n{context.blocks[3]}\n\n"
        f"{scene_mod.scene_to_text(scene)}\n\n"
        f"Output language: {tgt}.\n"
        "Traduis l'intégralité du texte source (SOURCE TEXT block), dans l'ordre, "
        "paragraphe par paragraphe. Réponds UNIQUEMENT avec la traduction."
        f"\n\n{source_block}"
    )
    return [{"role": "system", "content": chapter_prompt}, {"role": "user", "content": user}]


async def run_chapter_ab(
    session: AsyncSession,
    session_factory: async_sessionmaker[AsyncSession],
    work: Work,
    gateway: LlmGateway,
    settings: Settings,
    models: ModelsConfig,
    *,
    translator_model: str,
    game_rows: list[dict[str, Any]],
    chapter_indices: set[int] | None = None,
    concurrency: int = 4,
    prompt_file: str | Path,
    label: str | None = None,
    with_judge_score: bool = False,
) -> ChapterReport:
    """Translate the game's chapters in one go (real route, free output),
    align, then compare per group against the merged published translations.

    `prompt_file` carries the strategy **and** the free-output contract (the
    `__TRANSLATE_CONSTRAINTS__` token is mandatory, F2); the call key is that of
    `translation_key` (prompt fingerprint included): the chapter route never
    shares its calls with the segmented route (invariant 6).
    """
    candidate_cfg = models.get("translator")
    if candidate_cfg.model != translator_model:
        raise ValueError(
            f"le rôle translator du gateway est {candidate_cfg.model!r}, "
            f"pas le candidat {translator_model!r} — config swapé par le CLI ?"
        )
    bible = await persist.load_bible(session, work.id)
    if bible is None:
        raise ValueError(f"bible introuvable pour l'œuvre {work.id}")
    alias_index = AliasIndex([(a.alias_form, a.entity_id) for a in bible.aliases])
    prompt_version = settings.prompts_version
    chapter_prompt = load_variant_prompt(settings.prompts_dir, prompt_version, prompt_file)
    prompt_label = f"lab:{Path(prompt_file).stem}"
    scene_prompt = scene_mod.load_scene_prompt(settings.prompts_dir, prompt_version)
    scene_prompt, chapter_prompt, _j, _r, _c = translation_pipeline._format_prompts(
        scene_prompt, chapter_prompt, "", "", "",
        work.source_language, work.target_language,
    )
    analyst_model = models.get("analyst").spec
    analyst_model_plain = analyst_model

    wanted: dict[int, set[str]] = {}
    for row in game_rows:
        seg_id = str(row["segment_id"])
        chapter_index = int(seg_id.split(".c", 1)[1].split(".", 1)[0])
        wanted.setdefault(chapter_index, set()).add(seg_id)

    seg_types = {
        seg.id: seg.type.value for chapter in work.chapters for seg in chapter.segments
    }
    alignment_kinds: dict[str, int] = {}
    alignment_kinds_game: dict[str, int] = {}
    chapter_errors: list[str] = []
    source_segments = 0
    groups: list[Any] = []
    all_groups_by_chapter: dict[int, list[Any]] = {}
    group_chapter: dict[str, int] = {}
    for chapter in work.chapters:
        if chapter_indices is not None and chapter.index not in chapter_indices:
            continue
        if chapter.index not in wanted:
            continue
        window = Window(
            work_id=work.id, chapter_index=chapter.index, segments=tuple(chapter.segments)
        )
        source_segments += len(window.segments)
        # Production-version context and scene analysis: the chapter route
        # shares these calls with the segmented route (cache replay) - only the
        # translation differs, isolated by the prompt fingerprint.
        context, eff_cfg, _effort = await translation_pipeline._build_window_context(
            session,
            work,
            bible,
            alias_index,
            window,
            translator_cfg=candidate_cfg,
            prompt_version=prompt_version,
            effort_window=window,
        )
        scene = await scene_mod.analyze_scene(
            gateway,
            session,
            context,
            scene_prompt=scene_prompt,
            prompt_version=prompt_version,
            analyst_model=analyst_model,
            analyst_model_plain=analyst_model_plain,
            bible_version=bible.version,
        )
        # The scene analysis logged its `llm_calls` row (flush): committing it
        # before translation frees the SQLite write lock during the translation
        # HTTP call (otherwise `database is locked` for the other writers). The
        # context and the scene stay in memory. A translation failure leaves the
        # scene call committed (partial progress assumed); the resume reuses it
        # through the idempotency cache.
        await session.commit()
        messages = build_chapter_messages(context, scene, chapter_prompt, work.target_language)
        key = translator_mod.translation_key(
            context, analyst_model, eff_cfg.spec, translate_prompt=chapter_prompt
        )
        translated, _call = await gateway.complete_text(
            session=session,
            role="translator",
            messages=messages,
            idempotency_key=key,
            prompt_version=prompt_label,
            temperature=0.2,
            bible_version=bible.version,
        )
        # Log the translation before any analysis: an alignment failure must
        # never roll back the proof of the call (invariant 9).
        await session.commit()
        paragraphs = split_paragraphs(translated)
        if len(paragraphs) < max(1, len(window.segments) // 4):
            # Degenerate output (one fragment for a whole chapter): a targeted
            # retry - different key (invariant 6), never replaying the bad output
            # as is. Still degenerate -> chapter flagged.
            retry_messages = messages + [
                {
                    "role": "user",
                    "content": "Ta réponse précédente ne contenait pas la traduction "
                    "complète du chapitre. Traduis l'intégralité du texte source, "
                    "paragraphe par paragraphe, sans commentaire ni JSON.",
                }
            ]
            translated, _call = await gateway.complete_text(
                session=session,
                role="translator",
                messages=retry_messages,
                idempotency_key=idempotency_key(key, "retry", "completude"),
                prompt_version=prompt_label,
                temperature=0.2,
                bible_version=bible.version,
            )
            await session.commit()
            paragraphs = split_paragraphs(translated)
        if not paragraphs:
            chapter_errors.append(f"chapitre {chapter.index} : traduction vide")
            continue
        try:
            aligned: AlignmentResult = align_paragraphs(
                [(seg.id, seg.source_text) for seg in window.segments],
                paragraphs,
            )
        except ValueError as exc:
            chapter_errors.append(f"chapitre {chapter.index} : {exc}")
            continue
        for kind, count in aligned.kind_counts.items():
            alignment_kinds[kind] = alignment_kinds.get(kind, 0) + count
        all_groups_by_chapter[chapter.index] = list(aligned.groups)
        for group in aligned.groups:
            if not any(sid in wanted[chapter.index] for sid in group.source_ids):
                continue
            groups.append(group)
            group_chapter["+".join(group.source_ids)] = chapter.index
            alignment_kinds_game[group.kind] = (
                alignment_kinds_game.get(group.kind, 0) + 1
            )
    if not groups:
        if chapter_errors:
            return ChapterReport.from_pairs(
                translator_model,
                (),
                alignment_kinds=alignment_kinds,
                alignment_kinds_game=alignment_kinds_game,
                source_segments=source_segments,
                chapter_errors=chapter_errors,
            )
        raise ValueError("aucun segment du jeu n'a pu être aligné (chapitres/filtre)")

    # Release the write lock before the parallel labelling phase (SQLite).
    await session.commit()

    # Neighbors (previous/next group of the chapter, game-excluded groups
    # included) of each game group: the judge context on the published side
    # needs them as much as the candidate side (symmetric blind judge).
    neighbors: dict[str, tuple[Any | None, Any | None]] = {}
    for group in groups:
        gid = "+".join(group.source_ids)
        ch_groups = all_groups_by_chapter.get(group_chapter[gid], [])
        pos = next(i for i, g in enumerate(ch_groups) if "+".join(g.source_ids) == gid)
        neighbors[gid] = (
            ch_groups[pos - 1] if pos > 0 else None,
            ch_groups[pos + 1] if pos < len(ch_groups) - 1 else None,
        )
    needed_ids: set[str] = set()
    for group in groups:
        for g in (group, *neighbors["+".join(group.source_ids)]):
            if g is not None:
                needed_ids.update(g.source_ids)

    async with session_factory() as lookup:
        published_texts = {
            tr.segment_id: tr.texte
            for tr in (
                (
                    await lookup.execute(
                        select(Translation)
                        .where(Translation.segment_id.in_(sorted(needed_ids)))
                        .where(Translation.status.in_(persist.FINAL_STATUSES))
                        .order_by(Translation.segment_id, Translation.id)
                    )
                )
                .scalars()
                .all()
            )
        }

    def _merged_published(group: Any) -> str:
        """Merged published text of a group - `""` unless **complete** coverage:
        a truncated published text against the merged source would read as an
        omission of the published text."""
        if not all(sid in published_texts for sid in group.source_ids):
            return ""
        return MERGE_JOIN.join(published_texts[sid] for sid in group.source_ids)

    rows: list[annotation.SheetRow] = []
    group_ids: list[str] = []
    for group in groups:
        group_id = "+".join(group.source_ids)
        published = _merged_published(group)
        if not published:
            continue
        group_ids.append(group_id)
        split = annotation.split_for(group.source_ids[0])
        segment_type = seg_types.get(group.source_ids[0], "narration")
        rows.append(
            annotation.SheetRow(
                segment_id=group_id + _PUB_SUFFIX,
                split=split,
                segment_type=segment_type,
                source=group.source_text,
                target=published,
            )
        )
        rows.append(
            annotation.SheetRow(
                segment_id=group_id + _CAND_SUFFIX,
                split=split,
                segment_type=segment_type,
                source=group.source_text,
                target=group.target_text,
            )
        )
    if not rows:
        raise ValueError("aucun groupe aligné n'a de traduction publiée à comparer")
    filled = await proxy_annotation.fill_candidates_proxy(
        gateway,
        session_factory,
        rows,
        source_language=work.source_language,
        target_language=work.target_language,
        model=ANNOTATOR_MODEL,
        concurrency=concurrency,
    )
    labels = {row.segment_id: (row.human or "") for row in filled}

    judge_pub: dict[str, float] = {}
    judge_cand: dict[str, float] = {}
    if with_judge_score:
        seg_by_id = {
            seg.id: seg for chapter in work.chapters for seg in chapter.segments
        }

        def _neighbor(
            group_g: Any | None, text_of: Any
        ) -> tuple[str, str] | None:
            if group_g is None:
                return None
            text = text_of(group_g)
            return (group_g.source_text, text) if text else None

        contexts_pub: dict[str, str] = {}
        contexts_cand: dict[str, str] = {}
        pub_items: list[tuple[str, str, str]] = []
        cand_items: list[tuple[str, str, str]] = []
        for group in groups:
            group_id = "+".join(group.source_ids)
            if group_id not in group_ids:
                continue
            ch = group_chapter[group_id]
            prev_g, next_g = neighbors[group_id]
            segs = tuple(seg_by_id[sid] for sid in group.source_ids if sid in seg_by_id)
            pub_text = _merged_published(group)
            if pub_text:
                pub_items.append((group_id + _PUB_SUFFIX, group.source_text, pub_text))
                contexts_pub[group_id + _PUB_SUFFIX] = score_context_block(
                    bible=bible,
                    alias_index=alias_index,
                    work_id=work.id,
                    chapter_index=ch,
                    segments=segs,
                    neighbor_prev=_neighbor(prev_g, _merged_published),
                    neighbor_next=_neighbor(next_g, _merged_published),
                )
            cand_items.append((group_id + _CAND_SUFFIX, group.source_text, group.target_text))
            contexts_cand[group_id + _CAND_SUFFIX] = score_context_block(
                bible=bible,
                alias_index=alias_index,
                work_id=work.id,
                chapter_index=ch,
                segments=segs,
                neighbor_prev=_neighbor(prev_g, lambda g: g.target_text),
                neighbor_next=_neighbor(next_g, lambda g: g.target_text),
            )
        # A single concurrent batch (distinct IDs per side suffix): the scoring
        # phase, the costliest one, respects the declared concurrency.
        scores = await score_texts(
            gateway,
            session_factory,
            pub_items + cand_items,
            source_language=work.source_language,
            target_language=work.target_language,
            concurrency=concurrency,
            contexts={**contexts_pub, **contexts_cand},
        )
        judge_pub = {k: v for k, v in scores.items() if k.endswith(_PUB_SUFFIX)}
        judge_cand = {k: v for k, v in scores.items() if k.endswith(_CAND_SUFFIX)}

    pairs: list[ChapterPair] = []
    for group in groups:
        group_id = "+".join(group.source_ids)
        if group_id not in group_ids:
            continue
        pairs.append(
            ChapterPair(
                group_id=group_id,
                source_ids=group.source_ids,
                kind=group.kind,
                human_published=labels.get(group_id + _PUB_SUFFIX, ""),
                human_candidate=labels.get(group_id + _CAND_SUFFIX, ""),
                judge_published=judge_pub.get(group_id + _PUB_SUFFIX),
                judge_candidate=judge_cand.get(group_id + _CAND_SUFFIX),
            )
        )

    config: dict[str, Any] = {
        "label": label,
        "run_id": gateway.run_id,
        "prompt_file": str(prompt_file),
        "prompt_version": prompt_label,
        "prompt_fingerprint": prompt_fingerprint(chapter_prompt),
        "translator_spec": candidate_cfg.spec,
    }
    usage = await run_llm_usage(session, gateway.run_id)
    return ChapterReport.from_pairs(
        translator_model,
        tuple(pairs),
        alignment_kinds=alignment_kinds,
        alignment_kinds_game=alignment_kinds_game,
        source_segments=source_segments,
        config=config,
        usage=usage,
        chapter_errors=chapter_errors,
    )
