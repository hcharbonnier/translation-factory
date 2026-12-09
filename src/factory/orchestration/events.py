"""In-process event bus for live progress (SSE, D-W1/D-W3)."""

from __future__ import annotations

import asyncio
from typing import Any

Event = dict[str, Any]

_HISTORY_LIMIT = 20


class EventBus:
    """Per-work pub/sub: SSE subscribers receive progress events.

    A small history is replayed on subscription: a client connecting right after a
    transition (pause, end of stage) sees the recent state.
    """

    def __init__(self) -> None:
        self._queues: dict[str, set[asyncio.Queue[Event]]] = {}
        self._history: dict[str, list[Event]] = {}

    def subscribe(self, work_id: str) -> asyncio.Queue[Event]:
        queue: asyncio.Queue[Event] = asyncio.Queue()
        self._queues.setdefault(work_id, set()).add(queue)
        for event in self._history.get(work_id, []):
            queue.put_nowait(event)
        return queue

    def unsubscribe(self, work_id: str, queue: asyncio.Queue[Event]) -> None:
        subscribers = self._queues.get(work_id)
        if subscribers is not None:
            subscribers.discard(queue)
            if not subscribers:
                self._queues.pop(work_id, None)

    async def publish(self, work_id: str, event: Event) -> None:
        history = self._history.setdefault(work_id, [])
        history.append(event)
        del history[:-_HISTORY_LIMIT]
        for queue in list(self._queues.get(work_id, ())):
            queue.put_nowait(event)
