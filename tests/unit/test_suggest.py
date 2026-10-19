"""Tests de l'assistant E8 v1.1 : payload de candidats, provenance, codes typés."""

from __future__ import annotations

import json
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from factory.ingestion.suggest import (
    CODE_LLM_UNUSABLE,
    build_candidate_payload,
    build_ruleset,
    chapter_rule_idempotency_key,
    suggest_chapter_rule,
)
from tests.helpers import build_stub_gateway, make_transport

GOOD_PATTERN = r"^Chapitre ([0-9]+) - (.*)$"
GOOD_JSON = json.dumps({"schema_version": 1, "pattern": GOOD_PATTERN, "examples": []})


def make_text() -> str:
    lines: list[str] = []
    for i in range(1, 6):
        lines.append(f"Chapitre {i} - Partie {i}")
        lines.append(f"Corps du chapitre {i} : " + "texte narratif. " * 10)
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Payload E8.1 : clusters, candidats contextualisés, négatifs.
# ---------------------------------------------------------------------------


def test_candidate_payload_structure() -> None:
    text = "\n".join(
        [
            "Table des matieres.....1",
            "",
            "Chapitre 1 - Ab",
            "Un corps narratif suffisamment long pour ne pas être un titre.",
            "",
            "Chapitre 2 - Cd",
            "Un corps narratif suffisamment long pour ne pas être un titre.",
            "",
            "***",
            '"Une seule réplique de dialogue."',
            "",
            "42",
        ]
    )
    payload = build_candidate_payload(text)
    assert payload["clusters"], "clusters de formes attendus"
    assert payload["clusters"][0]["count"] >= 2
    texts = [c["text"] for c in payload["candidates"]]
    assert texts[:2] == ["Chapitre 1 - Ab", "Chapitre 2 - Cd"]
    assert payload["candidates"][0]["after"].startswith("Un corps")
    kinds = {n["kind"] for n in payload["negatives"]}
    assert "toc" in kinds
    assert "page_number" in kinds
    assert "separator" in kinds
    assert "dialogue" in kinds


# ---------------------------------------------------------------------------
# suggest_chapter_rule : le LLM propose, la validation décide.
# ---------------------------------------------------------------------------


async def test_suggest_valid_rule_with_provenance(session: AsyncSession, tmp_path: Any) -> None:
    transport = make_transport(lambda model, body: GOOD_JSON)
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
    assert outcome.reason_code is None
    assert outcome.llm_call_id is not None
    assert outcome.provenance["schema_version"] == "1"
    assert outcome.provenance["prompt_label"] == "chapter-rule-v2"
    assert outcome.provenance["preprocess_version"]
    assert outcome.provenance["source_digest"]
    assert outcome.provenance["model"]


async def test_suggest_rejects_bad_rule_typed(session: AsyncSession, tmp_path: Any) -> None:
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
    assert outcome.reason_code == "PATTERN_INVALID"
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
    assert outcome.reason_code == CODE_LLM_UNUSABLE
    assert "non exploitable" in (outcome.reason or "")


async def test_suggest_cached_on_repeat(session: AsyncSession, tmp_path: Any) -> None:
    # Convention des assistants webui : même contexte → même clé → pas de
    # second appel modèle (le transport ne doit être appelé qu'une fois).
    calls = {"n": 0}

    def handler(model: str, body: dict[str, Any]) -> str:
        calls["n"] += 1
        return GOOD_JSON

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


async def test_ruleset_file_for_reingestion(session: AsyncSession, tmp_path: Any) -> None:
    # Le ruleset (--output ruleset.json) porte la règle + sa provenance : la
    # ré-ingestion ne dépend que de lui (invariant 6), jamais d'un nouvel appel.
    transport = make_transport(lambda model, body: GOOD_JSON)
    gateway = build_stub_gateway(session, transport, tmp_path)
    outcome = await suggest_chapter_rule(
        session,
        gateway,
        text=make_text(),
        prompts_dir="prompts",
        prompt_version="v3",
    )
    ruleset = build_ruleset(outcome)
    assert ruleset["schema_version"] == 1
    assert ruleset["pattern"] == GOOD_PATTERN
    assert ruleset["provenance"]["prompt_label"] == "chapter-rule-v2"


def test_cache_key_covers_prompt_content() -> None:
    # Le digest du prompt entre dans la clé : une édition du prompt en place sous
    # la même étiquette de version ne rejoue jamais une réponse périmée.
    a = chapter_rule_idempotency_key("payload", "v3", "prompt A")
    assert a == chapter_rule_idempotency_key("payload", "v3", "prompt A")  # stable
    assert a != chapter_rule_idempotency_key("payload", "v3", "prompt B")
    assert a != chapter_rule_idempotency_key("autre payload", "v3", "prompt A")


def test_candidate_sampling_spread_over_file() -> None:
    # Au-delà de MAX_CANDIDATES, l'échantillon couvre toute l'œuvre (formes de
    # fin de fichier comprises), pas seulement ses premières lignes.
    lines: list[str] = []
    for i in range(1, 61):
        lines.append(f"Chapitre {i} - Titre {i}")
        lines.append(f"Corps du chapitre {i} : " + "texte narratif. " * 10)
        lines.append("")
    payload = build_candidate_payload("\n".join(lines))
    texts = [c["text"] for c in payload["candidates"]]
    assert len(texts) == 40
    assert texts[0] == "Chapitre 1 - Titre 1"
    assert texts[-1] == "Chapitre 60 - Titre 60"


async def test_outcome_carries_preview_cuts(session: AsyncSession, tmp_path: Any) -> None:
    # L'aperçu (coupures) est porté jusqu'au consommateur CLI/web, même rejeté.
    transport = make_transport(lambda model, body: GOOD_JSON)
    gateway = build_stub_gateway(session, transport, tmp_path)
    outcome = await suggest_chapter_rule(
        session,
        gateway,
        text=make_text(),
        prompts_dir="prompts",
        prompt_version="v3",
    )
    assert outcome.valid is True
    assert len(outcome.cuts) == 5
    assert outcome.cuts[0].line_no == 1
    assert outcome.cuts[0].chapter_chars > 0


async def test_rejects_unsupported_schema_version(session: AsyncSession, tmp_path: Any) -> None:
    # Une sortie hors schéma v1 est une réponse non exploitable, jamais appliquée.
    transport = make_transport(
        lambda model, body: json.dumps({"schema_version": 2, "pattern": GOOD_PATTERN, "examples": []})
    )
    gateway = build_stub_gateway(session, transport, tmp_path)
    outcome = await suggest_chapter_rule(
        session,
        gateway,
        text=make_text(),
        prompts_dir="prompts",
        prompt_version="v3",
    )
    assert outcome.valid is False
    assert outcome.reason_code == CODE_LLM_UNUSABLE
    assert "schema_version" in (outcome.reason or "")
