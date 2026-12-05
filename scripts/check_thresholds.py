"""Verifie que les seuils enregistres correspondent au code et sont pre-enregistres.

Le registre `config/thresholds.json` est la liste versionnee des seuils qui
decident du routage QA, du score, des controles deterministes, du juge et de
l'audit. Chaque entree porte sa valeur courante, sa valeur de reference
pre-enregistree et sa provenance (decision et artefact).

Regle (plan section 2.1, invariant 6) : une modification de constante de seuil n'est
acceptee que si le registre est mis a jour **et** qu'un artefact de
pre-enregistrement existe. Le controle est deterministe, hors reseau et ne
charge pas le paquet `factory` : les valeurs sont lues par analyse AST.

Sortie : code 0 si tout est conforme, code 1 avec la liste des ecarts sinon.
"""

from __future__ import annotations

import argparse
import ast
import hashlib
import json
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any


class ThresholdError(Exception):
    """Erreur de registre ou d'extraction d'une valeur de seuil."""


#: Natures acceptees par le registre. Une nouvelle nature exige une mise a jour
#: explicite du controle et de sa documentation.
ALLOWED_KINDS = frozenset(
    {
        "blocking",
        "warning",
        "score",
        "routing",
        "judge",
        "calibration",
        "selection",
        "structural",
    }
)


@dataclass(frozen=True)
class ThresholdEntry:
    id: str
    group: str
    kind: str
    source: str
    symbol: str
    value: Any
    baseline_value: Any
    decision: str
    artifact: str | None


@dataclass(frozen=True)
class ChangeEntry:
    group: str
    previous_value: Any
    value: Any
    decision: str
    preregistration: str


@dataclass(frozen=True)
class Registry:
    schema_version: int
    baseline_digest: str
    thresholds: tuple[ThresholdEntry, ...]
    changes: tuple[ChangeEntry, ...]


@dataclass(frozen=True)
class _Module:
    path: Path
    assignments: dict[str, ast.expr]
    imports: dict[str, tuple[str, str]]


def _require(mapping: dict[str, Any], key: str, expected: type, where: str) -> Any:
    if key not in mapping:
        raise ThresholdError(f"{where} : champ obligatoire absent : {key}")
    value = mapping[key]
    if not isinstance(value, expected):
        raise ThresholdError(
            f"{where} : {key} doit etre de type {expected.__name__}, recu {type(value).__name__}"
        )
    return value


def _optional_str(mapping: dict[str, Any], key: str, where: str) -> str | None:
    value = mapping.get(key)
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        raise ThresholdError(f"{where} : {key} doit etre une chaine non vide")
    return value


def _resolve_within(root: Path, relative: str, label: str) -> Path:
    """Resout un chemin relatif en refusant l'absolu et la sortie du depot."""
    candidate = Path(relative)
    if candidate.is_absolute():
        raise ThresholdError(f"{label} : chemin absolu interdit : {relative}")
    root_resolved = root.resolve()
    resolved = (root_resolved / candidate).resolve()
    try:
        resolved.relative_to(root_resolved)
    except ValueError:
        raise ThresholdError(f"{label} : chemin hors du depot interdit : {relative}") from None
    return resolved


def compute_baseline_digest(values: dict[str, Any]) -> str:
    """Empreinte canonique des valeurs de reference, pour detecter une edition."""
    encoded = json.dumps(values, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def load_registry(path: Path) -> Registry:
    """Charge et valide le registre JSON."""
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise ThresholdError(f"registre introuvable : {path}") from exc
    except json.JSONDecodeError as exc:
        raise ThresholdError(f"registre JSON invalide ({path}) : {exc}") from exc
    if not isinstance(raw, dict):
        raise ThresholdError("registre : la racine doit etre un objet JSON")
    schema_version = _require(raw, "schema_version", int, "registre")
    if schema_version != 1:
        raise ThresholdError(f"registre : schema_version non supportee : {schema_version}")
    baseline_digest = _require(raw, "baseline_digest", str, "registre")
    if not baseline_digest.strip():
        raise ThresholdError("registre : baseline_digest vide")
    raw_thresholds = _require(raw, "thresholds", list, "registre")
    if not raw_thresholds:
        raise ThresholdError("registre : la liste thresholds est vide")
    raw_changes = raw.get("changes", [])
    if not isinstance(raw_changes, list):
        raise ThresholdError("registre : changes doit etre une liste")

    thresholds: list[ThresholdEntry] = []
    seen_ids: set[str] = set()
    for index, item in enumerate(raw_thresholds):
        where = f"thresholds[{index}]"
        if not isinstance(item, dict):
            raise ThresholdError(f"{where} : objet JSON attendu")
        threshold_id = _require(item, "id", str, where)
        if not threshold_id.strip():
            raise ThresholdError(f"{where} : id vide")
        if threshold_id in seen_ids:
            raise ThresholdError(f"{where} : id duplique : {threshold_id}")
        seen_ids.add(threshold_id)
        group = _optional_str(item, "group", where) or threshold_id
        kind = _require(item, "kind", str, where)
        if kind not in ALLOWED_KINDS:
            raise ThresholdError(f"{where} : kind inconnue : {kind}")
        source = _require(item, "source", str, where)
        if not source.strip():
            raise ThresholdError(f"{where} : source vide")
        symbol = _require(item, "symbol", str, where)
        if not symbol.strip():
            raise ThresholdError(f"{where} : symbol vide")
        value = _require(item, "value", object, where)
        baseline_value = _require(item, "baseline_value", object, where)
        provenance = _require(item, "provenance", dict, where)
        decision = _require(provenance, "decision", str, f"{where}.provenance")
        if not decision.strip():
            raise ThresholdError(f"{where}.provenance : decision vide")
        artifact = _optional_str(provenance, "artifact", f"{where}.provenance")
        thresholds.append(
            ThresholdEntry(
                id=threshold_id,
                group=group,
                kind=kind,
                source=source,
                symbol=symbol,
                value=value,
                baseline_value=baseline_value,
                decision=decision,
                artifact=artifact,
            )
        )

    changes: list[ChangeEntry] = []
    for index, item in enumerate(raw_changes):
        where = f"changes[{index}]"
        if not isinstance(item, dict):
            raise ThresholdError(f"{where} : objet JSON attendu")
        group = _require(item, "group", str, where)
        if not group.strip():
            raise ThresholdError(f"{where} : group vide")
        previous_value = _require(item, "previous_value", object, where)
        value = _require(item, "value", object, where)
        decision = _require(item, "decision", str, where)
        if not decision.strip():
            raise ThresholdError(f"{where} : decision vide")
        preregistration = _require(item, "preregistration", str, where)
        if not preregistration.strip():
            raise ThresholdError(f"{where} : preregistration vide")
        changes.append(
            ChangeEntry(
                group=group,
                previous_value=previous_value,
                value=value,
                decision=decision,
                preregistration=preregistration,
            )
        )

    return Registry(
        schema_version=schema_version,
        baseline_digest=baseline_digest,
        thresholds=tuple(thresholds),
        changes=tuple(changes),
    )


class SourceIndex:
    """Analyse AST paresseuse des fichiers source du depot."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self._modules: dict[Path, _Module] = {}

    def _module_path(self, module: str) -> Path:
        parts = module.split(".")
        candidates = [
            self.root / "src" / Path(*parts).with_suffix(".py"),
            self.root / "src" / Path(*parts) / "__init__.py",
        ]
        for candidate in candidates:
            if candidate.is_file():
                return candidate
        raise ThresholdError(f"module introuvable : {module}")

    def _module(self, path: Path) -> _Module:
        resolved = path.resolve()
        cached = self._modules.get(resolved)
        if cached is not None:
            return cached
        if not resolved.is_file():
            raise ThresholdError(f"fichier source introuvable : {path}")
        try:
            tree = ast.parse(resolved.read_text(encoding="utf-8"), filename=str(resolved))
        except SyntaxError as exc:
            raise ThresholdError(f"source illisible ({path}) : {exc}") from exc
        assignments: dict[str, ast.expr] = {}
        imports: dict[str, tuple[str, str]] = {}

        def collect(body: list[ast.stmt]) -> None:
            for node in body:
                if isinstance(node, ast.Assign):
                    for target in node.targets:
                        if isinstance(target, ast.Name):
                            assignments[target.id] = node.value
                elif isinstance(node, ast.AnnAssign):
                    if isinstance(node.target, ast.Name) and node.value is not None:
                        assignments[node.target.id] = node.value
                elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
                    for alias in node.names:
                        imports[alias.asname or alias.name] = (node.module, alias.name)
                elif isinstance(node, ast.ClassDef) and node.name == "Settings":
                    collect(node.body)

        collect(tree.body)
        module = _Module(path=resolved, assignments=assignments, imports=imports)
        self._modules[resolved] = module
        return module

    def evaluate(self, source: str, symbol: str) -> Any:
        path = _resolve_within(self.root, source, f"source {source}")
        module = self._module(path)
        if symbol not in module.assignments:
            raise ThresholdError(f"symbole introuvable : {source}:{symbol}")
        value = self._eval(module.assignments[symbol], module, ())
        return _canonical(value)

    def _eval(self, node: ast.expr, module: _Module, stack: tuple[tuple[Path, str], ...]) -> Any:
        if isinstance(node, ast.Constant):
            return node.value
        if isinstance(node, ast.Tuple):
            return tuple(self._eval(item, module, stack) for item in node.elts)
        if isinstance(node, ast.List):
            return [self._eval(item, module, stack) for item in node.elts]
        if isinstance(node, ast.Set):
            return [self._eval(item, module, stack) for item in node.elts]
        if isinstance(node, ast.Dict):
            result: dict[str, Any] = {}
            for key_node, value_node in zip(node.keys, node.values, strict=True):
                if key_node is None:
                    raise ThresholdError("expression non supportee : deversement de dictionnaire")
                key = self._dict_key(key_node, module, stack)
                result[key] = self._eval(value_node, module, stack)
            return result
        if isinstance(node, ast.UnaryOp):
            operand = self._eval(node.operand, module, stack)
            if isinstance(node.op, ast.USub):
                return -operand
            if isinstance(node.op, ast.UAdd):
                return +operand
            if isinstance(node.op, ast.Not):
                return not operand
            raise ThresholdError(f"operateur unaire non supporte : {type(node.op).__name__}")
        if isinstance(node, ast.BinOp):
            left = self._eval(node.left, module, stack)
            right = self._eval(node.right, module, stack)
            return _binary(node.op, left, right)
        if isinstance(node, ast.Name):
            return self._resolve_name(node.id, module, stack)
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "len"
            and len(node.args) == 1
            and not node.keywords
        ):
            return len(self._eval(node.args[0], module, stack))
        raise ThresholdError(
            f"expression non supportee ({module.path.name}) : {type(node).__name__}"
        )

    def _dict_key(
        self, node: ast.expr, module: _Module, stack: tuple[tuple[Path, str], ...]
    ) -> str:
        if isinstance(node, ast.Constant):
            return str(node.value)
        if isinstance(node, ast.Attribute):
            return node.attr
        if isinstance(node, ast.Name):
            return node.id
        if isinstance(node, ast.Tuple):
            parts = [self._dict_key(item, module, stack) for item in node.elts]
            return "|".join(parts)
        raise ThresholdError(f"cle de dictionnaire non supportee : {type(node).__name__}")

    def _resolve_name(
        self, name: str, module: _Module, stack: tuple[tuple[Path, str], ...]
    ) -> Any:
        key = (module.path, name)
        if key in stack:
            raise ThresholdError(f"cycle de resolution : {module.path.name}:{name}")
        if name in module.assignments:
            return self._eval(module.assignments[name], module, stack + (key,))
        if name in module.imports:
            imported_module, imported_name = module.imports[name]
            target = self._module(self._module_path(imported_module))
            if imported_name not in target.assignments:
                raise ThresholdError(
                    f"symbole importe introuvable : {imported_module}:{imported_name}"
                )
            target_key = (target.path, imported_name)
            if target_key in stack:
                raise ThresholdError(
                    f"cycle de resolution : {imported_module}:{imported_name}"
                )
            return self._eval(
                target.assignments[imported_name],
                target,
                stack + (key, target_key),
            )
        raise ThresholdError(f"nom non resolu ({module.path.name}) : {name}")


def _binary(op: ast.operator, left: Any, right: Any) -> Any:
    if isinstance(op, ast.Add):
        return left + right
    if isinstance(op, ast.Sub):
        return left - right
    if isinstance(op, ast.Mult):
        return left * right
    if isinstance(op, ast.Div):
        return left / right
    if isinstance(op, ast.FloorDiv):
        return left // right
    if isinstance(op, ast.Mod):
        return left % right
    if isinstance(op, ast.Pow):
        return left**right
    raise ThresholdError(f"operateur binaire non supporte : {type(op).__name__}")


def _canonical(value: Any) -> Any:
    if isinstance(value, tuple):
        return [_canonical(item) for item in value]
    if isinstance(value, list):
        return [_canonical(item) for item in value]
    if isinstance(value, dict):
        return {str(key): _canonical(item) for key, item in value.items()}
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    raise ThresholdError(f"valeur non serialisable : {type(value).__name__}")


def _grouped(
    registry: Registry,
) -> dict[str, list[ThresholdEntry]]:
    groups: dict[str, list[ThresholdEntry]] = {}
    for entry in registry.thresholds:
        groups.setdefault(entry.group, []).append(entry)
    return groups


def _check_group_consistency(registry: Registry) -> list[str]:
    errors: list[str] = []
    for group, entries in sorted(_grouped(registry).items()):
        first = entries[0]
        for entry in entries[1:]:
            if entry.value != first.value:
                errors.append(
                    f"groupe {group} : valeurs divergentes entre {first.id} et {entry.id}"
                )
            if entry.baseline_value != first.baseline_value:
                errors.append(
                    f"groupe {group} : valeurs de reference divergentes entre "
                    f"{first.id} et {entry.id}"
                )
    return errors


def _check_changes(registry: Registry, root: Path) -> list[str]:
    errors: list[str] = []
    known_groups = set(_grouped(registry))
    grouped_changes: dict[str, list[ChangeEntry]] = {}
    for change in registry.changes:
        grouped_changes.setdefault(change.group, []).append(change)
        if change.group not in known_groups:
            errors.append(f"changement {change.group} : groupe inconnu du registre")
        if change.value == change.previous_value:
            errors.append(f"changement {change.group} : valeur identique a la precedente")
        try:
            preregistration = _resolve_within(
                root,
                change.preregistration,
                f"changement {change.group} : pre-enregistrement",
            )
        except ThresholdError as exc:
            errors.append(str(exc))
        else:
            if not preregistration.is_file():
                errors.append(
                    f"changement {change.group} : artefact de pre-enregistrement absent : "
                    f"{change.preregistration}"
                )
    for group, changes in sorted(grouped_changes.items()):
        entries = _grouped(registry).get(group)
        if not entries:
            continue
        first = entries[0]
        if changes[0].previous_value != first.baseline_value:
            errors.append(
                f"groupe {group} : le premier changement ne part pas de la valeur de "
                f"reference ({first.baseline_value!r})"
            )
        for previous, current in zip(changes, changes[1:], strict=False):
            if current.previous_value != previous.value:
                errors.append(
                    f"groupe {group} : chaine de changements incoherente entre "
                    f"{previous.value!r} et {current.previous_value!r}"
                )
        if changes[-1].value != first.value:
            errors.append(
                f"groupe {group} : la valeur du registre ({first.value!r}) ne correspond "
                f"pas au dernier changement enregistre ({changes[-1].value!r})"
            )
    for group, entries in sorted(_grouped(registry).items()):
        if group in grouped_changes:
            continue
        first = entries[0]
        if first.value != first.baseline_value:
            errors.append(
                f"groupe {group} : valeur modifiee sans aucun changement enregistre"
            )
    return errors


def check_registry(registry_path: Path, root: Path) -> list[str]:
    """Retourne la liste des ecarts ; liste vide si le registre est conforme."""
    registry = load_registry(registry_path)
    errors = _check_group_consistency(registry)
    expected_digest = compute_baseline_digest(
        {entry.id: entry.baseline_value for entry in registry.thresholds}
    )
    if expected_digest != registry.baseline_digest:
        errors.append(
            "registre : baseline_digest ne correspond pas aux baseline_value "
            "(une valeur de reference a ete modifiee)"
        )
    errors.extend(_check_changes(registry, root))
    index = SourceIndex(root)
    for entry in registry.thresholds:
        if entry.artifact is not None:
            try:
                artifact = _resolve_within(
                    root, entry.artifact, f"{entry.id} : provenance"
                )
            except ThresholdError as exc:
                errors.append(str(exc))
            else:
                if not artifact.is_file():
                    errors.append(
                        f"{entry.id} : artefact de provenance absent : {entry.artifact}"
                    )
        try:
            actual = index.evaluate(entry.source, entry.symbol)
        except ThresholdError as exc:
            errors.append(f"{entry.id} : {exc}")
            continue
        if actual != entry.value:
            hint = ""
            for change in registry.changes:
                if change.group == entry.group and change.value == actual:
                    hint = (
                        " ; un changement est enregistre pour cette valeur, mettre a jour "
                        "la valeur du registre"
                    )
            errors.append(
                f"{entry.id} : {entry.source}:{entry.symbol} vaut {actual!r}, "
                f"registre = {entry.value!r}{hint}"
            )
    return errors


def _default_paths() -> tuple[Path, Path]:
    root = Path(__file__).resolve().parents[1]
    return root / "config" / "thresholds.json", root


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Verifie le registre des seuils pre-enregistres."
    )
    parser.add_argument(
        "--registry",
        type=Path,
        default=None,
        help="chemin du registre (defaut : config/thresholds.json)",
    )
    parser.add_argument(
        "--root",
        type=Path,
        default=None,
        help="racine du depot (defaut : racine du script)",
    )
    args = parser.parse_args(argv)
    default_registry, default_root = _default_paths()
    registry_path = args.registry or default_registry
    root = args.root or default_root
    try:
        errors = check_registry(registry_path, root)
    except ThresholdError as exc:
        print(f"ERREUR: {exc}", file=sys.stderr)
        return 1
    if errors:
        for error in errors:
            print(f"ERREUR: {error}", file=sys.stderr)
        print(
            f"ECHEC: {len(errors)} ecart(s) de seuils. Voir docs/threshold-policy.md.",
            file=sys.stderr,
        )
        return 1
    count = len(load_registry(registry_path).thresholds)
    print(f"OK: {count} seuil(s) conformes au registre pre-enregistre.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
