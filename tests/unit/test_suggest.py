"""Tests de l'assistant E8 : validation déterministe + flux de suggestion (LLM stubé)."""

from __future__ import annotations

import json
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from factory.ingestion.suggest import suggest_chapter_rule, validate_chapter_rule
from tests.helpers import build_stub_gateway, make_transport

GOOD_PATTERN = r"^Chapitre ([0-9]+) - (.*)$"


def make_text() -> str:
    lines: list[str] = []
    for i in range(1, 6):
        lines.append(f"Chapitre {i} - Partie {i}")
        lines.append(f"Corps du chapitre {i} : " + "texte narratif. " * 10)
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# validate_chapter_rule : la porte de sortie déterministe (jamais un LLM cru).
# ---------------------------------------------------------------------------


def test_valid_rule() -> None:
    result = validate_chapter_rule(GOOD_PATTERN, make_text())
    assert result.ok is True
    assert result.reason is None
    assert result.match_count == 5
    assert result.examples[0] == "Chapitre 1 - Partie 1"
    assert len(result.examples) <= 10


def test_rejects_invalid_regex() -> None:
    result = validate_chapter_rule("(", make_text())
    assert result.ok is False
    assert "règle de titres invalide" in (result.reason or "")


def test_rejects_rule_without_group() -> None:
    result = validate_chapter_rule("Chapitre", make_text())
    assert result.ok is False
    assert "groupe" in (result.reason or "")


def test_rejects_too_few_matches() -> None:
    result = validate_chapter_rule(r"^Chapitre (3) - (.*)$", make_text())
    assert result.ok is False
    assert "titres matchés" in (result.reason or "")


def test_rejects_body_line_matches() -> None:
    result = validate_chapter_rule(r"^(.*)$", make_text())
    assert result.ok is False
    assert result.reason is not None


def test_rejects_unreadable_number() -> None:
    # Groupe 1 non numérique (« Chapitre 1 » entier) : illisible par le parser.
    result = validate_chapter_rule(r"^(Chapitre [0-9]+) - (.*)$", make_text())
    assert result.ok is False
    assert "illisible" in (result.reason or "")


def test_rejects_non_contiguous_numbers() -> None:
    text = make_text().replace("Chapitre 2", "Chapitre 8", 1).replace("Chapitre 3", "Chapitre 9", 1)
    result = validate_chapter_rule(GOOD_PATTERN, text)
    assert result.ok is False
    assert "non contigus" in (result.reason or "")


def test_accepts_adjacent_duplicate_numbers() -> None:
    # Fragments adjacents de même numéro : fusionnés par le parser — valides.
    text = "Chapitre 1 - Suite\n" + "suite du corps. " * 10 + "\nChapitre 1 - Suite\nsuite.\n" * 1
    text += "\nChapitre 2 - Suite\n" + "corps deux. " * 10
    result = validate_chapter_rule(GOOD_PATTERN, text)
    assert result.ok is True


def test_rejects_clustered_matches() -> None:
    # Tous les titres dans le premier quart du fichier : la règle ne couvre pas
    # le fichier (soit le découpage change après, soit elle matche un en-tête).
    text = "\n".join(f"Chapitre {i} - T{i}" for i in (1, 2, 3)) + "\n" + "corps. " * 2000
    result = validate_chapter_rule(GOOD_PATTERN, text)
    assert result.ok is False
    assert "concentré" in (result.reason or "")


# ---------------------------------------------------------------------------
# suggest_chapter_rule : le LLM propose, la validation décide.
# ---------------------------------------------------------------------------


async def test_suggest_valid_rule(session: AsyncSession, tmp_path: Any) -> None:
    transport = make_transport(
        lambda model, body: json.dumps({"pattern": GOOD_PATTERN, "examples": ["Chapitre 1 - Partie 1"]})
    )
    gateway = build_stub_gateway(session, transport, tmp_path)
    outcome = await suggest_chapter_rule(
        session,
        gateway,
        text=make_text(),
        prompts_dir="prompts",
        prompt_version="v3",
    )
    assert outcome.valid is True
    assert outcome.pattern == GOOD_PATTERN
    assert outcome.match_count == 5
    assert outcome.llm_call_id is not None


async def test_suggest_rejects_bad_rule(session: AsyncSession, tmp_path: Any) -> None:
    transport = make_transport(lambda model, body: json.dumps({"pattern": "abc", "examples": []}))
    gateway = build_stub_gateway(session, transport, tmp_path)
    outcome = await suggest_chapter_rule(
        session,
        gateway,
        text=make_text(),
        prompts_dir="prompts",
        prompt_version="v3",
    )
    assert outcome.valid is False
    assert outcome.reason is not None
    assert outcome.pattern == "abc"  # la règle rejetée reste consultable


async def test_suggest_survives_unusable_response(session: AsyncSession, tmp_path: Any) -> None:
    transport = make_transport(lambda model, body: "pas du json du tout")
    gateway = build_stub_gateway(session, transport, tmp_path)
    outcome = await suggest_chapter_rule(
        session,
        gateway,
        text=make_text(),
        prompts_dir="prompts",
        prompt_version="v3",
    )
    assert outcome.valid is False
    assert "non exploitable" in (outcome.reason or "")


async def test_suggest_cached_on_repeat(session: AsyncSession, tmp_path: Any) -> None:
    # Convention des assistants webui : même contexte → même clé → pas de
    # second appel modèle (le transport ne doit être appelé qu'une fois).
    calls = {"n": 0}

    def handler(model: str, body: dict[str, Any]) -> str:
        calls["n"] += 1
        return json.dumps({"pattern": GOOD_PATTERN, "examples": []})

    gateway = build_stub_gateway(session, make_transport(handler), tmp_path)
    for _ in range(2):
        outcome = await suggest_chapter_rule(
            session,
            gateway,
            text=make_text(),
            prompts_dir="prompts",
            prompt_version="v3",
        )
        assert outcome.valid is True
    assert calls["n"] == 1
