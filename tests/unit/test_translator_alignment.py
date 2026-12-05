"""Validation de l'alignement à la source de la traduction (plan qualité A-3)."""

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
    """`complete_resilient` minimal : rejoue le mapping plan → `complete`."""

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
    """Tolérance d'alignement (30/10, banc A/B) : `gemini-3.1-pro` renvoie les
    IDs dans leur forme visuelle `[id]` — normalisés avant appariement, le
    contenu des traductions n'est jamais touché."""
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
    """D-J11 (bascule gemini) : gemini **annote** parfois la clé d'un suffixe
    `|type` (observé chapitre 12 du banc, ex. `[id|dialogue]`) — seul le
    préfixe avant le premier `|` est retenu ; un ID segment ne contient
    jamais `|`, le contenu des traductions n'est jamais touché."""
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
    # Le stub ne doit pas masquer le commit : on enregistre combien d'appels
    # LLM ont eu lieu au moment ou la session est commitee. Une seule valeur,
    # egale a 1, prouve le commit entre le premier appel et la reprise.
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
    """Même tolérance d'alignement sur le chemin de réparation / seconde chance."""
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
