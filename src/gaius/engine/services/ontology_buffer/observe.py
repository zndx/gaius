"""A harvest wave opens one forge session on one context-sized FIFO slice."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from typing import Any

from gaius.core.budgets import AGENT_TURN_MAX_TOKENS, THINKING_CONTEXT_WINDOW
from gaius.engine.services.ontology_buffer.cycle import advance_schema
from gaius.engine.services.ontology_buffer.models import RawEntry
from gaius.engine.services.ontology_buffer.register import entry_from_harvest

SLICE_BUDGET = THINKING_CONTEXT_WINDOW - AGENT_TURN_MAX_TOKENS
_wave = asyncio.Lock()
_judged: set[str] = set()


def estimate_tokens(text: str) -> int:
    return max(1, len(text) // 4)


def pack_slice(entries: list[RawEntry], *, budget: int = SLICE_BUDGET) -> list[RawEntry]:
    """Oldest first, one buffer, stop before the next entry would exceed the budget.

    An entry is never split. A single entry longer than the budget is its own slice.
    """
    ordered = sorted(entries, key=lambda item: item.at)
    if ordered and len({item.buffer for item in ordered}) > 1:
        raise RuntimeError("a salience slice is one buffer, not a mix of rings")
    chosen: list[RawEntry] = []
    used = 0
    for entry in ordered:
        cost = estimate_tokens(entry.text)
        if not chosen and cost > budget:
            return [entry]
        if chosen and used + cost > budget:
            break
        chosen.append(entry)
        used += cost
    return chosen


def should_observe(result: dict[str, Any]) -> bool:
    return result.get("status") == "completed"


async def observe_after(pool: Any, buffer: str, result: dict[str, Any]) -> dict[str, Any]:
    if pool is None or not should_observe(result):
        return result
    result = dict(result)
    result["observations"] = await observe_wave(pool, buffer)
    return result


async def observe_wave(
    pool: Any,
    buffer: str,
    *,
    entries: list[RawEntry] | None = None,
    session: object | None = None,
    forge_root=None,
    index=None,
    reasoner=None,
    budget: int = SLICE_BUDGET,
) -> dict[str, Any]:
    """Judge one slice and prompt observations. A busy session defers the wave."""
    if _wave.locked():
        return {"status": "busy", "buffer": buffer}
    async with _wave:
        rows = entries if entries is not None else await _load(pool, buffer)
        fresh = [row for row in rows if row.id not in _judged and not row.judged]
        slice_rows = pack_slice(fresh, budget=budget)
        if not slice_rows:
            return {"status": "empty", "buffer": buffer}
        if index is None:
            from gaius.engine.services.portfolio.cycle import _sdg_index

            index = _sdg_index()
        register, quarantined = await advance_schema(
            slice_rows,
            index=index,
            session=session,
            use_acp=session is None,
            forge_root=forge_root,
            reasoner=reasoner,
        )
        for row in slice_rows:
            if row.judged:
                _judged.add(row.id)
        if forge_root is not None and register.schema.instances:
            _chain(forge_root, register.schema.instances)
        return {
            "status": "observed",
            "buffer": buffer,
            "slice": [row.id for row in slice_rows],
            "admitted": len(register.schema.instances),
            "quarantined": len(quarantined),
        }


def _chain(root, instances) -> None:
    from datetime import datetime, timezone

    from gaius.engine.services.ontology_buffer.forge import FORGE_REL
    from gaius.engine.services.ontology_buffer.zettel import chain_zettel

    obs = root / FORGE_REL / "lanes" / "append" / "observation.md"
    body = obs.read_text(encoding="utf-8") if obs.is_file() else instances[0].narrative
    _path, prev, nxt = chain_zettel(root, body, now=datetime.now(timezone.utc))
    for item in instances:
        item.prev_path = prev
        item.next_path = nxt


async def _load(pool: Any, buffer: str) -> list[RawEntry]:
    async with pool.acquire() as conn:
        records = await conn.fetch(
            """
            SELECT id::text AS id, buffer, content, created_at
              FROM buffer_entries
             WHERE buffer = $1
               AND compacted_at IS NULL
             ORDER BY created_at ASC
             LIMIT 400
            """,
            buffer,
        )
    rows = []
    for record in records:
        at = record["created_at"]
        if not isinstance(at, datetime):
            at = datetime.now(timezone.utc)
        rows.append(entry_from_harvest(
            id=record["id"],
            buffer=record["buffer"],
            text=record["content"] or "",
            at=at,
        ))
    return rows
