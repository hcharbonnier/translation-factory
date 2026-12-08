"""Aligneur monotone à transitions m-n de la route chapitre (D-CH1)."""

from __future__ import annotations

import pytest

from factory.evaluation.alignment import (
    AlignGroup,
    AlignmentResult,
    align_paragraphs,
    split_paragraphs,
    validate_alignment,
)


def _src(*texts: str) -> list[tuple[str, str]]:
    return [(f"s{i}", t) for i, t in enumerate(texts, 1)]


def test_split_paragraphs_on_blank_lines() -> None:
    assert split_paragraphs("a\n\n b \n\n\n\nc") == ["a", "b", "c"]
    assert split_paragraphs("  \n\n ") == []


def test_one_to_one_passthrough() -> None:
    result = align_paragraphs(_src("aaaa", "bbbb", "cccc"), ["aaaa", "bbbb", "cccc"])

    assert [g.kind for g in result.groups] == ["1-1", "1-1", "1-1"]
    assert [g.source_ids for g in result.groups] == [("s1",), ("s2",), ("s3",)]
    assert result.kind_counts == {"1-1": 3}


def test_detects_two_sources_fused_into_one_target() -> None:
    # Deux segments courts, une traduction longue → groupe 2-1, sources fusionnées.
    result = align_paragraphs(_src("aaaa", "bbbb"), ["aaaa bbbb cccc dddd"])

    assert len(result.groups) == 1
    group = result.groups[0]
    assert group.kind == "2-1"
    assert group.source_ids == ("s1", "s2")
    assert group.source_text == "aaaa\n\nbbbb", "côté source fusionné → paire 1-1"


def test_detects_one_source_split_into_two_targets() -> None:
    result = align_paragraphs(_src("aaaa bbbb cccc dddd"), ["aaaa bbbb", "cccc dddd"])

    assert len(result.groups) == 1
    group = result.groups[0]
    assert group.kind == "1-2"
    assert group.source_ids == ("s1",)
    assert group.target_text == "aaaa bbbb\n\ncccc dddd"


def test_mixed_alignment_is_monotonic_and_covers_all_sources() -> None:
    sources = _src("aaaa", "bbbb", "cccccc", "dd")
    targets = ["aaaa", "bbbb cccccc", "cc", "dd"]

    result = align_paragraphs(sources, targets)

    covered = [sid for g in result.groups for sid in g.source_ids]
    assert covered == ["s1", "s2", "s3", "s4"], "couverture totale, ordre source gardé"
    # La cible surnuméraire « cc » est absorbée par une transition 2-2
    # (s2+s3 ↔ 2 paragraphes) : fusions détectées, pas d'orphelin.
    assert [g.kind for g in result.groups] == ["1-1", "2-2", "1-1"]
    assert result.groups[1].source_ids == ("s2", "s3")
    assert sum(result.kind_counts.values()) == 3


def test_merged_group_text_uses_the_same_join_both_sides() -> None:
    result = align_paragraphs(_src("aaaa", "bbbb"), ["aaaa bbbb cccc dddd"])
    group = result.groups[0]
    assert group.source_text.split("\n\n") == ["aaaa", "bbbb"]
    assert group.target_text == "aaaa bbbb cccc dddd"


def test_empty_target_is_refused() -> None:
    with pytest.raises(ValueError, match="traduction vide"):
        align_paragraphs(_src("aaaa"), [])


def test_empty_source_yields_no_group() -> None:
    result = align_paragraphs([], ["aaaa"])
    assert result.groups == ()


def test_extreme_ratio_still_covers_every_source() -> None:
    # 2 segments → 5 paragraphes : le plafond de fusion s'élève, couverture tenue.
    result = align_paragraphs(_src("aa", "bb"), ["aaaa", "bbbb", "cccc", "dddd", "eeee"])

    covered = [sid for g in result.groups for sid in g.source_ids]
    assert covered == ["s1", "s2"]
    assert all(isinstance(g, AlignGroup) for g in result.groups)


def test_ratio_beyond_four_to_one_is_still_aligned() -> None:
    # 2 segments -> 9 paragraphes (ratio > 4:1) : aucun chapitre abandonné.
    targets = [f"para {i}" for i in range(9)]
    result = align_paragraphs(_src("aa", "bb"), targets)

    assert [sid for g in result.groups for sid in g.source_ids] == ["s1", "s2"]
    assert [i for g in result.groups for i in g.target_indices] == list(range(9))


def test_validate_alignment_reports_full_coverage() -> None:
    validation = validate_alignment(
        _src("aaaa", "bbbb", "cccc"), ["aaaa", "bbbb", "cccc"]
    )

    assert validation.degraded is False
    assert validation.reason is None
    assert validation.alignment_rate == 1.0
    assert validation.target_coverage == 1.0
    assert validation.monotonicity_violations == 0
    assert validation.kind_counts == {"1-1": 3}


def test_validate_alignment_keeps_merge_and_split_groups() -> None:
    validation = validate_alignment(
        _src("aaaa", "bbbb", "cccc dddd"), ["aaaa bbbb", "cccc dddd"]
    )

    assert validation.degraded is False
    assert validation.kind_counts == {"2-1": 1, "1-1": 1}
    assert [sid for g in validation.groups for sid in g.source_ids] == [
        "s1",
        "s2",
        "s3",
    ]


def test_validate_alignment_degrades_on_empty_target() -> None:
    validation = validate_alignment(_src("aaaa"), [])

    assert validation.degraded is True
    assert validation.groups == ()
    assert validation.reason is not None
    assert "traduction vide" in validation.reason
    assert validation.alignment_rate == 0.0


def test_validate_alignment_degrades_when_source_is_empty_and_target_is_not() -> None:
    validation = validate_alignment([], ["aaaa"])

    assert validation.degraded is True
    assert validation.reason is not None
    assert "source vide" in validation.reason
    assert validation.target_coverage == 0.0


def test_validate_alignment_empty_chapter_is_not_a_degradation() -> None:
    validation = validate_alignment([], [])

    assert validation.degraded is False
    assert validation.reason == "chapitre vide"
    assert validation.groups == ()


def test_validate_alignment_degrades_on_infeasible_tiling(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def boom(*_args: object, **_kwargs: object) -> AlignmentResult:
        raise ValueError("alignement infaisable : stub")

    monkeypatch.setattr("factory.evaluation.alignment.align_paragraphs", boom)

    validation = validate_alignment(_src("aaaa"), ["bbbb"])

    assert validation.degraded is True
    assert validation.groups == ()
    assert validation.reason is not None
    assert "infaisable" in validation.reason


def test_validate_alignment_detects_monotonicity_violation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    groups = (
        AlignGroup(("s1",), "aaaa", (1,), "bbbb"),
        AlignGroup(("s2",), "cccc", (1,), "dddd"),
    )

    def fake_align(*_args: object, **_kwargs: object) -> AlignmentResult:
        return AlignmentResult(groups=groups, kind_counts={"1-1": 2})

    monkeypatch.setattr("factory.evaluation.alignment.align_paragraphs", fake_align)

    validation = validate_alignment(_src("aaaa", "cccc"), ["bbbb", "dddd"])

    assert validation.degraded is True
    assert validation.monotonicity_violations == 1
    assert validation.reason is not None
    assert "non monotone" in validation.reason
