"""Record one prime-agent prompt as a Phoenix OpenInference trajectory.

The finished prompt is an OTLP ``ExportTraceServiceRequest``. That protobuf
is posted to the collector and landed in the Signals warehouse. A warehouse
miss raises. The collector is the live copy; the warehouse object is the
record Foundry reads later.
"""

from __future__ import annotations

import json
import logging
import os
import urllib.error
import urllib.request
from datetime import datetime, timezone
from typing import Any

log = logging.getLogger("gaius.acp.prime_trace")

GURU_NOWRITE = "#OT.00000001.NOWRITE"
GURU_NOSIGNALS = "#OT.00000004.NOSIGNALS"

_DATA_MARKERS = ("data:",)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _ns(moment: datetime) -> int:
    return int(moment.timestamp() * 1_000_000_000)


def _scrub(text: str) -> str:
    raw = text or ""
    if "base64," in raw and any(marker in raw for marker in _DATA_MARKERS):
        return "[payload omitted]"
    return raw


def _text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return _scrub(value)
    return _scrub(json.dumps(value, default=str, separators=(",", ":")))


def tool_fields(update: Any) -> dict[str, str]:
    """Name, id, input, and output from one ACP tool update."""
    content = getattr(update, "content", None) or []
    pieces: list[str] = []
    for item in content:
        block = getattr(item, "content", item)
        text = getattr(block, "text", None)
        if text:
            pieces.append(str(text))
        path = getattr(item, "path", None)
        if path:
            pieces.append(str(path))
    raw_out = getattr(update, "raw_output", None)
    output = _text(raw_out) if raw_out is not None else _scrub("\n".join(pieces))
    return {
        "id": str(getattr(update, "tool_call_id", "") or ""),
        "name": str(getattr(update, "title", "") or "tool"),
        "input": _text(getattr(update, "raw_input", None)),
        "output": output,
        "status": str(getattr(update, "status", "") or ""),
    }


def tool_line(update: Any) -> str:
    fields = tool_fields(update)
    parts = [fields["name"]]
    if fields["input"]:
        parts.append(fields["input"])
    if fields["output"]:
        parts.append(fields["output"])
    if fields["status"]:
        parts.append(fields["status"])
    return " ".join(parts)


class PrimeSessionTrace:
    """One ACP prompt. Child spans are thoughts and tool calls."""

    def __init__(self, session_id: str, surface: str):
        self.session_id = session_id or ""
        self.surface = surface or "acp"
        self.trace_id = os.urandom(16).hex()
        self.root_id = os.urandom(8).hex()
        self.prompt = ""
        self.started = _now()
        self.spans: list[dict[str, Any]] = []
        self._thought: dict[str, Any] | None = None
        self._tools: dict[str, dict[str, Any]] = {}
        self._landed = False

    def begin(self, prompt: str) -> None:
        self.prompt = prompt or ""
        self.started = _now()

    def thought(self, text: str) -> None:
        if self._thought is None:
            self._thought = self._open("prime-agent.thought", "CHAIN", text)
            return
        prior = self._thought["attributes"].get("output.value") or ""
        self._thought["attributes"]["output.value"] = prior + text
        self._thought["attributes"]["input.value"] = self._thought["attributes"]["output.value"]

    def tool(self, update: Any) -> None:
        self._close_thought()
        fields = tool_fields(update)
        key = fields["id"] or fields["name"]
        current = self._tools.get(key)
        if current is None:
            current = self._open(fields["name"], "TOOL", fields["input"])
            current["attributes"]["tool.name"] = fields["name"]
            current["attributes"]["tool.id"] = fields["id"]
            if fields["input"]:
                current["attributes"]["tool.parameters"] = fields["input"]
            self._tools[key] = current
        if fields["input"]:
            current["attributes"]["input.value"] = fields["input"]
            current["attributes"]["tool.parameters"] = fields["input"]
        if fields["output"]:
            current["attributes"]["output.value"] = fields["output"]
        if fields["status"] in {"completed", "failed"}:
            current["status_code"] = "ERROR" if fields["status"] == "failed" else "OK"
            self._close(current)
            self._tools.pop(key, None)

    def finish(self, output: str, status: str, message: str = "") -> str:
        if self._landed:
            return ""
        self._close_thought()
        for tool in list(self._tools.values()):
            if tool.get("status_code") != "ERROR":
                tool["status_code"] = "ERROR"
                tool["status_message"] = "tool call did not finish"
            self._close(tool)
        self._tools.clear()
        ended = _now()
        root = {
            "trace_id": self.trace_id,
            "span_id": self.root_id,
            "parent_id": "",
            "name": "prime-agent",
            "span_kind": "AGENT",
            "start_ns": _ns(self.started),
            "end_ns": _ns(ended),
            "status_code": "ERROR" if status == "ERROR" else "OK",
            "status_message": message,
            "attributes": self._attrs(
                "AGENT",
                input_value=self.prompt,
                output_value=output or "",
            ),
        }
        root["attributes"]["agent.name"] = "prime-agent"
        spans = [root, *self.spans]
        uri = self._land(spans, ended, root["status_code"])
        self._landed = True
        return uri

    def _attrs(self, kind: str, *, input_value: str, output_value: str) -> dict[str, str]:
        return {
            "openinference.span.kind": kind,
            "session.id": self.session_id,
            "input.value": _scrub(input_value),
            "input.mime_type": "text/plain",
            "output.value": _scrub(output_value),
            "output.mime_type": "text/plain",
            "metadata": json.dumps(
                {"surface": self.surface, "agent": "prime-agent"},
                separators=(",", ":"),
            ),
        }

    def _open(self, name: str, kind: str, text: str) -> dict[str, Any]:
        started = _now()
        return {
            "trace_id": self.trace_id,
            "span_id": os.urandom(8).hex(),
            "parent_id": self.root_id,
            "name": name,
            "span_kind": kind,
            "start_ns": _ns(started),
            "end_ns": _ns(started),
            "status_code": "OK",
            "status_message": "",
            "attributes": self._attrs(kind, input_value=text, output_value=text),
        }

    def _close(self, span: dict[str, Any]) -> None:
        span["end_ns"] = _ns(_now())
        self.spans.append(span)

    def _close_thought(self) -> None:
        if self._thought is None:
            return
        self._close(self._thought)
        self._thought = None

    def _land(self, spans: list[dict[str, Any]], ended: datetime, status: str) -> str:
        self._ensure_signals()
        from signals.ops.prime_trace import index_row, land, object_uri

        row = index_row(
            trace_id=self.trace_id,
            session_id=self.session_id,
            surface=self.surface,
            span_count=len(spans),
            start=self.started,
            end=ended,
            status_code=status,
            s3_uri=object_uri(self.trace_id),
        )
        try:
            uri = land(spans, row)
        except Exception as exc:
            raise RuntimeError(
                f"{GURU_NOWRITE} prime-agent trajectory was not landed: {exc}"
            ) from exc
        if not os.environ.get("PYTEST_CURRENT_TEST"):
            self._emit(spans)
        return uri

    def _emit(self, spans: list[dict[str, Any]]) -> None:
        """Post the same protobuf the warehouse stored. A collector miss is logged."""
        from signals.ops.prime_trace import encode_request

        endpoint = (os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT") or "http://localhost:4337").rstrip("/")
        # The devenv collector speaks OTLP/HTTP on 4338. Phoenix reads this protobuf.
        http = endpoint.replace(":4337", ":4338")
        if not http.endswith("/v1/traces"):
            http = http + "/v1/traces"
        payload = encode_request(spans)
        request = urllib.request.Request(
            http,
            data=payload,
            method="POST",
            headers={"Content-Type": "application/x-protobuf"},
        )
        try:
            with urllib.request.urlopen(request, timeout=10) as response:
                if response.status >= 300:
                    log.warning("prime trace collector HTTP %s", response.status)
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            log.warning("prime trace collector did not accept the protobuf: %s", exc)

    def _ensure_signals(self) -> None:
        import sys

        root = (os.environ.get("SIGNALS_ROOT") or "").strip()
        if not root:
            raise RuntimeError(
                f"{GURU_NOSIGNALS} SIGNALS_ROOT is unset; the prime-agent trajectory has nowhere to land"
            )
        src = os.path.join(root, "src")
        if src not in sys.path:
            sys.path.insert(0, src)
