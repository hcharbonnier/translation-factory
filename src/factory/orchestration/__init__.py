"""Orchestration of controllable stages (D-W3): jobs, pause/resume/relaunch.

Two executors behind the same lifecycle interface:
- **local** (ingest, prepass, audit, export, translate without Temporal): cooperative
  pause between units via a checkpoint consulted by the pipelines;
- **Temporal** (durable translation): `pause`/`resume`/`stop` signals of the
  BookWorkflow (M3), driven by an injectable bridge (`temporal.TemporalBridge`).
"""
