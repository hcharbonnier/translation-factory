"""Validation of the source alignment of the translation (quality plan A-3)."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock

from factory.context.assembler import AssembledContext
from factory.models.translation import SceneAnalysis, TranslationItem, TranslationOutput
from factory.translation import repair as repair_mod
from factory.translation import translator


def _output(*items: tuple[str, str]) -> TranslationOutput:
    return TranslationOutput(
        translations=[TranslationItem(id=segment_id, target=target) for segment_id, target in items]
    )


def _gateway(complete: AsyncMock) -> SimpleNamespace:
    """Minimal `complete_resilient`: replays the plan -> `complete` mapping."""

    async def _resilient(**kwargs: Any) -> tuple[Any, Any]:
        plan = kwargs["plan"]
        return await complete(
            session=kwargs["session"],
            role=plan.role,
            messages=plan.messages,
            schema=kwargs["schema"],
            idempotency_key=plan.key,
            prompt_version=kwargs.get("prompt_version"),
            temperature=kwargs.get("temperature", 0.0),
            reasoning_effort=plan.reasoning_effort,
            thinking=plan.thinking,
            bible_version=kwargs.get("bible_version"),
        )

    return SimpleNamespace(complete_resilient=_resilient)


def test_validate_output_drops_extras_and_detects_duplicates() -> None:
    validated = translator.validate_translation_output(
        ["s1", "s2"],
        _output(("s1", "premier"), ("s1", "second"), ("invente", "hors fenêtre")),
    )

    assert validated.translations == {"s1": "premier"}
    assert validated.duplicate_ids == ["s1"]
    assert validated.extra_ids == ["invente"]
    assert validated.missing_ids == ["s2"]


def test_validate_output_keeps_window_order_for_missing_ids() -> None:
    validated = translator.validate_translation_output(
        ["s1", "s2", "s3"], _output(("s2", "traduit"))
    )

    assert validated.missing_ids == ["s1", "s3"]


def test_validate_output_accepts_bracketed_ids() -> None:
    """Alignment tolerance (30/10, A/B bench): `gemini-3.1-pro` returns the
    IDs in their visual form `[id]` - normalized before matching, the
    translation content is never touched."""
    validated = translator.validate_translation_output(
        ["wpilot.c0004.p00001", "wpilot.c0004.p00002"],
        _output(
            ("[wpilot.c0004.p00001]", "premier"),
            ("[wpilot.c0004.p00002]", "second"),
        ),
    )

    assert validated.translations == {
        "wpilot.c0004.p00001": "premier",
        "wpilot.c0004.p00002": "second",
    }
    assert validated.missing_ids == []
    assert validated.extra_ids == []
    assert translator.normalize_segment_id(" [s1] ") == "s1"
    assert translator.normalize_segment_id("s1") == "s1"


def test_validate_output_accepts_typed_bracketed_ids() -> None:
    """D-J11 (gemini switch): gemini sometimes **annotates** the key with a
    `|type` suffix (observed in chapter 12 of the bench, e.g. `[id|dialogue]`) - only
    the prefix before the first `|` is kept; a segment ID never contains
    `|`, the translation content is never touched."""
    validated = translator.validate_translation_output(
        ["wpilot.c0012.p00005", "wpilot.c0012.p00006"],
        _output(
            ("[wpilot.c0012.p00005|dialogue]", "premier"),
            ("wpilot.c0012.p00006|narration", "second"),
        ),
    )

    assert validated.translations == {
        "wpilot.c0012.p00005": "premier",
        "wpilot.c0012.p00006": "second",
    }
    assert validated.missing_ids == []
    assert validated.extra_ids == []
    assert translator.normalize_segment_id("[ s1 | dialogue ]") == "s1"


async def test_translate_window_retries_only_missing_segments() -> None:
    context = cast(
        AssembledContext,
        SimpleNamespace(
            stable_prefix="PREFIX",
            variable_blocks="FENÊTRE",
            context_hash="ctx",
            window=SimpleNamespace(segment_ids=["s1", "s2"]),
        ),
    )
    complete = AsyncMock(
        side_effect=[
            (_output(("s1", "un"), ("invente", "écarté")), SimpleNamespace()),
            (_output(("s2", "deux"), ("s1", "ignoré")), SimpleNamespace()),
        ]
    )
    gateway = _gateway(complete)
    # The stub must not hide the commit: we record how many LLM calls
    # occurred at the moment the session is committed. A single value,
    # equal to 1, proves the commit between the first call and the retry.
    commits: list[int] = []
    session = SimpleNamespace(
        commit=AsyncMock(side_effect=lambda: commits.append(complete.await_count))
    )

    result = await translator.translate_window(
        cast(Any, gateway),
        cast(Any, session),
        context,
        SceneAnalysis(),
        translate_prompt="TRADUIS",
        prompt_version="v4",
        analyst_model="analyst",
        translator_model="translator",
    )

    assert result == {"s1": "un", "s2": "deux"}
    assert commits == [1], "commit attendu entre le premier appel et la reprise"
    assert complete.await_count == 2
    first_key = complete.await_args_list[0].kwargs["idempotency_key"]
    second = complete.await_args_list[1].kwargs
    assert second["idempotency_key"] != first_key
    assert "s2" in second["messages"][-1]["content"]
    assert "Traduis uniquement les segments manquants" in second["messages"][-1]["content"]


async def test_translate_window_does_not_retry_a_complete_output() -> None:
    context = cast(
        AssembledContext,
        SimpleNamespace(
            stable_prefix="PREFIX",
            variable_blocks="FENÊTRE",
            context_hash="ctx",
            window=SimpleNamespace(segment_ids=["s1"]),
        ),
    )
    complete = AsyncMock(return_value=(_output(("s1", "un")), SimpleNamespace()))
    gateway = _gateway(complete)

    result = await translator.translate_window(
        cast(Any, gateway),
        cast(Any, SimpleNamespace()),
        context,
        SceneAnalysis(),
        translate_prompt="TRADUIS",
        prompt_version="v4",
        analyst_model="analyst",
        translator_model="translator",
    )

    assert result == {"s1": "un"}
    assert complete.await_count == 1

async def test_repair_window_accepts_bracketed_ids(monkeypatch: Any) -> None:
    """Same alignment tolerance on the repair / second chance path."""
    monkeypatch.setattr(repair_mod, "build_repair_messages", lambda *a, **k: [])
    monkeypatch.setattr(repair_mod, "attempt_key_for", lambda *a, **k: "key")
    monkeypatch.setattr(repair_mod, "thinking_replay", lambda plan: None)
    gateway = SimpleNamespace(
        complete_resilient=AsyncMock(return_value=(_output(("[s1]", "corrigé")), SimpleNamespace()))
    )

    result = await repair_mod.repair_window(
        cast(Any, gateway),
        cast(Any, SimpleNamespace()),
        cast(Any, SimpleNamespace()),
        cast(Any, SimpleNamespace()),
        ["s1"],
        {"s1": "faux"},
        [],
        [],
        repair_prompt="P",
        prompt_version="v4",
        translator_model="m",
        attempt=1,
    )

    assert result == {"s1": "corrigé"}
