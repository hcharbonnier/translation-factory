"""Hierarchical summaries: chapter -> arc -> work (map-reduce, invariant 3).

Chapter summaries (produced by the map) are reduced into arc summaries then into
a work summary. They feed the ARC block of the context (`scope="arc"`,
`ref_id = {work_id}.a{index:02d}`), the invalidation audit and the future webui.

Idempotent: the idempotency key depends on the **refs + versions** of the inputs
(invariant 1) -- changing a chapter summary re-triggers the reduction of its arc.
Append-only: an unchanged text does not create a version.

**Bounded output.** A fold *condenses*: the output is capped
(`MAX_SUMMARY_CHARS`) and the cap is requested in the prompt. Measured on the
work w009 (500 chapters, 21/10): without a cap, the model reproduces instead of
condensing (15,710 to 19,593 characters for an arc summary of 80 chapters) and
the final fold of an arc enters a generation loop until truncation (16,384
tokens, output lost, pre-pass failed). A summary over budget is therefore
**retried by a repair** (tightened request, own idempotency key) then, as a last
resort, **mechanically bounded** -- never left as-is, never fatal for the run.

**Coverage and anchoring.** Two defects are checked:

- *coverage*: the text of a chapter is **all its segments, last included**
  (`chapter_source_text`). A chapter summary that ignores the last segment
  (relaunch or final revelation) is reported (`chapter_summary_issues`);
- *anchoring*: a summary must not forge a proper name absent from the texts it
  derives from. The fold tests each label of the summary against its inputs
  (`invented_labels`) and, on violation, **regenerates** it with a dedicated
  repair; a persistent violation is reported (`FoldOutcome.unanchored`) without
  ever being fatal (invariant 9). The summaries remain in the source language
  (spec `prompts/{version}/extract.md`): no translation here.

**Chapter summary repair.** A stored chapter summary that misses its last segment
or forges a proper name is retried **once** before the arc reduction
(`regenerate_chapter_summaries`): different call, stricter prompt (last segment
explicitly cited, anchoring recalled) and own idempotency key. A retry that
remains defective, or that fails, is never fatal: the original summary is kept
and the degradation is counted (`FoldOutcome.chapter_unrepaired`). No loop: one
retry per chapter and per run.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from factory.db.orm import Summary
from factory.languages import get_profile, truncate_head
from factory.llm.client import (
    CallPlan,
    LlmError,
    LlmGateway,
    LlmTruncatedError,
    idempotency_key,
    prompt_fingerprint,
)
from factory.llm.parallel import DEFAULT_PHASE_CONCURRENCY, fan_out, unit_limit, unit_session
from factory.models.ir import Arc, Chapter, Segment, Work, chapter_hash
from factory.models.prepass import SummaryFold

# Size of a reduction batch (hierarchical map-reduce beyond).
CHUNK = 20

#: Output cap of a fold (characters).
#:
#: A synthesis summary condenses 20 chapter summaries (about 600 characters
#: each) or 4 arc summaries: it fits well below. Beyond, the model has no longer
#: condensed -- it reproduced (invariant 4: the structured output must be
#: *reliable*, not verbose). The final safety cut is made on a sentence end
#: (never in the middle of a word).
MAX_SUMMARY_CHARS = 6000

#: Version of the (dedicated) fold prompt.
#:
#: The fold prompt is built in the code, not in `prompts/<version>/`: without its
#: own version, a text change would not change the idempotency key and the cache
#: would serve a summary produced by another prompt (invariant 6). The global
#: version (`prompts_version`) remains in the key: it versions the rest of the
#: pre-pass.
#:
#: v3: coverage instruction (last provided event included) and anchoring (no
#: proper name absent from the provided summaries) -- earlier outputs must not be
#: served again.
FOLD_PROMPT_VERSION = "v3"

# Fold progress step: label of the finished fold call.
FoldProgressFn = Callable[[str], Awaitable[None]]


@dataclass(frozen=True)
class FoldOutcome:
    """Summary of a fold phase: produced units and bounded summaries.

    `degraded` > 0: summaries exceeded the output budget and were mechanically
    bounded after an insufficient repair -- the content is usable but truncated
    (invariant 9: the degradation is visible).
    `dropped_chars` accumulates the characters removed by this bound (A-8): the
    mechanical fallback is measured, not only signaled.
    `unanchored` > 0: summaries still contained, after repair, a proper name
    absent from their inputs -- reported, never fatal.
    `chapter_issues` > 0: stored chapter summaries are still reported by the
    coverage/anchoring audit **after** the bounded retry (missing last segment or
    invented label).
    `chapter_regenerated` > 0: chapter summaries were successfully retried (the
    stored summary was replaced).
    `chapter_unrepaired` > 0: chapter summary retries failed or remained
    defective; the original summary is kept (visible degradation, not fatal).
    """

    units: int
    degraded: int = 0
    dropped_chars: int = 0
    unanchored: int = 0
    chapter_issues: int = 0
    chapter_regenerated: int = 0
    chapter_unrepaired: int = 0
    summary: str | None = None


#: CJK label: a run of two or more ideograms (proper name or forged term).
_CJK = r"\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff"
_CJK_LABEL = re.compile(rf"[{_CJK}]{{2,}}")
_CJK_CHAR = re.compile(rf"[{_CJK}]")

#: Maximum length (in ideograms) of a quoted content kept as a label: beyond, it
#: is a quotation (proverb, sentence), never a proper name.
_MAX_QUOTED_CJK_CHARS = 6

#: Full-width CJK punctuation folded onto its ASCII equivalent, to compare a
#: quotation with its source whatever the width used (w007: `，`/`？` in source,
#: `,`/`?` in the summary). Quotes are folded too.
_CJK_PUNCTUATION = str.maketrans(
    {
        "，": ",",
        "。": ".",
        "？": "?",
        "！": "!",
        "：": ":",
        "；": ";",
        "、": ",",
        "（": "(",
        "）": ")",
        "【": "[",
        "】": "]",
        "「": '"',
        "」": '"',
        "『": '"',
        "』": '"',
        "“": '"',
        "”": '"',
        "‘": "'",
        "’": "'",
        "　": " ",
    }
)
_SPACES = re.compile(r"\s+")

#: Delimited CJK label (not adjacent to other ideograms): short form usable as a
#: proper name. Names drowned in a continuous sentence cannot be isolated without
#: a lexicon: they are covered by quoting.
_CJK_DELIMITED_LABEL = re.compile(rf"(?<![{_CJK}])[{_CJK}]{{2,4}}(?![{_CJK}])")

#: Content between quotes (straight, typographic, CJK): quoted label.
_QUOTED_LABEL = re.compile(r"[「『“\"]([^」』”\"\n]{1,40})[」』”\"]")

#: Latin label: capitalized word of two letters or more (probable proper name).
_LATIN_LABEL = re.compile(r"(?<![A-Za-zÀ-ÖØ-Þà-öø-ÿ'’-])[A-ZÀ-ÖØ-Þ][A-Za-zÀ-ÖØ-Þà-öø-ÿ'’-]+")

#: Separators ignored to compare a Latin name with its spelling variants
#: ("Li-Yao" / "Li Yao" / "LiYao"; "O'Brien" / "OBrien").
_LATIN_SEPARATORS = re.compile(r"[\s'’\-]")

#: Sentence end: a capital at the start of a sentence is not a name signal.
_SENTENCE_END = ".!?…。！？"

#: Frequent CJK grammatical characters / function words.
#:
#: A CJK run containing one is not a proper name: it is a phrase ("修复后",
#: "为了省钱", "跑步上学", "他使用"). The filter is deliberately coarse (no lexical
#: segmentation) and may miss a rare name containing one of these characters: the
#: compromise leans toward "no false positive". A longer quoted label (up to 6)
#: remains examined, but must also carry a name marker.
_CJK_FUNCTION_CHARS = frozenset(
    "的了是在和与就都也很不没有你我他她它这那们为从到会要能可被把让给对向过"
    "用还又再只才更最已经正将等吗呢吧啊呀着得地"
)

#: Prefixes of frequent Chinese surnames (person name form).
_CJK_SURNAMES = frozenset(
    "李王张刘陈杨赵黄周吴徐孙胡朱高林何郭马罗梁宋郑谢韩唐冯于董萧程曹袁邓许"
    "傅沈曾彭吕苏卢蒋蔡贾丁魏薛叶阎余潘杜戴夏钟汪田任姜范方石姚谭廖邹熊金陆"
    "郝孔白崔康毛邱秦江史顾侯邵孟龙万段雷钱汤尹黎易常武乔贺赖龚文"
)

#: Nickname prefixes ("小丑男", "老王头").
_CJK_NICKNAME_PREFIXES = frozenset("小老阿大")

#: Suffixes of proper names (places, factions, objects, techniques).
_CJK_NAME_SUFFIXES = frozenset(
    "城派宗帮门族国教盟殿阁楼山河湖谷峰洞岛村镇区宫寺塔剑刀社军团会家庄"
)

#: Generic phrases whose form mimics a name (prefix 小/老/大 or suffix 家/会):
#: they are never invented labels. Deliberately short list -- common words that
#: would accidentally pass the form filter.
_CJK_GENERIC_LABELS = frozenset(
    {
        "大家",
        "老师",
        "老板",
        "老婆",
        "老公",
        "老家",
        "老头",
        "老太",
        "老大",
        "大爷",
        "大妈",
        "大叔",
        "大伯",
        "小姐",
        "小子",
        "小孩",
        "大方",
        "大概",
        "大约",
        "大量",
        "大街",
        "大会",
        "大陆",
        "大厅",
        "大楼",
        "大事",
        "大师",
        "大人",
        "大王",
    }
)


@dataclass(frozen=True)
class SummaryIssues:
    """Deterministic anomalies of a chapter summary (coverage + anchoring).

    `invented`: labels of the summary absent verbatim from the chapter source.
    `missing_last_segment`: the last segment of the chapter left no trace in the
    summary (relaunch or final revelation omitted).
    """

    ref_id: str
    invented: tuple[str, ...] = ()
    missing_last_segment: bool = False

    @property
    def has_issues(self) -> bool:
        return bool(self.invented) or self.missing_last_segment


def _is_cjk(label: str) -> bool:
    return _CJK_LABEL.fullmatch(label) is not None


def _normalize_for_comparison(text: str) -> str:
    """Fold the full-width CJK punctuation and remove the spaces.

    A quotation reproduced with another punctuation width (`，`/`？` in source,
    `,`/`?` in the summary -- case w007) must be recognized as present.
    """
    return _SPACES.sub("", text.translate(_CJK_PUNCTUATION))


def _looks_like_cjk_label(label: str, *, quoted: bool) -> bool:
    """True if a CJK run has the **form** of a proper name, not of a phrase.

    The detector has no lexicon: it approximates by the form. A run of 2 to 4
    ideograms (up to 6 if quoted, the quotes signaling a longer label) is kept if
    it contains no frequent grammatical character and carries a name marker
    (initial surname, nickname prefix, place/faction/object suffix). The generic
    phrases of w006 (`靠近落点`, `修复后`, `为了省钱`, `跑步上学`, `他使用`) do not
    pass this filter; an invented name (`小丑男`, `李耀`, `千幻宗`) does. Assumed
    compromise: a short label without a recognizable marker (e.g. a quoted object
    "天雷珠") is no longer reported -- no generic false positive remains.
    """
    limit = 6 if quoted else 4
    if not 2 <= len(label) <= limit:
        return False
    if any(char in _CJK_FUNCTION_CHARS for char in label):
        return False
    if label in _CJK_GENERIC_LABELS:
        return False
    return (
        label[0] in _CJK_SURNAMES
        or label[0] in _CJK_NICKNAME_PREFIXES
        or label[-1] in _CJK_NAME_SUFFIXES
    )


def _label_candidates(text: str) -> list[str]:
    """Candidate "proper names" of a text, without depending on the target language.

    Three families, deliberately conservative (a false label would trigger a
    useless repair): quoted content, delimited short CJK runs, and capitalized
    Latin words outside a sentence head (the capital is grammatical there). An
    unquoted CJK run is kept only if it has the form of a proper name
    (`_looks_like_cjk_label`): a generic phrase must not be reported as an
    invented label. A quoted content carrying more than six ideograms is a
    quotation (proverb, sentence) and is never a label; below, the usual form
    filter applies to purely CJK contents. A CJK name drowned in a continuous
    sentence remains undetectable without a lexicon: the extraction prompt spec
    already requires that no label be forged.
    """
    candidates: list[str] = []
    for match in _QUOTED_LABEL.finditer(text):
        label = match.group(1).strip()
        if not label:
            continue
        if len(_CJK_CHAR.findall(label)) > _MAX_QUOTED_CJK_CHARS:
            continue
        if _is_cjk(label):
            if _looks_like_cjk_label(label, quoted=True):
                candidates.append(label)
        else:
            candidates.append(label)
    candidates.extend(
        label
        for label in _CJK_DELIMITED_LABEL.findall(text)
        if _looks_like_cjk_label(label, quoted=False)
    )
    for match in _LATIN_LABEL.finditer(text):
        prefix = text[: match.start()].rstrip()
        if not prefix or prefix[-1] in _SENTENCE_END:
            continue
        candidates.append(match.group(0))
    return [candidate for candidate in candidates if candidate]


def invented_labels(text: str, reference: str) -> list[str]:
    """Labels of `text` absent from `reference` (strict anchoring, verbatim).

    CJK: presence of the substring after folding the full-width punctuation and
    spaces (`_normalize_for_comparison`), so that a quotation reproduced with
    `,`/`?` is recognized in a source written `，`/`？` (w007). Latin: comparison
    insensitive to case and separators (`_LATIN_SEPARATORS`), so as not to report
    a spelling variant of a name really present. Sorted return from longest to
    shortest (a compound label prevails over its fragments), deduplicated.
    """
    labels: dict[str, str] = {}
    normalized_reference = _normalize_for_comparison(reference)
    normalized_latin_reference = _LATIN_SEPARATORS.sub("", reference.casefold())
    for label in _label_candidates(text):
        if _CJK_CHAR.search(label) is not None:
            found = _normalize_for_comparison(label) in normalized_reference
        else:
            found = (
                _LATIN_SEPARATORS.sub("", label.casefold()) in normalized_latin_reference
            )
        if not found:
            labels.setdefault(label, label)
    return sorted(labels, key=lambda item: (-len(item), item))


def _coverage_tokens(text: str) -> set[str]:
    """Distinctive tokens of a segment to judge its coverage by a summary.

    CJK trigrams and Latin words of four letters or more: specific enough that a
    simple reuse of a function word does not suffice, broad enough that a
    legitimate reformulation of a covered segment is not reported.
    """
    tokens: set[str] = set()
    for run in _CJK_LABEL.findall(text):
        tokens.update(run[index : index + 3] for index in range(len(run) - 2))
    tokens.update(re.findall(r"[A-Za-zÀ-ÖØ-Þà-öø-ÿ]{4,}", text))
    return tokens


def chapter_segments(chapter: Chapter) -> list[Segment]:
    """Segments of the chapter in their index order (title included, last included)."""
    return sorted(chapter.segments, key=lambda segment: segment.index)


def chapter_source_text(chapter: Chapter) -> str:
    """Full text of a chapter: **all** its segments, last included.

    Single input window of the coverage checks. Any partial selection (`[:-1]`,
    exclusive loop bound) would omit the last segment -- precisely the case of
    chapter 20 of w002, whose final relaunch had disappeared from the summary.
    """
    return "\n".join(segment.source_text for segment in chapter_segments(chapter))


def _missing_last_segment(chapter: Chapter, summary: str) -> bool:
    """True if the last segment carries distinctive tokens all absent.

    A last segment without a distinctive token (punctuation, onomatopoeia alone)
    does not allow a conclusion: it is not reported.
    """
    segments = chapter_segments(chapter)
    if not segments:
        return False
    tokens = _coverage_tokens(segments[-1].source_text)
    if not tokens:
        return False
    return not any(token in summary for token in tokens)


def chapter_summary_issues(
    work_id: str, chapter: Chapter, summary: str
) -> SummaryIssues | None:
    """Anomalies of a chapter summary against its full source text.

    `None` if the summary is anchored and covers the last segment.
    """
    ref_id = f"{work_id}.c{chapter.index:04d}"
    invented = tuple(invented_labels(summary, chapter_source_text(chapter)))
    missing = _missing_last_segment(chapter, summary)
    if not invented and not missing:
        return None
    return SummaryIssues(ref_id=ref_id, invented=invented, missing_last_segment=missing)


async def audit_chapter_summaries(
    session: AsyncSession, work: Work
) -> list[SummaryIssues]:
    """Deterministic audit of the stored chapter summaries (no LLM call).

    Checks each summary against the **full** text of its chapter: invented labels
    and coverage of the last segment. Returns the anomalies sorted by `ref_id`; a
    chapter without a summary is not reported here (absence already visible in
    the fold entries).
    """
    entries = await _latest_summaries(session, work.id, "chapter")
    by_ref = {ref: text for ref, _version, text in entries}
    issues: list[SummaryIssues] = []
    for chapter in sorted(work.chapters, key=lambda item: item.index):
        summary = by_ref.get(f"{work.id}.c{chapter.index:04d}")
        if summary is None:
            continue
        issue = chapter_summary_issues(work.id, chapter, summary)
        if issue is not None:
            issues.append(issue)
    return issues


#: Version of the chapter summary retry prompt (dedicated).
#:
#: Like the fold prompt, it is built in the code: without its own version, a text
#: edit would not change the idempotency key and the cache would serve a summary
#: produced by another prompt (invariant 6).
CHAPTER_SUMMARY_REPAIR_VERSION = "v1"


@dataclass(frozen=True)
class ChapterRepairOutcome:
    """Summary of the bounded retry of chapter summaries.

    `regenerated`: clean retries, stored as a new version.
    `unrepaired`: failed or still defective retries; the original summary is kept
    (visible degradation, never fatal).
    """

    regenerated: int = 0
    unrepaired: int = 0


def build_chapter_summary_repair_messages(
    chapter: Chapter,
    previous_summary: str,
    issues: SummaryIssues,
    source_language: str = "zh-s",
    target_language: str = "fr",
) -> list[dict[str, str]]:
    """Chapter summary retry messages (a single attempt).

    The prompt is stricter than the extraction: it **cites the last segment** to
    cover, recalls the prohibition to forge a proper name and requires the source
    language. The full chapter text remains provided so that the model can
    rewrite the summary without guessing.
    """
    src = get_profile(source_language).name
    tgt = get_profile(target_language).name
    segments = chapter_segments(chapter)
    last_text = segments[-1].source_text if segments else ""
    chapter_text = chapter_source_text(chapter)
    defects: list[str] = []
    if issues.missing_last_segment:
        defects.append(
            "Le résumé précédent omettait le dernier segment du chapitre. "
            f"Le dernier segment est : « {last_text} ». Il doit être couvert "
            "explicitement."
        )
    if issues.invented:
        shown = " », « ".join(issues.invented[:10])
        more = "" if len(issues.invented) <= 10 else f" (+{len(issues.invented) - 10} autres)"
        defects.append(
            "Le résumé précédent employait des labels absents du chapitre : "
            f"« {shown} »{more}. N'emploie que des formes littéralement présentes "
            "dans le texte."
        )
    system = (
        f"Tu rédiges le résumé d'un chapitre d'une œuvre en {src} (traduction prévue "
        f"vers {tgt}). Réécris le résumé du chapitre en 5 à 10 lignes, factuel, sans "
        "interprétation stylistique. Le résumé couvre le chapitre ENTIER, dernier "
        "segment inclus : une relance, une révélation ou un événement de la dernière "
        "ligne n'est jamais omis. N'emploie aucun nom propre absent du texte du "
        "chapitre : reprends les formes exactes. "
        f"Rédige le résumé dans la langue source ({src}) ; ne le traduis pas. "
        "Réponds UNIQUEMENT en JSON conforme au schéma."
    )
    user = "\n".join(
        [
            f"Chapter {chapter.index}:",
            chapter_text,
            "",
            "Résumé précédent à corriger :",
            previous_summary,
            "",
            "Défauts à corriger :",
            *defects,
            "",
            f"Dernier segment à couvrir impérativement : {last_text}",
        ]
    )
    return [
        {"role": "system", "content": system},
        {"role": "user", "content": user},
    ]


def _chapter_summary_repair_key(
    work: Work,
    chapter: Chapter,
    previous_summary: str,
    prompt_version: str,
    model: str,
) -> str:
    """Idempotency key dedicated to the retry of a chapter summary.

    Distinct from the map key (`map`) and the fold key (`prepass-fold`): the
    retry is a **different call**, so it carries its own key (invariant 6). It
    depends on the chapter content, the prompt version, the model and the
    fingerprint of the previous summary -- never on raw text.
    """
    return idempotency_key(
        "prepass-chapter-summary-repair",
        work.id,
        f"c{chapter.index:04d}",
        chapter_hash(chapter),
        work.source_language,
        work.target_language,
        CHAPTER_SUMMARY_REPAIR_VERSION,
        prompt_version,
        model,
        prompt_fingerprint(previous_summary),
    )


async def _regenerate_chapter_summary(
    gateway: LlmGateway,
    session: AsyncSession,
    work: Work,
    chapter: Chapter,
    previous_summary: str,
    issues: SummaryIssues,
    *,
    prompt_version: str,
    model: str,
    role: str,
    thinking: bool | None,
) -> str | None:
    """A bounded retry; `None` if it fails or remains defective.

    Not fatal: any LLM error is absorbed (the degradation is counted by the
    caller), a cancellation is never absorbed. The summary is returned only if it
    no longer carries any deterministic anomaly; otherwise the original remains
    in place.
    """
    plan = CallPlan(
        role=role,
        messages=build_chapter_summary_repair_messages(
            chapter, previous_summary, issues, work.source_language, work.target_language
        ),
        key=_chapter_summary_repair_key(
            work, chapter, previous_summary, prompt_version, model
        ),
        thinking=thinking,
    )
    try:
        decision, _call = await gateway.complete_resilient(
            session=session,
            plan=plan,
            schema=SummaryFold,
            prompt_version=prompt_version,
        )
    except LlmError:
        # The `llm_calls` row of the failure must survive: the session is
        # dedicated to this phase, commit it before returning.
        await session.commit()
        return None
    repaired = decision.summary.strip()
    residual = (
        chapter_summary_issues(work.id, chapter, repaired) if repaired else issues
    )
    if residual is not None:
        # The response (even defective) is a cacheable call: committing it
        # avoids replaying it on the next pass (invariant 6).
        await session.commit()
        return None
    return repaired


async def regenerate_chapter_summaries(
    gateway: LlmGateway,
    session: AsyncSession,
    work: Work,
    *,
    prompt_version: str,
    model: str,
    role: str = "analyst",
    thinking: bool | None = None,
) -> ChapterRepairOutcome:
    """Bounded retry of the reported chapter summaries (one per chapter).

    Called before the arc reduction. For each chapter whose stored summary misses
    its last segment or forges a proper name, **a single** retry is attempted
    (dedicated key). A clean retry replaces the summary (new version); a failed
    or still defective retry keeps the original and is counted, without ever
    failing the run. No loop: the number of attempts is bounded by the number of
    reported chapters.
    """
    entries = await _latest_summaries(session, work.id, "chapter")
    by_ref = {ref: text for ref, _version, text in entries}
    regenerated = 0
    unrepaired = 0
    for chapter in sorted(work.chapters, key=lambda item: item.index):
        ref = f"{work.id}.c{chapter.index:04d}"
        previous_summary = by_ref.get(ref)
        if previous_summary is None:
            continue
        issues = chapter_summary_issues(work.id, chapter, previous_summary)
        if issues is None:
            continue
        repaired = await _regenerate_chapter_summary(
            gateway,
            session,
            work,
            chapter,
            previous_summary,
            issues,
            prompt_version=prompt_version,
            model=model,
            role=role,
            thinking=thinking,
        )
        if repaired is None:
            unrepaired += 1
            continue
        await store_summary(session, work.id, "chapter", ref, repaired)
        await session.commit()
        regenerated += 1
    return ChapterRepairOutcome(regenerated=regenerated, unrepaired=unrepaired)


def fold_call_count(entry_count: int) -> int:
    """Number of LLM calls of a fold: batches of `CHUNK`, final fold included.

    Deterministic from the entry count: used to establish the progress scale
    (`summary_fold_plan`) without launching the calls.
    """
    calls = 0
    remaining = entry_count
    while remaining > CHUNK:
        remaining = (remaining + CHUNK - 1) // CHUNK
        calls += remaining
    return calls + 1


def arc_ref_id(work_id: str, arc_index: int) -> str:
    """Canonical ref of an arc summary (expected by the context and the audit)."""
    return f"{work_id}.a{arc_index:02d}"


def work_ref_id(work_id: str) -> str:
    return work_id


def build_fold_messages(
    label: str,
    entries: list[tuple[str, str]],
    source_language: str = "zh-s",
    target_language: str = "fr",
    *,
    budget_chars: int = MAX_SUMMARY_CHARS,
    correction: str | None = None,
) -> list[dict[str, str]]:
    """Reduction messages: `{(ref_id, text)}` -> condensed summary.

    Language-neutral prompt: the language names come from the profiles, the
    answer is requested in the language of the provided summaries (any pair).

    The **output budget** is announced: without a cap, the model reproduces the
    summaries instead of condensing them (measured: 15,710 to 19,593 characters
    for an arc of 80 chapters, w009). `correction` carries the retry after an
    over-budget summary ("your summary was N characters") or after an invented
    label.

    Two guards are explicitly requested: the synthesis covers **the whole**
    provided portion, last event included; it uses no proper name absent from the
    provided summaries (anchoring checked afterwards in the code).
    """
    src = get_profile(source_language).name
    tgt = get_profile(target_language).name
    system = (
        f"Tu rédiges un résumé de synthèse pour un pipeline de traduction d'une œuvre "
        f"en {src} vers {tgt}. À partir des résumés fournis ({label}), produis un résumé "
        "condensé qui conserve les faits marquants, l'évolution des personnages et l'état "
        "du récit à la fin de la partie couverte. Couvre toute la portion fournie, "
        "y compris le dernier événement : une relance ou une révélation finale n'est "
        "jamais omise. N'invente rien et n'emploie aucun nom propre absent des résumés "
        "fournis : reprends les formes exactes. Condense : ne réécris "
        "pas les événements un par un, ne reprends pas les détails secondaires. "
        f"Le résumé ne doit pas dépasser {budget_chars} caractères. "
        "Answer in the same language as the provided summaries, ONLY in JSON "
        "conforming to the schema."
    )
    parts = [f"- [{ref}] {text}" for ref, text in entries]
    if correction:
        parts.insert(0, correction)
    user = "\n".join(parts)
    return [
        {"role": "system", "content": system},
        {"role": "user", "content": user},
    ]


def bound_summary(text: str, limit: int = MAX_SUMMARY_CHARS) -> tuple[str, int]:
    """Bound an over-budget summary **from the head** (D-7). `(text, removed)`.

    **Last-resort** safeguard: the end of the summary (which leads to the entry
    point of the next arc) is kept, the beginning yields -- never the end of the
    arc -- the head being realigned on a sentence end (never in the middle of a
    word). The number of removed characters is returned and counted in the phase
    summary (`FoldOutcome.dropped_chars`): a truncated summary is a **visible**
    degradation (A-8, invariant 9), not a summary like the pipeline produces.
    Implementation shared with the stable prefix truncation
    (`languages.truncate_head`).
    """
    return truncate_head(text, limit)


def _inputs_digest(entries: list[tuple[str, int, str]]) -> str:
    """Fingerprint of the entries on refs + versions (never raw text, invariant 1)."""
    joined = "|".join(f"{ref}@{version}" for ref, version, _text in sorted(entries))
    return hashlib.sha256(joined.encode("utf-8")).hexdigest()[:16]


async def _latest_summaries(
    session: AsyncSession, work_id: str, scope: str
) -> list[tuple[str, int, str]]:
    """Latest version of each summary `(ref_id, version, text)` of a scope."""
    rows = (
        (
            await session.execute(
                select(Summary).where(Summary.work_id == work_id, Summary.scope == scope)
            )
        )
        .scalars()
        .all()
    )
    latest: dict[str, Summary] = {}
    for row in rows:
        cur = latest.get(row.ref_id)
        if cur is None or row.version > cur.version:
            latest[row.ref_id] = row
    return [(ref, row.version, row.text) for ref, row in sorted(latest.items())]


async def store_summary(
    session: AsyncSession, work_id: str, scope: str, ref_id: str, text: str
) -> None:
    """Append-only: new version if the text changes (idempotent otherwise)."""
    if not text:
        return
    rows = (
        (
            await session.execute(
                select(Summary).where(
                    Summary.work_id == work_id, Summary.scope == scope, Summary.ref_id == ref_id
                )
                .order_by(Summary.version.desc())
            )
        )
        .scalars()
        .all()
    )
    latest = rows[0] if rows else None
    if latest is not None and latest.text == text:
        return
    version = (latest.version if latest is not None else 0) + 1
    session.add(
        Summary(work_id=work_id, scope=scope, ref_id=ref_id, text=text, version=version)
    )
    await session.flush()


def _anchor_correction(labels: list[str]) -> str:
    """Repair correction: proper names absent from the provided summaries."""
    shown = " », « ".join(labels[:10])
    more = "" if len(labels) <= 10 else f" (+{len(labels) - 10} autres)"
    return (
        "Ta réponse précédente contenait des noms propres absents des résumés "
        f"fournis : « {shown} »{more}. N'emploie aucun nom propre qui ne figure "
        "pas littéralement dans les résumés fournis ; reprends les formes exactes."
    )


async def _fold_call(
    gateway: LlmGateway,
    session: AsyncSession,
    work: Work,
    label: str,
    entries: list[tuple[str, str]],
    *,
    prompt_version: str,
    key: str,
    role: str,
    thinking: bool | None = None,
) -> tuple[str, bool, int, bool]:
    """One fold: summaries -> condensed summary.

    Returns `(text, degraded, removed characters, not anchored)`.

    The fold is **bounded**, **repaired** and **anchored**:

    1. nominal call (budget and anchoring announced in the prompt);
    2. if the output is truncated (`LlmTruncatedError`), over budget, or contains
       a proper name absent from the inputs, **repair**: it is a *different
       call*, so it carries **its own idempotency key** (invariant 6);
    3. as a last resort, the summary is **mechanically bounded**
       (`bound_summary`): the fold remains complete, the summary is truncated --
       the degradation is reported (`degraded=True`) and counted in the phase
       summary;
    4. an invented label that resists the repair is **reported**
       (`unanchored=True`) without being fatal: the summary remains usable.

    A truncation that resists the repair propagates: a summary is not fabricated
    from an incomplete output (invariant 4).

    Session contract: `session` is dedicated to this fold (no foreign pending
    write); the commit before the repair is deliberate and preserves the
    idempotency cache (the committed nominal is reused).
    """
    reference = "\n".join(text for _ref, text in entries)
    nominal = CallPlan(
        role=role,
        messages=build_fold_messages(
            label, entries, work.source_language, work.target_language
        ),
        key=key,
        thinking=thinking,
    )
    # Budget repair: tightened budget + mention of the failure. Called as a
    # fallback of a truncation, then explicitly if the nominal output exceeds the
    # budget.
    repair = CallPlan(
        role=role,
        messages=build_fold_messages(
            label,
            entries,
            work.source_language,
            work.target_language,
            budget_chars=MAX_SUMMARY_CHARS // 2,
            correction=(
                "Ta réponse précédente était inutilisable (tronquée ou trop longue) : "
                f"produis un résumé de moins de {MAX_SUMMARY_CHARS} caractères, en gardant "
                "l'essentiel."
            ),
        ),
        key=idempotency_key(key, "repair"),
        thinking=thinking,
    )
    decision, _call = await gateway.complete_resilient(
        session=session,
        plan=nominal,
        schema=SummaryFold,
        prompt_version=prompt_version,
        replays=[repair],
    )
    summary = decision.summary
    over_budget = len(summary) > MAX_SUMMARY_CHARS
    invented = invented_labels(summary, reference) if reference else []
    if not over_budget and not invented:
        return summary, False, 0, False

    # Repair (budget or anchoring): distinct call, distinct key.
    #
    # Commit **before** the repair call: the nominal summary has already logged
    # its `llm_calls` row (flush). Keeping this transaction open during the
    # second HTTP call would hold the SQLite write lock (other writers wait then
    # fail with `database is locked`). The nominal is a valid and cached call:
    # committing loses nothing, the resume reuses it and only replays the repair
    # (invariant 6).
    await session.commit()
    if over_budget:
        plan = repair
        decision, _call = await gateway.complete_resilient(
            session=session,
            plan=plan,
            schema=SummaryFold,
            prompt_version=prompt_version,
        )
    else:
        plan = CallPlan(
            role=role,
            messages=build_fold_messages(
                label,
                entries,
                work.source_language,
                work.target_language,
                correction=_anchor_correction(invented),
            ),
            key=idempotency_key(key, "anchor"),
            thinking=thinking,
        )
        try:
            decision, _call = await gateway.complete_resilient(
                session=session,
                plan=plan,
                schema=SummaryFold,
                prompt_version=prompt_version,
            )
        except LlmTruncatedError:
            # The nominal is usable (within budget): a truncated anchoring repair
            # must not fail the fold. The nominal is kept and the non-anchored
            # label is reported (invariant 9).
            return summary, False, 0, True
    summary = decision.summary
    over_budget = len(summary) > MAX_SUMMARY_CHARS
    invented = invented_labels(summary, reference) if reference else []
    if not over_budget and not invented:
        return summary, False, 0, False
    if over_budget:
        bounded, dropped = bound_summary(summary)
        return bounded, True, dropped, bool(invented)
    return summary, False, 0, True


async def _fold(
    gateway: LlmGateway,
    session: AsyncSession,
    work: Work,
    label: str,
    entries: list[tuple[str, int, str]],
    *,
    prompt_version: str,
    model: str,
    key_tag: str,
    role: str = "analyst",
    thinking: bool | None = None,
    progress: FoldProgressFn | None = None,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
    concurrency: int = 1,
) -> tuple[str, int, int, int]:
    """Reduction of a list of summaries (map-reduce in batches of `CHUNK`).

    The key of the final fold is chained on the fingerprint of the **real
    inputs** (`root_digest`) -- the intermediate refs being synthetic (`s{i}@1`),
    a multi-level fold whose key would not depend on it would replay a stale
    summary after a change of an input (invariant 6 gap).

    The batches of the same level are independent: they run in parallel
    (`concurrency`, one DB session per batch); the levels remain sequential (one
    level folds the previous one). Returns `(summary, bounded summaries, removed
    characters, non-anchored summaries)`.
    """
    planned = fold_call_count(len(entries))
    done = 0
    degraded = 0
    dropped_chars = 0
    unanchored = 0

    async def _tick() -> None:
        nonlocal done
        done += 1
        if progress is not None:
            await progress(f"{label} — pliage {done}/{planned}")

    root_digest = _inputs_digest(entries)
    current = list(entries)
    step = 0
    while len(current) > CHUNK:
        indexed_chunks = [
            (step, i // CHUNK, current[i : i + CHUNK]) for i in range(0, len(current), CHUNK)
        ]

        async def _one(
            indexed: tuple[int, int, list[tuple[str, int, str]]],
        ) -> tuple[str, int, str, bool, int, bool]:
            step_idx, i, chunk = indexed
            digest = _inputs_digest(chunk)
            key = idempotency_key(
                "prepass-fold", work.id, f"{key_tag}.s{step_idx}.{i}", digest,
                FOLD_PROMPT_VERSION, prompt_version, model,
            )
            async with unit_session(session_factory, session) as s:
                summary, bounded, dropped, not_anchored = await _fold_call(
                    gateway,
                    s,
                    work,
                    label,
                    [(r, t) for r, _v, t in chunk],
                    prompt_version=prompt_version,
                    key=key,
                    role=role,
                    thinking=thinking,
                )
                # Along the way: the call (and its idempotent cache) survives a
                # stop -- the resume replays without regenerating (invariant 6).
                await s.commit()
            await _tick()
            return (
                f"{key_tag}.s{step_idx}.{i}",
                1,
                summary,
                bounded,
                dropped,
                not_anchored,
            )

        folded = await fan_out(indexed_chunks, _one, limit=unit_limit(session_factory, concurrency))
        degraded += sum(1 for item in folded if item[3])
        dropped_chars += sum(item[4] for item in folded)
        unanchored += sum(1 for item in folded if item[5])
        current = [
            (ref, version, text)
            for ref, version, text, _bounded, _dropped, _not_anchored in folded
        ]
        step += 1
    key = idempotency_key(
        "prepass-fold", work.id, key_tag, root_digest, FOLD_PROMPT_VERSION, prompt_version, model
    )
    summary, bounded, dropped, not_anchored = await _fold_call(
        gateway,
        session,
        work,
        label,
        [(r, t) for r, _v, t in current],
        prompt_version=prompt_version,
        key=key,
        role=role,
        thinking=thinking,
    )
    await session.commit()
    await _tick()
    return (
        summary,
        degraded + (1 if bounded else 0),
        dropped_chars + dropped,
        unanchored + (1 if not_anchored else 0),
    )


def _arc_entries(
    work: Work, arc: Arc, by_ref: dict[str, tuple[int, str]]
) -> list[tuple[str, int, str]]:
    """Fold entries of an arc: available chapter summaries, by chapter."""
    entries: list[tuple[str, int, str]] = []
    for chapter in work.chapters:
        if not (arc.chapter_start <= chapter.index <= arc.chapter_end):
            continue
        ref = f"{work.id}.c{chapter.index:04d}"
        if ref in by_ref:
            version, text = by_ref[ref]
            entries.append((ref, version, text))
    return entries


async def summary_fold_plan(session: AsyncSession, work: Work) -> int:
    """Number of planned fold calls (arcs + work): progress scale.

    Reproduces the selection of `build_arc_summaries`/`build_work_summary` so
    that the announced steps (`progress`) are exactly the ones emitted. The
    chapter summary retries are outside this scale: they have their own summary
    (`FoldOutcome.chapter_regenerated`/`chapter_unrepaired`) and are not folds.
    """
    chapters = await _latest_summaries(session, work.id, "chapter")
    by_ref = {ref: (version, text) for ref, version, text in chapters}
    total = 0
    arc_units = 0
    for arc in work.arcs:
        entries = _arc_entries(work, arc, by_ref)
        if not entries:
            continue
        arc_units += 1
        total += fold_call_count(len(entries))
    if arc_units:
        return total + fold_call_count(arc_units)
    if chapters:
        return fold_call_count(len(chapters))
    return 0


async def build_arc_summaries(
    gateway: LlmGateway,
    session: AsyncSession,
    work: Work,
    *,
    prompt_version: str,
    model: str,
    role: str = "analyst",
    thinking: bool | None = None,
    progress: FoldProgressFn | None = None,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
    concurrency: int = DEFAULT_PHASE_CONCURRENCY,
) -> FoldOutcome:
    """Arc summary per arc (reduction of chapter summaries). Phase summary.

    The arcs are independent (each folds its own chapter summaries): they run in
    parallel, one DB session per arc. Session budget: at most about `concurrency
    + active_arcs` for a positive concurrency (parallel fold batches only if few
    arcs -- `concurrency` split between the two levels); `concurrency = 0`
    (unlimited) has no phase bound and follows the number of items. Bound to know
    for sizing the pool (`db.engine.make_engine`).

    Before the reduction, the reported chapter summaries are retried once
    (`regenerate_chapter_summaries`): the summary exposes the successful retries
    (`chapter_regenerated`) and the non-fatal failures (`chapter_unrepaired`).
    """
    # Bounded retry of the reported chapter summaries (last segment omitted or
    # invented proper name): a single attempt per chapter, before the reduction.
    # The extraction prompt is fixed separately; this retry makes the run
    # repairable without loop and without fatal failure.
    repair = await regenerate_chapter_summaries(
        gateway,
        session,
        work,
        prompt_version=prompt_version,
        model=model,
        role=role,
        thinking=thinking,
    )
    chapters = await _latest_summaries(session, work.id, "chapter")
    by_ref = {ref: (version, text) for ref, version, text in chapters}
    # Residual deterministic audit of the chapter summaries (coverage of the last
    # segment and label anchoring): reported in the summary after the retry.
    chapter_issues = len(await audit_chapter_summaries(session, work))
    active: list[tuple[Arc, list[tuple[str, int, str]]]] = []
    for arc in work.arcs:
        entries = _arc_entries(work, arc, by_ref)
        if entries:
            active.append((arc, entries))
    limit = unit_limit(session_factory, concurrency)
    # 0 = unlimited (with a session factory): the fold batches remain so.
    chunk_parallelism = (
        0 if limit <= 0 else max(1, limit // min(limit, max(1, len(active))))
    )

    async def _one(item: tuple[Arc, list[tuple[str, int, str]]]) -> tuple[int, int, int, int]:
        arc, entries = item
        label = f"l'arc {arc.name or arc.index}, chapitres {arc.chapter_start}-{arc.chapter_end}"
        async with unit_session(session_factory, session) as s:
            summary, degraded, dropped, unanchored = await _fold(
                gateway,
                s,
                work,
                label,
                entries,
                prompt_version=prompt_version,
                model=model,
                key_tag=arc_ref_id(work.id, arc.index),
                role=role,
                thinking=thinking,
                progress=progress,
                session_factory=session_factory if chunk_parallelism != 1 else None,
                concurrency=chunk_parallelism,
            )
            await store_summary(s, work.id, "arc", arc_ref_id(work.id, arc.index), summary)
            await s.commit()
        return 1, degraded, dropped, unanchored

    counts = await fan_out(active, _one, limit=limit)
    return FoldOutcome(
        units=sum(unit for unit, _degraded, _dropped, _unanchored in counts),
        degraded=sum(degraded for _unit, degraded, _dropped, _unanchored in counts),
        dropped_chars=sum(dropped for _unit, _degraded, dropped, _unanchored in counts),
        unanchored=sum(unanchored for _unit, _degraded, _dropped, unanchored in counts),
        chapter_issues=chapter_issues,
        chapter_regenerated=repair.regenerated,
        chapter_unrepaired=repair.unrepaired,
    )


async def build_work_summary(
    gateway: LlmGateway,
    session: AsyncSession,
    work: Work,
    *,
    prompt_version: str,
    model: str,
    role: str = "analyst",
    thinking: bool | None = None,
    progress: FoldProgressFn | None = None,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
    concurrency: int = DEFAULT_PHASE_CONCURRENCY,
) -> FoldOutcome:
    """Work summary: reduction of the arc summaries (or chapter summaries without arc)."""
    entries = await _latest_summaries(session, work.id, "arc")
    label = "l'œuvre entière, par arcs"
    if not entries:
        entries = await _latest_summaries(session, work.id, "chapter")
        label = "l'œuvre entière, par chapitres"
    if not entries:
        return FoldOutcome(units=0)
    summary, degraded, dropped, unanchored = await _fold(
        gateway,
        session,
        work,
        label,
        entries,
        prompt_version=prompt_version,
        model=model,
        key_tag=work_ref_id(work.id),
        role=role,
        thinking=thinking,
        progress=progress,
        session_factory=session_factory,
        concurrency=concurrency,
    )
    await store_summary(session, work.id, "work", work_ref_id(work.id), summary)
    await session.commit()
    return FoldOutcome(
        units=1,
        degraded=degraded,
        dropped_chars=dropped,
        unanchored=unanchored,
        summary=summary,
    )
