"""Presence predicate for persisted LLM debug payloads.

A JSON column stores a Python None as JSON null, not SQL NULL. The predicate
must treat JSON null, SQL NULL and a missing text response as absent, while a
present request or response body counts as captured.
"""

from __future__ import annotations

from sqlalchemy import create_engine, select, text
from sqlalchemy.dialects import postgresql

from factory.db.orm import LlmCall
from factory.web.payload_view import has_debug_payload_expression


def test_has_debug_payload_expression_on_sqlite() -> None:
    engine = create_engine("sqlite://")
    LlmCall.__table__.create(engine)
    with engine.begin() as conn:
        conn.execute(
            LlmCall.__table__.insert(),
            [
                {
                    "id": 1,
                    "role": "extractor",
                    "model": "m",
                    "request_payload": None,
                    "response_payload": None,
                },
                {
                    "id": 2,
                    "role": "extractor",
                    "model": "m",
                    "request_payload": {"messages": []},
                    "response_payload": None,
                },
                {
                    "id": 3,
                    "role": "extractor",
                    "model": "m",
                    "request_payload": None,
                    "response_payload": "upstream timeout",
                },
                {
                    "id": 4,
                    "role": "extractor",
                    "model": "m",
                    "request_payload": {"messages": []},
                    "response_payload": "ok",
                },
            ],
        )
        # Force SQL NULL on the JSON column: the ORM normally writes JSON null.
        conn.execute(text("UPDATE llm_calls SET request_payload = NULL WHERE id = 1"))
        stmt = select(LlmCall.id, has_debug_payload_expression().label("present")).order_by(
            LlmCall.id
        )
        present = dict(conn.execute(stmt).all())

    assert present == {1: False, 2: True, 3: True, 4: True}


def test_has_debug_payload_expression_compiles_for_postgresql() -> None:
    compiled = str(
        select(has_debug_payload_expression()).compile(dialect=postgresql.dialect())
    )
    assert "IS NOT NULL" in compiled
    assert "jsonb" in compiled.lower()
