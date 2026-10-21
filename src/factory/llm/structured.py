"""Sortie structurée LLM : génération de schémas stricts + spéc de tool (function calling).

Le pipeline exige une sortie structurée fiable (invariant 4 : « sortie structurée en
JSON schema, alignement par segment »). En mode ``json_object`` le modèle produit un
JSON quelconque sans contrainte (il peut réinventer la structure ou recopier le
schéma) ; en mode ``json_schema`` strict certains backends locaux saturent le budget
de tokens et renvoient vide.

Deux transports portent **le même schéma strict** :

- le **function calling** (``tools`` + ``tool_choice``) : le décodeur est contraint au
  schéma et l'instance valide revient dans ``tool_calls[0].function.arguments`` ;
- la **réponse JSON contrainte** (``response_format: json_schema``) : le décodeur est
  contraint par le même schéma et le JSON revient dans ``content``.

Les deux sont contraignants ; ils ne s'équivalent pas. Un modèle qui ne sait pas
émettre de *tool call* produit un texte qui **boucle** et ne s'arrête jamais : sans
plafond de tokens, la génération défile jusqu'à saturer le contexte et le backend
renvoie une erreur « context size exceeded » (mesuré sur le rôle `judge` — voir
`docs/rapport-schemas-et-contexte-llm.md` §3.3). Le transport ``json_schema`` ne
dépend d'aucun ``tool call`` : le modèle s'arrête de lui-même. C'est pourquoi le
mode de transport est un réglage **par rôle** (`output_mode`, `models.yaml`) et non
une constante du code.

`strict_json_schema` transforme le schéma JSON d'un modèle pydantic en schéma *strict*
compatible avec les décodeurs guidés locaux (vLLM / llama.cpp) : références inlinées
(pas de `$ref`/`$defs`), `additionalProperties: false` sur chaque objet, toutes les
propriétés en `required`, types nullables simplifiés (le défaut couvre l'absence).
"""

from __future__ import annotations

from typing import Any, cast

from pydantic import BaseModel

# Clés de métadonnée JSON-Schema à retirer (jamais de nom de champ) : on ne les
# supprime qu'au niveau d'un fragment de schéma, jamais sur les noms de propriétés.
_META_KEYS = ("$defs", "definitions", "$schema", "title", "description")


def _drop_null(node: dict[str, Any]) -> Any:
    """``anyOf``/``oneOf`` de [type, null] → type (nullable → non-null : le défaut couvre l'absence)."""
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
            return {"type": "object"}  # cycle défensif
        return _clean(defs[name], defs, seen | {name})
    out: dict[str, Any] = {}
    for key, value in node.items():
        if key in _META_KEYS:
            continue
        if key == "properties" and isinstance(value, dict):
            # itérer par NOM de propriété : jamais de saut, même pour `description`.
            out["properties"] = {pk: _clean(pv, defs, seen) for pk, pv in value.items()}
        else:
            out[key] = _clean(value, defs, seen)
    out = _drop_null(out)
    if isinstance(out, dict):
        props = out.get("properties")
        if isinstance(props, dict) and props:
            # Objet à champs nommés : strict (pas de champ superflu, tous requis).
            out["additionalProperties"] = False
            out["required"] = sorted(props.keys())
        # `dict[str, X]` : pas de clé `properties`, `additionalProperties` porte le schéma
        # de la valeur — on ne l'écrase pas (l'objet reste ouvert aux clés arbitraires).
    return out


def strict_json_schema(model: type[BaseModel]) -> dict[str, Any]:
    """Schéma JSON strict (inliné, `additionalProperties:false`, tout en `required`) d'un modèle."""
    raw = model.model_json_schema(by_alias=True)
    defs = raw.pop("$defs", {})
    return cast("dict[str, Any]", _clean(raw, defs, set()))


_TOOL_NAME = "{role}_output"


def build_tool(model: type[BaseModel], role: str) -> dict[str, Any]:
    """Spéc de tool (function calling) pour la sortie d'un rôle, contrainte au schéma."""
    return {
        "type": "function",
        "function": {
            "name": _TOOL_NAME.format(role=role),
            "description": "Sortie structurée",
            "parameters": strict_json_schema(model),
        },
    }


def build_json_schema_response(model: type[BaseModel], role: str) -> dict[str, Any]:
    """Champ `response_format` de la requête : sortie structurée par réponse JSON contrainte.

    Porte **le même schéma strict** que `build_tool` (mêmes contraintes de
    décodeur) mais via le champ `response_format` : le backend contraint le
    décodeur et rend le JSON dans `content` — sans exiger de *tool call*. Un
    modèle incapable d'émettre un *tool call* (il écrit l'appel en texte et
    boucle) reste donc utilisable sur ce transport.
    """
    return {
        "type": "json_schema",
        "json_schema": {
            "name": _TOOL_NAME.format(role=role),
            "strict": True,
            "schema": strict_json_schema(model),
        },
    }
