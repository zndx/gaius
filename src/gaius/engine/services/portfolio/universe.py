"""Who is in the book this cycle.

The watchlist file is not an input. A name enters because the FMP tape
or a cognition row cited it, or because the current book already holds
it. New names are ordered by how many distinct event kinds mention them,
so a single headline does not outrank a name the landscape keeps
returning to.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any


@dataclass
class Candidate:
    symbol: str
    kinds: set[str] = field(default_factory=set)
    origins: list[str] = field(default_factory=list)
    titles: list[str] = field(default_factory=list)
    newest: datetime | None = None

    @property
    def breadth(self) -> int:
        return len(self.kinds)


def landscape(
    rows: list[dict[str, Any]],
    *,
    held: set[str],
    thoughts: list[dict[str, Any]] | None = None,
    new_limit: int = 8,
) -> list[Candidate]:
    """Held names first, then the broadest new symbols on the tape."""
    by_symbol: dict[str, Candidate] = {}
    for row in rows:
        symbol = str(row.get("symbol") or "").strip().upper()
        if not symbol or symbol == "CASH":
            continue
        cand = by_symbol.setdefault(symbol, Candidate(symbol=symbol))
        kind = str(row.get("kind") or "").strip().lower()
        if kind:
            cand.kinds.add(kind)
        origin = str(row.get("origin") or "")
        if origin:
            cand.origins.append(origin)
        title = str(row.get("title") or "").strip()
        if title and len(cand.titles) < 3:
            cand.titles.append(title)
        when = row.get("created_at")
        if isinstance(when, datetime) and (cand.newest is None or when > cand.newest):
            cand.newest = when
    for thought in thoughts or []:
        origin = str(thought.get("origin") or "")
        text = str(thought.get("text") or "")
        for cand in by_symbol.values():
            if cand.symbol in text.upper() and origin and len(cand.origins) < 6:
                cand.origins.append(origin)
    held_syms = sorted(s for s in held if s and s != "CASH")
    fresh = [c for s, c in by_symbol.items() if s not in held]
    fresh.sort(key=lambda c: (c.breadth, c.newest or datetime.min), reverse=True)
    ordered = [by_symbol.get(s) or Candidate(symbol=s) for s in held_syms]
    ordered.extend(fresh[:new_limit])
    return ordered


def outsiders(candidates: list[Candidate], held: set[str]) -> list[str]:
    return [c.symbol for c in candidates if c.symbol not in held]
