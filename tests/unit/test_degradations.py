"""Visible degradations (A-8, D-Q9): variant cap, unfound forms,
language profile fallback, skipped seam - pure functions of the job report.
"""

from __future__ import annotations

from factory.languages import fallback_language_codes
from factory.models.bible import EntityType
from factory.models.ir import Chapter, Segment, Work
from factory.models.prepass import ChapterExtraction, ExtractedEntity, RegisterInfo
from factory.prepass import reduce as reduce_mod


def _seg(work_id: str, chapter: int, index: int, text: str) -> Segment:
    return Segment(
        id=f"{work_id}.c{chapter:04d}.p{index:05d}",
        chapter_index=chapter,
        index=index,
        source_text=text,
        source_hash="h",
        char_count=len(text),
    )


def _work_with_chapter(texts: list[str]) -> Work:
    segments = [_seg("w1", 1, i, text) for i, text in enumerate(texts, start=1)]
    chapter = Chapter(index=1, char_count=sum(len(t) for t in texts), segments=segments)
    return Work(id="w1", title="T", chapters=[chapter])


def _ext(entities: list[ExtractedEntity]) -> ChapterExtraction:
    return ChapterExtraction(
        entities=entities,
        register_info=RegisterInfo(dominant="martial"),
        summary="Résumé.",
    )


def _char(form: str) -> ExtractedEntity:
    return ExtractedEntity(form=form, type=EntityType.CHARACTER, role="protagonist")


def test_unfound_forms_reports_hallucinations_only() -> None:
    """A hallucinated form is reported; a real form never is."""
    work = _work_with_chapter(["林黛玉 arrives at 洛阳城.", "She waits."])
    extractions = {
        1: _ext([_char("林黛玉"), _char("神秘人")]),
        2: _ext([_char("神秘人")]),
    }
    assert reduce_mod.unfound_forms(work, extractions) == ["神秘人"]


def test_unfound_forms_strips_segment_id_prefix() -> None:
    """A form rendered with the segment ID prefix stays a real form."""
    work = _work_with_chapter(["Lin Daiyu bows."])
    extractions = {1: _ext([_char("[w1.c0001.p00001]Lin Daiyu")])}
    assert reduce_mod.unfound_forms(work, extractions) == []


def test_unfound_forms_deterministic_order() -> None:
    """Distinct forms, sorted: the report is deterministic."""
    work = _work_with_chapter(["Alpha walks."])
    extractions = {1: _ext([_char("Zeta"), _char("Beta"), _char("Alpha")])}
    assert reduce_mod.unfound_forms(work, extractions) == ["Beta", "Zeta"]


def test_variant_batch_plan_covers_all_candidates() -> None:
    """D-3: the batch plan covers **all** pairs - structural remainder zero.

    The silent cap of 100 is replaced by batch processing:
    105 candidates -> 11 batches, no pair left unprocessed (pre-registered threshold
    "remainder = 0": if a cap returns, this coverage breaks).
    """
    entities = [_char(f"名{i:03d}") for i in range(105)]
    entities += [_char(f"名{i:03d}号") for i in range(105)]
    extractions = {1: _ext(entities)}
    groups = reduce_mod.mention_groups(extractions)
    candidates = reduce_mod.variant_candidates(groups)
    assert len(candidates) == 105
    batches = reduce_mod.variant_batch_plan(candidates)
    scheduled = [pair for batch in batches for pair in batch]
    assert sorted(scheduled) == sorted(candidates), "aucune paire hors du plan de lots"
    assert len(batches) == 11, "lots de 10 — la traîne reste couverte"
    assert all(len(batch) <= 10 for batch in batches)


def test_variant_min_len_by_script() -> None:
    """D-3: length threshold per script (source profile), not a global constant."""
    from factory.languages import get_profile

    assert get_profile("zh-s").term_rules.variant_min_len == 2
    assert get_profile("en").term_rules.variant_min_len >= 2


def test_fallback_language_codes_reports_unregistered_only() -> None:
    """Only languages outside the registry are reported (`other` fallback)."""
    assert fallback_language_codes(source="sv", target="fr") == {"source": "sv"}
    assert fallback_language_codes(source="zh-s", target="fr") == {}
    # E-6: ko/ru/de/es/it/pt are declared profiles - no more fallback.
    assert fallback_language_codes(source="ko", target="pt") == {}
    # Normalization applied before comparison with the registry.
    assert fallback_language_codes(source="en_US", target="fr-CA") == {}
    assert fallback_language_codes(source="eng", target="fra") == {}
    # Chinese without a resolved variant: `zh` key absent from the registry = real fallback.
    assert fallback_language_codes(source="zh") == {"source": "zh"}


def test_fallback_language_codes_ignores_missing_values() -> None:
    """An absent code is not a fallback: it is missing data (import)."""
    assert fallback_language_codes(source=None, target="") == {}
