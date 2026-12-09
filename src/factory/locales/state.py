"""Persistent state of a UI language translation.

The file `artifacts/i18n/<code>.state.json` is written by the background task
launched by `POST /api/locales`. It is read by the progress endpoint
(`GET /api/locales/{code}/progress`) and by the live banner
(`GET /api/live`): this module is the single access point to this format.

Reading is **best-effort**: an absent, unreadable or malformed file is
ignored (the caller treats the absence of state as "unknown"). No sensitive
content is stored there: code, progress, model and cost only.

Since coverage detection, the state also carries `source_digest`
(content fingerprint of the source bundle at launch), `mode` (`full` or
`incremental`) and `missing` (number of missing keys translated in
incremental mode). `source_digest` serves as a **baseline**: a language without a fingerprint
(state prior to this evolution) is not signaled as stale, and the
first translation launched after the evolution establishes the reference.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

#: Suffix of the state files, under `artifacts_dir/i18n/`.
STATE_SUFFIX = ".state.json"


def state_dir(settings: Any) -> Path:
    """Directory of the language translation states."""
    return Path(settings.artifacts_dir) / "i18n"


def state_path(settings: Any, code: str) -> Path:
    """Path of a language's state file."""
    return state_dir(settings) / f"{code}{STATE_SUFFIX}"


def read_state(path: Path) -> dict[str, Any]:
    """Read a state file; return `{}` if it is absent or invalid."""
    if not path.is_file():
        return {}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return {}
    return payload if isinstance(payload, dict) else {}


def iter_states(settings: Any) -> list[dict[str, Any]]:
    """Known states, sorted by language code (best-effort reading)."""
    directory = state_dir(settings)
    if not directory.is_dir():
        return []
    try:
        paths = sorted(directory.glob(f"*{STATE_SUFFIX}"))
    except OSError:
        return []
    states: list[dict[str, Any]] = []
    for path in paths:
        state = read_state(path)
        if state:
            states.append(state)
    return states
