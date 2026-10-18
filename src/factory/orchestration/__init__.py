"""Orchestration des étapes pilotables (D-W3) : jobs, pause/reprise/relance.

Deux exécuteurs derrière la même interface de cycle de vie :
- **local** (ingest, prepass, audit, export, translate sans Temporal) : pause
  coopérative entre unités via un checkpoint consulté par les pipelines ;
- **Temporal** (traduction durable) : signaux `pause`/`resume`/`stop` du
  BookWorkflow (M3), pilotés par un pont injectable (`temporal.TemporalBridge`).
"""
