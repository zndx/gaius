"""Record the Gaius half of an inference call as OpenInference spans.

``inference.generate`` is the handler. ``inference.vllm`` is the private
model read. Both are children of the Signals ``inference.forward`` span
when that call sent a traceparent. Video bytes and the model URL are not
stored. The warehouse write is queued, not awaited, so it does not sit on
the token stream.
"""

from __future__ import annotations

import json
import logging
import os
import sys
from datetime import datetime, timezone
from typing import Any

log = logging.getLogger("gaius.engine.inference_trace")

GURU_NOWRITE = "#OT.00000001.NOWRITE"
_sink: list[dict[str, Any]] | None = None


def traceparent_of(context) -> str:
    metadata = getattr(context, "invocation_metadata", None)
    if metadata is None:
        return ""
    items = metadata() if callable(metadata) else metadata
    for item in items or []:
        key = getattr(item, "key", None)
        if key is None and isinstance(item, tuple):
            key, value = item[0], item[1]
        else:
            value = getattr(item, "value", "")
        if key == "traceparent":
            return str(value or "")
    return ""


def _ensure_signals() -> None:
    root = (os.environ.get("SIGNALS_ROOT") or "").strip()
    if not root:
        raise RuntimeError(f"{GURU_NOWRITE} SIGNALS_ROOT is unset")
    src = os.path.join(root, "src")
    if src not in sys.path:
        sys.path.insert(0, src)


def redacted_messages(messages: list[dict[str, Any]], *, video_bytes: int) -> list[dict[str, str]]:
    """Text roles only. A video part becomes a byte count, never a data URL."""
    _ensure_signals()
    from signals.ops.inference_trace import message

    out: list[dict[str, str]] = []
    for item in messages or []:
        role = str(item.get("role") or "user")
        content = item.get("content")
        if isinstance(content, list):
            texts = [
                str(part.get("text") or "")
                for part in content
                if isinstance(part, dict) and part.get("type") == "text"
            ]
            text = "\n".join(piece for piece in texts if piece)
        else:
            text = str(content or "")
        out.append(message(role, text))
    if video_bytes and out:
        note = out[-1]["message.content"]
        suffix = f"[video {video_bytes} bytes]"
        out[-1] = message(out[-1]["message.role"], f"{note}\n{suffix}".strip())
    elif video_bytes:
        out.append(message("user", f"[video {video_bytes} bytes]"))
    return out


def record_generation(
    *,
    parent_header: str,
    capability: str,
    model: str,
    prompt: str,
    video_bytes: int,
    video_mime: str,
    completion: str,
    reasoning: str,
    finish: str,
    prompt_tokens: int,
    completion_tokens: int,
    invocation: dict[str, Any],
    started: datetime,
    vllm_started: datetime | None,
    vllm_ended: datetime | None,
    ended: datetime,
    status: str,
    status_message: str = "",
) -> None:
    """Queue the generate span and, when the model was called, the LLM span."""
    try:
        _submit(
            _rows(
                parent_header=parent_header,
                capability=capability,
                model=model,
                prompt=prompt,
                video_bytes=video_bytes,
                video_mime=video_mime,
                completion=completion,
                reasoning=reasoning,
                finish=finish,
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                invocation=invocation,
                started=started,
                vllm_started=vllm_started,
                vllm_ended=vllm_ended,
                ended=ended,
                status=status,
                status_message=status_message,
            )
        )
    except Exception as exc:  # noqa: BLE001 — tracing must not replace the model error
        log.error("%s %s", GURU_NOWRITE, exc)


def _rows(**kwargs: Any) -> list[dict[str, Any]]:
    _ensure_signals()
    from signals.ops.inference_trace import (
        make_span,
        message,
        new_span_id,
        new_trace_id,
        parse_traceparent,
    )

    parent = parse_traceparent(str(kwargs["parent_header"] or ""))
    if parent is None:
        trace_id, parent_id = new_trace_id(), ""
    else:
        trace_id, parent_id = parent
    generate_id = new_span_id()
    messages = redacted_messages(
        [{"role": "user", "content": kwargs["prompt"]}],
        video_bytes=int(kwargs["video_bytes"] or 0),
    )
    output = kwargs["completion"] or ""
    mime = "text/plain"
    if kwargs["reasoning"]:
        output = json.dumps(
            {"completion": kwargs["completion"] or "", "reasoning": kwargs["reasoning"]},
            separators=(",", ":"),
        )
        mime = "application/json"
    meta = {
        "capability": kwargs["capability"],
        "service": "gaius",
        "video_bytes": int(kwargs["video_bytes"] or 0),
        "video_mime": kwargs["video_mime"] or "",
        "reasoning_chars": len(kwargs["reasoning"] or ""),
    }
    common = dict(
        trace_id=trace_id,
        status_code=kwargs["status"],
        status_message=kwargs["status_message"],
        input_value=kwargs["prompt"] or "",
        input_mime_type="text/plain",
        output_value=output,
        output_mime_type=mime,
        llm_model_name=kwargs["model"] or "",
        llm_finish_reason=kwargs["finish"] or "",
        prompt_tokens=int(kwargs["prompt_tokens"] or 0),
        completion_tokens=int(kwargs["completion_tokens"] or 0),
        input_messages=messages,
        output_messages=[message("assistant", kwargs["completion"] or "")] if output else [],
        metadata=meta,
    )
    rows = [
        make_span(
            span_id=generate_id,
            parent_id=parent_id,
            name="inference.generate",
            span_kind="CHAIN",
            start=kwargs["started"],
            end=kwargs["ended"],
            invocation=kwargs["invocation"],
            **common,
        )
    ]
    if kwargs["vllm_started"] is not None:
        vllm_end = kwargs["vllm_ended"] or kwargs["ended"]
        rows.append(
            make_span(
                span_id=new_span_id(),
                parent_id=generate_id,
                name="inference.vllm",
                span_kind="LLM",
                start=kwargs["vllm_started"],
                end=vllm_end,
                llm_system="vllm",
                llm_provider="vllm",
                invocation=kwargs["invocation"],
                **common,
            )
        )
    return rows


def _submit(rows: list[dict[str, Any]]) -> None:
    if os.environ.get("PYTEST_CURRENT_TEST"):
        if _sink is not None:
            _sink.extend(rows)
        return
    _ensure_signals()
    from signals.ops.inference_trace import submit_spans

    submit_spans(rows)
