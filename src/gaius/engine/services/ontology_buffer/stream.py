"""In-process fan-out for one observation cycle.

WatchObservations is the wire. This bus is how the forge reaches that stream
without a caller writing another project's store.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from typing import Any

_subscribers: list[asyncio.Queue] = []


def subscribe() -> asyncio.Queue:
    queue: asyncio.Queue = asyncio.Queue(maxsize=256)
    _subscribers.append(queue)
    return queue


def unsubscribe(queue: asyncio.Queue) -> None:
    if queue in _subscribers:
        _subscribers.remove(queue)


def publish(
    *,
    kind: str,
    text: str,
    buffer: str = "",
    phase: str = "",
    admitted: int = 0,
    observations: int = 0,
    guru: str = "",
    terminal: bool = False,
) -> None:
    """Hand one update to every watcher. A slow watcher keeps the newest."""
    event = {
        "kind": kind,
        "buffer": buffer,
        "phase": phase,
        "text": (text or "")[:8192],
        "admitted": admitted,
        "observations": observations,
        "guru": guru,
        "terminal": terminal,
        "at_unix_ms": int(datetime.now(timezone.utc).timestamp() * 1000),
    }
    for queue in list(_subscribers):
        _offer(queue, event)


def _offer(queue: asyncio.Queue, event: dict[str, Any]) -> None:
    try:
        queue.put_nowait(event)
        return
    except asyncio.QueueFull:
        pass
    try:
        queue.get_nowait()
    except asyncio.QueueEmpty:
        return
    try:
        queue.put_nowait(event)
    except asyncio.QueueFull:
        return
