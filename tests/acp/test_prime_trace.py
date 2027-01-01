"""A prime-agent prompt becomes a Phoenix OTLP trajectory."""

from __future__ import annotations

from types import SimpleNamespace

import pytest


def test_a_prompt_lands_agent_thought_and_tool_spans(monkeypatch) -> None:
    monkeypatch.setenv("SIGNALS_ROOT", "/home/rch/local/src/wxs/signals")
    monkeypatch.setenv("PYTEST_CURRENT_TEST", "test_a_prompt_lands")
    import sys

    sys.path.insert(0, "/home/rch/local/src/wxs/signals/src")
    from signals.ops import prime_trace
    from signals.ops.prime_trace import read_parquet

    sink: list[dict] = []
    prime_trace._test_sink = sink
    from gaius.acp.prime_trace import PrimeSessionTrace

    trace = PrimeSessionTrace("sess-forge", "forge")
    trace.begin("judge the prospects slice")
    trace.thought("the farmland row changes what the schema attends")
    trace.tool(SimpleNamespace(
        tool_call_id="call-1",
        title="list_buffer",
        raw_input={"buffer": "prospects"},
        raw_output=None,
        content=None,
        status="in_progress",
    ))
    trace.tool(SimpleNamespace(
        tool_call_id="call-1",
        title="list_buffer",
        raw_input=None,
        raw_output={"ids": ["farm"]},
        content=None,
        status="completed",
    ))
    uri = trace.finish("one observation", "OK")
    assert uri.endswith("/trace.parquet")
    assert len(sink) == 1
    row = sink[0]["row"]
    assert row["session_id"] == "sess-forge"
    assert row["surface"] == "forge"
    assert row["span_count"] == 3
    stored = read_parquet(sink[0]["payload"])
    spans = stored["resource_spans"][0]["scope_spans"][0]["spans"]
    kinds = []
    for span in spans:
        attrs = {item["key"]: item["value"]["string_value"] for item in span["attributes"]}
        kinds.append(attrs["openinference.span.kind"])
        assert attrs["session.id"] == "sess-forge"
    assert kinds == ["AGENT", "CHAIN", "TOOL"]
    tool = {item["key"]: item["value"]["string_value"] for item in spans[2]["attributes"]}
    assert tool["tool.name"] == "list_buffer"
    assert "farm" in tool["output.value"]
    assert spans[1]["parent_span_id"] == spans[0]["span_id"]
    prime_trace._test_sink = None


def test_a_missing_signals_root_does_not_drop_the_trajectory(monkeypatch) -> None:
    monkeypatch.delenv("SIGNALS_ROOT", raising=False)
    from gaius.acp.prime_trace import PrimeSessionTrace

    trace = PrimeSessionTrace("sess", "acp")
    trace.begin("hello")
    with pytest.raises(RuntimeError, match="NOSIGNALS"):
        trace.finish("world", "OK")
