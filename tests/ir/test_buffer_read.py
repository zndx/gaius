"""Buffer tools return rows. They do not write a zettel."""
from __future__ import annotations

import pytest

from gaius.ir.buffer_read import read_live_prospect, search_live_prospects

_ID = "11f9146a-d75c-4385-b462-61337ce32c80"


class _Conn:
    def __init__(self):
        self.calls = 0

    async def fetch(self, _sql, *_args):
        self.calls += 1
        return [
            {
                "id": _ID,
                "role": "content",
                "source_url": "https://example.test/a",
                "chars": 40,
                "excerpt": "Is the AI trade losing its dominance",
            }
        ]

    async def fetchrow(self, _sql, *_args):
        self.calls += 1
        return {
            "id": _ID,
            "role": "content",
            "source_url": "",
            "content": "Is the AI trade losing its dominance in full",
        }


@pytest.mark.asyncio
async def test_short_query_does_not_search():
    conn = _Conn()
    out = await search_live_prospects(conn, "SharpaWave")
    assert conn.calls == 0
    assert out["results"] == []
    assert "shorter than 12" in out["error"]


@pytest.mark.asyncio
async def test_search_returns_an_excerpt_and_read_returns_the_row():
    conn = _Conn()
    found = await search_live_prospects(conn, "Is the AI trade losing its dominance")
    assert found["total"] == 1
    assert found["results"][0]["id"] == _ID
    assert "content" not in found["results"][0]
    row = await read_live_prospect(conn, _ID)
    assert row["content"].startswith("Is the AI trade")
    missing = await read_live_prospect(conn, "not-a-uuid")
    assert "uuid" in missing["error"]
