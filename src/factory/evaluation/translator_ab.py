"""Banc A/B de traducteurs (30/10, opérateur) : même source, deux modèles, même proxy.

Le rôle `translator` est le **pivot** (AGENTS.md) : changer son modèle invalide
tout le corpus — la bascule se décide donc sur données, jamais sur prospectus.
Chaque segment du jeu annoté est re-traduit par le candidat via la **route
réelle** (`analyze_scene` + `translate_window`, contexte de fenêtre de
production, clés d'idempotence spécifiques au candidat — aucune ligne publiée
n'est touchée, aucune entrée de cache historique polluée), puis étiqueté par le
proxy D-P2 (grille E.6, `fill_sheet_proxy`) **à l'aveugle** comme le jeu.

Le rapport compare **par segment** l'étiquette du candidat à celle de la
traduction publiée (mêmes segments, mêmes strates) : taux de refus respectifs,
table appariée, désaccord. Rejouable sans coût (clés dédiées `ab-…` rejouées
du cache d'idempotence). Ne conclut que sur les segments du jeu présentés —
jamais d'extrapolation au corpus entier.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from factory.config import Settings
from factory.context.alias_index import AliasIndex
from factory.context.assembler import Window
from factory.db import persist
from factory.evaluation import annotation, proxy_annotation
from factory.llm.client import LlmGateway
from factory.llm.roles import ModelsConfig
from factory.models.ir import Work
from factory.translation import pipeline as translation_pipeline
from factory.translation import scene as scene_mod
from factory.translation import translator as translator_mod

#: Rôle programmatique de l'annotateur proxy (D-P2/D-J4, E.17.4 quater).
ANNOTATOR_MODEL = "anthropic/claude-sonnet-5.5"


@dataclass(frozen=True)
class AbPair:
    """Paire appariée : même segment, deux traductions, deux étiquettes proxy."""

    segment_id: str
    human_published: str
    human_candidate: str
    candidate_rejected: bool
    published_rejected: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "segment_id": self.segment_id,
            "human_published": self.human_published,
            "human_candidate": self.human_candidate,
        }


@dataclass(frozen=True)
class AbReport:
    """Résultat du banc A/B — comparaison appariée sur les segments du jeu."""

    translator_model: str
    n: int
    published_rejected: int
    candidate_rejected: int
    improved: int  # publiée refusée, candidate acceptée
    degraded: int  # publiée acceptée, candidate refusée
    pairs: tuple[AbPair, ...]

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
            "published_rejection_rate": round(self.published_rejection_rate, 4),
            "candidate_rejection_rate": round(self.candidate_rejection_rate, 4),
            "improved": self.improved,
            "degraded": self.degraded,
            "pairs": [p.to_dict() for p in self.pairs],
        }


def game_rows_from_jsonl(paths: list[str]) -> list[dict[str, Any]]:
    """Lignes du jeu annoté (une par segment) : segment_id, human, notes."""
    import json

    rows: list[dict[str, Any]] = []
    for path in paths:
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                if line.strip():
                    rows.append(json.loads(line))
    return rows


async def run_translator_ab(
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
) -> AbReport:
    """Traduit les segments du jeu avec le candidat (route réelle) et les fait
    étiqueter par le proxy ; compare par segment à l'étiquette publiée.

    Le candidat est le rôle `translator` du **gateway** (D-M17 : le routage est
    par rôle, jamais de bascule silencieuse) — le config passé par le CLI porte
    déjà le candidat ; `translator_model` ne sert qu'au rapport et à la garde.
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
    scene_prompt, translate_prompt, _j, _r, _c = translation_pipeline._format_prompts(
        scene_mod.load_scene_prompt(settings.prompts_dir, prompt_version),
        translator_mod.load_translate_prompt(settings.prompts_dir, prompt_version),
        "",
        "",
        "",
        work.source_language,
        work.target_language,
    )
    analyst_model = models.get("analyst").spec
    analyst_model_plain = analyst_model  # repli identique : la clé du candidat est neuve
    wanted: dict[int, set[str]] = {}
    for row in game_rows:
        seg_id = str(row["segment_id"])
        chapter_index = int(seg_id.split(".c", 1)[1].split(".", 1)[0])
        wanted.setdefault(chapter_index, set()).add(seg_id)
    candidate_texts: dict[str, str] = {}
    for chapter in work.chapters:
        if chapter_indices is not None and chapter.index not in chapter_indices:
            continue
        if chapter.index not in wanted:
            continue
        window = Window(
            work_id=work.id, chapter_index=chapter.index, segments=tuple(chapter.segments)
        )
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
        texts = await translator_mod.translate_window(
            gateway,
            session,
            context,
            scene,
            translate_prompt=translate_prompt,
            prompt_version=prompt_version,
            analyst_model=analyst_model,
            translator_model=eff_cfg.spec,
            target_language=work.target_language,
            bible_version=bible.version,
        )
        for seg_id in wanted[chapter.index]:
            if seg_id in texts:
                candidate_texts[seg_id] = texts[seg_id]
    # Libère le verrou d'écriture de la session externe **avant** la phase
    # d'étiquetage parallèle (SQLite : un writer non committé bloque les
    # autres — « database is locked » après le délai d'attente) : les journaux
    # des appels candidat sont persistés ici, les sessions de l'annotateur
    # écrivent ensuite chacune la leur.
    await session.commit()
    # Feuille du candidat, étiquetée par le proxy comme le jeu (D-P2).
    seg_types = {
        seg.id: seg.type.value for chapter in work.chapters for seg in chapter.segments
    }
    seg_sources = {
        seg.id: seg.source_text for chapter in work.chapters for seg in chapter.segments
    }
    sheet = [
        annotation.SheetRow(
            segment_id=row["segment_id"],
            split=annotation.split_for(str(row["segment_id"])),
            segment_type=seg_types.get(str(row["segment_id"]), "narration"),
            source=seg_sources.get(str(row["segment_id"]), ""),
            target=candidate_texts[str(row["segment_id"])],
        )
        for row in game_rows
        if str(row["segment_id"]) in candidate_texts
    ]
    if not sheet:
        raise ValueError("aucun segment du jeu n'a pu être traduit (chapitres/filtre)")
    filled = await proxy_annotation.fill_candidates_proxy(
        gateway,
        session_factory,
        sheet,
        source_language=work.source_language,
        target_language=work.target_language,
        model=ANNOTATOR_MODEL,
        concurrency=concurrency,
    )
    candidate_labels = {row.segment_id: (row.human or "") for row in filled}
    pairs: list[AbPair] = []
    for row in game_rows:
        seg_id = str(row["segment_id"])
        if seg_id not in candidate_labels:
            continue
        published = str(row.get("human") or "")
        candidate = candidate_labels[seg_id]
        pairs.append(
            AbPair(
                segment_id=seg_id,
                human_published=published,
                human_candidate=candidate,
                published_rejected=published != "accepted",
                candidate_rejected=candidate != "accepted",
            )
        )
    return AbReport(
        translator_model=translator_model,
        n=len(pairs),
        published_rejected=sum(1 for p in pairs if p.published_rejected),
        candidate_rejected=sum(1 for p in pairs if p.candidate_rejected),
        improved=sum(1 for p in pairs if p.published_rejected and not p.candidate_rejected),
        degraded=sum(1 for p in pairs if not p.published_rejected and p.candidate_rejected),
        pairs=tuple(pairs),
    )
