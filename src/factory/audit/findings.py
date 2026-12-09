"""Audit findings -- types shared by the checks and the closed loop.

Neutral module (no LLM or query dependency) so that the deterministic checks
(`arc_audit`), the stylistic audit (`style`) and the closed loop
(`closed_loop`) share the **same** severity definition (G-4).
"""

from __future__ import annotations

from dataclasses import dataclass, field

#: Severity of a finding (G-4): only `blocking` findings reopen a targeted
#: translation (`audit/closed_loop.py`); `warning` findings are reported
#: without rewriting. **Single decision point**: adding a `blocking` audit type
#: requires an entry here *and* a selection test; an unknown type falls back to
#: `warning` (never a rewrite by default).
#: An entity without a decision cannot be fixed by re-translation (a bible
#: decision is missing): it remains `warning`. A stylistic drift is an arc
#: signal (style guide, editorial decision), not a segment defect: `warning`
#: as well.
FINDING_SEVERITY: dict[str, str] = {
    "term_variant": "blocking",
    "tu_vous": "blocking",
    # A source number missing from the target is a localized factual error
    # (the `fr` profile enables `QaProfile.numbers.blocking`): the audit routes it
    # to targeted repair like the other deterministic `blocking` defects.
    "numbers": "blocking",
    "new_entity": "warning",
    "style_drift": "warning",
}
BLOCKING = "blocking"
WARNING = "warning"


@dataclass
class AuditFinding:
    kind: str  # term_variant | numbers | new_entity | tu_vous | style_drift
    entity_id: str | None = None
    segment_id: str | None = None
    details: str = ""
    # Exact decision carried by a `term_variant`: the targeted repair passes it
    # through as-is (source form -> target form) and then verifies its presence.
    # Never inferred from the translation text (invariant 1).
    source_form: str | None = None
    target_form: str | None = None

    @property
    def severity(self) -> str:
        """`blocking` (reopens a translation) or `warning` (reported, G-4)."""
        return FINDING_SEVERITY.get(self.kind, WARNING)

    @property
    def blocking(self) -> bool:
        return self.severity == BLOCKING


@dataclass
class AuditResult:
    work_id: str
    findings: list[AuditFinding] = field(default_factory=list)
    segments_checked: int = 0

    @property
    def term_variants(self) -> list[AuditFinding]:
        return [f for f in self.findings if f.kind == "term_variant"]

    @property
    def new_entities(self) -> list[AuditFinding]:
        return [f for f in self.findings if f.kind == "new_entity"]

    @property
    def tu_vous_issues(self) -> list[AuditFinding]:
        return [f for f in self.findings if f.kind == "tu_vous"]

    @property
    def style_drifts(self) -> list[AuditFinding]:
        return [f for f in self.findings if f.kind == "style_drift"]

    def blocking_findings(self) -> list[AuditFinding]:
        return [f for f in self.findings if f.blocking]

    def blocking_targets(self) -> list[str]:
        """Segments to reopen: sorted stable IDs, never raw text (inv. 1).

        A `blocking` finding without a segment (aggregate, e.g. arc tu/vous)
        targets nothing: it is reported, the targeted correction waits for G-3.
        """
        return sorted({f.segment_id for f in self.findings if f.blocking and f.segment_id})
