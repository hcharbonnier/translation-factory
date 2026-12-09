"""Content-addressed artifact storage (SHA-256).

Invariant 9 (full provenance): intermediate drafts (LLM payloads, pre-pass
extraction) are kept, addressed by their fingerprint, never modified.
"""

from __future__ import annotations

import base64
import hashlib
import json
from pathlib import Path
from typing import Any


def artifact_id(path: str | Path, artifacts_dir: str | Path) -> str:
    """Artifact identifier: repository-relative path, URL-safe encoded.

    The download (`GET /api/artifacts/{id}`) decodes then checks that the
    path stays **under** `artifacts_dir`: never an arbitrary file
    read (section 7 of the webui plan).
    """
    rel = Path(path).resolve().relative_to(Path(artifacts_dir).resolve())
    return base64.urlsafe_b64encode(str(rel).encode("utf-8")).decode("ascii")


class ArtifactStore:
    def __init__(self, root: str | Path) -> None:
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)

    def _path(self, sha256: str) -> Path:
        # Shard into subdirectories (first 2 characters) to limit directory
        # size on large volumes.
        return self.root / sha256[:2] / f"{sha256}.json"

    def store(self, obj: object) -> str:
        """Serialize `obj` (sorted keys, UTF-8) and return its SHA-256 fingerprint."""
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
