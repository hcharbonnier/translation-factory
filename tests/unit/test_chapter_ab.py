"""Banc « chapitre entier » : messages à source continue et agrégats de rapport."""

from __future__ import annotations

from types import SimpleNamespace

from factory.evaluation.chapter_ab import ChapterPair, ChapterReport, build_chapter_messages
from factory.models.translation import SceneAnalysis


def _context() -> SimpleNamespace:
    return SimpleNamespace(
        stable_prefix="PREFIX",
        blocks=["PREFIX", "ARC", "ENTITÉS", "CONTINUITÉ", "[s1|narration] 窗口"],
        window=SimpleNamespace(
            segments=[
                SimpleNamespace(id="s1", source_text="第一段。"),
                SimpleNamespace(id="s2", source_text="第二段。"),
            ]
        ),
    )


def test_build_chapter_messages_use_continuous_source_without_ids() -> None:
    messages = build_chapter_messages(
        _context(),
        SceneAnalysis(),
        "PROMPT CHAPITRE",
        target_language="fr",
    )

    assert messages[0] == {"role": "system", "content": "PROMPT CHAPITRE"}
    user = messages[1]["content"]
    assert "PREFIX" in user and "ARC" in user and "ENTITÉS" in user and "CONTINUITÉ" in user
    assert "== TEXTE SOURCE ==" in user
    assert "第一段。\n\n第二段。" in user
    assert "[s1|narration]" not in user, "jamais d'index de segment : source continue"
    assert "Langue de sortie : français." in user
    assert "UNIQUEMENT avec la traduction" in user


def test_chapter_report_aggregates_groups_and_alignment() -> None:
    pairs = (
        ChapterPair(
            "g1", ("s1", "s2"), "2-1", "repair", "accepted",
            judge_published=5.0, judge_candidate=8.0,
        ),
        ChapterPair(
            "g2", ("s3",), "1-1", "accepted", "repair",
            judge_published=7.0, judge_candidate=6.0,
        ),
        ChapterPair("g3", ("s4",), "1-2", "accepted", "accepted"),
    )

    report = ChapterReport.from_pairs(
        "m/candidat",
        pairs,
        alignment_kinds={"2-1": 1, "1-1": 4, "1-2": 1},
        alignment_kinds_game={"2-1": 1, "1-1": 1, "1-2": 1},
        source_segments=42,
        config={"label": "ch-v5"},
    )

    assert report.n == 3
    assert report.published_majors == 1
    assert report.candidate_majors == 1
    assert report.major_improved == 1
    assert report.major_degraded == 1
    assert report.judge_n == 2, "la paire sans note reste hors moyennes"
    assert report.judge_published_mean == 6.0
    assert report.judge_candidate_mean == 7.0
    assert report.judge_delta_mean == 1.0
    assert report.judge_wins == 1 and report.judge_losses == 1 and report.judge_ties == 0
    assert report.alignment_kinds == {"2-1": 1, "1-1": 4, "1-2": 1}
    assert report.alignment_kinds_game == {"2-1": 1, "1-1": 1, "1-2": 1}
    assert report.source_segments == 42
    data = report.as_dict()
    assert data["config"] == {"label": "ch-v5"}
    assert data["pairs"][0]["kind"] == "2-1"
    assert data["pairs"][0]["source_ids"] == ["s1", "s2"]
