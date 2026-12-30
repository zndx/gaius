"""Clipstral over the vLLM processes the engine already started.

The CLI and a remote peer both call this module. It does not load weights
and it does not choose a GPU. The RUNNING activity assigned the devices;
the engine started one Clipstral process on each of them.
"""

from __future__ import annotations

import base64
import json
import urllib.error
import urllib.request
from typing import Any

from gaius.engine.embeddings.clipstral import EMBEDDING_DIM, GURU_NOCARD, MODEL_ID

GURU_NOENDPOINT = "#EM.00000007.NOENDPOINT"


def embed_endpoints() -> list[str]:
    """Base URLs of healthy vLLM embed servers in this engine process."""
    from gaius.engine.backends.vllm_controller import ProcessStatus
    from gaius.engine.services.orchestrator_service import get_orchestrator_service

    orch = get_orchestrator_service()
    controller = getattr(orch, "_vllm", None)
    processes = getattr(controller, "_processes", {}) if controller is not None else {}
    urls: list[str] = []
    for proc in processes.values():
        if getattr(proc, "task", "") != "embed":
            continue
        if proc.status not in (ProcessStatus.HEALTHY, ProcessStatus.STARTING):
            continue
        urls.append(proc.base_url)
    return urls


def _post_embedding(base_url: str, body: dict[str, Any]) -> list[float]:
    payload = json.dumps(body).encode("utf-8")
    request = urllib.request.Request(
        base_url.rstrip("/") + "/embeddings",
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=120) as response:
            parsed = json.loads(response.read().decode("utf-8"))
    except urllib.error.URLError as exc:
        raise RuntimeError(
            f"{GURU_NOENDPOINT} vLLM embed at {base_url} failed: {exc}"
        ) from exc
    try:
        vector = parsed["data"][0]["embedding"]
    except (KeyError, IndexError, TypeError) as exc:
        raise RuntimeError(
            f"{GURU_NOENDPOINT} vLLM embed at {base_url} returned no vector."
        ) from exc
    if len(vector) != EMBEDDING_DIM:
        raise RuntimeError(
            f"{GURU_NOENDPOINT} vLLM embed returned {len(vector)} dims, "
            f"expected {EMBEDDING_DIM}."
        )
    return [float(item) for item in vector]


def _one_endpoint() -> str:
    urls = embed_endpoints()
    if not urls:
        raise RuntimeError(
            f"{GURU_NOCARD} no vLLM embed server is running. "
            "Clipstral loads only when the activity has started it on the engine."
        )
    return urls[0]


def endpoint_base_url(endpoint: dict[str, Any] | None) -> str | None:
    """OpenAI base URL of the replica ModelReady already selected."""
    port = endpoint.get("port") if isinstance(endpoint, dict) else None
    if not port:
        return None
    return f"http://127.0.0.1:{int(port)}/v1"


def embed_frames(frames: list[bytes], *, base_url: str | None = None) -> list[float]:
    """One vector for these PNG frames, from the assigned embed server."""
    if not frames:
        raise RuntimeError(f"{GURU_NOCARD} a clip embedding needs frames.")
    parts = []
    for blob in frames:
        encoded = base64.b64encode(blob).decode("ascii")
        parts.append(
            {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{encoded}"}}
        )
    return _post_embedding(
        base_url or _one_endpoint(),
        {
            "model": MODEL_ID,
            "messages": [{"role": "user", "content": parts}],
        },
    )


def embed_text(text: str, *, base_url: str | None = None) -> list[float]:
    """One vector for this text, from the same embed server as the clips."""
    query = (text or "").strip()
    if not query:
        raise RuntimeError(f"{GURU_NOCARD} a text embedding needs text.")
    return _post_embedding(
        base_url or _one_endpoint(),
        {"model": MODEL_ID, "input": query},
    )


def run_video_command(args: str) -> dict[str, Any]:
    """``status``, ``index <path>``, or ``search <text>``. Same path as /video."""
    from gaius.search.video_index import index_status, index_video, search_videos

    parts = (args or "").split(maxsplit=1)
    sub = parts[0].lower() if parts else "status"
    rest = parts[1].strip() if len(parts) > 1 else ""
    if sub == "status":
        found = embed_endpoints()
        status = index_status()
        status["embed_endpoints"] = found
        status["message"] = "video index"
        return status
    if sub == "index":
        if not rest:
            raise RuntimeError("usage: video index <path>")
        result = index_video(rest)
        result["message"] = f"indexed {result.get('clips', 0)} clips"
        return result
    if sub == "search":
        if not rest:
            raise RuntimeError("usage: video search <text>")
        return {"hits": search_videos(rest), "message": "video search"}
    raise RuntimeError("usage: video status | video index <path> | video search <text>")
