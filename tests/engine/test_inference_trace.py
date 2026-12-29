"""Gaius inference spans are children of the forwarder and omit the clip."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import gaius.engine.inference_trace as trace


def test_generation_span_is_a_child_and_drops_the_clip(monkeypatch) -> None:
    monkeypatch.setenv("SIGNALS_ROOT", "/home/rch/local/src/wxs/signals")
    monkeypatch.setenv("PYTEST_CURRENT_TEST", "test_generation_span")
    sink: list[dict] = []
    trace._sink = sink
    start = datetime(2026, 12, 29, 21, 36, 52, tzinfo=timezone.utc)
    trace.record_generation(
        parent_header="00-" + "ab" * 16 + "-" + "cd" * 8 + "-01",
        capability="thinking",
        model="Qwen/Qwen3.8-27B",
        prompt="What happens in this clip? data:video/mp4;base64,AAAA",
        video_bytes=4096,
        video_mime="video/mp4",
        completion="an excavator digs",
        reasoning="look at the bucket",
        finish="stop",
        prompt_tokens=972,
        completion_tokens=40,
        invocation={"max_tokens": 256, "temperature": 0.2, "reasoning_effort": "xhigh"},
        started=start,
        vllm_started=start + timedelta(milliseconds=20),
        vllm_ended=start + timedelta(seconds=12),
        ended=start + timedelta(seconds=12, milliseconds=40),
        status="OK",
    )
    assert [row["name"] for row in sink] == ["inference.generate", "inference.vllm"]
    generate, vllm = sink
    assert generate["parent_id"] == "cd" * 8
    assert generate["span_kind"] == "CHAIN"
    assert vllm["parent_id"] == generate["span_id"]
    assert vllm["span_kind"] == "LLM"
    assert vllm["llm_token_count_prompt"] == 972
    assert vllm["llm_system"] == "vllm"
    blob = json.dumps(sink)
    assert "base64" not in blob
    assert "8080" not in blob
    assert "What happens in this clip?" in blob
    assert json.loads(vllm["metadata"])["video_bytes"] == 4096
    trace._sink = None
