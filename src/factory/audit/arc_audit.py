"""Per-work consistency audit (M4): deterministic checks, without LLM.

Checks terminology consistency over all final translations: term variants (same
entity translated differently), entities without a decision, tu/vous
inconsistencies. Since G-2, it also adds **deterministic stylometry** (per
chapter then per arc, bounded z-score). Results are usable for targeted
invalidation: the closed loop (`closed_loop.py`, G-1) reopens the localized
`blocking` discrepancies.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping, Sequence
from typing import Any, cast

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from factory.audit import style
from factory.audit.findings import AuditFinding, AuditResult
from factory.bible.short_forms import (
    distinctive_tokens,
    is_strict_short_form,
    outermost_match_forms,
    present_short_runs,
)
from factory.context.alias_index import AliasIndex
from factory.context.assembler import (
    Window,
    _address_rules_a_date,
    _decision_by_entity,
    _present_entities_at_date,
)
from factory.db.orm import Arc as ArcRow
from factory.db.orm import Chapter, Segment, Translation
from factory.db.orm import Work as WorkRow
from factory.languages import NameQaRules, get_profile
from factory.models.bible import Bible, Entity, TermDecision
from factory.models.ir import Segment as IRSegment
from factory.models.qa import CheckSeverity
from factory.orchestration.progress import counter, progress_event
from factory.qa import term_check
from factory.qa.address_matrix import register_violates, resolve_segment_address
from factory.qa.deterministic import _drop_compound_embedded_matches, check_numbers

FINAL_STATUSES = ("accepted", "flagged")
TRANSLATED_TYPES = {"dialogue", "narration", "poem", "system", "title"}

# Step progress (W6 fine): payload `{phase, current, total, message}`.
ProgressFn = Callable[[dict[str, Any]], Awaitable[None]]


async def _report(
    progress: ProgressFn | None,
    phase: str,
    current: int,
    total: int,
    message: str = "",
    *,
    overall: dict[str, Any] | None = None,
    task: dict[str, Any] | None = None,
) -> None:
    if progress is None:
        return
    await progress(
        progress_event(phase, current, total, message, overall=overall, task=task)
    )


async def load_final_translation_rows(
    session: AsyncSession, segment_ids: Sequence[str]
) -> dict[str, tuple[int, str]]:
    """Best final row per segment: `(row id, text)`.

    Tie-break `(attempt, id)`: same rule as the pipeline and the export -- two
    attempts with the same number are never separated by the order of the SQL
    query (determinism of the audit and of the stylistic sampling).
    """
    ids = list(segment_ids)
    if not ids:
        return {}
    rows = (
        (
            await session.execute(
                select(Translation).where(
                    Translation.segment_id.in_(ids),
                    Translation.status.in_(FINAL_STATUSES),
                )
            )
        )
        .scalars()
        .all()
    )
    best: dict[str, tuple[int, int, str]] = {}
    for row in rows:
        key = (row.attempt, row.id)
        current = best.get(row.segment_id)
        if current is None or key > (current[0], current[1]):
            best[row.segment_id] = (row.attempt, row.id, row.texte)
    return {sid: (value[1], value[2]) for sid, value in best.items()}


def _present_generic_tokens(
    decision: TermDecision,
    entity: Entity | None,
    text: str,
    source_forms: Sequence[str],
    target_language: str,
    mode: term_check.MatchMode,
    rules: NameQaRules,
) -> list[str]:
    """Generic tokens present, if the source made the term generic.

    Same rule as the deterministic name check (fix w002, `check_names`): when a
    decision carries a long form (`星耀联邦` -> "Federation of Xingyao") but the
    source only uses **strictly shorter / generic** aliases (`联邦`), a
    distinctive token of the decided form present in the target ("the
    Federation") is an accepted trace -- the full specific variant must not be
    required.

    The safeguard is the same: **all** matched source forms must be strictly
    shorter than the canonical form. A mention of the full canonical form, or of
    an alias of equal or greater length, keeps the strict behavior (a different
    specific form is still reported).
    """
    if entity is None or not source_forms:
        return []
    if not all(
        is_strict_short_form(form, entity.canonical_form) for form in source_forms
    ):
        return []
    return [
        token
        for token in distinctive_tokens(decision.target_form, rules)
        if term_check.term_present(token, text, mode, target_language=target_language)
    ]


def check_term_variants(
    segments: Sequence[Segment],
    translations: dict[str, str],
    bible: Bible,
    alias_index: AliasIndex,
    target_language: str = "fr",
    *,
    decisions: Mapping[str, TermDecision] | None = None,
    visible_entities: set[str] | None = None,
    source_language: str = "zh-s",
) -> list[AuditFinding]:
    """Same entity translated differently: the bible term is absent from the translation.

    Matching by `qa.term_check` (word boundaries + inflections according to the
    target language profile, never a substring); stray insertions (correct term
    present + residual core outside the decided form) are reported as variants.

    G-3: `decisions` is the **dated map** (`_decision_by_entity`) and
    `visible_entities` the entities revealed at the chapter (prompt and QA) --
    otherwise a future decision or a not-yet-revealed alias would produce a
    false discrepancy. By default (historical calls): all decisions, no filter.

    **Short alias tolerance** (same rule as the name QA, FP measured on `w001`):
    the matcher keeps the **form** of each external occurrence
    (`outermost_match_forms`). When **all** matched source forms are aliases
    **strictly shorter** than the canonical form of the entity, a contiguous
    edge of the target form carrying at least two full words is accepted
    (`Li Yao` for `Li Yao the Vulture`, `Peng Hai` for
    `Peng Hai, the demonic Blade`). A mention of the full canonical form, or of
    an alias of equal or greater length, keeps the strict behavior: inversion
    and omission remain `blocking`.

    **Covered generic** (aligned with the deterministic name check, fix w002):
    when a decision carries a long form (`星耀联邦` ->
    "Federation of Xingyao") and the source only uses **strictly shorter /
    generic** aliases (`联邦`), a distinctive token of the decided form present
    in the target ("the Federation") is accepted; the full specific variant is
    not required. A full canonical source form, an alias of equal or greater
    length, or a target without any distinctive token keep the strict behavior
    (a different specific variant and an absent mandatory term remain
    `blocking`).
    """
    decision_by_entity = (
        dict(decisions)
        if decisions is not None
        else {d.entity_id: d for d in bible.decisions}
    )
    entity_by_id = {e.id: e for e in bible.entities}
    decided_forms = tuple(d.target_form for d in decision_by_entity.values())
    aliases_by_entity: dict[str, list[str]] = {}
    for a in bible.aliases:
        aliases_by_entity.setdefault(a.entity_id, []).append(a.alias_form)
    name_rules = get_profile(target_language).qa.names
    source_suffixes = get_profile(source_language).alias_compound_suffixes
    findings: list[AuditFinding] = []
    for seg in segments:
        if seg.type not in TRANSLATED_TYPES:
            continue
        fr = translations.get(seg.id)
        if fr is None:
            continue
        forms_by_entity: dict[str, list[str]] = {}
        # Same compound filter as the QA and the gender check (w004):
        # `小黑` inside `小黑点` is not a mention of the entity Xiao Hei.
        for match in outermost_match_forms(
            _drop_compound_embedded_matches(
                alias_index.detect(seg.source_text),
                seg.source_text,
                source_suffixes,
            )
        ):
            if visible_entities is not None and match.entity_id not in visible_entities:
                continue
            forms_by_entity.setdefault(match.entity_id, []).append(match.form)
        for entity_id, source_forms in forms_by_entity.items():
            decision = decision_by_entity.get(entity_id)
            if decision is None:
                continue
            entity = entity_by_id.get(entity_id)
            mode = term_check.mode_for(entity.type if entity is not None else None)
            full_present = term_check.term_present(
                decision.target_form, fr, mode, target_language=target_language
            )
            short_runs = present_short_runs(
                decision, entity, fr, target_language, mode, name_rules, source_forms
            )
            # Bare generic form (`联邦` -> "the Federation") on a long decision:
            # same tolerance as the deterministic name check.
            generic_tokens = _present_generic_tokens(
                decision,
                entity,
                fr,
                source_forms,
                target_language,
                mode,
                name_rules,
            )
            if not full_present and not short_runs and not generic_tokens:
                findings.append(
                    AuditFinding(
                        kind="term_variant",
                        entity_id=entity_id,
                        segment_id=seg.id,
                        details=f"terme « {decision.target_form} » absent",
                        source_form=(
                            source_forms[0]
                            if source_forms
                            else (entity.canonical_form if entity is not None else None)
                        ),
                        target_form=decision.target_form,
                    )
                )
                continue
            others = tuple(f for f in decided_forms if f != decision.target_form)
            strays = term_check.find_stray_forms(
                decision.target_form,
                fr,
                (*others, *short_runs, *generic_tokens),
                target_language=target_language,
                mode=mode,
                alias_forms=tuple(aliases_by_entity.get(entity_id, ())),
            )
            if strays:
                sample = ", ".join(s.core for s in strays[:3])
                findings.append(
                    AuditFinding(
                        kind="term_variant",
                        entity_id=entity_id,
                        segment_id=seg.id,
                        details=(
                            f"insertion parasite « {sample} » à côté de « {decision.target_form} »"
                        ),
                        source_form=(
                            source_forms[0]
                            if source_forms
                            else (entity.canonical_form if entity is not None else None)
                        ),
                        target_form=decision.target_form,
                    )
                )
    return findings


def check_new_entities(
    segments: Sequence[Segment],
    bible: Bible,
    alias_index: AliasIndex,
    seen: set[str] | None = None,
    *,
    decided: set[str] | None = None,
    visible_entities: set[str] | None = None,
) -> list[AuditFinding]:
    """Entities present in the source but without a terminology decision **to date**.

    `seen` (optional) shares deduplication across several segment batches -- an
    entity yields only one finding over the whole work. G-3: `decided` is the map
    of decisions valid at the chapter and `visible_entities` the revealed
    entities (prompt and QA); an entity not yet revealed is not reported, and
    the finding carries the **segment** of first appearance.
    """
    decided_set = decided if decided is not None else {d.entity_id for d in bible.decisions}
    entity_by_id = {e.id: e for e in bible.entities}
    findings: list[AuditFinding] = []
    if seen is None:
        seen = set()
    for seg in segments:
        entity_ids = alias_index.entities_in(seg.source_text)
        if visible_entities is not None:
            entity_ids &= visible_entities
        for entity_id in entity_ids:
            if entity_id in seen or entity_id in decided_set:
                continue
            seen.add(entity_id)
            ent = entity_by_id.get(entity_id)
            label = ent.canonical_form if ent is not None else entity_id
            findings.append(
                AuditFinding(
                    kind="new_entity",
                    entity_id=entity_id,
                    segment_id=seg.id,
                    details=f"entité « {label} » sans décision",
                )
            )
    return findings


def check_tu_vous(
    segments: Sequence[Segment],
    translations: dict[str, str],
    bible: Bible,
    alias_index: AliasIndex,
    target_language: str = "fr",
    *,
    chapter_index: int | None = None,
    present: set[str] | None = None,
    source_language: str = "zh-s",
) -> list[AuditFinding]:
    """T-V inconsistencies **per segment**, **dated** rules (G-3).

    Same resolution as the prompt (`_address_rules_a_date`) and same register
    resolution as the QA (`qa.address_matrix.resolve_segment_address`).
    Unlike the QA, the audit has no scene analysis: the explicit source register
    decides first, otherwise the direction is assigned by the dialogue structure
    and **only** the speaker -> addressee rule applies; undeterminable direction
    = segment not judged. Applying both directions at once made every output
    faulty and made the rounds oscillate (finding w004). A rule is applied only
    to segments where **both entities of the pair** are detected; each faulty
    segment becomes a targeted finding (`segment_id`), reopenable by the closed
    loop.

    `present` (G-3): entities revealed at the chapter
    (`_present_entities_at_date`, the same filter as the prompt); failing that,
    all entities detected in the provided segments (historical call).
    """
    profile = get_profile(target_language)
    if profile.politeness is None:
        return []
    markers = profile.politeness.markers
    entity_by_id = {e.id: e for e in bible.entities}

    # Grouping by chapter: the caller may provide a specific chapter,
    # otherwise `chapter_index` (IR) is read -- the audit always goes per chapter.
    groups: dict[int, list[Segment]] = {}
    for seg in segments:
        idx = chapter_index if chapter_index is not None else int(
            getattr(seg, "chapter_index", 0)
        )
        groups.setdefault(idx, []).append(seg)

    def _label(entity_a_id: str, entity_b_id: str) -> str:
        a = entity_by_id.get(entity_a_id)
        b = entity_by_id.get(entity_b_id)
        return (
            f"{a.canonical_form if a else entity_a_id}"
            f"↔{b.canonical_form if b else entity_b_id}"
        )

    findings: list[AuditFinding] = []
    source_suffixes = get_profile(source_language).alias_compound_suffixes
    for idx, group in sorted(groups.items()):
        chapter_present = (
            set(present)
            if present is not None
            else alias_index.entities_in("\n".join(s.source_text for s in group))
        )
        rules = _address_rules_a_date(bible, chapter_present, idx)
        if not rules:
            continue
        for seg in group:
            if seg.type not in TRANSLATED_TYPES:
                continue
            text = translations.get(seg.id)
            if text is None:
                continue
            segment_entities = {
                match.entity_id
                for match in _drop_compound_embedded_matches(
                    alias_index.detect(seg.source_text),
                    seg.source_text,
                    source_suffixes,
                )
            }
            applicable = [
                rule
                for rule in rules
                if rule.entity_a in segment_entities
                and rule.entity_b in segment_entities
            ]
            if not applicable:
                continue
            resolved = resolve_segment_address(
                seg.source_text,
                applicable,
                alias_index,
                source_language,
                infer_direction=seg.type == "dialogue",
            )
            if resolved is None:
                continue
            expected, speaker, addressee = resolved
            if not register_violates(expected, text, markers):
                continue
            if speaker is not None and addressee is not None:
                label = _label(speaker, addressee)
                entity_id = speaker
            else:
                label = _label(applicable[0].entity_a, applicable[0].entity_b)
                entity_id = applicable[0].entity_a
            wrong = "vous" if expected == "tu" else "tu"
            findings.append(
                AuditFinding(
                    kind="tu_vous",
                    entity_id=entity_id,
                    segment_id=seg.id,
                    details=f"{label} : « {wrong} » mais règle « {expected} »",
                )
            )
    return findings


async def audit_work(
    session: AsyncSession,
    work_id: str,
    bible: Bible,
    alias_index: AliasIndex,
    *,
    progress: ProgressFn | None = None,
    style_z: float | None = None,
    style_min_arcs: int | None = None,
) -> AuditResult:
    """Deterministic consistency audit over all final translations of the work.

    `progress` (W6 fine): one step per chapter for the
    `terminology variants` and `entities without decision` checks, a single
    phase for `tu/vous`, then one step per chapter for `stylometry` and a
    `stylistic drift` phase -- payload `{phase, current, total, message}`.

    `style_z` / `style_min_arcs`: G-2 thresholds (defaults pre-registered in
    `audit/style.py`, overridable by the caller's `Settings`).
    """
    target_language = "fr"
    source_language = "zh-s"
    work_row = await session.get(WorkRow, work_id)
    if work_row is not None:
        target_language = work_row.target_language
        source_language = work_row.source_language or source_language

    segment_rows = (
        (
            await session.execute(
                select(Segment)
                .join(Chapter, Segment.chapter_id == Chapter.id)
                .where(Chapter.work_id == work_id)
            )
        )
        .scalars()
        .all()
    )
    segment_ids = [s.id for s in segment_rows]
    if not segment_ids:
        return AuditResult(work_id=work_id)

    translation_rows = await load_final_translation_rows(session, segment_ids)
    translations = {sid: value[1] for sid, value in translation_rows.items()}

    # Chapter grouping (index order): progress steps and deterministic
    # traversal, independent of the order of the SQL query.
    chapter_rows = (
        (
            await session.execute(
                select(Chapter.id, Chapter.index, Chapter.arc_id).where(
                    Chapter.work_id == work_id
                )
            )
        )
        .all()
    )
    index_by_id = {str(cid): int(idx) for cid, idx, _ in chapter_rows}
    arc_by_chapter = {str(cid): arc_id for cid, _, arc_id in chapter_rows}
    rows_by_chapter: dict[str, list[Segment]] = {}
    for seg in segment_rows:
        rows_by_chapter.setdefault(seg.chapter_id, []).append(seg)
    ordered_ids = [cid for cid, _ in sorted(index_by_id.items(), key=lambda t: t[1])]
    total = len(ordered_ids)

    # Global gauge: each check traverses all segments of the work.
    segment_count = {cid: len(rows_by_chapter.get(cid, [])) for cid in ordered_ids}
    checks_total = 5 * len(segment_ids)
    checks_done = 0

    def _overall() -> dict[str, Any]:
        return counter(checks_done, checks_total, "segments", "audit")

    def _task(current: int, task_total: int, label: str, unit: str = "chapters") -> dict[str, Any]:
        return counter(current, task_total, unit, label)

    # G-3: **dated** context per chapter -- same filters as the prompt
    # (`_present_entities_at_date`) and same decisions as the assembly
    # (`_decision_by_entity`, `valid_from/to` ranges). Historical audits
    # (without these filters) reported future decisions and aliases.
    chapter_context: dict[str, tuple[int, set[str], dict[str, TermDecision]]] = {}
    for cid in ordered_ids:
        chapter_index = index_by_id[cid]
        window = Window(
            work_id=work_id,
            chapter_index=chapter_index,
            segments=cast(tuple[IRSegment, ...], tuple(rows_by_chapter.get(cid, []))),
        )
        chapter_context[cid] = (
            chapter_index,
            set(_present_entities_at_date(alias_index, window, bible)),
            _decision_by_entity(bible, chapter_index),
        )

    findings: list[AuditFinding] = []
    await _report(
        progress,
        "variantes terminologiques",
        0,
        total,
        overall=_overall(),
        task=_task(0, total, "audit_checks"),
    )
    for k, cid in enumerate(ordered_ids, start=1):
        _, visible, decisions = chapter_context[cid]
        findings.extend(
            check_term_variants(
                rows_by_chapter.get(cid, []),
                translations,
                bible,
                alias_index,
                target_language,
                decisions=decisions,
                visible_entities=visible,
                source_language=source_language,
            )
        )
        checks_done += segment_count[cid]
        await _report(
            progress,
            "variantes terminologiques",
            k,
            total,
            f"chapitre {index_by_id[cid]}",
            overall=_overall(),
            task=_task(k, total, "audit_checks"),
        )

    await _report(
        progress,
        "entités sans décision",
        0,
        total,
        overall=_overall(),
        task=_task(0, total, "audit_checks"),
    )
    seen: set[str] = set()
    for k, cid in enumerate(ordered_ids, start=1):
        _, visible, decisions = chapter_context[cid]
        findings.extend(
            check_new_entities(
                rows_by_chapter.get(cid, []),
                bible,
                alias_index,
                seen=seen,
                decided=set(decisions),
                visible_entities=visible,
            )
        )
        checks_done += segment_count[cid]
        await _report(
            progress,
            "entités sans décision",
            k,
            total,
            f"chapitre {index_by_id[cid]}",
            overall=_overall(),
            task=_task(k, total, "audit_checks"),
        )

    await _report(
        progress, "tu/vous", 0, 1, overall=_overall(), task=_task(0, 1, "tu_vous", "steps")
    )
    for cid in ordered_ids:
        chapter_index, visible, _ = chapter_context[cid]
        findings.extend(
            check_tu_vous(
                rows_by_chapter.get(cid, []),
                translations,
                bible,
                alias_index,
                target_language,
                chapter_index=chapter_index,
                present=visible,
                source_language=source_language,
            )
        )
    checks_done += len(segment_ids)
    await _report(
        progress, "tu/vous", 1, 1, overall=_overall(), task=_task(1, 1, "tu_vous", "steps")
    )

    # Localized `blocking` deterministic defects (invariant 8, G-1): the closed
    # loop must not ignore a blocking publication check (finding w005:
    # `8000 absent` remained `flagged` after the translation repair rounds).
    # `numbers` is the only localized blocking deterministic check not already
    # covered by the audit checks (`term_variant`, `tu_vous`); `names` and QA
    # `tu_vous` remain `warning` by design.
    await _report(
        progress,
        "nombres",
        0,
        total,
        overall=_overall(),
        task=_task(0, total, "audit_checks"),
    )
    for k, cid in enumerate(ordered_ids, start=1):
        chapter_segments = rows_by_chapter.get(cid, [])
        chapter_window = Window(
            work_id=work_id,
            chapter_index=index_by_id[cid],
            segments=cast(tuple[IRSegment, ...], tuple(chapter_segments)),
        )
        numbers_check = check_numbers(
            chapter_window, translations, source_language, target_language
        )
        if not numbers_check.passed and numbers_check.severity == CheckSeverity.BLOCKING:
            by_id = {seg.id: seg for seg in chapter_segments}
            for segment_id in numbers_check.segment_ids:
                segment = by_id.get(segment_id)
                if segment is None:
                    continue
                # Per-segment detail: the check replayed on a single segment
                # keeps a stable and strictly local `details` (the finding key
                # does not embed the other defects of the chapter).
                single = Window(
                    work_id=work_id,
                    chapter_index=index_by_id[cid],
                    segments=cast(tuple[IRSegment, ...], (segment,)),
                )
                detail_check = check_numbers(
                    single, translations, source_language, target_language
                )
                findings.append(
                    AuditFinding(
                        kind="numbers",
                        segment_id=segment_id,
                        details=detail_check.details or numbers_check.details or "nombre(s) absent(s)",
                    )
                )
        checks_done += segment_count[cid]
        await _report(
            progress,
            "nombres",
            k,
            total,
            f"chapitre {index_by_id[cid]}",
            overall=_overall(),
            task=_task(k, total, "audit_checks"),
        )

    # G-2: deterministic stylometry per chapter then per arc, bounded z-score.
    profile = get_profile(target_language)
    await _report(
        progress,
        "stylométrie",
        0,
        total,
        overall=_overall(),
        task=_task(0, total, "style_metrics"),
    )
    chapter_metrics: dict[str, style.StyleMetrics] = {}
    for k, cid in enumerate(ordered_ids, start=1):
        chapter_metrics[cid] = style.chapter_style_metrics(
            rows_by_chapter.get(cid, []), translations, profile
        )
        checks_done += segment_count[cid]
        await _report(
            progress,
            "stylométrie",
            k,
            total,
            f"chapitre {index_by_id[cid]}",
            overall=_overall(),
            task=_task(k, total, "style_metrics"),
        )

    arc_rows = (
        (await session.execute(select(ArcRow.id, ArcRow.index, ArcRow.name).where(ArcRow.work_id == work_id)))
        .all()
    )
    arcs_by_index: dict[int, style.ArcStyle] = {}
    for arc_id, arc_index, arc_name in arc_rows:
        metrics = style.StyleMetrics()
        for cid, c_arc in arc_by_chapter.items():
            if str(c_arc) == str(arc_id) and cid in chapter_metrics:
                metrics = metrics.merge(chapter_metrics[cid])
        if metrics.measured:
            arcs_by_index[int(arc_index)] = style.ArcStyle(
                index=int(arc_index), name=arc_name, metrics=metrics
            )
    await _report(
        progress, "dérive stylistique", 0, 1, overall=_overall(), task=_task(0, 1, "style_drift", "steps")
    )
    drifts = style.detect_style_drift(
        [arcs_by_index[index] for index in sorted(arcs_by_index)],
        z_threshold=style.STYLE_DRIFT_Z if style_z is None else style_z,
        min_arcs=style.STYLE_DRIFT_MIN_ARCS if style_min_arcs is None else style_min_arcs,
    )
    findings.extend(style.style_drift_findings(drifts))
    await _report(
        progress, "dérive stylistique", 1, 1, overall=_overall(), task=_task(1, 1, "style_drift", "steps")
    )

    return AuditResult(
        work_id=work_id,
        findings=findings,
        segments_checked=sum(1 for s in segment_rows if s.type in TRANSLATED_TYPES),
    )
