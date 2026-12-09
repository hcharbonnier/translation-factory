"""LLM structured output: strict schema generation + tool spec (function calling).

The pipeline requires reliable structured output (invariant 4: "structured output in
JSON schema, per-segment alignment"). In ``json_object`` mode the model produces an
arbitrary JSON without constraint (it may reinvent the structure or copy the
schema); in strict ``json_schema`` mode some local backends saturate the token
budget and return empty.

Two transports carry **the same strict schema**:

- **function calling** (``tools`` + ``tool_choice``): the decoder is constrained to the
  schema and the valid instance comes back in ``tool_calls[0].function.arguments``;
- the **constrained JSON response** (``response_format: json_schema``): the decoder is
  constrained by the same schema and the JSON comes back in ``content``.

Both are constraining; they are not equivalent. A model that cannot
emit a *tool call* produces text that **loops** and never stops: without a
token cap, generation runs on until it saturates the context and the backend
returns a "context size exceeded" error (measured on the `judge` role - see
`docs/rapport.md` section 7). The ``json_schema`` transport does
not depend on any ``tool call``: the model stops by itself. This is why the
transport mode is a **per-role** setting (`output_mode`, configured in the
webui) and not a code constant.

`strict_json_schema` turns a pydantic model's JSON schema into a *strict* schema
compatible with local guided decoders (vLLM / llama.cpp): inlined references
(no `$ref`/`$defs`), `additionalProperties: false` on each object, all
properties in `required`, simplified nullable types (the default covers absence).
"""

from __future__ import annotations

from typing import Any, cast

from pydantic import BaseModel

# JSON-Schema metadata keys to remove (never a field name): they are only
# deleted at the level of a schema fragment, never on property names.
_META_KEYS = ("$defs", "definitions", "$schema", "title", "description")


def _drop_null(node: dict[str, Any]) -> Any:
    """``anyOf``/``oneOf`` of [type, null] -> type (nullable -> non-null: the default covers absence)."""
    for key in ("anyOf", "oneOf"):
        branch = node.get(key)
        if isinstance(branch, list) and len(branch) == 2:
            a, b = branch
            if isinstance(a, dict) and a.get("type") == "null":
                return b
            if isinstance(b, dict) and b.get("type") == "null":
                return a
    return node


def _clean(node: Any, defs: dict[str, Any], seen: set[str]) -> Any:
    if isinstance(node, list):
        return [_clean(x, defs, seen) for x in node]
    if not isinstance(node, dict):
        return node
    if "$ref" in node:
        name = node["$ref"].rsplit("/", 1)[-1]
        if name in seen:
            return {"type": "object"}  # defensive cycle
        return _clean(defs[name], defs, seen | {name})
    out: dict[str, Any] = {}
    for key, value in node.items():
        if key in _META_KEYS:
            continue
        if key == "properties" and isinstance(value, dict):
            # iterate by property NAME: never skip, even for `description`.
            out["properties"] = {pk: _clean(pv, defs, seen) for pk, pv in value.items()}
        else:
            out[key] = _clean(value, defs, seen)
    out = _drop_null(out)
    if isinstance(out, dict):
        props = out.get("properties")
        if isinstance(props, dict) and props:
            # Object with named fields: strict (no superfluous field, all required).
            out["additionalProperties"] = False
            out["required"] = sorted(props.keys())
        # `dict[str, X]`: no `properties` key, `additionalProperties` carries the value
        # schema - we do not overwrite it (the object stays open to arbitrary keys).
    return out


def strict_json_schema(model: type[BaseModel]) -> dict[str, Any]:
    """Strict JSON schema (inlined, `additionalProperties:false`, all in `required`) of a model."""
    raw = model.model_json_schema(by_alias=True)
    defs = raw.pop("$defs", {})
    return cast("dict[str, Any]", _clean(raw, defs, set()))


_TOOL_NAME = "{role}_output"


def build_tool(model: type[BaseModel], role: str) -> dict[str, Any]:
    """Tool spec (function calling) for a role's output, constrained to the schema."""
    return {
        "type": "function",
        "function": {
            "name": _TOOL_NAME.format(role=role),
            "description": "Sortie structurée",
            "parameters": strict_json_schema(model),
        },
    }


def build_json_schema_response(model: type[BaseModel], role: str) -> dict[str, Any]:
    """Request `response_format` field: structured output via constrained JSON response.

    Carries **the same strict schema** as `build_tool` (same decoder
    constraints) but via the `response_format` field: the backend constrains the
    decoder and returns the JSON in `content` - without requiring a *tool call*. A
    model unable to emit a *tool call* (it writes the call in text and
    loops) therefore remains usable on this transport.
    """
    return {
        "type": "json_schema",
        "json_schema": {
            "name": _TOOL_NAME.format(role=role),
            "strict": True,
            "schema": strict_json_schema(model),
        },
    }
