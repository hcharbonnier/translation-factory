"""Audit de dérive stylistique (G-2).

Deux étages, complémentaires :

1. **Déterministe** (`chapter_style_metrics` / `detect_style_drift`) : métriques
   par chapitre puis par arc — longueur moyenne de phrase, part de dialogue,
   ratio cible/source, richesse lexicale, densité de ponctuation — comparées
   arc à arc par un z-score **borné** (|z| ≤ 3). Aucun LLM, aucun texte brut
   dans les clés ; les seuils sont pré-enregistrés (plan §6.3).
2. **LLM échantillonné** (`audit_style_llm`, rôle `analyst`) : aux frontières
   d'arcs (fin de l'arc N-1, début de l'arc N) et avec le guide de style, un
   verdict de ton/registre. Les frontières sont échantillonnées et bornées
   (`style_audit_max_pairs`) ; la clé d'idempotence porte l'empreinte du prompt,
   le guide de style et les IDs/hashes des extraits (invariant 6).

Les signalements sont des `AuditFinding(kind="style_drift")` **`warning`**
(G-4) : une dérive est un signal d'arc à instruire (guide de style, décision
éditoriale), pas un défaut de segment à re-traduire automatiquement.
"""

from __future__ import annotations

import json
import math
import re
import statistics
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from factory.audit.findings import AuditFinding
from factory.config import Settings
from factory.languages import LanguageProfile, get_profile
from factory.llm.client import LlmGateway, idempotency_key, prompt_fingerprint
from factory.models.bible import Bible
from factory.models.ir import Chapter, Work
from factory.orchestration.progress import counter, progress_event

ProgressFn = Callable[[dict[str, Any]], Awaitable[None]]

STYLE_AUDIT_PROMPT_FILE = "style_audit.md"

# --- Seuils pré-enregistrés (plan §6.3, G-2, 06/11) -------------------------
#: z-score borné au-delà duquel un arc dérive (≈ 1 % sous normalité).
STYLE_DRIFT_Z = 2.5
#: Nombre minimal d'arcs mesurés pour qu'une dispersion soit interprétable.
STYLE_DRIFT_MIN_ARCS = 3
#: Frontières d'arcs auditées par le LLM (échantillonnage déterministe).
STYLE_AUDIT_MAX_PAIRS = 8
#: Segments de chaque côté d'une frontière (fin N-1 / début N).
STYLE_AUDIT_SEGMENTS = 3
#: Longueur minimale (caractères cibles) de chaque extrait pour être jugé.
STYLE_AUDIT_MIN_CHARS = 200

METRIC_LABELS: dict[str, str] = {
    "mean_sentence_tokens": "longueur de phrase",
    "dialogue_share": "part de dialogue",
    "ratio": "ratio cible/source",
    "lexical_richness": "richesse lexicale",
    "punctuation_per_100": "densité de ponctuation",
}
METRICS: tuple[str, ...] = tuple(METRIC_LABELS)

#: Types de segments traduits (miroir de `arc_audit.TRANSLATED_TYPES` ; défini
#: ici pour que `style.py` ne dépende pas de l'audit qui l'importe).
STYLE_SEGMENT_TYPES = frozenset({"dialogue", "narration", "poem", "system", "title"})

_WORD_RE = re.compile(r"[^\W_]+(?:['’\-][^\W_]+)*", re.UNICODE)
_CHAR_RE = re.compile(r"[^\W_]", re.UNICODE)
_SPACED_SENTENCE_RE = re.compile(r"(?<=[.!?…])\s+|\n+")
_CJK_SENTENCE_RE = re.compile(r"[。！？…]+|\n+")
#: Ponctuation de rythme (l'apostrophe d'élision n'en est pas une).
_PUNCT_RE = re.compile(r"[.,;:!?…。，；：！？·—–]")


def tokenize(text: str, profile: LanguageProfile) -> list[str]:
    """Unités lexicales : mots pour une langue espacée, caractères sinon.

    L'unité est **propre à la cible** et stable à l'intérieur d'une œuvre : un
    z-score ne compare jamais des mots latins à des caractères CJK.
    """
    if profile.space_aware:
        return _WORD_RE.findall(text)
    return _CHAR_RE.findall(text)


def split_sentences(text: str, profile: LanguageProfile) -> list[str]:
    """Découpage de phrase **grossier** (métrique de rythme, pas de linguistique)."""
    pattern = _SPACED_SENTENCE_RE if profile.space_aware else _CJK_SENTENCE_RE
    return [part.strip() for part in pattern.split(text) if part.strip()]


@dataclass(frozen=True)
class StyleMetrics:
    """Compteurs bruts d'un chapitre ou d'un arc (fusionnables)."""

    sentences: int = 0
    tokens: int = 0
    dialogue_chars: int = 0
    target_chars: int = 0
    source_chars: int = 0
    punctuation: int = 0
    types: frozenset[str] = frozenset()

    @property
    def mean_sentence_tokens(self) -> float:
        return self.tokens / self.sentences if self.sentences else 0.0

    @property
    def dialogue_share(self) -> float:
        return self.dialogue_chars / self.target_chars if self.target_chars else 0.0

    @property
    def ratio(self) -> float:
        return self.target_chars / self.source_chars if self.source_chars else 0.0

    @property
    def lexical_richness(self) -> float:
        """Richesse de Herdan (`types / √tokens`) : peu sensible à la longueur."""
        return len(self.types) / math.sqrt(self.tokens) if self.tokens else 0.0

    @property
    def punctuation_per_100(self) -> float:
        return self.punctuation / self.tokens * 100.0 if self.tokens else 0.0

    def values(self) -> dict[str, float]:
        return {name: getattr(self, name) for name in METRICS}

    def merge(self, other: StyleMetrics) -> StyleMetrics:
        return StyleMetrics(
            sentences=self.sentences + other.sentences,
            tokens=self.tokens + other.tokens,
            dialogue_chars=self.dialogue_chars + other.dialogue_chars,
            target_chars=self.target_chars + other.target_chars,
            source_chars=self.source_chars + other.source_chars,
            punctuation=self.punctuation + other.punctuation,
            types=self.types | other.types,
        )

    @property
    def measured(self) -> bool:
        return self.target_chars > 0 and self.tokens > 0


EMPTY_METRICS = StyleMetrics()


def chapter_style_metrics(
    segments: Sequence[Any],
    translations: Mapping[str, str],
    profile: LanguageProfile,
) -> StyleMetrics:
    """Métriques d'un chapitre, sur les seuls segments **traduits** et traduisibles.

    `segments` accepte les lignes ORM (`Segment`) comme les objets de l'IR :
    seuls `id`, `index`, `type` et `source_text` sont lus.
    """
    metrics = EMPTY_METRICS
    types: set[str] = set()
    for seg in sorted(segments, key=lambda item: item.index):
        if seg.type not in STYLE_SEGMENT_TYPES:
            continue
        text = translations.get(seg.id)
        if text is None or not text.strip():
            continue
        tokens = tokenize(text, profile)
        metrics = StyleMetrics(
            sentences=metrics.sentences + len(split_sentences(text, profile)),
            tokens=metrics.tokens + len(tokens),
            dialogue_chars=metrics.dialogue_chars
            + (len(text) if seg.type == "dialogue" else 0),
            target_chars=metrics.target_chars + len(text),
            source_chars=metrics.source_chars + len(seg.source_text),
            punctuation=metrics.punctuation + len(_PUNCT_RE.findall(text)),
            types=metrics.types,
        )
        types.update(token.lower() for token in tokens)
    return StyleMetrics(
        sentences=metrics.sentences,
        tokens=metrics.tokens,
        dialogue_chars=metrics.dialogue_chars,
        target_chars=metrics.target_chars,
        source_chars=metrics.source_chars,
        punctuation=metrics.punctuation,
        types=frozenset(types),
    )


@dataclass(frozen=True)
class ArcStyle:
    """Métriques agrégées d'un arc (index éditorial de l'arc)."""

    index: int
    name: str | None
    metrics: StyleMetrics


def detect_style_drift(
    arcs: Sequence[ArcStyle],
    *,
    z_threshold: float = STYLE_DRIFT_Z,
    min_arcs: int = STYLE_DRIFT_MIN_ARCS,
) -> dict[int, dict[str, float]]:
    """z-scores **bornés** (|z| ≤ 3) par arc et par métrique.

    Renvoie `{index_arc: {métrique: z}}` pour les seules métriques dont
    |z| dépasse `z_threshold`. Moins de `min_arcs` arcs mesurés, ou dispersion
    nulle (σ = 0) : aucun verdict — on ne compare pas du bruit.
    """
    measured = [arc for arc in arcs if arc.metrics.measured]
    if len(measured) < min_arcs:
        return {}
    drifts: dict[int, dict[str, float]] = {}
    for name in METRICS:
        values = [arc.metrics.values()[name] for arc in measured]
        mean = statistics.fmean(values)
        spread = statistics.pstdev(values)
        if spread < 1e-9:
            continue
        for arc, value in zip(measured, values, strict=True):
            z = max(-3.0, min(3.0, (value - mean) / spread))
            if abs(z) > z_threshold:
                drifts.setdefault(arc.index, {})[name] = z
    return drifts


def style_drift_findings(drifts: Mapping[int, Mapping[str, float]]) -> list[AuditFinding]:
    """Un signalement `style_drift` par arc, métriques triées (déterministe)."""
    findings: list[AuditFinding] = []
    for arc_index in sorted(drifts):
        parts = [
            f"{METRIC_LABELS[name]} {z:+.2f}σ"
            for name, z in sorted(drifts[arc_index].items())
        ]
        findings.append(
            AuditFinding(
                kind="style_drift",
                entity_id=None,
                segment_id=None,
                details=f"arc {arc_index} : " + " ; ".join(parts),
            )
        )
    return findings


# --- Audit LLM échantillonné -------------------------------------------------

DEFAULT_STYLE_AUDIT_PROMPT = (
    "Tu es un analyste stylistique de traduction littéraire. On te donne le "
    "guide de style d'une œuvre, puis la fin d'un arc et le début du suivant "
    "(traductions finales, IDs stables). Compare le ton, le registre, la voix, "
    "le rythme et le niveau de langue. Ne juge pas la fidélité au source. "
    "Signale une dérive seulement si elle est perceptible. Réponds en JSON "
    "strict : drift (booléen), severity (none|minor|major), observations "
    "(au plus 5, courtes, en français), confidence (0 à 1)."
)


class StyleAuditVerdict(BaseModel):
    """Verdict structuré de l'analyste (sortie LLM)."""

    drift: bool = Field(description="Une dérive de ton/registre est-elle perceptible ?")
    severity: Literal["none", "minor", "major"] = "none"
    observations: list[str] = Field(default_factory=list, max_length=5)
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)


@dataclass(frozen=True)
class StyleExcerpt:
    segment_id: str
    source_hash: str
    text: str
    row_id: int


@dataclass(frozen=True)
class StyleSample:
    """Extraits d'une frontière d'arc (fin N-1 / début N)."""

    prev_index: int
    next_index: int
    prev_name: str | None
    next_name: str | None
    prev: tuple[StyleExcerpt, ...] = ()
    next: tuple[StyleExcerpt, ...] = ()


def _arc_chapters(work: Work, start: int, end: int) -> list[Chapter]:
    return [
        chapter
        for chapter in sorted(work.chapters, key=lambda item: item.index)
        if start <= chapter.index <= end
    ]


def _excerpts(
    chapter: Chapter,
    translations: Mapping[str, tuple[int, str]],
    *,
    limit: int,
    from_end: bool,
) -> tuple[StyleExcerpt, ...]:
    rows: list[StyleExcerpt] = []
    for seg in sorted(chapter.segments, key=lambda item: item.index):
        if seg.type not in STYLE_SEGMENT_TYPES:
            continue
        final = translations.get(seg.id)
        if final is None or not final[1].strip():
            continue
        rows.append(
            StyleExcerpt(
                segment_id=seg.id,
                source_hash=seg.source_hash,
                text=final[1],
                row_id=final[0],
            )
        )
    if from_end:
        return tuple(rows[-limit:]) if limit else ()
    return tuple(rows[:limit])


def sample_style_boundaries(
    work: Work,
    translations: Mapping[str, tuple[int, str]],
    *,
    segments: int = STYLE_AUDIT_SEGMENTS,
    min_chars: int = STYLE_AUDIT_MIN_CHARS,
    max_pairs: int = STYLE_AUDIT_MAX_PAIRS,
) -> list[StyleSample]:
    """Frontières d'arcs échantillonnées de façon déterministe.

    Seules les frontières dont **les deux** extraits sont traduits et assez
    longs sont retenues ; au-delà de `max_pairs`, les frontières sont réparties
    uniformément (pas de biais « début d'œuvre »).
    """
    if max_pairs <= 0 or segments <= 0:
        return []
    arcs = sorted(work.arcs, key=lambda arc: arc.index)
    samples: list[StyleSample] = []
    for prev, nxt in zip(arcs, arcs[1:], strict=False):
        prev_chapters = _arc_chapters(work, prev.chapter_start, prev.chapter_end)
        next_chapters = _arc_chapters(work, nxt.chapter_start, nxt.chapter_end)
        prev_chapter = next(
            (chapter for chapter in reversed(prev_chapters) if _has_translation(chapter, translations)),
            None,
        )
        next_chapter = next(
            (chapter for chapter in next_chapters if _has_translation(chapter, translations)),
            None,
        )
        if prev_chapter is None or next_chapter is None:
            continue
        before = _excerpts(prev_chapter, translations, limit=segments, from_end=True)
        after = _excerpts(next_chapter, translations, limit=segments, from_end=False)
        if not before or not after:
            continue
        if len("".join(e.text for e in before)) < min_chars:
            continue
        if len("".join(e.text for e in after)) < min_chars:
            continue
        samples.append(
            StyleSample(
                prev_index=prev.index,
                next_index=nxt.index,
                prev_name=prev.name,
                next_name=nxt.name,
                prev=before,
                next=after,
            )
        )
    if len(samples) > max_pairs:
        if max_pairs == 1:
            indices = [len(samples) // 2]
        else:
            indices = sorted(
                {
                    round(i * (len(samples) - 1) / (max_pairs - 1))
                    for i in range(max_pairs)
                }
            )
        samples = [samples[i] for i in indices]
    return samples


def _has_translation(chapter: Chapter, translations: Mapping[str, tuple[int, str]]) -> bool:
    return any(seg.id in translations for seg in chapter.segments)


def load_style_audit_prompt(prompts_dir: str | Path, version: str) -> str:
    """Prompt d'audit stylistique depuis `prompts/{version}/style_audit.md`.

    Repli sur `DEFAULT_STYLE_AUDIT_PROMPT` pour les versions antérieures à
    l'introduction du fichier ; l'empreinte de contenu entre dans la clé
    (éditer `style_audit.md` en place rejoue l'audit — invariant 6).
    """
    path = Path(prompts_dir) / version / STYLE_AUDIT_PROMPT_FILE
    if path.is_file():
        return path.read_text(encoding="utf-8")
    return DEFAULT_STYLE_AUDIT_PROMPT


def _style_guide_block(bible: Bible) -> str:
    guide = bible.style_guide
    if guide is None:
        return "(aucun guide de style enregistré)"
    return json.dumps(guide.content, ensure_ascii=False, sort_keys=True, indent=2)


def _excerpt_block(excerpts: Sequence[StyleExcerpt]) -> str:
    return "\n".join(f"[{e.segment_id}] {e.text}" for e in excerpts)


def build_style_messages(
    sample: StyleSample, bible: Bible, prompt: str, target_language: str = "fr"
) -> list[dict[str, str]]:
    """Messages de l'audit LLM d'une frontière (texte source jamais inclus)."""
    profile = get_profile(target_language)
    user = "\n".join(
        [
            "# - GUIDE DE STYLE",
            _style_guide_block(bible),
            "",
            f"# - FIN DE L'ARC {sample.prev_index}"
            + (f" ({sample.prev_name})" if sample.prev_name else ""),
            _excerpt_block(sample.prev),
            "",
            f"# - DÉBUT DE L'ARC {sample.next_index}"
            + (f" ({sample.next_name})" if sample.next_name else ""),
            _excerpt_block(sample.next),
            "",
            f"Compare ces extraits traduits en {profile.name} et rends ton verdict.",
        ]
    )
    return [
        {"role": "system", "content": prompt},
        {"role": "user", "content": user},
    ]


def style_sample_key(
    sample: StyleSample,
    *,
    work_id: str,
    prompt: str,
    prompt_version: str,
    role_spec: str,
    style_guide_version: int,
    style_guide: str,
) -> str:
    """Clé d'idempotence : IDs, hashes sources, lignes de traduction et empreintes.

    `role_spec` est l'identifiant effectif du rôle (`RoleConfig.spec` : modèle,
    backend, raisonnement, température réglée) — changer un réglage du rôle
    rejoue l'audit (invariant 6), pas seulement changer le nom du modèle. Le
    guide de style et les textes des extraits n'entrent que par leur **digest**
    (`prompt_fingerprint`), jamais en clair (invariant 1) : éditer un extrait
    ou le guide en place rejoue l'audit.
    """
    digest = prompt_fingerprint(
        json.dumps(
            [
                [e.segment_id, e.source_hash, e.row_id]
                for e in (*sample.prev, *sample.next)
            ],
            ensure_ascii=False,
        ),
        "".join(e.text for e in (*sample.prev, *sample.next)),
        style_guide,
    )
    return idempotency_key(
        "audit-style",
        work_id,
        str(sample.prev_index),
        str(sample.next_index),
        prompt_version,
        role_spec,
        prompt_fingerprint(prompt),
        str(style_guide_version),
        digest,
    )


async def audit_style_llm(
    session: AsyncSession,
    work: Work,
    bible: Bible,
    settings: Settings,
    gateway: LlmGateway,
    translations: Mapping[str, tuple[int, str]],
    *,
    prompt: str,
    progress: ProgressFn | None = None,
) -> list[AuditFinding]:
    """Audit LLM des frontières d'arcs (rôle `analyst`), échantillonné et borné.

    `translations` : `segment_id → (id de la ligne finale, texte)` (fourni par
    l'appelant, qui applique la même règle de « meilleure ligne » que l'audit).
    Chaque appel est journalisé (rôle, modèle, prompt, bible, coût) sous le run
    `audit-{work_id}` ; la clé inclut les IDs/hashes des extraits.
    """
    samples = sample_style_boundaries(
        work,
        translations,
        segments=settings.style_audit_segments,
        min_chars=settings.style_audit_min_chars,
        max_pairs=settings.style_audit_max_pairs,
    )
    if not samples:
        return []
    role_spec = gateway.models.get("analyst").spec
    style_version = bible.style_guide.version if bible.style_guide else 0
    guide_block = _style_guide_block(bible)
    findings: list[AuditFinding] = []
    total = len(samples)
    for k, sample in enumerate(samples, start=1):
        messages = build_style_messages(
            sample, bible, prompt, target_language=work.target_language
        )
        verdict, _call = await gateway.complete(
            session=session,
            role="analyst",
            messages=messages,
            schema=StyleAuditVerdict,
            idempotency_key=style_sample_key(
                sample,
                work_id=work.id,
                prompt=prompt,
                prompt_version=settings.prompts_version,
                role_spec=role_spec,
                style_guide_version=style_version,
                style_guide=guide_block,
            ),
            prompt_version=settings.prompts_version,
            bible_version=bible.version,
        )
        await session.commit()
        if verdict.drift and verdict.severity != "none":
            observations = "; ".join(verdict.observations[:3])
            details = (
                f"frontière arc {sample.prev_index}→{sample.next_index} : "
                f"dérive {verdict.severity} ({verdict.confidence:.2f})"
            )
            if observations:
                details += f" — {observations}"
            findings.append(AuditFinding(kind="style_drift", details=details))
        if progress is not None:
            await progress(
                progress_event(
                    "dérive stylistique (LLM)",
                    k,
                    total,
                    f"frontière {sample.prev_index}→{sample.next_index}",
                    task=counter(k, total, "calls", "style_drift"),
                )
            )
    return findings
