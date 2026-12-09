"""Shared orchestration errors (standalone module, no dependency).

`JobCanceled` is raised by the pause/stop checkpoint between two work units. It
lives here (and not in `manager`) so that the phase pipelines (`prepass.map`,
`translation.pipeline`) recognize it without creating an import cycle -- a
cancellation is never a chapter failure.
"""

from __future__ import annotations


class JobCanceled(Exception):
    """Stop requested: the job is canceled, the unit in progress is not cut."""


class AuditIncomplete(Exception):
    """Audit finished but `blocking` discrepancies remain unresolved.

    An audit job must never be marked `done` in this state (finding
    w002: 105 `blocking` discrepancies remaining on a `done` job). The exception
    makes the final state explicit (`failed`) and prevents the silent chain into
    export.
    """


class NamingIncomplete(Exception):
    """`delta` entities remain undecided after automatic routing.

    The namer (or its fallback) did not decide part of the scope -- empty form,
    collision, or silent response. The state is made explicit instead of leaving
    entities silently undecided until a manual job.
    """


__all__ = ["AuditIncomplete", "JobCanceled", "NamingIncomplete"]
