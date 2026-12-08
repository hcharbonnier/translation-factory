"""Read-only series graph for the grouped bible view (S12.3).

A series is the connected component of `work_relations` (sequel,
same_universe, prequel) that contains the requested work. The component is
ordered for reading when sequence relations exist; same-universe links do not
impose an order and are only used to connect works.

The graph is read-only: it never writes, re-decides or invalidates anything.
"""

from __future__ import annotations

from dataclasses import dataclass
from heapq import heapify, heappop, heappush

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from factory.db.orm import WorkRelation as WorkRelationRow
from factory.models.relations import SEQUENCE_KINDS, RelationKind


@dataclass(frozen=True)
class SeriesEdge:
    """A declared relation between two works of the same component."""

    work_id: str
    related_work_id: str
    kind: RelationKind


@dataclass(frozen=True)
class SeriesGraph:
    """The connected series component of a work, in reading order."""

    work_ids: list[str]
    edges: list[SeriesEdge]


async def load_series_graph(session: AsyncSession, work_id: str) -> SeriesGraph:
    """Return the series component containing `work_id`.

    All relation rows are loaded once and traversed as an undirected graph:
    any declared relation (including same_universe) makes two works belong to
    the same series view. A work without relations is a component of one.
    """
    rows = (
        await session.execute(
            select(
                WorkRelationRow.work_id,
                WorkRelationRow.related_work_id,
                WorkRelationRow.kind,
            ).order_by(
                WorkRelationRow.work_id,
                WorkRelationRow.related_work_id,
                WorkRelationRow.kind,
            )
        )
    ).all()
    all_edges = [
        SeriesEdge(str(w), str(r), RelationKind(str(k))) for w, r, k in rows
    ]

    adjacency: dict[str, set[str]] = {}
    for edge in all_edges:
        adjacency.setdefault(edge.work_id, set()).add(edge.related_work_id)
        adjacency.setdefault(edge.related_work_id, set()).add(edge.work_id)

    component: set[str] = {work_id}
    stack = [work_id]
    while stack:
        current = stack.pop()
        for neighbour in adjacency.get(current, ()):
            if neighbour not in component:
                component.add(neighbour)
                stack.append(neighbour)

    edges = [
        edge
        for edge in all_edges
        if edge.work_id in component and edge.related_work_id in component
    ]
    return SeriesGraph(_reading_order(component, edges), edges)


def _reading_order(work_ids: set[str], edges: list[SeriesEdge]) -> list[str]:
    """Topological order for sequence relations, then stable id order.

    `sequel` and `prequel` define "reads before" edges; `same_universe` does
    not. Nodes without sequence constraints are sorted by id, which keeps the
    output deterministic when a series has no declared order.
    """
    prerequisites: dict[str, set[str]] = {work_id: set() for work_id in work_ids}
    dependents: dict[str, set[str]] = {work_id: set() for work_id in work_ids}
    for edge in edges:
        if edge.kind not in SEQUENCE_KINDS:
            continue
        if edge.kind is RelationKind.SEQUEL:
            before, after = edge.related_work_id, edge.work_id
        else:
            before, after = edge.work_id, edge.related_work_id
        if before in work_ids and after in work_ids:
            prerequisites[after].add(before)
            dependents[before].add(after)

    remaining = {work_id: len(prerequisites[work_id]) for work_id in work_ids}
    ready = [work_id for work_id, count in remaining.items() if count == 0]
    heapify(ready)
    order: list[str] = []
    while ready:
        current = heappop(ready)
        order.append(current)
        for dependent in sorted(dependents[current]):
            remaining[dependent] -= 1
            if remaining[dependent] == 0:
                heappush(ready, dependent)
    # A malformed cycle must not hide works from a read-only view.
    order.extend(sorted(work_ids - set(order)))
    return order
