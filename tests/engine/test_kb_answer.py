"""stream=answer maps a harness reply. The harness itself is not spawned."""
from __future__ import annotations

from pathlib import Path

import pytest

from gaius.acp.client import ACPConnectionError
from gaius.engine.generated.zndx.engine.v1 import engine_pb2 as zpb
from gaius.engine.s2s import attach_local_note
from gaius.engine.services.kb_answer import (
    INLINE_NOTE_BYTES,
    answer_prompt,
    collect_kb_answer,
    parse_harness_reply,
)
from gaius.engine.services.search_hint import collect_search, to_proto
from gaius.engine.services.summary_lineup import LineupNote

_PAPERS = "current/bookmarks/papers/2026-W07_papers.md"
_REPLY = """\
SkillRL is in the papers manifest.

```json
{"citations":[{"path":"%s","title":"Papers","snippet":"SkillRL","start":0,"end":7}]}
```
""" % _PAPERS


def test_prompt_does_not_name_a_weight():
    text = answer_prompt("What is SkillRL?")
    assert "search_kb" in text
    assert "read_kb" in text
    assert "search_buffer" in text
    assert "read_buffer" in text
    assert "do not write a zettel" in text
    assert "BEGIN GAIUS BUFFER NOTE" not in text
    assert "Qwen" not in text
    assert "Inkling" not in text


def test_fenced_citation_array_is_kept_and_trailing_text_is_not_prose():
    """prime-agent writes a bare array, then a chart footer can follow the fence."""
    raw = """\
The phrase is in the week file.

```json
[
  {
    "path": "current/bookmarks/papers/2026-W07_papers.md",
    "title": "Papers — Week 2026-W07 X Bookmarks",
    "snippet": "Introducing Agent World Model",
    "start": 0,
    "end": 10
  }
]
```

_Chart for GAIUS unavailable — ohlc symbol is an infra token, not a ticker._
"""
    prose, cites = parse_harness_reply(raw)
    assert prose == "The phrase is in the week file."
    assert "Chart" not in prose
    assert cites[0]["path"] == _PAPERS
    assert cites[0]["snippet"] == "Introducing Agent World Model"


def test_last_citation_fence_wins():
    raw = """\
First fence is an example.
```json
{"citations":[{"path":"current/nope.md","snippet":"nope","start":0,"end":1}]}
```
SkillRL is the one to keep.
```json
{"citations":[{"path":"%s","snippet":"SkillRL","start":0,"end":7}]}
```
""" % _PAPERS
    prose, cites = parse_harness_reply(raw)
    assert prose.startswith("First fence")
    assert "SkillRL is the one" in prose
    assert cites[0]["path"] == _PAPERS


@pytest.mark.asyncio
async def test_answer_maps_a_kb_citation(monkeypatch):
    def load(path):
        assert path == _PAPERS
        return "Papers", "short body"

    monkeypatch.setattr("gaius.engine.services.kb_answer._load_note", load)

    async def ask(prompt):
        assert "Qwen" not in prompt
        assert "Inkling" not in prompt
        return _REPLY

    out = await collect_kb_answer("What is SkillRL?", ask=ask)
    assert out["stream"] == "answer"
    assert out["answer"].startswith("SkillRL")
    assert out["note"] == ""
    hit = out["hits"][0]
    assert hit["url"] == _PAPERS
    assert hit["source"] == "kb"
    assert hit["start_index"] == 0
    assert hit["end_index"] == 7
    assert hit["snippet"] == "SkillRL"


@pytest.mark.asyncio
async def test_invalid_paths_are_dropped(monkeypatch):
    def load(path):
        raise AssertionError(path)

    monkeypatch.setattr("gaius.engine.services.kb_answer._load_note", load)

    async def ask(_prompt):
        return """\
Nothing cited.
```json
{"citations":[
  {"path":"current/../../etc/passwd"},
  {"path":"../secret.md"},
  {"url":"https://example.test/note.md"},
  {"path":"lens/week"}
]}
```
"""

    out = await collect_kb_answer("papers", ask=ask)
    assert out["hits"] == []
    assert out["note"] == "no citations"
    assert out["answer"].startswith("Nothing")


@pytest.mark.asyncio
async def test_missing_note_is_not_a_citation(monkeypatch):
    monkeypatch.setattr("gaius.engine.services.kb_answer._load_note", lambda _path: None)

    async def ask(_prompt):
        return """\
```json
{"citations":[{"path":"current/topics/missing.md","snippet":"x","start":0,"end":1}]}
```
"""

    out = await collect_kb_answer("missing", ask=ask)
    assert out["hits"] == []
    assert out["note"] == "no citations"


@pytest.mark.asyncio
async def test_oversized_rustfs_citation_is_a_locator(monkeypatch):
    monkeypatch.setenv("GAIUS_KB_BACKEND", "rustfs")
    monkeypatch.setenv("GAIUS_KB_BUCKET", "zndx-gaius")
    body = "y" * (INLINE_NOTE_BYTES + 8)
    monkeypatch.setattr(
        "gaius.engine.services.kb_answer._load_note",
        lambda _path: ("Papers", body),
    )

    async def ask(_prompt):
        return _REPLY

    out = await collect_kb_answer("What is SkillRL?", ask=ask)
    assert out["hits"][0]["url"] == f"rustfs://zndx-gaius/{_PAPERS}"
    assert len(out["hits"][0]["snippet"]) < 300


@pytest.mark.asyncio
async def test_filesystem_keeps_the_path_when_the_note_is_large(monkeypatch):
    monkeypatch.setenv("GAIUS_KB_BACKEND", "filesystem")
    monkeypatch.delenv("GAIUS_KB_BUCKET", raising=False)
    body = "y" * (INLINE_NOTE_BYTES + 8)
    monkeypatch.setattr(
        "gaius.engine.services.kb_answer._load_note",
        lambda _path: ("Papers", body),
    )

    async def ask(_prompt):
        return _REPLY

    out = await collect_kb_answer("What is SkillRL?", ask=ask)
    assert out["hits"][0]["url"] == _PAPERS
    assert "rustfs://" not in out["hits"][0]["url"]


@pytest.mark.asyncio
async def test_harness_failure_is_an_honest_note():
    async def ask(_prompt):
        raise ACPConnectionError(
            "prime-agent is not installed (#ACP.00000012.AGENTMISSING)"
        )

    out = await collect_kb_answer("SkillRL", ask=ask)
    assert out["hits"] == []
    assert out["answer"] == ""
    assert "ACP.00000012.AGENTMISSING" in out["note"]


@pytest.mark.asyncio
async def test_dead_endpoint_reply_is_not_scored_as_no_citations():
    class Orch:
        def __init__(self):
            self.events: list[tuple[str, str]] = []

        def pin_endpoint(self, name: str) -> None:
            self.events.append(("pin", name))

        def unpin_endpoint(self, name: str) -> None:
            self.events.append(("unpin", name))

    orch = Orch()

    class Services:
        orchestrator_service = orch

    async def ask(_prompt):
        assert orch.events == [("pin", "thinking")]
        return (
            "Engine/Complete failed (thinking @ 127.0.0.1:50051). "
            "Guru: #GR.00000003.NOCAP "
            "vLLM thinking is absent, not HEALTHY. "
            "Guru: #EP.00000016.NOTREADY"
        )

    out = await collect_kb_answer("Introducing Agent World Model", ask=ask, services=Services())
    assert out["hits"] == []
    assert "no citations" not in out["note"]
    assert out["note"] == "#EP.00000016.NOTREADY heavy endpoint is not HEALTHY"
    assert orch.events == [("pin", "thinking"), ("unpin", "thinking")]


@pytest.mark.asyncio
async def test_empty_answer_query_does_not_call_the_harness():
    async def ask(_prompt):
        raise AssertionError("harness")

    out = await collect_kb_answer("   ", ask=ask)
    assert out["note"] == "empty query"
    assert out["hits"] == []


@pytest.mark.asyncio
async def test_kb_stream_does_not_call_the_harness(monkeypatch):
    async def ask(_prompt):
        raise AssertionError("harness")

    async def _kb(query, max_results=10):
        return []

    monkeypatch.setattr("gaius.storage.kb_ops.search_kb", _kb)
    out = await collect_search("theta", stream="kb", answer_ask=ask)
    assert out["stream"] == "kb"
    assert "answer" not in out or out.get("answer", "") == ""


@pytest.mark.asyncio
async def test_answer_stream_does_not_walk_the_index(monkeypatch):
    async def _kb(*_args, **_kwargs):
        raise AssertionError("lexical search")

    monkeypatch.setattr("gaius.storage.kb_ops.search_kb", _kb)
    monkeypatch.setattr(
        "gaius.engine.services.kb_answer._load_note",
        lambda _path: ("Kudu", "kudu body"),
    )

    async def ask(_prompt):
        return """\
Kudu keeps the table.
```json
{"citations":[{"path":"current/topics/kudu.md","title":"Kudu","snippet":"table","start":0,"end":4}]}
```
"""

    out = await collect_search("kudu", stream="answer", answer_ask=ask)
    hint = to_proto(out)
    assert hint.stream == "answer"
    assert hint.answer.startswith("Kudu")
    assert hint.hits[0].url == "current/topics/kudu.md"
    assert hint.hits[0].start_index == 0
    assert hint.hits[0].end_index == 4
    assert hint.hits[0].source == "kb"


def _note(body: str) -> LineupNote:
    return LineupNote(
        id=_PAPERS,
        title="Papers",
        body=body,
        links=["https://example.test/paper"],
    )


def _attach(monkeypatch, body: str) -> zpb.ServerQueryResponse:
    monkeypatch.setattr(
        "gaius.engine.services.agenda_notes.kb_root_from_env",
        lambda: Path("/tmp"),
    )
    monkeypatch.setattr(
        "gaius.engine.services.summary_lineup.get_note",
        lambda _kb, _note_id: _note(body),
    )
    resp = zpb.ServerQueryResponse()
    attach_local_note(resp, _PAPERS)
    return resp


def test_note_oversized_on_rustfs_points_at_the_object(monkeypatch):
    monkeypatch.setenv("GAIUS_KB_BACKEND", "rustfs")
    monkeypatch.setenv("GAIUS_KB_BUCKET", "zndx-gaius")
    resp = _attach(monkeypatch, "x" * (INLINE_NOTE_BYTES + 1))
    assert resp.note.body == ""
    assert resp.note.title == "Papers"
    assert f"rustfs://zndx-gaius/{_PAPERS}" in list(resp.note.links)
    assert "https://example.test/paper" in list(resp.note.links)


def test_note_on_filesystem_stays_inline(monkeypatch):
    monkeypatch.setenv("GAIUS_KB_BACKEND", "filesystem")
    body = "x" * (INLINE_NOTE_BYTES + 1)
    resp = _attach(monkeypatch, body)
    assert resp.note.body == body
    assert all(not link.startswith("rustfs://") for link in resp.note.links)


def test_small_rustfs_note_stays_inline(monkeypatch):
    monkeypatch.setenv("GAIUS_KB_BACKEND", "rustfs")
    monkeypatch.setenv("GAIUS_KB_BUCKET", "zndx-gaius")
    resp = _attach(monkeypatch, "short")
    assert resp.note.body == "short"
    assert all(not link.startswith("rustfs://") for link in resp.note.links)
