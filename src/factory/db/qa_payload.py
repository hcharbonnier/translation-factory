"""Canonical representation of the `qa_results.checks` payload.

One shared decoder for every reader. Writers store the payload as a native JSON
object (dict or list) and let the JSON column serialize it once. Historical rows
hold a JSON string, sometimes double-encoded (`json.dumps` applied twice); those
stay readable because the decoder unwraps strings until it reaches the object.

The decoder is idempotent: decoding a decoded payload returns it unchanged, so a
reader never has to know whether the row predates the normalization.
"""

from __future__ import annotations

import json
from typing import Any

#: Safety bound on string unwrapping: real payloads are at most double-encoded.
_MAX_DECODE_DEPTH = 4


def decode_qa_payload(raw: Any) -> Any:
    """Decode `qa_results.checks` into its Python object, tolerating legacy forms.

    Accepts `dict` / `list` (canonical), `str` (JSON text), `bytes` (JSON UTF-8)
    and double-encoded strings. A string that is not valid JSON is returned
    untouched; `None` passes through. Idempotent.
    """
    value: Any = raw
    if isinstance(value, (bytes, bytearray)):
        value = bytes(value).decode("utf-8")
    depth = 0
    while isinstance(value, str) and depth < _MAX_DECODE_DEPTH:
        try:
            value = json.loads(value)
        except (json.JSONDecodeError, TypeError):
            return value
        depth += 1
    return value


def encode_qa_payload(payload: Any) -> Any:
    """Return `payload` in canonical storage form: a native JSON object.

    A `dict` / `list` is stored as is (the JSON column serializes it once). A
    string input is decoded first, so no writer can reintroduce the double
    encoding. `None` passes through.
    """
    return decode_qa_payload(payload)


__all__ = ["decode_qa_payload", "encode_qa_payload"]
