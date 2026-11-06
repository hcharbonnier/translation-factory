"""Contexte de réparation (v2) : cadre complet + voisins + version dans la clé."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, cast

import pytest

from factory.translation import repair as repair_mod
from factory.translation.pipeline import _format_prompts
from factory.translation.repair import build_repair_messages


def _context() -> SimpleNamespace:
    return SimpleNamespace(
        blocks=[
            "PREFIX (consignes + guide de style + noyau de bible)",
            "ARC",
            "ENTITÉS (décisions + matrice d'appel)",
            "CONTINUITÉ",
            "[fenêtre]",
        ],
        context_hash="hash",
    )


def _window() -> SimpleNamespace:
    segs = [
        SimpleNamespace(id=f"s{i}", source_text=f"source {i}") for i in range(1, 5)
    ]
    return SimpleNamespace(segments=segs)


def test_repair_messages_carry_the_full_translation_frame() -> None:
    messages = build_repair_messages(
        cast(Any, _context()),
        cast(Any, _window()),
        ["s2"],
        {"s1": "t1", "s2": "faux", "s3": "t3"},
        [],
        [],
        "PROMPT",
        target_language="fr",
    )

    user = messages[1]["content"]
    for block in ("PREFIX", "ARC", "ENTITÉS", "CONTINUITÉ"):
        assert block in user, f"bloc {block} absent du message de réparation"
    assert messages[0] == {"role": "system", "content": "PROMPT"}


def test_repair_messages_show_neighbors_and_protect_them() -> None:
    messages = build_repair_messages(
        cast(Any, _context()),
        cast(Any, _window()),
        ["s2"],
        {"s1": "t1", "s2": "faux", "s3": "t3", "s4": "t4"},
        [],
        [],
        "PROMPT",
    )

    user = messages[1]["content"]
    assert "[s1] voisin : source 1 → t1" in user
    assert "[s3] voisin : source 3 → t3" in user
    assert "ne pas modifier" in user
    assert "[s2] source : source 2" in user
    assert "[s2] traduction actuelle : faux" in user
    assert "[s1] source :" not in user, "les voisins ne sont pas des segments à corriger"
    assert "[s3] source :" not in user


def test_failed_neighbor_is_not_duplicated_as_neighborhood() -> None:
    messages = build_repair_messages(
        cast(Any, _context()),
        cast(Any, _window()),
        ["s1", "s2"],
        {"s1": "faux1", "s2": "faux2"},
        [],
        [],
        "PROMPT",
    )

    user = messages[1]["content"]
    assert "[s1] voisin" not in user
    assert "[s2] voisin" not in user
    assert "[s1] source : source 1" in user
    assert "[s2] source : source 2" in user


def test_attempt_key_reflects_message_version(monkeypatch: pytest.MonkeyPatch) -> None:
    """Changer le format des messages re-clé les tentatives (jamais de rejeu)."""
    ctx = cast(Any, _context())
    base = repair_mod.repair_key(ctx, ["s1"], [], [], 1, "m", repair_prompt="P")
    base_sc = repair_mod.second_chance_key(ctx, ["s1"], [], [], 1, "m", repair_prompt="P")
    monkeypatch.setattr(repair_mod, "ATTEMPT_MESSAGE_VERSION", 99)
    assert repair_mod.repair_key(ctx, ["s1"], [], [], 1, "m", repair_prompt="P") != base
    assert (
        repair_mod.second_chance_key(ctx, ["s1"], [], [], 1, "m", repair_prompt="P") != base_sc
    ), "les deux namespaces partagent la version de messages"


def test_v5_repair_prompt_expands_politeness_rules() -> None:
    """`repair.md` v5 porte le jeton de politesse, développé comme `translate.md`."""
    import pathlib

    prompts_dir = pathlib.Path("prompts")
    _s, _t, _j, repair_prompt, _c = _format_prompts(
        "",
        "",
        "",
        repair_mod.load_repair_prompt(prompts_dir, "v5"),
        None,
        "zh-s",
        "fr",
    )
    assert "__POLITENESS_RULES__" not in repair_prompt
    assert "MATRICE D'APPEL" in repair_prompt
    assert "matrice d'appel" in repair_prompt
    assert "style" in repair_prompt
    assert "reformuler" in repair_prompt, "le but reformulate est couvert par le prompt système"
    assert "Tu corriges UNIQUEMENT" not in repair_prompt
