"""Overwatch names buffer topics. prime-agent does not, and stale ids do not."""
from __future__ import annotations

import pytest

from gaius.engine.services.overwatch_judge import OverwatchJudge
from gaius.ir.buffer_adapt import adapt_buffer_family, shape_topic

_CONTENT = "11f9146a-d75c-4385-b462-61337ce32c80"
_SUMMARY = "b21fbeb3-f6a8-444a-b7e7-5d34a5d1d371"
_PHRASE = "Is the AI trade losing its dominance"
_SUMMARY_PHRASE = "Dec 4, 2026, Dec 11, 2026, and Dec 13, 2026"


def _catalog_row(ident: str, role: str, excerpt: str) -> dict:
    return {"id": ident, "role": role, "excerpt": excerpt, "chars": len(excerpt)}


class _Conn:
    def __init__(self, catalog, live):
        self.catalog = catalog
        self.live = live

    async def fetch(self, sql, *args):
        if "excerpt" in sql:
            return self.catalog
        needle = args[0][1:-1].replace("\\%", "%").replace("\\_", "_").replace("\\\\", "\\")
        return [row for row in self.live if needle in row["content"]][:2]


class _Judge:
    def __init__(self, result):
        self.result = result
        self.prompts: list[str] = []

    async def adapt_buffer_topics(self, catalog: str):
        self.prompts.append(catalog)
        return self.result


@pytest.mark.asyncio
async def test_valid_topics_become_answer_then_kb():
    catalog = [
        _catalog_row(_CONTENT, "content", f"watch note. {_PHRASE} today"),
        _catalog_row(_SUMMARY, "summary", f"week of {_SUMMARY_PHRASE} in the book"),
    ]
    live = [
        {"id": _CONTENT, "content": catalog[0]["excerpt"] + " tail"},
        {"id": _SUMMARY, "content": catalog[1]["excerpt"] + " tail"},
    ]
    judge = _Judge(
        {
            "status": "verdict",
            "topics": [
                {
                    "id": "buf-content",
                    "role": "content",
                    "buffer_id": _CONTENT,
                    "query": _PHRASE,
                },
                {
                    "id": "buf-summary",
                    "role": "summary",
                    "buffer_id": _SUMMARY,
                    "query": _SUMMARY_PHRASE,
                },
                {
                    "role": "content",
                    "buffer_id": "00000000-0000-0000-0000-000000000000",
                    "query": _PHRASE,
                },
            ],
        }
    )
    topics, meta = await adapt_buffer_family(_Conn(catalog, live), judge)
    assert meta["ok"] is True
    assert [topic["id"] for topic in topics] == ["buf-content", "buf-summary"]
    assert [topic["order"] for topic in topics] == [["answer", "kb"], ["answer", "kb"]]
    assert _CONTENT in judge.prompts[0]
    assert "00000000-0000-0000-0000-000000000000" not in [
        topic["buffer_id"] for topic in topics
    ]


@pytest.mark.asyncio
async def test_judge_down_does_not_keep_a_stale_id():
    judge = _Judge(
        {"status": "judge_unavailable", "reason": "no subscription credential"}
    )
    topics, meta = await adapt_buffer_family(
        _Conn([_catalog_row(_CONTENT, "content", _PHRASE + " extra words")], []),
        judge,
    )
    assert topics == []
    assert meta["ok"] is False
    assert "#OW.00000001.JUDGEDOWN" in meta["error"]
    assert _CONTENT not in meta["error"]


@pytest.mark.asyncio
async def test_shared_phrase_is_rejected():
    excerpt = f"shared {_PHRASE} in two rows"
    catalog = [
        _catalog_row(_CONTENT, "content", excerpt),
        _catalog_row(_SUMMARY, "summary", excerpt),
    ]
    live = [
        {"id": _CONTENT, "content": excerpt},
        {"id": _SUMMARY, "content": excerpt},
    ]
    judge = _Judge(
        {
            "status": "verdict",
            "topics": [
                {"role": "content", "buffer_id": _CONTENT, "query": _PHRASE},
            ],
        }
    )
    topics, meta = await adapt_buffer_family(_Conn(catalog, live), judge)
    assert topics == []
    assert meta["ok"] is False
    assert "#OW.00000002.JUDGEERR" in meta["error"]


def test_phrase_must_be_copied_from_the_excerpt():
    catalog = {
        _CONTENT: _catalog_row(_CONTENT, "content", f"prefix {_PHRASE} suffix")
    }
    assert shape_topic(
        {"role": "content", "buffer_id": _CONTENT, "query": "not in the excerpt at all here"},
        catalog,
    ) is None
    shaped = shape_topic(
        {"role": "content", "buffer_id": _CONTENT, "query": _PHRASE},
        catalog,
    )
    assert shaped is not None
    assert shaped["query"] == _PHRASE


def test_parse_keeps_the_last_topics_object():
    raw = (
        '{"topics": [{"buffer_id": "nope", "query": "old phrase here", "role": "content"}]}\n'
        '{"topics": [{"buffer_id": "' + _SUMMARY + '", '
        '"query": "the live phrase here", "role": "summary"}]}'
    )
    topics = OverwatchJudge._parse_buffer_topics(raw)
    assert topics is not None
    assert topics[0]["role"] == "summary"
    assert topics[0]["buffer_id"] == _SUMMARY


def test_parse_without_topics_is_none():
    assert OverwatchJudge._parse_buffer_topics('{"in_contract": true}') is None


@pytest.mark.asyncio
async def test_adapt_fails_closed_without_a_local_model(monkeypatch):
    monkeypatch.setattr(
        OverwatchJudge, "preflight", staticmethod(lambda: "no subscription")
    )

    out = await OverwatchJudge().adapt_buffer_topics("catalog")
    assert out["status"] == "judge_unavailable"
    assert out["reason"] == "no subscription"
