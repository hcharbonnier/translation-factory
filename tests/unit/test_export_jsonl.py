"""Tests unitaires du JSONL d'export (E-7) : schema, ordre, ancres, echappement."""

from __future__ import annotations

import json
from pathlib import Path

from factory.db.orm import Translation
from factory.export.jsonl import (
    JSONL_FIELDS,
    JSONL_SCHEMA,
    chapter_anchor,
    chapter_file_name,
    chapter_href,
    clean_text,
    records_for_work,
    rendered_chapter_indices,
    segment_href,
    write_records,
)
from factory.models.ir import Arc, Chapter, Segment, SegmentType, Work, segment_id, source_hash


def _translation(
    segment: Segment,
    text: str,
    *,
    attempt: int = 1,
    model: str = "test/model",
    status: str = "accepted",
    context_hash: str = "ctx",
) -> Translation:
    return Translation(
        segment_id=segment.id,
        attempt=attempt,
        texte=text,
        context_hash=context_hash,
        idempotency_key=f"{segment.id}-{attempt}",
        model=model,
        status=status,
    )


def _segment(
    work_id: str,
    chapter_index: int,
    index: int,
    text: str,
    *,
    type: SegmentType = SegmentType.NARRATION,
) -> Segment:
    return Segment(
        id=segment_id(work_id, chapter_index, index),
        chapter_index=chapter_index,
        index=index,
        source_text=text,
        source_hash=source_hash(text),
        char_count=len(text),
        type=type,
    )


def _work() -> Work:
    return Work(
        id="w1",
        title="Test",
        source_language="zh-s",
        target_language="fr",
        chapters=[
            Chapter(
                index=2,
                segments=[
                    _segment("w1", 2, 1, "Deuxieme corps."),
                    _segment("w1", 2, 0, "Titre deux", type=SegmentType.TITLE),
                ],
            ),
            Chapter(
                index=1,
                segments=[
                    _segment("w1", 1, 1, "Corps un."),
                    _segment("w1", 1, 0, "Titre un", type=SegmentType.TITLE),
                ],
            ),
        ],
        arcs=[
            Arc(index=2, name="Volume 2", chapter_start=2, chapter_end=2),
            Arc(index=1, name="Volume 1", chapter_start=1, chapter_end=1),
        ],
    )


def _translations(work: Work, *, include_title: bool = True) -> dict[str, Translation]:
    rows: dict[str, Translation] = {}
    for chapter in work.chapters:
        for segment in chapter.segments:
            if segment.type == SegmentType.TITLE and not include_title:
                continue
            rows[segment.id] = _translation(segment, f"FR {segment.index}")
    return rows


def test_schema_fields_and_stable_order() -> None:
    work = _work()
    records = records_for_work(work, _translations(work))

    assert records
    assert list(records[0]) == list(JSONL_FIELDS)
    assert all(record["schema"] == JSONL_SCHEMA for record in records)
    # Chapitre croissant, puis index de segment croissant (titres inclus).
    assert [(r["chapter"], r["segment"]) for r in records] == [
        (1, 0),
        (1, 1),
        (2, 0),
        (2, 1),
    ]
    # Arc resolu de facon deterministe, malgre l'ordre d'entree des arcs.
    assert [(r["arc"], r["arc_name"]) for r in records] == [
        (1, "Volume 1"),
        (1, "Volume 1"),
        (2, "Volume 2"),
        (2, "Volume 2"),
    ]


def test_anchors_are_stable_and_documented() -> None:
    assert chapter_file_name(3) == "chapter_0003.xhtml"
    assert chapter_anchor(3) == "chapter-0003"
    assert chapter_href(3) == "chapter_0003.xhtml#chapter-0003"
    assert segment_href(3, "w1.c0003.p00002") == "chapter_0003.xhtml#w1.c0003.p00002"

    work = _work()
    records = records_for_work(work, _translations(work))
    for record in records:
        assert record["anchor"] == (
            f"{chapter_file_name(record['chapter'])}#{record['id']}"
        )


def test_clean_text_strips_inline_tags_and_normalizes_whitespace() -> None:
    assert clean_text('  <i>Un</i>\n<b>deux</b><br/>trois  ') == "Un deux trois"


def test_clean_text_strips_nested_and_adjacent_tags_but_keeps_unknown_tags() -> None:
    # Nested and adjacent inventoried tags are all removed.
    assert clean_text("<i><b>Un</b></i><b>deux</b><i>trois</i>") == "Un deux trois"
    # A tag outside the inline inventory is not markup: it stays literal text.
    assert clean_text("<u>Un</u> <i>deux</i>") == "<u>Un</u> deux"


def test_records_clean_inventoried_tags_from_target() -> None:
    work = _work()
    translations = _translations(work)
    body = next(
        segment
        for chapter in work.chapters
        for segment in chapter.segments
        if segment.type != SegmentType.TITLE
    )
    translations[body.id] = _translation(body, "<i><b>Cible</b></i><br/>texte")
    record = next(r for r in records_for_work(work, translations) if r["id"] == body.id)
    assert record["target"] == "Cible texte"


def test_write_records_sorts_escapes_and_is_idempotent(tmp_path: Path) -> None:
    work = _work()
    translations = _translations(work)
    translations["w1.c0001.p00001"] = _translation(
        _segment("w1", 1, 1, "x"),
        'Dit "bonjour" \\ fin\u0000 林黛玉',
    )
    records = records_for_work(work, translations)

    first = tmp_path / "a.jsonl"
    second = tmp_path / "b.jsonl"
    write_records(first, reversed(records))
    write_records(second, records)
    assert first.read_bytes() == second.read_bytes()

    data = first.read_bytes()
    assert b"\r\n" not in data and data.endswith(b"\n")
    lines = data.decode("utf-8").splitlines()
    assert len(lines) == len(records)
    parsed = [json.loads(line) for line in lines]
    key = lambda r: (r["chapter"], r["segment"], r["id"])  # noqa: E731 - cle de tri locale
    assert parsed == sorted(parsed, key=key)
    assert [r["id"] for r in parsed] == [r["id"] for r in sorted(records, key=key)]

    # Echappement : NUL et guillemets ne cassent pas la ligne, unicode reste lisible.
    body = next(line for line in lines if "w1.c0001.p00001" in line)
    assert "\\u0000" in body
    assert "林黛玉" in body
    assert json.loads(body)["target"]

    # Re-ecriture des memes lignes : octets identiques.
    write_records(first, parsed)
    assert first.read_bytes() == data


def test_title_only_chapter_is_not_exported() -> None:
    work = _work()
    work.chapters.append(
        Chapter(
            index=3,
            segments=[_segment("w1", 3, 0, "Titre seul", type=SegmentType.TITLE)],
        )
    )
    translations = _translations(work)
    assert rendered_chapter_indices(work.chapters, translations) == {1, 2}
    records = records_for_work(work, translations)
    assert {record["chapter"] for record in records} == {1, 2}
    assert all(record["type"] != "title" or record["chapter"] != 3 for record in records)
