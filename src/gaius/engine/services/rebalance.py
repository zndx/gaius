"""Paper rebalance boundary from the FMP prospects tape.

A name on the watchlist is ``review`` when the window holds an 8-K,
insider print, congressional trade, or M&A row for it. Every other
name with a row in the window is ``hold``. No weights and no order.

An empty window is not a hold. The caller says the tape is stale.
"""

from __future__ import annotations

import json
from typing import Any

REVIEW_KINDS = frozenset({"8-k", "8k", "insider", "congress", "m&a"})


def _kind(row: dict[str, Any]) -> str:
    return str(row.get("kind") or "").strip().lower()


def _symbol(row: dict[str, Any]) -> str:
    return str(row.get("symbol") or "").strip()


def paper_rebalance(headlines: list[dict[str, Any]]) -> dict[str, list[str]]:
    """Split on-watch tape rows into review and hold symbols.

    Off-watch rows do not move a name. A name in both lists stays review.
    """
    review: set[str] = set()
    seen: set[str] = set()
    for row in headlines:
        if not row.get("on_watch"):
            continue
        symbol = _symbol(row)
        if not symbol:
            continue
        seen.add(symbol)
        if _kind(row) in REVIEW_KINDS:
            review.add(symbol)
    hold = sorted(seen - review)
    return {"review": sorted(review), "hold": hold}


async def tape_headlines(pool: Any, *, hours: int = 36, limit: int = 40) -> list[dict[str, Any]]:
    """On-watch and off-watch rows from the live prospects buffer."""
    if pool is None:
        return []
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            """
            SELECT metadata, created_at
              FROM buffer_entries
             WHERE buffer = 'prospects'
               AND compacted_at IS NULL
               AND created_at > NOW() - make_interval(hours => $1)
             ORDER BY created_at DESC
             LIMIT $2
            """,
            hours,
            limit,
        )
    out: list[dict[str, Any]] = []
    for row in rows:
        meta = row["metadata"]
        if isinstance(meta, str):
            meta = json.loads(meta or "{}")
        meta = dict(meta or {})
        out.append(
            {
                "kind": meta.get("kind") or "",
                "symbol": meta.get("symbol") or "",
                "title": meta.get("title") or "",
                "when": row["created_at"].isoformat(),
                "on_watch": bool(meta.get("primary")),
            }
        )
    return out
