"""Read-only view of live prospects buffer rows.

The IR harness uses this to decide whether a row belongs in the answer.
Nothing here writes a file. A row id is not a knowledge-base path.
"""
from __future__ import annotations

import re
from typing import Any

from gaius.ir.buffer_zettel import MIN_QUERY_CHARS, like_literal

MAX_RESULTS = 3
EXCERPT_CHARS = 280
_UUID = re.compile(
    r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-"
    r"[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"
)

_SEARCH = """
SELECT id::text AS id, role, source_url,
       length(content) AS chars,
       left(content, $3) AS excerpt
  FROM buffer_entries
 WHERE buffer = 'prospects'
   AND compacted_at IS NULL
   AND content ILIKE $1 ESCAPE '\\'
 ORDER BY created_at DESC
 LIMIT $2
"""

_READ = """
SELECT id::text AS id, role, source_url, content
  FROM buffer_entries
 WHERE buffer = 'prospects'
   AND compacted_at IS NULL
   AND id = $1::uuid
"""


def _limit(limit: int) -> int:
    try:
        n = int(limit)
    except (TypeError, ValueError):
        n = MAX_RESULTS
    return max(1, min(n, MAX_RESULTS))


async def search_live_prospects(
    conn: Any,
    query: str,
    limit: int = MAX_RESULTS,
) -> dict[str, Any]:
    """Live rows whose text contains the query. Short queries are refused."""
    q = " ".join((query or "").split())
    if len(q) < MIN_QUERY_CHARS:
        return {
            "error": "query shorter than 12 characters; buffer not searched",
            "results": [],
            "total": 0,
        }
    rows = await conn.fetch(
        _SEARCH, f"%{like_literal(q)}%", _limit(limit), EXCERPT_CHARS
    )
    results = [
        {
            "id": str(row["id"]),
            "role": str(row["role"]),
            "source_url": str(row["source_url"] or ""),
            "chars": int(row["chars"]),
            "excerpt": str(row["excerpt"] or ""),
        }
        for row in rows
    ]
    return {"results": results, "total": len(results)}


async def read_live_prospect(conn: Any, buffer_id: str) -> dict[str, Any]:
    """One live prospects row. Missing and malformed ids are errors."""
    ident = (buffer_id or "").strip()
    if not _UUID.fullmatch(ident):
        return {"error": "buffer_id is not a uuid"}
    row = await conn.fetchrow(_READ, ident)
    if row is None:
        return {"error": f"no live prospects row {ident}"}
    return {
        "id": str(row["id"]),
        "role": str(row["role"]),
        "source_url": str(row["source_url"] or ""),
        "content": str(row["content"] or ""),
    }
