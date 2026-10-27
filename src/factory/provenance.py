"""Provenance partagée : commit Git et identifiants d’environnement."""

from __future__ import annotations

import subprocess


def git_commit() -> str | None:
    """Commit courant, ou `None` hors dépôt / si `git` est indisponible."""
    try:
        out = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            check=True,
            timeout=5,
        )
        return out.stdout.strip()
    except Exception:
        return None
