"""Omission detection tests (C2.3): ratio per segment-type stratum
vs window median, empty targets, threshold per source language profile."""

from __future__ import annotations

from factory.context.assembler import Window
from factory.models.ir import Segment, SegmentType, source_hash
from factory.qa.omission import check_omission


def _seg(
    i: int, source: str, target_len: int, seg_type: SegmentType = SegmentType.NARRATION
) -> tuple[Segment, str]:
    seg_id = f"w1.c0001.p{i:05d}"
    seg = Segment(
        id=seg_id,
        chapter_index=1,
        index=i,
        source_text=source,
        source_hash=source_hash(source),
        char_count=len(source),
        type=seg_type,
    )
    # Target of targeted length (dummy content, only the length counts).
    return seg, "x" * target_len


def _window(*segs: Segment) -> Window:
    return Window(work_id="w1", chapter_index=1, segments=tuple(segs))


def test_omission_detected_short_segment() -> None:
    """A segment clearly shorter than the window rhythm is flagged."""
    # 5 source segments of 100 chars. -> targets ~200 chars. (ratio ~2); one at 40 chars.
    pairs = [_seg(i, "源" * 100, 200) for i in range(4)]
    odd, odd_target = _seg(9, "源" * 100, 40)
    segs = [s for s, _t in pairs] + [odd]
    translations = {s.id: t for s, t in pairs}
    translations[odd.id] = odd_target
    check = check_omission(_window(*segs), translations)
    assert not check.passed
    assert odd.id in (check.details or "")
    assert "omission probable" in (check.details or "")
    assert check.segment_ids == [odd.id], "IDs stables des segments suspects"


def test_omission_passes_uniform_window() -> None:
    """Homogeneous window: no flag."""
    pairs = [_seg(i, "源" * 100, 200) for i in range(5)]
    translations = {s.id: t for s, t in pairs}
    assert check_omission(_window(*(s for s, _t in pairs)), translations).passed


def test_omission_ignores_short_sources() -> None:
    """Source segments too short: volatile ratio, out of scope.

    The threshold comes from the source language profile (zh-s: 10 chars.) - the 9-char.
    segment would be flagged if it were usable (ratio 0.11, deficit 17 chars.).
    """
    pairs = [_seg(i, "源" * 100, 200) for i in range(4)]
    tiny, tiny_target = _seg(9, "源" * 9, 1)  # ratio ~0.11 but source too short
    segs = [s for s, _t in pairs] + [tiny]
    translations = {s.id: t for s, t in pairs}
    translations[tiny.id] = tiny_target
    check = check_omission(_window(*segs), translations)
    assert check.passed, "sous le seuil du profil zh-s (10 car.) : hors périmètre"
    assert check.segment_ids == []


def test_omission_threshold_follows_source_profile() -> None:
    """The source length threshold follows the profile: zh-s (10) uses what fr (20) ignores."""
    pairs = [_seg(i, "源" * 100, 200) for i in range(4)]
    tiny, tiny_target = _seg(9, "源" * 15, 1)  # ratio ~0.07, deficit ~29 chars.
    segs = [s for s, _t in pairs] + [tiny]
    translations = {s.id: t for s, t in pairs}
    translations[tiny.id] = tiny_target
    # zh-s (min 10 chars.): the segment is usable -> flagged.
    check = check_omission(_window(*segs), translations, "zh-s")
    assert not check.passed
    assert check.segment_ids == [tiny.id]
    # fr (min 20 chars.): source too short -> out of scope.
    fr_check = check_omission(_window(*segs), translations, "fr")
    assert fr_check.passed
    assert fr_check.segment_ids == []


def test_omission_empty_target_detected() -> None:
    """Empty target on a long segment: certain omission."""
    pairs = [_seg(i, "源" * 100, 200) for i in range(4)]
    odd, _ = _seg(9, "源" * 100, 0)
    segs = [s for s, _t in pairs] + [odd]
    translations = {s.id: t for s, t in pairs}
    translations[odd.id] = ""
    check = check_omission(_window(*segs), translations)
    assert not check.passed
    assert odd.id in (check.details or "")
    assert check.segment_ids == [odd.id]


def test_omission_half_empty_window_flagged() -> None:
    """A half-empty window is never accepted silently (median >= 0).

    Empty targets are excluded from the median and flagged directly: the
    baseline does not collapse and the pass is not silent.
    """
    healthy = [_seg(i, "源" * 100, 200) for i in range(2)]
    empties = [_seg(10 + i, "源" * 100, 0) for i in range(2)]
    segs = [s for s, _t in healthy + empties]
    translations = {s.id: t for s, t in healthy}
    translations.update({s.id: "" for s, _t in empties})
    check = check_omission(_window(*segs), translations)
    assert not check.passed
    assert check.segment_ids == [s.id for s, _t in empties]
    assert "cible vide" in (check.details or "")


def test_omission_strata_do_not_flag_healthy_narration() -> None:
    """Per-type strata: the poems median does not flag a healthy narration.

    Window rich in poems (ratio ~6): with a global median, the healthy
    narration (ratio 1.5) fell below 0.35 x median. Each stratum has its baseline.
    """
    poems = [_seg(i, "源" * 100, 600, SegmentType.POEM) for i in range(5)]
    narrations = [_seg(10 + i, "源" * 100, 150) for i in range(3)]
    pairs = poems + narrations
    translations = {s.id: t for s, t in pairs}
    check = check_omission(_window(*(s for s, _t in pairs)), translations)
    assert check.passed, "narration saine non signalée (baseline de sa strate)"
    assert check.segment_ids == []

    # A real omission in the poems stratum is still flagged.
    bad_poem, bad_target = _seg(99, "源" * 100, 60, SegmentType.POEM)
    segs = [s for s, _t in pairs] + [bad_poem]
    translations[bad_poem.id] = bad_target
    check2 = check_omission(_window(*segs), translations)
    assert not check2.passed
    assert check2.segment_ids == [bad_poem.id]


def test_omission_needs_absolute_shortfall() -> None:
    """A relative gap alone is not enough: an absolute deficit is required.

    Window of small segments: the ratio can vary strongly without omission.
    """
    pairs = [_seg(i, "源" * 20, 40) for i in range(4)]  # ratio 2.0, median 2.0
    odd, odd_target = _seg(9, "源" * 20, 8)  # ratio 0.4 < 0.35x2.0=0.7, deficit 32 chars.
    segs = [s for s, _t in pairs] + [odd]
    translations = {s.id: t for s, t in pairs}
    translations[odd.id] = odd_target
    # The absolute deficit is 40-8 = 32 >= 15: here it is flagged...
    check = check_omission(_window(*segs), translations)
    assert not check.passed

    # ...but with expected 20-char. segments (deficit 12 < 15): not flagged.
    pairs2 = [_seg(i, "源" * 20, 30) for i in range(4)]  # median ratio 1.5 -> expected 30
    odd2, odd2_target = _seg(9, "源" * 20, 20)  # ratio 1.0 > 0.35x1.5=0.525: not suspect
    segs2 = [s for s, _t in pairs2] + [odd2]
    translations2 = {s.id: t for s, t in pairs2}
    translations2[odd2.id] = odd2_target
    assert check_omission(_window(*segs2), translations2).passed


def test_omission_single_segment_passes() -> None:
    """A window of a single usable segment: no median, no flag."""
    seg, target = _seg(0, "源" * 100, 40)
    assert check_omission(_window(seg), {seg.id: target}).passed
