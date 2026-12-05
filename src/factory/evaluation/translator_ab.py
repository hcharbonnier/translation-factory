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

import asyncio
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from factory.config import Settings
from factory.context.alias_index import AliasIndex
from factory.context.assembler import Window
from factory.db import persist
from factory.db.orm import LlmCall, Translation
from factory.evaluation import annotation, proxy_annotation
from factory.languages import get_profile
from factory.llm.client import LlmGateway, idempotency_key, prompt_fingerprint
from factory.llm.parallel import optional_semaphore
from factory.llm.roles import ModelsConfig, RoleConfig, without_thinking
from factory.models.ir import Work
from factory.translation import pipeline as translation_pipeline
from factory.translation import scene as scene_mod
from factory.translation import translator as translator_mod

#: Rôle programmatique de l'annotateur proxy (D-P2/D-J4, E.17.4 quater).
ANNOTATOR_MODEL = "anthropic/claude-sonnet-5.5"

#: Étiquette « majeur » de la barre D-J8 (`repair` vs `accepted`) : l'axe de
#: qualité du banc — le refus E.6 sature et ne mesure rien (handover §7).
MAJOR_LABEL = "repair"


@dataclass(frozen=True)
class AbPair:
    """Paire appariée : même segment, deux traductions, deux étiquettes proxy.

    `judge_*` (optionnel) : notes 0-10 du juge, en relecture aveugle — indicateur
    continu **exploratoire** (le critère de décision pré-enregistré reste la
    barre majeure, D-J8).
    """

    segment_id: str
    human_published: str
    human_candidate: str
    candidate_rejected: bool
    published_rejected: bool
    judge_published: float | None = None
    judge_candidate: float | None = None

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "segment_id": self.segment_id,
            "human_published": self.human_published,
            "human_candidate": self.human_candidate,
        }
        if self.judge_published is not None:
            out["judge_published"] = self.judge_published
        if self.judge_candidate is not None:
            out["judge_candidate"] = self.judge_candidate
        return out


@dataclass(frozen=True)
class AbReport:
    """Résultat du banc A/B — comparaison appariée sur les segments du jeu.

    Deux barres, jamais confondues (D-J8, handover §6-§7) : la **majeure**
    (`repair` vs `accepted`, l'axe de qualité) et le refus E.6 (`!= accepted`,
    saturant, informatif). `usage` agrège `llm_calls` par rôle pour le `run_id`
    du banc (attribution de coût par config, pleine précision).
    """

    translator_model: str
    n: int
    published_rejected: int
    candidate_rejected: int
    improved: int  # publiée refusée E.6, candidate acceptée
    degraded: int  # publiée acceptée, candidate refusée E.6
    pairs: tuple[AbPair, ...]
    published_majors: int = 0
    candidate_majors: int = 0
    major_improved: int = 0  # publiée majeure, candidate sans majeur
    major_degraded: int = 0  # publiée sans majeur, candidate majeure
    config: dict[str, Any] = field(default_factory=dict)
    usage: dict[str, dict[str, Any]] = field(default_factory=dict)
    # Notation continue du juge (0-10, aveugle) — exploratoire, jamais décisif.
    judge_n: int = 0
    judge_published_mean: float = 0.0
    judge_candidate_mean: float = 0.0
    judge_delta_mean: float = 0.0
    judge_wins: int = 0  # candidat mieux noté que publié
    judge_losses: int = 0
    judge_ties: int = 0

    @classmethod
    def from_pairs(
        cls,
        translator_model: str,
        pairs: tuple[AbPair, ...],
        *,
        config: dict[str, Any] | None = None,
        usage: dict[str, dict[str, Any]] | None = None,
    ) -> AbReport:
        def _major(label: str) -> bool:
            return label == MAJOR_LABEL

        scored: list[tuple[float, float]] = []
        for p in pairs:
            published_score, candidate_score = p.judge_published, p.judge_candidate
            if published_score is not None and candidate_score is not None:
                scored.append((published_score, candidate_score))
        n_scored = len(scored)
        return cls(
            translator_model=translator_model,
            n=len(pairs),
            published_rejected=sum(1 for p in pairs if p.published_rejected),
            candidate_rejected=sum(1 for p in pairs if p.candidate_rejected),
            improved=sum(1 for p in pairs if p.published_rejected and not p.candidate_rejected),
            degraded=sum(1 for p in pairs if not p.published_rejected and p.candidate_rejected),
            pairs=pairs,
            published_majors=sum(1 for p in pairs if _major(p.human_published)),
            candidate_majors=sum(1 for p in pairs if _major(p.human_candidate)),
            major_improved=sum(
                1 for p in pairs if _major(p.human_published) and not _major(p.human_candidate)
            ),
            major_degraded=sum(
                1 for p in pairs if not _major(p.human_published) and _major(p.human_candidate)
            ),
            config=dict(config or {}),
            usage=dict(usage or {}),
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
        )

    @property
    def candidate_rejection_rate(self) -> float:
        return self.candidate_rejected / self.n if self.n else 0.0

    @property
    def published_rejection_rate(self) -> float:
        return self.published_rejected / self.n if self.n else 0.0

    @property
    def published_major_rate(self) -> float:
        return self.published_majors / self.n if self.n else 0.0

    @property
    def candidate_major_rate(self) -> float:
        return self.candidate_majors / self.n if self.n else 0.0

    def as_dict(self) -> dict[str, Any]:
        return {
            "translator_model": self.translator_model,
            "n": self.n,
            "published_rejection_rate": round(self.published_rejection_rate, 4),
            "candidate_rejection_rate": round(self.candidate_rejection_rate, 4),
            "improved": self.improved,
            "degraded": self.degraded,
            "published_majors": self.published_majors,
            "candidate_majors": self.candidate_majors,
            "published_major_rate": round(self.published_major_rate, 4),
            "candidate_major_rate": round(self.candidate_major_rate, 4),
            "major_improved": self.major_improved,
            "major_degraded": self.major_degraded,
            "judge_n": self.judge_n,
            "judge_published_mean": self.judge_published_mean,
            "judge_candidate_mean": self.judge_candidate_mean,
            "judge_delta_mean": self.judge_delta_mean,
            "judge_wins": self.judge_wins,
            "judge_losses": self.judge_losses,
            "judge_ties": self.judge_ties,
            "config": self.config,
            "usage": self.usage,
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


def load_variant_prompt(
    prompts_dir: str | Path, prompt_version: str, prompt_file: str | Path
) -> str:
    """Variante de campagne hors `prompts/{version}/` (handover §6.1).

    Le jeton `__TRANSLATE_CONSTRAINTS__` est **obligatoire** (F2 : la comparaison
    varie la stratégie, jamais les contraintes) ; il est développé avec le
    fragment de la version de production. Retourne le prompt avant placeholders
    de langue — `_format_prompts` les applique ensuite, comme en production.
    """
    path = Path(prompt_file)
    text = path.read_text(encoding="utf-8")
    if translator_mod.CONSTRAINTS_TOKEN not in text:
        raise ValueError(
            f"{path} : jeton {translator_mod.CONSTRAINTS_TOKEN} absent — un variant de "
            "campagne porte toujours le fragment partagé de contraintes (F2)"
        )
    return translator_mod.expand_constraints(text, prompts_dir, prompt_version)


def candidate_translator_config(
    base: RoleConfig, model: str, thinking: bool | None
) -> RoleConfig:
    """Config du rôle `translator` pour un candidat (D-M17 : le candidat **est** le rôle).

    `thinking` force la bascule : `True` (pensée active, leviers du rôle
    conservés), `False` (kill-switch — `without_thinking` retire aussi
    effort/budget, la combinaison `thinking: false` + levier est refusée par la
    validation de configuration), `None` (réglage du rôle tel quel). Le `spec`
    change avec `thinking` : les clés d'idempotence des configs on/off sont
    distinctes (invariant 6).
    """
    if thinking is None:
        return replace(base, model=model)
    if thinking:
        return replace(base, model=model, thinking=True)
    return replace(without_thinking(base), model=model)


async def run_llm_usage(
    session: AsyncSession, run_id: str | None
) -> dict[str, dict[str, Any]]:
    """Usage `llm_calls` du run, par rôle — coût attribuable par config (§6.3).

    Stockage pleine précision (`Float` IEEE754, aucun arrondi) : seuls les
    affichages arrondissent (6 décimales, handover §5.5). Les appels rejoués du
    cache ne journalisent aucune nouvelle ligne : les totaux d'une config sont
    stables entre re-runs.
    """
    if not run_id:
        return {}
    rows = (
        await session.execute(
            select(
                LlmCall.role,
                func.count(LlmCall.id),
                func.sum(LlmCall.input_tokens),
                func.sum(LlmCall.output_tokens),
                func.sum(LlmCall.reasoning_tokens),
                func.sum(LlmCall.cost_usd),
            )
            .where(LlmCall.run_id == run_id)
            .group_by(LlmCall.role)
        )
    ).all()
    return {
        str(role): {
            "calls": int(n),
            "input_tokens": int(inp or 0),
            "output_tokens": int(out or 0),
            "reasoning_tokens": int(reasoning or 0),
            "cost_usd": float(cost or 0.0),
        }
        for role, n, inp, out, reasoning, cost in rows
    }


#: Étiquette de version du prompt de notation (journal `llm_calls`, invariant 9).
SCORE_VERSION = "ab-judge-score-v2"

#: Notation continue 0-10 du juge — relecture **aveugle** : aucune étiquette ni
#: confiance machine, aucune mention de config. La **matière littéraire** est
#: fournie comme au juge de production (D-J) : décisions de bible des entités
#: présentes + voisinage (segment précédent/suivant avec sa traduction) — sans
#: elle, ni les écarts de terminologie ni les ruptures de registre local ne sont
#: visibles. Barème ancré pour des notes comparables entre appels. Indicateur
#: exploratoire : le critère de décision pré-enregistré reste la barre majeure
#: (D-J8).
SCORE_SYSTEM_PROMPT = """Tu es un expert en traduction littéraire, en évaluation \
AVEUGLE. On te donne un segment SOURCE et sa TRADUCTION, pour la paire de langues \
indiquée, et éventuellement un contexte de référence (décisions de bible, extraits \
voisins). Aucun verdict automatique ne t'est fourni et tu ne dois en présumer \
aucun : juge uniquement ce que tu lis. Le contexte éclaire le sens et la \
terminologie ; **seuls la SOURCE et sa TRADUCTION sont notés** — les extraits \
voisins ne sont pas notés, ils servent à juger la cohérence et le registre.

Note la qualité de la traduction sur une échelle entière de 0 à 10 :
- 10 : publiable en l'état, aucune retouche nécessaire ;
- 8–9 : défauts mineurs de formulation, sens et style intacts ;
- 6–7 : défauts réels mais locaux (maladresse, registre, ponctuation), sens intact ;
- 4–5 : au moins un défaut majeur (sens altéré, omission, ajout, terminologie \
fausse), traduction globalement exploitable ;
- 2–3 : défauts majeurs nombreux ou sens fragilisé dans une part importante ;
- 0–1 : sens détruit, non exploitable.

`score` : la note entière. `justification` : une phrase courte en français, ou null.
Réponds UNIQUEMENT avec le JSON du schéma demandé, sans commentaire.
"""


class JudgeScore(BaseModel):
    """Sortie structurée de la notation continue (0-10) par segment."""

    score: int = Field(ge=0, le=10)
    justification: str | None = None


def build_score_messages(
    source: str,
    target: str,
    source_language: str,
    target_language: str,
    *,
    context_block: str = "",
) -> list[dict[str, str]]:
    """Messages du juge : la paire de langues, source et traduction — rien d'autre.

    Même discipline aveugle que la feuille proxy : aucune étiquette, aucune
    confiance, aucune mention de config ne doit atteindre le juge. `context_block`
    (optionnel) porte la matière littéraire légitime — décisions de bible et
    voisinage (`score_context_block`) — jamais des verdicts.
    """
    src = get_profile(source_language).name
    tgt = get_profile(target_language).name
    system = f"Langue source : {src}. Langue cible : {tgt}.\n\n{SCORE_SYSTEM_PROMPT}"
    prefix = f"{context_block}\n\n" if context_block else ""
    user = f"{prefix}== SOURCE ==\n{source}\n\n== TRADUCTION ==\n{target}"
    return [{"role": "system", "content": system}, {"role": "user", "content": user}]


def score_context_block(
    *,
    bible: Any,
    alias_index: AliasIndex,
    work_id: str,
    chapter_index: int,
    segments: tuple[Any, ...],
    neighbor_prev: tuple[str, str] | None = None,
    neighbor_next: tuple[str, str] | None = None,
) -> str:
    """Contexte littéraire du juge : décisions de bible + voisinage noté à part.

    Le bloc d'entités est **le même** que celui du traducteur (décisions à date,
    matrice d'appel, risques) — le juge de production le reçoit aussi (B-7) et
    son axe `terminology` en dépend. Le voisinage (segment précédent/suivant,
    source **et** traduction du côté évalué) éclaire cohérence et registre ; il
    est marqué « ne pas noter » dans le prompt de notation.
    """
    from factory.context import assembler

    window = Window(
        work_id=work_id, chapter_index=chapter_index, segments=tuple(segments)
    )
    present = assembler._present_entities_at_date(alias_index, window, bible)
    relations = assembler._relations_a_date(bible, set(present), chapter_index)
    risks = assembler.window_risk_notes(window, bible)
    parts: list[str] = []
    entities_block = assembler._block_entities(bible, present, chapter_index, relations, risks)
    if entities_block:
        parts.append(entities_block)
    if neighbor_prev is not None or neighbor_next is not None:
        lines = ["== CONTEXTE VOISIN (pour évaluer, ne pas noter) =="]
        if neighbor_prev is not None:
            lines.append(f"[précédent]\n{neighbor_prev[0]}\n{neighbor_prev[1]}")
        if neighbor_next is not None:
            lines.append(f"[suivant]\n{neighbor_next[0]}\n{neighbor_next[1]}")
        parts.append("\n".join(lines))
    return "\n\n".join(parts)


async def score_texts(
    gateway: LlmGateway,
    session_factory: async_sessionmaker[AsyncSession],
    items: list[tuple[str, str, str]],
    *,
    source_language: str,
    target_language: str,
    concurrency: int = 4,
    contexts: dict[str, str] | None = None,
) -> dict[str, float]:
    """Note 0-10 (rôle `judge`, aveugle) par `(segment_id, source, texte)` — idempotent.

    La clé porte l'ID de segment, l'**empreinte du texte noté**, celle du
    `context_block` (bible + voisinage), le spec du juge et celle du prompt
    (invariant 6) : re-noter un même texte dans le même contexte est gratuit,
    deux textes ou deux contextes différents ne partagent jamais leur note. Le
    routage est par rôle (D-M17) : le modèle est celui du rôle `judge` du
    gateway, jamais un swap.
    """
    if not items:
        return {}
    judge_spec = gateway.models.get("judge").spec
    fingerprint = prompt_fingerprint(SCORE_SYSTEM_PROMPT)
    sem = optional_semaphore(concurrency)

    async def _one(segment_id: str, source: str, text: str) -> tuple[str, float]:
        context_block = (contexts or {}).get(segment_id, "")
        async with sem, session_factory() as call_session:
            result, _call = await gateway.complete(
                session=call_session,
                role="judge",
                messages=build_score_messages(
                    source, text, source_language, target_language,
                    context_block=context_block,
                ),
                schema=JudgeScore,
                idempotency_key=idempotency_key(
                    "ab-judge-score",
                    segment_id,
                    prompt_fingerprint(text),
                    judge_spec,
                    source_language,
                    target_language,
                    fingerprint,
                    prompt_fingerprint(context_block) if context_block else "ctx:none",
                ),
                prompt_version=SCORE_VERSION,
                temperature=0.0,
            )
            await call_session.commit()
        return segment_id, float(result.score)

    outcomes = await asyncio.gather(
        *(_one(*item) for item in items), return_exceptions=True
    )
    scores: dict[str, float] = {}
    errors: list[str] = []
    for outcome in outcomes:
        if isinstance(outcome, BaseException):
            if not isinstance(outcome, Exception):
                raise outcome
            errors.append(str(outcome))
        else:
            scores[outcome[0]] = outcome[1]
    if errors:
        raise RuntimeError(
            f"{len(errors)} segment(s) non notés sur {len(items)} "
            f"({len(scores)} notés ; les appels réussis sont repris par le cache "
            "d'idempotence au prochain passage) : " + " ; ".join(errors[:5])
        )
    return scores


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
    prompt_file: str | Path | None = None,
    label: str | None = None,
    with_judge_score: bool = False,
) -> AbReport:
    """Traduit les segments du jeu avec le candidat (route réelle) et les fait
    étiqueter par le proxy ; compare par segment à l'étiquette publiée.

    Le candidat est le rôle `translator` du **gateway** (D-M17 : le routage est
    par rôle, jamais de bascule silencieuse) — le config passé par le CLI porte
    déjà le candidat ; `translator_model` ne sert qu'au rapport et à la garde.

    `prompt_file` (handover §6.1) : variante de campagne hors `prompts/{version}/`
    (jeton `__TRANSLATE_CONSTRAINTS__` obligatoire), journalisée en
    `lab:<fichier>` — sauf ce prompt, tout est identique à la route de
    production. `label` identifie la config dans `config`/le rapport ; le coût
    s'attribue par `run_id` du gateway (`ab-<label>`, §6.3). `with_judge_score`
    ajoute la notation continue 0-10 du juge (aveugle, appariée publiée/candidat)
    — indicateur exploratoire sous la barre majeure.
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
    if prompt_file is not None:
        translate_prompt_text = load_variant_prompt(
            settings.prompts_dir, prompt_version, prompt_file
        )
        translate_prompt_label = f"lab:{Path(prompt_file).stem}"
    else:
        translate_prompt_text = translator_mod.load_translate_prompt(
            settings.prompts_dir, prompt_version
        )
        translate_prompt_label = prompt_version
    scene_prompt, translate_prompt, _j, _r, _c = translation_pipeline._format_prompts(
        scene_mod.load_scene_prompt(settings.prompts_dir, prompt_version),
        translate_prompt_text,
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
    window_texts: dict[str, str] = {}  # traductions de toutes les fenêtres (voisinage)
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
        # L'analyse de scene a journalise sa ligne `llm_calls` (flush). La
        # committer avant l'appel de traduction libere le verrou d'ecriture
        # SQLite pendant cet appel HTTP (sinon `database is locked` pour les
        # autres ecrivains). Le contexte et la scene sont en memoire.
        await session.commit()
        texts = await translator_mod.translate_window(
            gateway,
            session,
            context,
            scene,
            translate_prompt=translate_prompt,
            prompt_version=translate_prompt_label,
            analyst_model=analyst_model,
            translator_model=eff_cfg.spec,
            target_language=work.target_language,
            bible_version=bible.version,
        )
        # Commit par chapitre : la traduction du chapitre est acquise avant le
        # chapitre suivant. Une panne laisse les chapitres deja traduits
        # committes (progression partielle documentee) ; la reprise reutilise
        # leurs appels via le cache d'idempotence, sans re-generation.
        await session.commit()
        window_texts.update(texts)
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
    judge_scores_pub: dict[str, float] = {}
    judge_scores_cand: dict[str, float] = {}
    if with_judge_score:
        seg_by_id = {
            seg.id: seg for chapter in work.chapters for seg in chapter.segments
        }
        order = {
            chapter.index: [seg.id for seg in chapter.segments]
            for chapter in work.chapters
        }
        chapter_of = {
            seg.id: chapter.index for chapter in work.chapters for seg in chapter.segments
        }
        neighbor_ids: set[str] = set()
        for seg_id in candidate_labels:
            ids = order.get(chapter_of.get(seg_id, -1), [])
            if seg_id not in ids:
                continue
            pos = ids.index(seg_id)
            if pos > 0:
                neighbor_ids.add(ids[pos - 1])
            if pos < len(ids) - 1:
                neighbor_ids.add(ids[pos + 1])
        async with session_factory() as lookup:
            published_texts = {
                tr.segment_id: tr.texte
                for tr in (
                    (
                        await lookup.execute(
                            select(Translation)
                            .where(
                                Translation.segment_id.in_(
                                    list(candidate_labels) + list(neighbor_ids)
                                )
                            )
                            .where(Translation.status.in_(persist.FINAL_STATUSES))
                            .order_by(Translation.segment_id, Translation.id)
                        )
                    )
                    .scalars()
                    .all()
                )
            }

        def _context_for(seg_id: str, translations: dict[str, str]) -> str:
            seg = seg_by_id.get(seg_id)
            if seg is None:
                return ""
            ch = chapter_of[seg_id]
            ids = order[ch]
            pos = ids.index(seg_id)
            prev = next_ = None
            if pos > 0 and translations.get(ids[pos - 1]):
                prev = (seg_by_id[ids[pos - 1]].source_text, translations[ids[pos - 1]])
            if pos < len(ids) - 1 and translations.get(ids[pos + 1]):
                next_ = (seg_by_id[ids[pos + 1]].source_text, translations[ids[pos + 1]])
            return score_context_block(
                bible=bible,
                alias_index=alias_index,
                work_id=work.id,
                chapter_index=ch,
                segments=(seg,),
                neighbor_prev=prev,
                neighbor_next=next_,
            )

        contexts_pub = {
            seg_id: _context_for(seg_id, published_texts) for seg_id in candidate_labels
        }
        contexts_cand = {
            seg_id: _context_for(seg_id, window_texts) for seg_id in candidate_labels
        }
        # Les deux côtés partagent les IDs de segment : deux lots indépendants,
        # lancés ensemble, la concurrence déclarée étant répartie entre eux.
        # 0 = illimité : les deux côtés le restent.
        side_concurrency = 0 if concurrency <= 0 else max(1, (concurrency + 1) // 2)
        judge_scores_pub, judge_scores_cand = await asyncio.gather(
            score_texts(
                gateway,
                session_factory,
                [
                    (seg_id, seg_sources.get(seg_id, ""), text)
                    for seg_id, text in published_texts.items()
                    if seg_id in candidate_labels
                ],
                source_language=work.source_language,
                target_language=work.target_language,
                concurrency=side_concurrency,
                contexts=contexts_pub,
            ),
            score_texts(
                gateway,
                session_factory,
                [
                    (seg_id, seg_sources.get(seg_id, ""), candidate_texts[seg_id])
                    for seg_id in candidate_labels
                    if seg_id in candidate_texts
                ],
                source_language=work.source_language,
                target_language=work.target_language,
                concurrency=side_concurrency,
                contexts=contexts_cand,
            ),
        )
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
                judge_published=judge_scores_pub.get(seg_id),
                judge_candidate=judge_scores_cand.get(seg_id),
            )
        )
    config: dict[str, Any] = {
        "label": label,
        "run_id": gateway.run_id,
        "prompt_file": str(prompt_file) if prompt_file is not None else None,
        "prompt_version": translate_prompt_label,
        "prompt_fingerprint": prompt_fingerprint(translate_prompt),
        "translator_spec": candidate_cfg.spec,
    }
    usage = await run_llm_usage(session, gateway.run_id)
    return AbReport.from_pairs(translator_model, tuple(pairs), config=config, usage=usage)
