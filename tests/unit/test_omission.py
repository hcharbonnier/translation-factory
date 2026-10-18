"""Tests de la détection d'omission (C2.3) : ratio nul-aligné vs médiane de fenêtre."""

from __future__ import annotations

from factory.context.assembler import Window
from factory.models.ir import Segment, SegmentType, source_hash
from factory.qa.omission import check_omission


def _seg(i: int, source: str, target_len: int) -> tuple[Segment, str]:
    seg_id = f"w1.c0001.p{i:05d}"
    seg = Segment(
        id=seg_id,
        chapter_index=1,
        index=i,
        source_text=source,
        source_hash=source_hash(source),
        char_count=len(source),
        type=SegmentType.NARRATION,
    )
    # Cible de longueur ciblée (contenu factice, la longueur seule compte).
    return seg, "x" * target_len


def _window(*segs: Segment) -> Window:
    return Window(work_id="w1", chapter_index=1, segments=tuple(segs))


def test_omission_detected_short_segment() -> None:
    """Un segment nettement plus court que le rythme de la fenêtre est signalé."""
    # 5 segments source de 100 car. → cibles ~200 car. (ratio ~2) ; un à 40 car.
    pairs = [_seg(i, "源" * 100, 200) for i in range(4)]
    odd, odd_target = _seg(9, "源" * 100, 40)
    segs = [s for s, _t in pairs] + [odd]
    translations = {s.id: t for s, t in pairs}
    translations[odd.id] = odd_target
    check = check_omission(_window(*segs), translations)
    assert not check.passed
    assert odd.id in (check.details or "")
    assert "omission probable" in (check.details or "")


def test_omission_passes_uniform_window() -> None:
    """Fenêtre homogène : aucun signalement."""
    pairs = [_seg(i, "源" * 100, 200) for i in range(5)]
    translations = {s.id: t for s, t in pairs}
    assert check_omission(_window(*(s for s, _t in pairs)), translations).passed


def test_omission_ignores_short_sources() -> None:
    """Segments source trop courts : ratio volatile, hors périmètre."""
    pairs = [_seg(i, "源" * 100, 200) for i in range(4)]
    tiny, tiny_target = _seg(9, "源" * 10, 5)  # ratio 0.5 mais source trop courte
    segs = [s for s, _t in pairs] + [tiny]
    translations = {s.id: t for s, t in pairs}
    translations[tiny.id] = tiny_target
    assert check_omission(_window(*segs), translations).passed


def test_omission_empty_target_detected() -> None:
    """Cible vide sur un segment long : omission certaine."""
    pairs = [_seg(i, "源" * 100, 200) for i in range(4)]
    odd, _ = _seg(9, "源" * 100, 0)
    segs = [s for s, _t in pairs] + [odd]
    translations = {s.id: t for s, t in pairs}
    translations[odd.id] = ""
    check = check_omission(_window(*segs), translations)
    assert not check.passed
    assert odd.id in (check.details or "")


def test_omission_needs_absolute_shortfall() -> None:
    """Un écart relatif seul ne suffit pas : il faut un déficit absolu.

    Fenêtre de petits segments : le ratio peut varier fortement sans omission.
    """
    pairs = [_seg(i, "源" * 20, 40) for i in range(4)]  # ratio 2.0, médiane 2.0
    odd, odd_target = _seg(9, "源" * 20, 8)  # ratio 0.4 < 0.35×2.0=0.7, déficit 32 car.
    segs = [s for s, _t in pairs] + [odd]
    translations = {s.id: t for s, t in pairs}
    translations[odd.id] = odd_target
    # Le déficit absolu vaut 40-8 = 32 ≥ 15 : ici il est signalé…
    check = check_omission(_window(*segs), translations)
    assert not check.passed

    # …mais avec des segments de 20 car. attendus (déficit 12 < 15) : non signalé.
    pairs2 = [_seg(i, "源" * 20, 30) for i in range(4)]  # médiane ratio 1.5 → attendu 30
    odd2, odd2_target = _seg(9, "源" * 20, 20)  # ratio 1.0 > 0.35×1.5=0.525 : pas suspect
    segs2 = [s for s, _t in pairs2] + [odd2]
    translations2 = {s.id: t for s, t in pairs2}
    translations2[odd2.id] = odd2_target
    assert check_omission(_window(*segs2), translations2).passed


def test_omission_single_segment_passes() -> None:
    """Une fenêtre d'un seul segment exploitable : pas de médiane, pas de signalement."""
    seg, target = _seg(0, "源" * 100, 40)
    assert check_omission(_window(seg), {seg.id: target}).passed
