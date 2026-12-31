"""In-memory raw rings. Salience decides who stays. A drop requires a slice."""

from __future__ import annotations

from collections import deque
from collections.abc import Callable

from gaius.engine.services.ontology_buffer.models import GURU_UNSLICED, RawEntry

RING_ORDER = ("ambient", "prospects", "publishing")


class RawRing:
    def __init__(
        self,
        name: str,
        *,
        capacity: int = 32,
        slicer: Callable[[RawEntry], None] | None = None,
    ) -> None:
        self.name = name
        self.capacity = capacity
        self._slicer = slicer
        self.entries: deque[RawEntry] = deque()

    def add(self, entry: RawEntry) -> None:
        self.entries.append(entry)
        while len(self.entries) > self.capacity:
            victim = min(self.entries, key=_retention_key)
            if not victim.sliced:
                if self._slicer is None:
                    raise RuntimeError(f"{GURU_UNSLICED}\n  {victim.id}")
                self._slicer(victim)
                if not victim.sliced:
                    raise RuntimeError(f"{GURU_UNSLICED}\n  slicer did not mark {victim.id}")
            self.entries.remove(victim)

    def salient(self, seen: set[str]) -> RawEntry | None:
        """Highest judged salience not yet sampled. Unjudged samples are not attended."""
        fresh = [item for item in self.entries if item.id not in seen and item.judged]
        if not fresh:
            return None
        return max(fresh, key=_retention_key)


def _retention_key(item: RawEntry) -> tuple[int, float, float]:
    """Judged samples outrank an unjudged one. Among judged, the higher score stays."""
    return (1 if item.judged else 0, item.salience, item.at.timestamp())
