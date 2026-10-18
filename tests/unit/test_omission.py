"""Tests de la détection d'omission (C2.3) : ratio par strate de type de segment
vs médiane de fenêtre, cibles vides, seuil par profil de langue source."""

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
    assert check.segment_ids == [odd.id], "IDs stables des segments suspects"


def test_omission_passes_uniform_window() -> None:
    """Fenêtre homogène : aucun signalement."""
    pairs = [_seg(i, "源" * 100, 200) for i in range(5)]
    translations = {s.id: t for s, t in pairs}
    assert check_omission(_window(*(s for s, _t in pairs)), translations).passed


def test_omission_ignores_short_sources() -> None:
    """Segments source trop courts : ratio volatile, hors périmètre.

    Le seuil vient du profil de langue source (zh-s : 10 car.) — le segment de
    9 car. serait signalé s'il était exploitable (ratio 0.11, déficit 17 car.).
    """
    pairs = [_seg(i, "源" * 100, 200) for i in range(4)]
    tiny, tiny_target = _seg(9, "源" * 9, 1)  # ratio ~0.11 mais source trop courte
    segs = [s for s, _t in pairs] + [tiny]
    translations = {s.id: t for s, t in pairs}
    translations[tiny.id] = tiny_target
    check = check_omission(_window(*segs), translations)
    assert check.passed, "sous le seuil du profil zh-s (10 car.) : hors périmètre"
    assert check.segment_ids == []


def test_omission_threshold_follows_source_profile() -> None:
    """Le seuil de longueur source suit le profil : zh-s (10) exploite ce que fr (20) ignore."""
    pairs = [_seg(i, "源" * 100, 200) for i in range(4)]
    tiny, tiny_target = _seg(9, "源" * 15, 1)  # ratio ~0.07, déficit ~29 car.
    segs = [s for s, _t in pairs] + [tiny]
    translations = {s.id: t for s, t in pairs}
    translations[tiny.id] = tiny_target
    # zh-s (min 10 car.) : le segment est exploitable → signalé.
    check = check_omission(_window(*segs), translations, "zh-s")
    assert not check.passed
    assert check.segment_ids == [tiny.id]
    # fr (min 20 car.) : source trop courte → hors périmètre.
    fr_check = check_omission(_window(*segs), translations, "fr")
    assert fr_check.passed
    assert fr_check.segment_ids == []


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
    assert check.segment_ids == [odd.id]


def test_omission_half_empty_window_flagged() -> None:
    """Une fenêtre à moitié vide n'est jamais acceptée en silence (médiane >= 0).

    Les cibles vides sont exclues de la médiane et signalées directement : la
    baseline ne s'effondre pas et le passage n'est pas silencieux.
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
    """Strates par type : la médiane des poèmes ne flag pas une narration saine.

    Fenêtre riche en poèmes (ratio ~6) : avec une médiane globale, la narration
    saine (ratio 1.5) tombait sous 0.35 × médiane. Chaque strate a sa baseline.
    """
    poems = [_seg(i, "源" * 100, 600, SegmentType.POEM) for i in range(5)]
    narrations = [_seg(10 + i, "源" * 100, 150) for i in range(3)]
    pairs = poems + narrations
    translations = {s.id: t for s, t in pairs}
    check = check_omission(_window(*(s for s, _t in pairs)), translations)
    assert check.passed, "narration saine non signalée (baseline de sa strate)"
    assert check.segment_ids == []

    # Une vraie omission dans la strate des poèmes reste signalée.
    bad_poem, bad_target = _seg(99, "源" * 100, 60, SegmentType.POEM)
    segs = [s for s, _t in pairs] + [bad_poem]
    translations[bad_poem.id] = bad_target
    check2 = check_omission(_window(*segs), translations)
    assert not check2.passed
    assert check2.segment_ids == [bad_poem.id]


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
