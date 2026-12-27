"""stream=answer: an ACP harness over the KB.

The engine spawns the harness and maps the paths it cites. This module
does not call Engine/Complete, and it does not name the resident weight.
The harness thinks through whatever capability the facade advertises.

A citation that fits stays a KB path. NOTE inlines that file. A note
larger than ``INLINE_NOTE_BYTES`` on a rustfs backend is a
``rustfs://bucket/path`` locator instead. The filesystem backend has no
second copy, so the path stays and NOTE still inlines the body.
"""
from __future__ import annotations

import json
import os
import re
from collections.abc import Awaitable, Callable
from typing import Any

INLINE_NOTE_BYTES = 48 * 1024
_KB_ROOTS = ("archive", "current", "scratch")
_FENCE_OPEN = re.compile(r"```(?:json)?\s*", re.IGNORECASE)


def rustfs_locator(path: str, nbytes: int) -> str:
    """Resource id for a note.

    ``rustfs://`` only when the live backend is rustfs and the body is
    over the inline cap. Otherwise the id is the KB path.
    """
    backend = os.environ.get("GAIUS_KB_BACKEND", "filesystem").strip().lower()
    if backend != "rustfs" or nbytes <= INLINE_NOTE_BYTES:
        return path
    bucket = os.environ.get("GAIUS_KB_BUCKET", "").strip() or "zndx-gaius"
    return f"rustfs://{bucket}/{path.lstrip('/')}"


def split_note_body(path: str, body: str, links: list[str]) -> tuple[str, list[str]]:
    """Inline a fitting note. Point an oversized rustfs note at the object."""
    locator = rustfs_locator(path, len((body or "").encode("utf-8")))
    if not locator.startswith("rustfs://"):
        return body, list(links)
    out = list(links)
    if locator not in out:
        out.append(locator)
    return "", out


def canonical_kb_path(raw: str) -> str | None:
    """A relative KB path under archive, current, or scratch. No traversal."""
    text = (raw or "").strip().replace("\\", "/")
    if not text or "://" in text or text.startswith("/") or "\x00" in text:
        return None
    parts = [part for part in text.split("/") if part and part != "."]
    if not parts or ".." in parts or parts[0] not in _KB_ROOTS:
        return None
    return "/".join(parts)


def _clip(text: str, n: int = 280) -> str:
    folded = " ".join((text or "").split())
    if len(folded) <= n:
        return folded
    return folded[: n - 1].rstrip() + "…"


def _load_note(path: str) -> tuple[str, str] | None:
    """Title and body for a KB path. Missing page → None (drop the citation)."""
    from gaius.engine.services.agenda_notes import kb_root_from_env
    from gaius.engine.services.summary_lineup import SummaryLineupError, get_note

    try:
        note = get_note(kb_root_from_env(), path)
    except (SummaryLineupError, OSError):
        return None
    return note.title or "", note.body or ""


def answer_prompt(query: str) -> str:
    """Instructions for the harness. Tools, then prose, then a citation fence."""
    return (
        "Answer a knowledge-base question for a federated peer.\n"
        "Use the gaius MCP tools search_kb and read_kb. Cite only paths "
        "those tools return under archive/, current/, or scratch/.\n"
        "Do not invent paths, and do not paste note bodies into the answer.\n"
        "Write the answer as prose. End with one fenced json block and "
        "nothing after it. At most 8 citations. Each object has path, title, "
        "snippet, start, and end. start and end are character offsets of "
        "that citation in the prose.\n"
        "\n"
        f"Question:\n{query}\n"
    )


def parse_harness_reply(raw: str) -> tuple[str, list[dict[str, Any]]]:
    """Prose before the last valid citation fence, and that fence's citations."""
    text = raw or ""
    chosen: tuple[int, list[dict[str, Any]]] | None = None
    for match in _FENCE_OPEN.finditer(text):
        rest = text[match.end():]
        brace = rest.find("{")
        if brace < 0:
            continue
        try:
            obj, _end = json.JSONDecoder().raw_decode(rest[brace:])
        except json.JSONDecodeError:
            continue
        cites = obj.get("citations") if isinstance(obj, dict) else None
        if isinstance(cites, list):
            chosen = (match.start(), cites)
    if chosen is not None:
        return text[: chosen[0]].strip(), chosen[1]
    stripped = text.strip()
    if stripped.startswith("{"):
        try:
            obj = json.loads(stripped)
        except json.JSONDecodeError:
            obj = None
        cites = obj.get("citations") if isinstance(obj, dict) else None
        if isinstance(cites, list):
            return "", cites
    return stripped, []


def _span(item: dict[str, Any], prose_len: int) -> tuple[int, int]:
    try:
        start = int(item.get("start", item.get("start_index", 0)) or 0)
        end = int(item.get("end", item.get("end_index", 0)) or 0)
    except (TypeError, ValueError):
        return 0, 0
    if start < 0 or end < start or end > prose_len:
        return 0, 0
    if start == 0 and end == 0:
        return 0, 0
    return start, end


def map_citations(prose: str, citations: list[Any]) -> list[dict[str, Any]]:
    """Cited KB paths that exist. Invalid or missing paths are dropped."""
    hits: list[dict[str, Any]] = []
    for item in citations:
        if len(hits) >= 8:
            break
        if not isinstance(item, dict):
            continue
        path = canonical_kb_path(str(item.get("path") or item.get("url") or ""))
        if path is None:
            continue
        loaded = _load_note(path)
        if loaded is None:
            continue
        title, body = loaded
        start, end = _span(item, len(prose))
        snippet = _clip(str(item.get("snippet") or ""))
        if not snippet and end > start:
            snippet = _clip(prose[start:end])
        hits.append(
            {
                "title": str(item.get("title") or title or path.rsplit("/", 1)[-1]),
                "url": rustfs_locator(path, len(body.encode("utf-8"))),
                "snippet": snippet,
                "source": "kb",
                "score": 1.0,
                "start_index": start,
                "end_index": end,
            }
        )
    return hits


async def _default_ask(prompt: str) -> str:
    """Spawn the configured search harness. Prompt timeout stays unset.

    The peer's gRPC deadline is the outer net. A flat read deadline here
    would cut a reasoning session.
    """
    from gaius.acp.client import ACPConfig, GaiusACPClient, search_harness_key

    config = ACPConfig(
        agent=search_harness_key(),
        include_gaius_mcp=True,
        prompt_timeout=None,
    )
    async with GaiusACPClient(config) as client:
        return await client.prompt(prompt)


async def collect_kb_answer(
    query: str,
    *,
    ask: Callable[[str], Awaitable[str]] | None = None,
) -> dict[str, Any]:
    """Brave-shaped KB answer. ``ask`` injects the harness for tests.

    ``ACPConnectionError`` becomes an empty hit list and an honest note.
    The search RPC does not abort, and nothing falls through to another
    harness or to Engine/Complete.
    """
    from gaius.acp.client import ACPConnectionError

    q = " ".join((query or "").split())
    out: dict[str, Any] = {
        "project": "gaius",
        "query": q,
        "stream": "answer",
        "hits": [],
        "note": "",
        "answer": "",
    }
    if not q:
        out["note"] = "empty query"
        return out
    try:
        raw = await (ask or _default_ask)(answer_prompt(q))
    except ACPConnectionError as exc:
        out["note"] = str(exc)
        return out
    prose, citations = parse_harness_reply(raw)
    hits = map_citations(prose, citations)
    out["answer"] = prose
    out["hits"] = hits
    if not hits:
        out["note"] = "no citations"
    return out
