"""Signalements d'audit — types partagés par les contrôles et la boucle fermée.

Module neutre (aucune dépendance au LLM ni aux requêtes) pour que les contrôles
déterministes (`arc_audit`), l'audit stylistique (`style`) et la boucle fermée
(`closed_loop`) partagent la **même** définition de gravité (G-4).
"""

from __future__ import annotations

from dataclasses import dataclass, field

#: Gravité d'un signalement (G-4) : seuls les `blocking` rouvrent une
#: traduction ciblée (`audit/closed_loop.py`) ; les `warning` sont rapportés
#: sans réécriture. **Point unique de décision** : ajouter un type d'audit
#: `blocking` exige une entrée ici *et* un test de sélection ; un type inconnu
#: retombe sur `warning` (jamais de réécriture par défaut).
#: Une entité sans décision ne peut pas être corrigée par une re-traduction (il
#: manque une décision de bible) : elle reste `warning`. Une dérive stylistique
#: est un signal d'arc (guide de style, décision éditoriale), pas un défaut de
#: segment : `warning` également.
FINDING_SEVERITY: dict[str, str] = {
    "term_variant": "blocking",
    "tu_vous": "blocking",
    "new_entity": "warning",
    "style_drift": "warning",
}
BLOCKING = "blocking"
WARNING = "warning"


@dataclass
class AuditFinding:
    kind: str  # term_variant | new_entity | tu_vous | style_drift
    entity_id: str | None = None
    segment_id: str | None = None
    details: str = ""

    @property
    def severity(self) -> str:
        """`blocking` (rouvre une traduction) ou `warning` (rapporté, G-4)."""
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
        """Segments à rouvrir : IDs stables triés, jamais de texte brut (inv. 1).

        Un signalement `blocking` sans segment (agrégat, ex. tu/vous d'arc) ne
        cible rien : il est rapporté, la correction ciblée attend G-3.
        """
        return sorted({f.segment_id for f in self.findings if f.blocking and f.segment_id})
