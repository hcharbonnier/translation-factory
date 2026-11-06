"""Audit de dérive stylistique (G-2) — métriques, z-score, échantillonnage, clés."""

from __future__ import annotations

import math
from types import SimpleNamespace

from factory.audit.style import (
    ArcStyle,
    StyleMetrics,
    chapter_style_metrics,
    detect_style_drift,
    sample_style_boundaries,
    split_sentences,
    style_drift_findings,
    style_sample_key,
    tokenize,
)
from factory.languages import get_profile
from factory.models.ir import Arc, Chapter, Segment, SegmentType, Work


def _work(chapters: int, segments: int = 3) -> Work:
    return Work(
        id="w",
        title="T",
        chapters=[
            Chapter(
                index=index,
                segments=[
                    Segment(
                        id=f"w.c{index:04d}.p{position:05d}",
                        chapter_index=index,
                        index=position,
                        source_text="source",
                        source_hash=f"h{index}{position}",
                        char_count=6,
                        type=SegmentType.NARRATION,
                    )
                    for position in range(segments)
                ],
            )
            for index in range(1, chapters + 1)
        ],
        arcs=[Arc(index=i, chapter_start=i, chapter_end=i) for i in range(1, chapters + 1)],
    )


def _translations(work: Work, text: str = "x" * 100) -> dict[str, tuple[int, str]]:
    rows: dict[str, tuple[int, str]] = {}
    row_id = 1
    for chapter in work.chapters:
        for segment in chapter.segments:
            rows[segment.id] = (row_id, text)
            row_id += 1
    return rows


def test_tokenize_and_split_by_profile() -> None:
    fr = get_profile("fr")
    assert tokenize("Bonjour le monde.", fr) == ["Bonjour", "le", "monde"]
    assert split_sentences("Bonjour le monde. Une autre phrase !", fr) == [
        "Bonjour le monde.",
        "Une autre phrase !",
    ]
    zh = get_profile("zh-s")
    assert tokenize("你好，世界。", zh) == ["你", "好", "世", "界"]
    assert split_sentences("你好。世界！", zh) == ["你好", "世界"]


def test_chapter_metrics_exact_values() -> None:
    segments = [
        SimpleNamespace(id="s1", index=0, type="dialogue", source_text="abc"),
        SimpleNamespace(id="s2", index=1, type="narration", source_text="abcd"),
        SimpleNamespace(id="s3", index=2, type="title", source_text="x"),
        SimpleNamespace(id="s4", index=3, type="author_note", source_text="x"),
    ]
    translations = {"s1": "Hello world.", "s2": "Bye.", "s4": "Ignored."}
    metrics = chapter_style_metrics(segments, translations, get_profile("fr"))
    assert metrics.sentences == 2
    assert metrics.tokens == 3
    assert metrics.dialogue_chars == len("Hello world.")
    assert metrics.target_chars == len("Hello world.") + len("Bye.")
    assert metrics.source_chars == len("abc") + len("abcd")
    assert metrics.punctuation == 2
    assert metrics.types == frozenset({"hello", "world", "bye"})
    assert metrics.mean_sentence_tokens == 1.5
    assert metrics.dialogue_share == len("Hello world.") / metrics.target_chars
    assert metrics.ratio == metrics.target_chars / metrics.source_chars
    assert metrics.lexical_richness == 3 / math.sqrt(3)
    assert metrics.punctuation_per_100 == 2 / 3 * 100


def _arc(index: int, *, sentences: int = 10, tokens: int = 10) -> ArcStyle:
    return ArcStyle(
        index=index,
        name=None,
        metrics=StyleMetrics(
            sentences=sentences,
            tokens=tokens,
            target_chars=100,
            source_chars=100,
            punctuation=1,
            types=frozenset({"a"}),
        ),
    )


def test_detect_style_drift_flags_a_single_outlier_with_nine_arcs() -> None:
    arcs = [_arc(index) for index in range(1, 9)] + [_arc(9, sentences=10, tokens=100)]
    drifts = detect_style_drift(arcs)
    assert set(drifts) == {9}
    assert "mean_sentence_tokens" in drifts[9]
    assert abs(drifts[9]["mean_sentence_tokens"]) > 2.5
    findings = style_drift_findings(drifts)
    assert findings[0].kind == "style_drift"
    assert findings[0].severity == "warning"
    assert "arc 9" in findings[0].details


def test_detect_style_drift_is_silent_on_uniform_or_too_few_arcs() -> None:
    assert detect_style_drift([_arc(index) for index in range(1, 9)]) == {}
    assert detect_style_drift([_arc(1), _arc(2), _arc(3, tokens=100)]) == {}


def test_sample_boundaries_caps_deterministically_and_takes_arc_edges() -> None:
    work = _work(4)
    translations = _translations(work)
    samples = sample_style_boundaries(
        work, translations, segments=2, min_chars=10, max_pairs=2
    )
    assert [(s.prev_index, s.next_index) for s in samples] == [(1, 2), (3, 4)]
    first = samples[0]
    assert [e.segment_id for e in first.prev] == [
        "w.c0001.p00001",
        "w.c0001.p00002",
    ]
    assert [e.segment_id for e in first.next] == [
        "w.c0002.p00000",
        "w.c0002.p00001",
    ]
    assert sample_style_boundaries(work, translations, max_pairs=0) == []


def test_sample_key_tracks_prompt_model_and_translation_row() -> None:
    work = _work(2, segments=1)
    translations = _translations(work, text="y" * 100)
    sample = sample_style_boundaries(work, translations, segments=1, min_chars=0)[0]
    base = dict(
        work_id="w",
        prompt="prompt",
        prompt_version="v5",
        role_spec="m",
        style_guide_version=1,
        style_guide="{}",
    )
    key = style_sample_key(sample, **base)
    assert key == style_sample_key(sample, **base)
    assert key != style_sample_key(sample, **{**base, "prompt": "autre"})
    assert key != style_sample_key(sample, **{**base, "role_spec": "n"})
    assert key != style_sample_key(sample, **{**base, "style_guide": '{"voice":"x"}'})
    changed = {
        **translations,
        sample.prev[0].segment_id: (999, sample.prev[0].text),
    }
    other = sample_style_boundaries(work, changed, segments=1, min_chars=0)[0]
    assert key != style_sample_key(other, **base)