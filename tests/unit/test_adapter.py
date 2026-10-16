"""Tests de l'adaptateur LLM : normalisation des réponses (modèles de raisonnement)."""

from __future__ import annotations

import pytest

from factory.llm.adapter import NoJsonError, extract_json, normalize_message


def test_normalize_prefers_content() -> None:
    msg = {"content": "réponse", "reasoning": "raisonnement"}
    assert normalize_message(msg) == "réponse"


def test_normalize_falls_back_to_reasoning() -> None:
    msg = {"content": "", "reasoning": '{"a": 1}'}
    assert normalize_message(msg) == '{"a": 1}'


def test_normalize_falls_back_to_reasoning_content() -> None:
    msg = {"content": None, "reasoning_content": '{"a": 1}'}
    assert normalize_message(msg) == '{"a": 1}'


def test_normalize_empty() -> None:
    assert normalize_message({"content": ""}) == ""
    assert normalize_message({}) == ""


def test_extract_json_direct() -> None:
    assert extract_json('{"a": 1}') == {"a": 1}


def test_extract_json_with_reasoning_around() -> None:
    text = 'Je réfléchis... {"translations": [{"id": "s1", "target": "bonjour"}]} ...fin'
    result = extract_json(text)
    assert result == {"translations": [{"id": "s1", "target": "bonjour"}]}


def test_extract_json_nested() -> None:
    text = 'preamble {"a": {"b": [1, 2]}} postamble'
    assert extract_json(text) == {"a": {"b": [1, 2]}}


def test_extract_json_with_escaped_quotes() -> None:
    text = 'x {"a": "il dit \\"bonjour\\""} y'
    assert extract_json(text) == {"a": 'il dit "bonjour"'}


def test_extract_json_not_found() -> None:
    with pytest.raises(NoJsonError):
        extract_json("aucun json ici")
