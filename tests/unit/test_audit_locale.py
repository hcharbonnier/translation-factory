"""Locale assertions for the audit severity labels and help text.

The audit findings table is a live preview; its severity badges must not promise
an action that the table never performs. The consequence wording lives in the
`audit.findings` help topic instead.
"""

from __future__ import annotations

import json
from pathlib import Path

BUNDLE_PATH = Path(__file__).resolve().parents[2] / "locales" / "en.json"


def _bundle() -> dict[str, object]:
    return json.loads(BUNDLE_PATH.read_text(encoding="utf-8"))


def test_audit_severity_labels_do_not_promise_an_action() -> None:
    strings = _bundle()["strings"]
    assert isinstance(strings, dict)
    assert strings["audit.severity.blocking"]["text"] == "Blocking"
    assert strings["audit.severity.warning"]["text"] == "Warning"


def test_audit_findings_help_explains_preview_and_history() -> None:
    help_topics = _bundle()["help"]
    assert isinstance(help_topics, dict)
    plain = help_topics["audit.findings"]["plain"]
    assert isinstance(plain, str)
    assert plain.isascii()
    assert "live preview" in plain
    assert "does not re-translate" in plain
    assert "bounded rounds" in plain
    assert "warnings are only reported" in plain
    assert "Open, Reported, Repaired or Remaining" in plain
