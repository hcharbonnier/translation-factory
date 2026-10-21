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
    `tool_calls[*].function.arguments` (dict ou chaîne). Un tool call malformé
    (`"function": null`, `arguments` absent ou non exploitable, entrée non objet —
    réponses tronquées) ne lève jamais d'exception : il est ignoré et l'extraction
    retombe sur les tool calls suivants puis sur `content`/`reasoning`
    (`normalize_message`) ; sans rien d'exploitable, chaîne vide — l'appelant
    normalise la réponse vide en erreur journalisée et retentée. Un seul
    extracteur partagé : les deux voies d'appel ne peuvent pas diverger (invariant 9).
    """
    tool_calls = message.get("tool_calls") or []
    if isinstance(tool_calls, list):
        for call in tool_calls:
            args = _tool_arguments(call)
            if args:
                return args
    return normalize_message(message)


def message_candidates(message: dict[str, Any]) -> list[str]:
    """Contenus textuels candidats d'un message assistant, du plus fiable au moins fiable.

    Un message peut porter la même information à plusieurs endroits : arguments
    du *tool call* (transport `tools`), `content` (transport `response_format`),
    `reasoning` / `reasoning_content` (certains modèles y logent le JSON et
    laissent `content` vide). Le structured output essaie chaque candidat jusqu'à
    ce qu'un seul soit conforme au schéma : une sortie tronquée dans le champ
    principal ne doit pas faire échouer l'appel quand un autre champ porte la
    réponse complète.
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
    """Arguments JSON d'un tool call ; `None` si l'entrée est malformée ou vide.

    Tolère `"function": null`, un `function` sans `arguments`, un `arguments`
    non exploitable ou un `call` qui n'est pas un objet JSON — dégradation sûre,
    jamais d'exception (les appels échoués doivent rester journalisables).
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
    """Premier candidat qui porte un objet JSON exploitable ; sinon le premier non vide.

    Règle partagée par la voie synchrone et la voie batch (symétrie, invariant 9) :
    pour une sortie structurée, on ne retient pas le premier champ *présent* mais
    le premier champ *exploitable*. Une sortie tronquée dans le champ principal
    (arguments de *tool call* coupés, `content` sans objet complet) ne fait donc
    pas échouer l'appel quand un autre champ porte la réponse complète.
    """
    for candidate in candidates:
        try:
            extract_json(candidate)
        except NoJsonError:
            continue
        return candidate
    return candidates[0] if candidates else ""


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
