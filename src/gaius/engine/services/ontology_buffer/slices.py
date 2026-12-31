"""Postgres slices of the rings, for restart. Not the buffer itself."""

from __future__ import annotations

from typing import Any

from gaius.engine.services.ontology_buffer.models import RawEntry

ENSURE_SQL = """
CREATE TABLE IF NOT EXISTS ontology_buffer_slices (
    id TEXT PRIMARY KEY,
    buffer TEXT NOT NULL,
    content TEXT NOT NULL,
    salience DOUBLE PRECISION NOT NULL,
    sliced_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
)
"""


async def flush_slices(pool: Any, entries: list[RawEntry]) -> int:
    if not entries:
        return 0
    async with pool.acquire() as conn:
        await conn.execute(ENSURE_SQL)
        await conn.executemany(
            """
            INSERT INTO ontology_buffer_slices (id, buffer, content, salience)
            VALUES ($1, $2, $3, $4)
            ON CONFLICT (id) DO NOTHING
            """,
            [(entry.id, entry.buffer, entry.text, entry.salience) for entry in entries],
        )
    return len(entries)
