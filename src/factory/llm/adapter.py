"""Adaptation des réponses LLM : normalisation pour les modèles de raisonnement.

Certains modèles de raisonnement (backend dev/test) placent le JSON dans le champ
`reasoning` et laissent `content` vide, surtout en mode `response_format: json_object`.
L'adaptateur normalise le message et extrait le JSON de manière robuste, derrière une
interface unique (invariant : le code métier ne dépend pas du fournisseur).
"""

from __future__ import annotations

import json
from typing import Any


class NoJsonError(ValueError):
    """Aucun objet JSON valide trouvé dans la réponse."""


def normalize_message(message: dict[str, Any]) -> str:
    """Extrait le contenu d'un message assistant, en gérant les modèles de raisonnement.

    Privilégie `content` ; si vide, retombe sur `reasoning` / `reasoning_content`.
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
    """Contenu exploitable d'un message assistant, voies sync et batch confondues.

    Sortie structurée par function calling : l'instance valide revient dans
    `tool_calls[0].function.arguments` (dict ou chaîne) ; sinon `content`, avec le
    repli modèles de raisonnement de `normalize_message`. Un seul extracteur partagé
    : les deux voies d'appel ne peuvent pas diverger (invariant 9).
    """
    tool_calls = message.get("tool_calls") or []
    if tool_calls:
        args = tool_calls[0].get("function", {}).get("arguments")
        if isinstance(args, dict):
            args = json.dumps(args, ensure_ascii=False)
        return args or ""
    return normalize_message(message)


def extract_json(text: str) -> Any:
    """Extrait le premier objet JSON d'une chaîne (tolère du texte de raisonnement autour)."""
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
    """Retourne le premier objet JSON équilibré commençant à `start`, sinon `None`."""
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
