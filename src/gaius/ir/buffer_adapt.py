"""Overwatch names the buffer topics. prime-agent does not.

The live prospects buffer changes, so the suite does not freeze row ids.
Overwatch (subscription grok) reads a catalog and returns phrases. This
module checks each phrase against the live table. A judge that is down,
or topics that do not validate, fail closed: no buffer trial, and no
fallback to a stale id or to the local harness.
"""
from __future__ import annotations

from typing import Any

from gaius.ir.buffer_zettel import like_literal

GURU_JUDGEDOWN = "#OW.00000001.JUDGEDOWN"
GURU_JUDGEERR = "#OW.00000002.JUDGEERR"
MIN_PHRASE = 24
MAX_TOPICS = 2

_CATALOG = """
SELECT id::text AS id, role, left(content, 500) AS excerpt,
       length(content) AS chars
  FROM (
        SELECT *
          FROM buffer_entries
         WHERE buffer = 'prospects'
           AND compacted_at IS NULL
           AND lower(role) = 'content'
           AND length(content) BETWEEN 80 AND 24000
         ORDER BY created_at DESC
         LIMIT 12
       ) content_rows
UNION ALL
SELECT id::text AS id, role, left(content, 500) AS excerpt,
       length(content) AS chars
  FROM (
        SELECT *
          FROM buffer_entries
         WHERE buffer = 'prospects'
           AND compacted_at IS NULL
           AND lower(role) = 'summary'
           AND length(content) BETWEEN 80 AND 24000
         ORDER BY created_at DESC
         LIMIT 12
       ) summary_rows
"""

_UNIQUE = """
SELECT id::text AS id
  FROM buffer_entries
 WHERE buffer = 'prospects'
   AND compacted_at IS NULL
   AND content ILIKE $1 ESCAPE '\\'
 LIMIT 2
"""


def catalog_text(rows: list[Any]) -> str:
    lines = []
    for row in rows:
        lines.append(
            f"- id={row['id']} role={row['role']} chars={row['chars']}\n"
            f"  excerpt: {row['excerpt']}"
        )
    return "\n".join(lines)


def shape_topic(item: dict[str, Any], catalog: dict[str, Any]) -> dict[str, Any] | None:
    """A proposed topic whose id, role, and phrase are in the catalog."""
    wanted = str(item.get("buffer_id") or "").strip().lower()
    row = None
    buffer_id = ""
    for key, value in catalog.items():
        if str(key).lower() == wanted:
            row = value
            buffer_id = str(key)
            break
    if row is None:
        return None
    role = str(item.get("role") or "").strip()
    if role.lower() != str(row["role"]).strip().lower():
        return None
    query = " ".join(str(item.get("query") or "").split())
    excerpt = str(row["excerpt"] or "")
    if len(query) < MIN_PHRASE or query not in excerpt:
        return None
    return {
        "buffer_id": buffer_id,
        "role": str(row["role"]),
        "query": query,
    }


def choose(valid: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """One content topic and one summary topic, in that order."""
    picked: list[dict[str, Any]] = []
    for role in ("content", "summary"):
        for topic in valid:
            if str(topic["role"]).lower() == role:
                picked.append(topic)
                break
    if not picked:
        picked = list(valid[:MAX_TOPICS])
    out = []
    for topic in picked[:MAX_TOPICS]:
        role = str(topic["role"]).lower()
        out.append(
            {
                "id": f"buf-{role}",
                "family": "buffer",
                "query": topic["query"],
                "contains": topic["query"],
                "buffer_id": topic["buffer_id"],
                "role": topic["role"],
                "buffer": "prospects",
                "order": ["answer", "kb"],
            }
        )
    return out


async def _unique(conn: Any, topic: dict[str, Any]) -> bool:
    pattern = f"%{like_literal(topic['query'])}%"
    rows = await conn.fetch(_UNIQUE, pattern)
    return len(rows) == 1 and str(rows[0]["id"]) == topic["buffer_id"]


async def _forecast(ok: bool, detail: str) -> None:
    try:
        from gaius.engine.services.efficacy_ledger import get_ledger

        ledger = get_ledger()
        if ledger is None:
            return
        await ledger.record_forecast(
            observer="judge:overwatch-grok",
            observer_kind="judge",
            call_site="overwatch_judge.adapt_buffer_topics",
            proposition=(
                "buffer IR topics name one live unique prospects row each"
            ),
            verdict="pass" if ok else "fail",
            p=0.7 if ok else 0.3,
            evidence={"detail": detail[:200]},
            model_id="grok",
        )
    except Exception:
        return


async def adapt_buffer_family(
    conn: Any,
    judge: Any,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Return validated buffer topics and the adaptation record.

    ``judge.adapt_buffer_topics`` is Overwatch. This function does not
    call prime-agent and does not fall back to a frozen buffer id.
    """
    rows = await conn.fetch(_CATALOG)
    if not rows:
        meta = {
            "ok": False,
            "status": "no_rows",
            "error": "no live prospects content or summary row in the adapt window",
            "topics": [],
        }
        await _forecast(False, meta["error"])
        return [], meta
    catalog = {str(row["id"]): row for row in rows}
    result = await judge.adapt_buffer_topics(catalog_text(rows))
    status = str(result.get("status") or "")
    if status != "verdict":
        reason = str(result.get("reason") or status or "judge unavailable")
        code = GURU_JUDGEDOWN if status in {"judge_unavailable", "budget_exhausted"} else GURU_JUDGEERR
        meta = {
            "ok": False,
            "status": status or "judge_unavailable",
            "error": f"{code} {reason}",
            "topics": [],
        }
        await _forecast(False, meta["error"])
        return [], meta
    valid: list[dict[str, Any]] = []
    for item in result.get("topics") or []:
        if not isinstance(item, dict):
            continue
        shaped = shape_topic(item, catalog)
        if shaped is None:
            continue
        if not await _unique(conn, shaped):
            continue
        valid.append(shaped)
    chosen = choose(valid)
    if not chosen:
        meta = {
            "ok": False,
            "status": "judge_error",
            "error": (
                f"{GURU_JUDGEERR} judge topics did not validate against live rows"
            ),
            "topics": [],
        }
        await _forecast(False, meta["error"])
        return [], meta
    meta = {
        "ok": True,
        "status": "verdict",
        "error": "",
        "topics": [
            {
                "id": topic["id"],
                "buffer_id": topic["buffer_id"],
                "query": topic["query"],
                "role": topic["role"],
            }
            for topic in chosen
        ],
    }
    await _forecast(True, ", ".join(topic["id"] for topic in chosen))
    return chosen, meta
