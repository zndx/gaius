"""The harness writes the zettel only when the response uses the buffer."""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

import pytest

from gaius.acp.client import ACPConnectionError
from gaius.engine.services.kb_answer import collect_kb_answer
from gaius.ir.buffer_zettel import (
    GURU_NOZETTEL,
    GURU_UNWARRANTED,
    BufferMatch,
    file_matches,
    like_literal,
    render_note,
    write_prompt,
)
from gaius.ir.report import render_report

_WHEN = datetime(2026, 12, 27, 15, 4, 5)
_MATCH = BufferMatch(
    id="11f9146a-d75c-4385-b462-61337ce32c80",
    role="content",
    content="Is the AI trade losing its dominance in this blurb and the rest of the row stays verbatim for the zettel body check",
    source_url="https://example.test/watch",
)
_REL = "scratch/2026-12-27/150405_fmp_content_11f9146a.md"


class _Conn:
    def __init__(self, rows):
        self.rows = rows
        self.calls = 0

    async def fetch(self, sql, *args):
        self.calls += 1
        if "strpos" in sql:
            prose = args[0]
            return [
                row
                for row in self.rows
                if len(row["content"]) >= 80 and row["content"][:80] in prose
            ]
        return self.rows

    async def fetchrow(self, _sql, *args):
        self.calls += 1
        ident = str(args[0]) if args else ""
        for row in self.rows:
            if str(row["id"]) == ident:
                return row
        return None


class _Pool:
    def __init__(self, rows):
        self.conn = _Conn(rows)

    def acquire(self):
        conn = self.conn

        class _Ctx:
            async def __aenter__(self):
                return conn

            async def __aexit__(self, *_args):
                return False

        return _Ctx()


def _row(match: BufferMatch = _MATCH) -> dict:
    return {
        "id": match.id,
        "role": match.role,
        "content": match.content,
        "source_url": match.source_url,
    }


def _load(root: Path):
    def load(path: str):
        file = root / path
        if not file.is_file():
            return None
        return path, file.read_text(encoding="utf-8")

    return load


def test_note_bytes_keep_the_row_and_do_not_name_a_weight():
    document = render_note(_MATCH)
    prompt = write_prompt("/tmp/note.md", "scratch/note.md", _MATCH, document)
    assert _MATCH.content in document
    assert "buffer_id:" in document
    assert "Qwen" not in prompt
    assert "Inkling" not in prompt
    assert file_matches(document, _MATCH)
    assert like_literal("100%_a") == "100\\%\\_a"


def test_summary_that_drops_the_body_does_not_match():
    kept = render_note(_MATCH).split("---\n\n", 1)[0] + "---\n\nshort\n"
    assert file_matches(kept, _MATCH) is False


@pytest.mark.asyncio
async def test_short_answer_does_not_touch_the_buffer(tmp_path: Path):
    pool = _Pool([_row()])

    async def ask(prompt: str):
        assert "search_buffer" in prompt
        assert "do not write a zettel" in prompt
        assert "BEGIN GAIUS BUFFER NOTE" not in prompt
        return "```json\n{\"citations\":[]}\n```"

    out = await collect_kb_answer(
        "SharpaWave", ask=ask, pool=pool, kb_root=tmp_path, now=_WHEN
    )
    assert "buffer zettel" not in out["note"]
    assert GURU_UNWARRANTED not in out["note"]
    assert pool.conn.calls == 0
    assert list(tmp_path.rglob("*.md")) == []


@pytest.mark.asyncio
async def test_cited_zettel_is_the_reference_and_the_engine_does_not_write_the_body(
    tmp_path: Path, monkeypatch
):
    pool = _Pool([_row()])
    calls: list[str] = []
    monkeypatch.setattr(
        "gaius.engine.services.kb_answer._load_note", _load(tmp_path)
    )

    async def ask(prompt: str):
        calls.append(prompt)
        dest = tmp_path / _REL
        dest.parent.mkdir(parents=True, exist_ok=True)
        assert not dest.exists()
        dest.write_text(render_note(_MATCH), encoding="utf-8")
        return (
            "The buffer row is on the scratch note.\n"
            "```json\n"
            "{\"citations\":[{\"path\":\"" + _REL + "\","
            "\"title\":\"AI trade\",\"snippet\":\"dominance\","
            "\"start\":0,\"end\":3}]}\n"
            "```"
        )

    out = await collect_kb_answer(
        _MATCH.content,
        ask=ask,
        pool=pool,
        kb_root=tmp_path,
        now=_WHEN,
    )
    assert len(calls) == 1
    assert "BEGIN GAIUS BUFFER NOTE" not in calls[0]
    text = (tmp_path / _REL).read_text(encoding="utf-8")
    assert text == render_note(_MATCH)
    assert f"buffer zettel: {_REL}" in out["note"]
    assert out["hits"][0]["url"] == _REL
    ledger = json.loads((tmp_path / ".buffer-zettels.json").read_text(encoding="utf-8"))
    assert ledger[_MATCH.id]["path"] == _REL

    async def answer_only(prompt: str):
        calls.append(prompt)
        assert "BEGIN GAIUS BUFFER NOTE" not in prompt
        return "Bookmark only.\n```json\n{\"citations\":[]}\n```"

    again = await collect_kb_answer(
        "SharpaWave",
        ask=answer_only,
        pool=pool,
        kb_root=tmp_path,
        now=datetime(2099, 1, 1, 0, 0, 0),
    )
    assert "buffer zettel" not in again["note"]
    assert len(list(tmp_path.rglob("*.md"))) == 1


@pytest.mark.asyncio
async def test_quoted_buffer_without_a_zettel_is_not_invented(tmp_path: Path):
    pool = _Pool([_row()])

    async def ask(_prompt: str):
        return _MATCH.content + "\n```json\n{\"citations\":[]}\n```"

    out = await collect_kb_answer(
        _MATCH.content,
        ask=ask,
        pool=pool,
        kb_root=tmp_path,
        now=_WHEN,
    )
    assert GURU_NOZETTEL in out["note"]
    assert out["hits"] == []
    assert list(tmp_path.rglob("*.md")) == []
    assert not (tmp_path / ".buffer-zettels.json").exists()


@pytest.mark.asyncio
async def test_uncited_zettel_is_unwarranted(tmp_path: Path):
    pool = _Pool([_row()])

    async def ask(_prompt: str):
        dest = tmp_path / _REL
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(render_note(_MATCH), encoding="utf-8")
        return "No buffer in this answer.\n```json\n{\"citations\":[]}\n```"

    out = await collect_kb_answer(
        "SharpaWave",
        ask=ask,
        pool=pool,
        kb_root=tmp_path,
        now=_WHEN,
    )
    assert GURU_UNWARRANTED in out["note"]
    assert out["hits"] == []
    assert (tmp_path / _REL).is_file()


@pytest.mark.asyncio
async def test_harness_down_writes_nothing(tmp_path: Path):
    pool = _Pool([_row()])
    seen: list[str] = []

    async def ask(prompt: str):
        seen.append(prompt)
        raise ACPConnectionError("prime-agent down")

    out = await collect_kb_answer(
        _MATCH.content, ask=ask, pool=pool, kb_root=tmp_path, now=_WHEN
    )
    assert len(seen) == 1
    assert "prime-agent down" in out["note"]
    assert out["hits"] == []
    assert list(tmp_path.rglob("*.md")) == []


def test_report_names_the_workflow_and_not_a_weight():
    payload = {
        "n_topics": 1,
        "macro": {
            "kb": {"ndcg@10": 0.0, "mrr@10": 0.0, "recall@5": 0.0},
            "answer": {"ndcg@10": 1.0, "mrr@10": 1.0, "recall@5": 1.0},
        },
        "buffer_adapt": {
            "ok": True,
            "status": "verdict",
            "error": "",
            "topics": [
                {
                    "id": "buf-content",
                    "role": "content",
                    "buffer_id": _MATCH.id,
                    "query": "Is the AI trade losing its dominance",
                }
            ],
        },
        "topics": [
            {
                "id": "buf-content",
                "family": "buffer",
                "query": "Is the AI trade losing its dominance",
                "n_relevant": 1,
                "arms": {
                    "answer": {
                        "hits": [],
                        "gains": [],
                        "metrics": {"ndcg@10": 0.0, "mrr@10": 0.0, "recall@5": 0.0},
                        "error": "",
                        "note": "buffer zettel: scratch/2026-12-27/note.md",
                        "wall_s": 1.5,
                        "rlm": {
                            "wall_s": 1.5,
                            "transcripts": 0,
                            "tools": None,
                            "citations": [],
                            "daemon_socket": False,
                            "prime_agent_pids": [],
                        },
                    }
                },
            }
        ],
        "publish": {"ok": True, "slug": "20261227-ir-eval-rlm", "error": ""},
    }
    body = render_report(payload)
    assert "nDCG@10" in body
    assert "prime-agent" in body
    assert "Overwatch" in body
    assert "rlm.spawn" in body
    assert "search_buffer" in body
    assert GURU_NOZETTEL in body
    assert GURU_UNWARRANTED in body
    assert "two turns" not in body
    assert "Qwen" not in body
    assert "Inkling" not in body
