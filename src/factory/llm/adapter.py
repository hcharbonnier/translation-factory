"""Adaptation of LLM responses: normalization for reasoning models.

Some reasoning models (dev/test backend) place the JSON in the
`reasoning` field and leave `content` empty, especially in `response_format: json_object`
mode. The adapter normalizes the message and extracts the JSON robustly, behind a
single interface (invariant: the business code does not depend on the provider).
"""

from __future__ import annotations

import json
from typing import Any


class NoJsonError(ValueError):
    """No valid JSON object found in the response."""


def normalize_message(message: dict[str, Any]) -> str:
    """Extract the content of an assistant message, handling reasoning models.

    Prefers `content`; if empty, falls back to `reasoning` / `reasoning_content`.
    """
    content = message.get("content")
    if isinstance(content, str) and content.strip():
        return content
    for key in ("reasoning", "reasoning_content"):
        reasoning = message.get(key)
        if isinstance(reasoning, str) and reasoning.strip():
            return reasoning
    return content if isinstance(content, str) else ""


def message_content(message: dict[str, Any]) -> str:
    """Usable content of an assistant message, sync and batch paths combined.

    Structured output via function calling: the valid instance comes back in
    `tool_calls[*].function.arguments` (dict or string). A malformed tool call
    (`"function": null`, `arguments` absent or unusable, non-object entry -
    truncated responses) never raises an exception: it is ignored and extraction
    falls back to the following tool calls then to `content`/`reasoning`
    (`normalize_message`); with nothing usable, an empty string - the caller
    normalizes the empty response into a journaled and retried error. A single
    shared extractor: the two call paths cannot diverge (invariant 9).
    """
    tool_calls = message.get("tool_calls") or []
    if isinstance(tool_calls, list):
        for call in tool_calls:
            args = _tool_arguments(call)
            if args:
                return args
    return normalize_message(message)


def message_candidates(message: dict[str, Any]) -> list[str]:
    """Candidate textual contents of an assistant message, from most reliable to least reliable.

    A message can carry the same information in several places: arguments
    of the *tool call* (`tools` transport), `content` (`response_format` transport),
    `reasoning` / `reasoning_content` (some models store the JSON there and
    leave `content` empty). Structured output tries each candidate until
    only one conforms to the schema: a truncated output in the main field
    must not fail the call when another field carries the
    complete response.
    """
    candidates: list[str] = []
    tool_calls = message.get("tool_calls") or []
    if isinstance(tool_calls, list):
        for call in tool_calls:
            args = _tool_arguments(call)
            if args:
                candidates.append(args)
    content = message.get("content")
    if isinstance(content, str) and content.strip():
        candidates.append(content)
    for key in ("reasoning", "reasoning_content"):
        reasoning = message.get(key)
        if isinstance(reasoning, str) and reasoning.strip():
            candidates.append(reasoning)
    return candidates


def _tool_arguments(call: Any) -> str | None:
    """JSON arguments of a tool call; `None` if the entry is malformed or empty.

    Tolerates `"function": null`, a `function` without `arguments`, an `arguments`
    that is unusable or a `call` that is not a JSON object - safe degradation,
    never an exception (failed calls must remain journalable).
    """
    if not isinstance(call, dict):
        return None
    function = call.get("function")
    if not isinstance(function, dict):
        return None
    args = function.get("arguments")
    if isinstance(args, dict):
        return json.dumps(args, ensure_ascii=False)
    if isinstance(args, str) and args.strip():
        return args
    return None


def select_json_content(candidates: list[str]) -> str:
    """First candidate that carries a usable JSON object; otherwise the first non-empty.

    Rule shared by the synchronous and the batch path (symmetry, invariant 9):
    for a structured output, we keep not the first *present* field but
    the first *usable* field. A truncated output in the main field
    (cut *tool call* arguments, `content` without a complete object) therefore does
    not fail the call when another field carries the complete response.
    """
    for candidate in candidates:
        try:
            extract_json(candidate)
        except NoJsonError:
            continue
        return candidate
    return candidates[0] if candidates else ""


def extract_json(text: str) -> Any:
    """Extract the first JSON object of a string (tolerates reasoning text around it)."""
    stripped = text.strip()
    try:
        return json.loads(stripped)
    except json.JSONDecodeError:
        pass
    start = stripped.find("{")
    while start != -1:
        candidate = _first_balanced_object(stripped, start)
        if candidate is not None:
            try:
                return json.loads(candidate)
            except json.JSONDecodeError:
                pass
        start = stripped.find("{", start + 1)
    raise NoJsonError("aucun objet JSON valide trouvé")


def _first_balanced_object(text: str, start: int) -> str | None:
    """Return the first balanced JSON object starting at `start`, otherwise `None`."""
    depth = 0
    in_str = False
    escape = False
    for i in range(start, len(text)):
        ch = text[i]
        if in_str:
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == '"':
                in_str = False
        else:
            if ch == '"':
                in_str = True
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    return text[start : i + 1]
    return None
