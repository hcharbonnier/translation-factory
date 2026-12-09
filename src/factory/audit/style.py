"""Stylistic drift audit (G-2).

Two complementary stages:

1. **Deterministic** (`chapter_style_metrics` / `detect_style_drift`): metrics
   per chapter then per arc -- mean sentence length, dialogue share, target/
   source ratio, lexical richness, punctuation density -- compared arc to arc by
   a **bounded** z-score (|z| <= 3). No LLM, no raw text in the keys; the
   thresholds are pre-registered (plan section 6.3).
2. **Sampled LLM** (`audit_style_llm`, role `analyst`): at arc boundaries (end
   of arc N-1, start of arc N) and with the style guide, a tone/register
   verdict. Boundaries are sampled and bounded (`style_audit_max_pairs`); the
   idempotency key carries the prompt fingerprint, the style guide and the
   IDs/hashes of the excerpts (invariant 6).

The findings are `AuditFinding(kind="style_drift")` **`warning`** (G-4): a drift
is an arc signal to investigate (style guide, editorial decision), not a
segment defect to re-translate automatically.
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

# --- Pre-registered thresholds (plan section 6.3, G-2, 06/11) -----------------
#: Bounded z-score beyond which an arc drifts (about 1% under normality).
STYLE_DRIFT_Z = 2.5
#: Minimum number of measured arcs for a spread to be interpretable.
STYLE_DRIFT_MIN_ARCS = 3
#: Arc boundaries audited by the LLM (deterministic sampling).
STYLE_AUDIT_MAX_PAIRS = 8
#: Segments on each side of a boundary (end N-1 / start N).
STYLE_AUDIT_SEGMENTS = 3
#: Minimum length (target characters) of each excerpt to be judged.
STYLE_AUDIT_MIN_CHARS = 200

METRIC_LABELS: dict[str, str] = {
    "mean_sentence_tokens": "longueur de phrase",
    "dialogue_share": "part de dialogue",
    "ratio": "ratio cible/source",
    "lexical_richness": "richesse lexicale",
    "punctuation_per_100": "densité de ponctuation",
}
METRICS: tuple[str, ...] = tuple(METRIC_LABELS)

#: Translated segment types (mirror of `arc_audit.TRANSLATED_TYPES`; defined
#: here so that `style.py` does not depend on the audit that imports it).
STYLE_SEGMENT_TYPES = frozenset({"dialogue", "narration", "poem", "system", "title"})

_WORD_RE = re.compile(r"[^\W_]+(?:['’\-][^\W_]+)*", re.UNICODE)
_CHAR_RE = re.compile(r"[^\W_]", re.UNICODE)
_SPACED_SENTENCE_RE = re.compile(r"(?<=[.!?…])\s+|\n+")
_CJK_SENTENCE_RE = re.compile(r"[。！？…]+|\n+")
#: Rhythm punctuation (the elision apostrophe is not one).
_PUNCT_RE = re.compile(r"[.,;:!?…。，；：！？·—–]")


def tokenize(text: str, profile: LanguageProfile) -> list[str]:
    """Lexical units: words for a spaced language, characters otherwise.

    The unit is **specific to the target** and stable within a work: a z-score
    never compares Latin words with CJK characters.
    """
    if profile.space_aware:
        return _WORD_RE.findall(text)
    return _CHAR_RE.findall(text)


def split_sentences(text: str, profile: LanguageProfile) -> list[str]:
    """**Rough** sentence splitting (rhythm metric, not linguistics)."""
    pattern = _SPACED_SENTENCE_RE if profile.space_aware else _CJK_SENTENCE_RE
    return [part.strip() for part in pattern.split(text) if part.strip()]


@dataclass(frozen=True)
class StyleMetrics:
    """Raw counters of a chapter or an arc (mergeable)."""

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
        """Herdan richness (`types / sqrt(tokens)`): little sensitive to length."""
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
    """Metrics of a chapter, on the **translated** and translatable segments only.

    `segments` accepts ORM rows (`Segment`) as well as IR objects: only `id`,
    `index`, `type` and `source_text` are read.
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
    """Aggregated metrics of an arc (editorial index of the arc)."""

    index: int
    name: str | None
    metrics: StyleMetrics


def detect_style_drift(
    arcs: Sequence[ArcStyle],
    *,
    z_threshold: float = STYLE_DRIFT_Z,
    min_arcs: int = STYLE_DRIFT_MIN_ARCS,
) -> dict[int, dict[str, float]]:
    """**Bounded** z-scores (|z| <= 3) per arc and per metric.

    Returns `{arc_index: {metric: z}}` for the metrics whose |z| exceeds
    `z_threshold` only. Fewer than `min_arcs` measured arcs, or zero spread
    (sigma = 0): no verdict -- noise is not compared.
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
    """One `style_drift` finding per arc, sorted metrics (deterministic)."""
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


# --- Sampled LLM audit -------------------------------------------------------

DEFAULT_STYLE_AUDIT_PROMPT = (
    "You are a stylistic analyst of literary translation. You are given the "
    "style guide of a work, then the end of one arc and the start of the next "
    "(final translations, stable IDs). Compare the tone, the register, the voice, "
    "the rhythm and the language level. Do not judge fidelity to the source. "
    "Report a drift only if it is perceptible. Answer in strict JSON: "
    "drift (boolean), severity (none|minor|major), observations "
    "(at most 5, short, in French), confidence (0 to 1)."
)


class StyleAuditVerdict(BaseModel):
    """Structured verdict of the analyst (LLM output)."""

    drift: bool = Field(description="Is a perceptible tone/register drift present?")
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
    """Excerpts of an arc boundary (end N-1 / start N)."""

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
    """Arc boundaries sampled deterministically.

    Only boundaries whose **both** excerpts are translated and long enough are
    kept; beyond `max_pairs`, boundaries are spread uniformly (no
    "start-of-work" bias).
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
    """Stylistic audit prompt from `prompts/{version}/style_audit.md`.

    Fallback to `DEFAULT_STYLE_AUDIT_PROMPT` for versions earlier than the
    introduction of the file; the content fingerprint enters the key (editing
    `style_audit.md` in place replays the audit -- invariant 6).
    """
    path = Path(prompts_dir) / version / STYLE_AUDIT_PROMPT_FILE
    if path.is_file():
        return path.read_text(encoding="utf-8")
    return DEFAULT_STYLE_AUDIT_PROMPT


def _style_guide_block(bible: Bible) -> str:
    guide = bible.style_guide
    if guide is None:
        return "(no style guide recorded)"
    return json.dumps(guide.content, ensure_ascii=False, sort_keys=True, indent=2)


def _excerpt_block(excerpts: Sequence[StyleExcerpt]) -> str:
    return "\n".join(f"[{e.segment_id}] {e.text}" for e in excerpts)


def build_style_messages(
    sample: StyleSample, bible: Bible, prompt: str, target_language: str = "fr"
) -> list[dict[str, str]]:
    """Messages of the LLM audit of a boundary (source text never included)."""
    profile = get_profile(target_language)
    user = "\n".join(
        [
            "# - STYLE GUIDE",
            _style_guide_block(bible),
            "",
            f"# - END OF ARC {sample.prev_index}"
            + (f" ({sample.prev_name})" if sample.prev_name else ""),
            _excerpt_block(sample.prev),
            "",
            f"# - START OF ARC {sample.next_index}"
            + (f" ({sample.next_name})" if sample.next_name else ""),
            _excerpt_block(sample.next),
            "",
            f"Compare these excerpts translated into {profile.name} and give your verdict.",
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
    """Idempotency key: IDs, source hashes, translation rows and fingerprints.

    `role_spec` is the effective identifier of the role (`RoleConfig.spec`:
    model, backend, reasoning, temperature setting) -- changing a role setting
    replays the audit (invariant 6), not only changing the model name. The style
    guide and the excerpt texts enter only by their **digest**
    (`prompt_fingerprint`), never in clear (invariant 1): editing an excerpt or
    the guide in place replays the audit.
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
    """LLM audit of arc boundaries (role `analyst`), sampled and bounded.

    `translations`: `segment_id -> (final row id, text)` (provided by the
    caller, which applies the same "best row" rule as the audit). Each call is
    logged (role, model, prompt, bible, cost) under the `audit-{work_id}` run;
    the key includes the IDs/hashes of the excerpts.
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
