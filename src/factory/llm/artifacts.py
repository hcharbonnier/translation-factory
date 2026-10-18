"""Stockage d'artefacts content-addressed (SHA-256).

Invariant 9 (provenance complète) : les brouillons intermédiaires (payloads LLM,
extraction du pré-passe) sont conservés, adressés par leur empreinte, jamais modifiés.
"""

from __future__ import annotations

import base64
import hashlib
import json
from pathlib import Path
from typing import Any


def artifact_id(path: str | Path, artifacts_dir: str | Path) -> str:
    """Identifiant d'artefact : chemin relatif au dépôt, encodé URL-safe.

    Le téléchargement (`GET /api/artifacts/{id}`) décode puis vérifie que le
    chemin reste **sous** `artifacts_dir` : jamais de lecture de fichier
    arbitraire (§7 du plan webui).
    """
    rel = Path(path).resolve().relative_to(Path(artifacts_dir).resolve())
    return base64.urlsafe_b64encode(str(rel).encode("utf-8")).decode("ascii")


class ArtifactStore:
    def __init__(self, root: str | Path) -> None:
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)

    def _path(self, sha256: str) -> Path:
        # Répartition sur sous-dossiers (2 premiers caractères) pour limiter la taille
        # des répertoires sur les gros volumes.
        return self.root / sha256[:2] / f"{sha256}.json"

    def store(self, obj: object) -> str:
        """Sérialise `obj` (clé triée, UTF-8) et retourne son empreinte SHA-256."""
        payload = json.dumps(obj, ensure_ascii=False, sort_keys=True)
        sha = hashlib.sha256(payload.encode("utf-8")).hexdigest()
        path = self._path(sha)
        if not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(payload, encoding="utf-8")
        return sha

    def load(self, sha256: str) -> dict[str, Any]:
        path = self._path(sha256)
        data = json.loads(path.read_text(encoding="utf-8"))
        assert isinstance(data, dict)
        return data

    def exists(self, sha256: str) -> bool:
        return self._path(sha256).exists()
