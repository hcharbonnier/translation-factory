"""Tests for the shared decoder of `qa_results.checks` (double encoding normalization)."""

from __future__ import annotations

import json

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from factory.db.orm import Chapter, QaResult, Segment, Translation
from factory.db.orm import Work as WorkRow
from factory.db.qa_payload import decode_qa_payload, encode_qa_payload
from factory.web.schemas import QaOut

_PAYLOAD = {
    "passes": [{"batch_index": 0, "issue_keys": [["w1.c0001.p00001", "accuracy", "major"]]}],
    "issues": [
        {
            "segment_id": "w1.c0001.p00001",
            "category": "accuracy",
            "severity": "major",
            "description": "sens inverse",
        }
    ],
    "confidence": 0.42,
    "notes": "note",
}

_CHECKS = [
    {"name": "alignment", "passed": True, "details": None, "segment_ids": []},
]


def test_decode_dict_payload() -> None:
    assert decode_qa_payload(_PAYLOAD) == _PAYLOAD


def test_decode_list_payload() -> None:
    assert decode_qa_payload(_CHECKS) == _CHECKS


def test_decode_json_string() -> None:
    assert decode_qa_payload(json.dumps(_PAYLOAD)) == _PAYLOAD


def test_decode_double_encoded_string() -> None:
    assert decode_qa_payload(json.dumps(json.dumps(_PAYLOAD))) == _PAYLOAD


def test_decode_bytes() -> None:
    assert decode_qa_payload(json.dumps(_PAYLOAD).encode("utf-8")) == _PAYLOAD
    assert decode_qa_payload(json.dumps(json.dumps(_CHECKS)).encode("utf-8")) == _CHECKS


def test_decode_already_decoded_is_idempotent() -> None:
    once = decode_qa_payload(json.dumps(json.dumps(_PAYLOAD)))
    assert decode_qa_payload(once) == once
    assert decode_qa_payload(decode_qa_payload(json.dumps(_CHECKS))) == _CHECKS


def test_decode_none_and_invalid_string_pass_through() -> None:
    assert decode_qa_payload(None) is None
    assert decode_qa_payload("not json") == "not json"


def test_encode_canonical_never_a_json_string() -> None:
    assert encode_qa_payload(_PAYLOAD) == _PAYLOAD
    assert encode_qa_payload(json.dumps(json.dumps(_CHECKS))) == _CHECKS
    assert encode_qa_payload(None) is None


def test_qa_out_api_shape_is_object_for_every_storage_form() -> None:
    """HTTP contract: `checks` comes out as an object (dict/list), never as a JSON string."""
    for raw in (json.dumps(_PAYLOAD), json.dumps(json.dumps(_PAYLOAD)), _PAYLOAD):
        out = QaOut(kind="judge", checks=raw)
        assert isinstance(out.checks, dict)
        assert out.checks["issues"][0]["segment_id"] == "w1.c0001.p00001"
        assert json.loads(out.model_dump_json())["checks"]["confidence"] == 0.42
    for raw in (json.dumps(_CHECKS), json.dumps(json.dumps(_CHECKS)), _CHECKS):
        out = QaOut(kind="deterministic", checks=raw)
        assert isinstance(out.checks, list)
        assert json.loads(out.model_dump_json())["checks"][0]["name"] == "alignment"


async def _seed_translation(session: AsyncSession) -> int:
    session.add(WorkRow(id="w1", title="Oeuvre", source_language="zh-s", target_language="fr"))
    session.add(Chapter(id="w1.c0001", work_id="w1", index=1))
    await session.flush()
    session.add(
        Segment(
            id="w1.c0001.p00001",
            chapter_id="w1.c0001",
            index=1,
            source_text="source",
            source_hash="h" * 64,
            char_count=6,
            type="dialogue",
        )
    )
    await session.flush()
    session.add(
        Translation(
            segment_id="w1.c0001.p00001",
            attempt=1,
            texte="cible",
            context_hash="c" * 64,
            idempotency_key="k-w1",
            status="accepted",
        )
    )
    await session.flush()
    row = (
        await session.execute(
            select(Translation).where(Translation.segment_id == "w1.c0001.p00001")
        )
    ).scalars().first()
    assert row is not None
    return row.id


async def test_pre_existing_double_encoded_row_stays_readable(session: AsyncSession) -> None:
    translation_id = await _seed_translation(session)
    session.add(
        QaResult(
            translation_id=translation_id,
            kind="judge",
            checks=json.dumps(json.dumps(_PAYLOAD)),
            verdict="flagged",
        )
    )
    await session.flush()
    row = (
        await session.execute(select(QaResult).where(QaResult.translation_id == translation_id))
    ).scalars().one()
    assert decode_qa_payload(row.checks) == _PAYLOAD


async def test_canonical_native_row_roundtrips(session: AsyncSession) -> None:
    translation_id = await _seed_translation(session)
    session.add(
        QaResult(
            translation_id=translation_id,
            kind="deterministic",
            checks=encode_qa_payload(_CHECKS),
            verdict="accepted",
        )
    )
    await session.flush()
    row = (
        await session.execute(select(QaResult).where(QaResult.translation_id == translation_id))
    ).scalars().one()
    assert isinstance(row.checks, list)
    assert decode_qa_payload(row.checks) == _CHECKS
