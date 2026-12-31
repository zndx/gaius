"""Dual linear register. One lane appends while the other is rendered."""

from __future__ import annotations

from gaius.engine.services.ontology_buffer.models import Claim, RawEntry, Schema
from gaius.engine.services.ontology_buffer.rings import RING_ORDER, RawRing


class DualRegister:
    def __init__(self) -> None:
        self.lanes: list[list[Claim]] = [[], []]
        self.append_at = 0
        self.schema = Schema()

    @property
    def append_lane(self) -> list[Claim]:
        return self.lanes[self.append_at]

    @property
    def render_lane(self) -> list[Claim]:
        return self.lanes[1 - self.append_at]

    def sample(self, rings: dict[str, RawRing]) -> list[Claim]:
        """One salient entry from each ring, in ring order, into the append lane."""
        seen = {claim.source_id for claim in self.append_lane}
        taken: list[Claim] = []
        for name in RING_ORDER:
            ring = rings.get(name)
            if ring is None:
                continue
            entry = ring.salient(seen)
            if entry is None:
                continue
            claim = Claim(
                source_id=entry.id,
                buffer=entry.buffer,
                text=entry.text,
                at=entry.at,
                salience=entry.salience,
            )
            self.append_lane.append(claim)
            taken.append(claim)
            seen.add(entry.id)
        return taken

    def freeze(self) -> list[Claim]:
        """The append lane becomes the render lane. The other lane is cleared to append."""
        frozen = list(self.append_lane)
        self.append_at = 1 - self.append_at
        self.lanes[self.append_at] = []
        self.lanes[1 - self.append_at] = frozen
        return frozen


def entry_from_harvest(
    *,
    id: str,
    buffer: str,
    text: str,
    at,
    salience: float | None = None,
) -> RawEntry:
    if salience is None:
        return RawEntry(id=id, buffer=buffer, text=text, at=at, salience=0.0, judged=False)
    return RawEntry(id=id, buffer=buffer, text=text, at=at, salience=float(salience), judged=True)
