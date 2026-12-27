"""The harness writes the zettel. The engine checks it."""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

import pytest

from gaius.acp.client import ACPConnectionError
from gaius.engine.services.kb_answer import collect_kb_answer
from gaius.ir.buffer_zettel import (
    GURU_NOZETTEL,
    BufferMatch,
    file_matches,
    like_literal,
    materialize_buffer_note,
    render_note,
    select_live_prospect,
    write_prompt,
)
from gaius.ir.report import render_report

_WHEN = datetime(2026, 12, 27, 15, 4, 5)
_MATCH = BufferMatch(
    id="11f9146a-d75c-4385-b462-61337ce32c80",
    role="content",
    content="Is the AI trade losing its dominance in this blurb",
    source_url="https://example.test/watch",
)


class _Conn:
    def __init__(self, rows):
        self.rows = rows
        self.calls = 0

    async def fetch(self, _sql, pattern):
        self.calls += 1
        self.pattern = pattern
        return self.rows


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


def _extract(prompt: str, buffer_id: str) -> tuple[Path, str]:
    token = buffer_id.replace("-", "")
    begin = f"----- BEGIN GAIUS BUFFER NOTE {token} -----"
    end = f"----- END GAIUS BUFFER NOTE {token} -----"
    document = prompt.split(begin + "\n", 1)[1].split("\n" + end, 1)[0]
    path = Path(prompt.split("Absolute path: ", 1)[1].split("\n", 1)[0].strip())
    return path, document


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
async def test_short_query_does_not_touch_the_buffer():
    pool = _Pool([{"id": _MATCH.id, "role": "content", "content": "x", "source_url": ""}])

    async def ask(prompt: str):
        assert "BEGIN GAIUS BUFFER NOTE" not in prompt
        return "```json\n{\"citations\":[]}\n```"

    assert await select_live_prospect(pool, "SharpaWave") is None
    assert pool.conn.calls == 0
    out = await collect_kb_answer("SharpaWave", ask=ask, pool=pool, kb_root=Path("/tmp"))
    assert "buffer zettel" not in out["note"]
    assert pool.conn.calls == 0


@pytest.mark.asyncio
async def test_engine_asks_the_harness_to_write_and_does_not_write_the_body(tmp_path: Path):
    pool = _Pool(
        [
            {
                "id": _MATCH.id,
                "role": _MATCH.role,
                "content": _MATCH.content,
                "source_url": _MATCH.source_url,
            }
        ]
    )
    calls: list[str] = []

    async def ask(prompt: str):
        calls.append(prompt)
        if "BEGIN GAIUS BUFFER NOTE" not in prompt:
            return "No note yet.\n```json\n{\"citations\":[]}\n```"
        path, document = _extract(prompt, _MATCH.id)
        assert not path.exists()
        path.write_text(document, encoding="utf-8")
        return "wrote"

    out = await collect_kb_answer(
        _MATCH.content,
        ask=ask,
        pool=pool,
        kb_root=tmp_path,
        now=_WHEN,
    )
    assert len(calls) == 2
    assert "BEGIN GAIUS BUFFER NOTE" in calls[0]
    assert "Question:" in calls[1]
    rel = "scratch/2026-12-27/150405_fmp_content_11f9146a.md"
    text = (tmp_path / rel).read_text(encoding="utf-8")
    assert _MATCH.content in text
    assert f"buffer zettel: {rel}" in out["note"]
    ledger = json.loads((tmp_path / ".buffer-zettels.json").read_text(encoding="utf-8"))
    assert ledger[_MATCH.id]["path"] == rel
    assert ledger[_MATCH.id]["deviation"] is False

    async def answer_only(prompt: str):
        calls.append(prompt)
        assert "BEGIN GAIUS BUFFER NOTE" not in prompt
        return "again\n```json\n{\"citations\":[]}\n```"

    again = await collect_kb_answer(
        _MATCH.content,
        ask=answer_only,
        pool=pool,
        kb_root=tmp_path,
        now=_WHEN,
    )
    assert f"buffer zettel: {rel}" in again["note"]
    assert calls[-1].startswith("Answer a knowledge-base") or "Question:" in calls[-1]


@pytest.mark.asyncio
async def test_missing_zettel_is_not_invented(tmp_path: Path):
    pool = _Pool(
        [
            {
                "id": _MATCH.id,
                "role": _MATCH.role,
                "content": _MATCH.content,
                "source_url": "",
            }
        ]
    )

    async def ask(prompt: str):
        if "BEGIN GAIUS BUFFER NOTE" in prompt:
            assigned, _document = _extract(prompt, _MATCH.id)
            assert not assigned.exists()
            return "declined"
        return "```json\n{\"citations\":[]}\n```"

    out = await collect_kb_answer(
        _MATCH.content,
        ask=ask,
        pool=pool,
        kb_root=tmp_path,
        now=_WHEN,
    )
    assert GURU_NOZETTEL in out["note"]
    assert out["hits"] == []
    assert list((tmp_path / "scratch").rglob("*.md")) == []


@pytest.mark.asyncio
async def test_deviation_path_in_the_same_day_is_accepted(tmp_path: Path):
    pool = _Pool(
        [
            {
                "id": _MATCH.id,
                "role": _MATCH.role,
                "content": _MATCH.content,
                "source_url": "",
            }
        ]
    )

    async def ask(prompt: str):
        if "BEGIN GAIUS BUFFER NOTE" in prompt:
            _assigned, document = _extract(prompt, _MATCH.id)
            other = tmp_path / "scratch/2026-12-27/150405_elsewhere.md"
            other.parent.mkdir(parents=True, exist_ok=True)
            other.write_text(document, encoding="utf-8")
            return "elsewhere"
        return "```json\n{\"citations\":[]}\n```"

    note = await materialize_buffer_note(
        pool, _MATCH.content, tmp_path, ask, now=_WHEN
    )
    assert "150405_elsewhere.md" in note
    assert "(deviation)" in note


@pytest.mark.asyncio
async def test_ambiguous_rows_do_not_write(tmp_path: Path):
    row = {
        "id": _MATCH.id,
        "role": "content",
        "content": _MATCH.content,
        "source_url": "",
    }
    pool = _Pool([row, {**row, "id": "b21fbeb3-f6a8-444a-b7e7-5d34a5d1d371"}])

    async def ask(prompt: str):
        assert "BEGIN GAIUS BUFFER NOTE" not in prompt
        return "```json\n{\"citations\":[]}\n```"

    out = await collect_kb_answer(
        _MATCH.content, ask=ask, pool=pool, kb_root=tmp_path
    )
    assert "not written" in out["note"]
    assert not (tmp_path / ".buffer-zettels.json").exists()


@pytest.mark.asyncio
async def test_harness_down_on_the_write_skips_the_citation_prompt(tmp_path: Path):
    pool = _Pool(
        [
            {
                "id": _MATCH.id,
                "role": _MATCH.role,
                "content": _MATCH.content,
                "source_url": "",
            }
        ]
    )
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


def test_report_names_the_workflow_and_not_a_weight():
    payload = {
        "n_topics": 1,
        "macro": {
            "kb": {"ndcg@10": 0.0, "mrr@10": 0.0, "recall@5": 0.0},
            "answer": {"ndcg@10": 1.0, "mrr@10": 1.0, "recall@5": 1.0},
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
    assert "rlm.spawn" in body
    assert "#IR.00000001.NOZETTEL" in body
    assert "Qwen" not in body
    assert "Inkling" not in body
