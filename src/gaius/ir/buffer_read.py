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
HEAD_CHARS = 160
MAX_LIST = 40
MAX_SAMPLE = 4
LIVE_BUFFERS = ("ambient", "prospects", "publishing")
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


def _buffer_name(buffer: str) -> str | None:
    name = (buffer or "").strip()
    if name in LIVE_BUFFERS:
        return name
    return None


def _head(text: str) -> str:
    return " ".join((text or "").split())[:HEAD_CHARS]


async def list_live_buffer(
    conn: Any,
    buffer: str,
    limit: int = MAX_LIST,
    offset: int = 0,
) -> dict[str, Any]:
    """Ids and heads. The body stays in the buffer until a sample asks for it."""
    name = _buffer_name(buffer)
    if name is None:
        return {"error": "buffer must be ambient, prospects, or publishing", "results": [], "total": 0}
    try:
        n = max(1, min(int(limit), MAX_LIST))
        skip = max(0, int(offset))
    except (TypeError, ValueError):
        return {"error": "limit and offset must be integers", "results": [], "total": 0}
    rows = await conn.fetch(
        """
        SELECT id::text AS id, length(content) AS chars,
               left(content, $3) AS head, created_at
          FROM buffer_entries
         WHERE buffer = $1
           AND compacted_at IS NULL
         ORDER BY created_at ASC
         LIMIT $2 OFFSET $4
        """,
        name,
        n,
        HEAD_CHARS,
        skip,
    )
    results = [
        {
            "id": str(row["id"]),
            "chars": int(row["chars"] or 0),
            "head": _head(str(row["head"] or "")),
            "at": row["created_at"].isoformat() if row["created_at"] is not None else "",
        }
        for row in rows
    ]
    return {"buffer": name, "results": results, "total": len(results)}


async def sample_live_buffer(conn: Any, buffer: str, ids: list[str]) -> dict[str, Any]:
    """The bodies the caller named. One call is a sample, not the buffer."""
    name = _buffer_name(buffer)
    if name is None:
        return {"error": "buffer must be ambient, prospects, or publishing", "results": []}
    wanted = []
    for raw in ids or []:
        ident = str(raw or "").strip()
        if not _UUID.fullmatch(ident):
            return {"error": f"not a uuid: {ident}", "results": []}
        if ident not in wanted:
            wanted.append(ident)
    if not wanted:
        return {"error": "name the ids to sample", "results": []}
    if len(wanted) > MAX_SAMPLE:
        return {
            "error": f"a sample is at most {MAX_SAMPLE} ids; call again for the next ones",
            "results": [],
        }
    rows = await conn.fetch(
        """
        SELECT id::text AS id, content
          FROM buffer_entries
         WHERE buffer = $1
           AND compacted_at IS NULL
           AND id = ANY($2::uuid[])
        """,
        name,
        wanted,
    )
    by_id = {str(row["id"]): str(row["content"] or "") for row in rows}
    missing = [ident for ident in wanted if ident not in by_id]
    if missing:
        return {"error": f"not in the live {name} buffer: {', '.join(missing)}", "results": []}
    return {
        "buffer": name,
        "results": [{"id": ident, "content": by_id[ident]} for ident in wanted],
    }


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
