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
from datetime import datetime
from pathlib import Path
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
    """One IR turn: retrieve, then answer. A buffer zettel is conditional.

    prime-agent writes a scratch zettel only when the response uses a
    live buffer row, and the citation list carries that path. A response
    that does not use the buffer writes nothing.
    """
    return (
        "Answer a knowledge-base question for a federated peer.\n"
        "Use search_kb and read_kb for notes. Use search_buffer and "
        "read_buffer to read live prospects buffer rows. Those buffer "
        "tools do not write a file. A buffer row is not a citable path.\n"
        "Include a buffer row only when that row is warranted for the "
        "question. When the answer uses buffer content, write one scratch "
        "zettel with create_kb in this same turn and cite that path. The "
        "zettel is the durable reference the response carries. Do not paste "
        "the raw row into the prose.\n"
        "The zettel is markdown. Frontmatter has buffer_id (the row id), "
        "buffer: prospects, role (the row role), and source_url. The body "
        "after the frontmatter is the row text, unchanged, not a summary. "
        "Put the file under scratch/<YYYY-MM-DD>/"
        "<HHMMSS>_fmp_<role>_<short id>.md.\n"
        "When the answer does not use buffer content, do not write a zettel.\n"
        "Cite only paths under archive/, current/, or scratch/ that exist. "
        "Do not invent paths, and do not paste note bodies into the answer.\n"
        "Write the answer as prose. End with one fenced json block and "
        "nothing after it. The block is a json array of citation objects, "
        "or an object whose citations field is that array. At most 8. "
        "Each object has path, title, snippet, start, and end. start and "
        "end are character offsets of that citation in the prose.\n"
        "\n"
        f"Question:\n{query}\n"
    )


def _citation_list(value: Any) -> list[Any] | None:
    """A citation list from either shape the harness writes.

    prime-agent ends the turn with a json array of citation objects.
    An object with a citations field is the other accepted shape.
    A bare object that itself has a path is one citation.
    """
    if isinstance(value, dict):
        cites = value.get("citations")
        if isinstance(cites, list):
            return cites
        if value.get("path") or value.get("url"):
            return [value]
        return None
    if isinstance(value, list) and all(isinstance(item, dict) for item in value):
        return value
    return None


def _decode_citation_value(text: str) -> Any | None:
    """The first JSON array or object in text. An array wins over an inner object."""
    starts = [pos for pos in (text.find("["), text.find("{")) if pos >= 0]
    if not starts:
        return None
    try:
        value, _end = json.JSONDecoder().raw_decode(text[min(starts):])
    except json.JSONDecodeError:
        return None
    return value


def parse_harness_reply(raw: str) -> tuple[str, list[dict[str, Any]]]:
    """Prose before the last valid citation fence, and that fence's citations."""
    text = raw or ""
    chosen: tuple[int, list[Any]] | None = None
    for match in _FENCE_OPEN.finditer(text):
        value = _decode_citation_value(text[match.end():])
        cites = _citation_list(value)
        if cites is not None:
            chosen = (match.start(), cites)
    if chosen is not None:
        return text[: chosen[0]].strip(), chosen[1]
    stripped = text.strip()
    cites = _citation_list(_decode_citation_value(stripped))
    if cites is not None and stripped[:1] in "[{":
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


_ENDPOINT_DOWN = (
    "#EP.00000016.NOTREADY",
    "#GR.00000003.NOCAP",
    "vLLM thinking is absent",
)


def heavy_endpoint_failure(text: str) -> str:
    """Short error when the harness reply is a dead heavy endpoint.

    An empty citation list is a retrieval result. This string is the
    endpoint being stopped under the turn, and the suite stops on it.
    """
    body = text or ""
    if not any(mark in body for mark in _ENDPOINT_DOWN):
        return ""
    if "#EP.00000016.NOTREADY" in body or "vLLM thinking is absent" in body:
        return "#EP.00000016.NOTREADY heavy endpoint is not HEALTHY"
    return "#GR.00000003.NOCAP heavy endpoint is not HEALTHY"


def _pool_from_services(services: Any | None) -> Any | None:
    pool = getattr(services, "db_pool", None)
    if pool is not None:
        return pool
    cog = getattr(services, "cognition_service", None)
    return getattr(cog, "_db_pool", None) if cog is not None else None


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
        trace_surface="kb",
    )
    async with GaiusACPClient(config) as client:
        return await client.prompt(prompt)


async def collect_kb_answer(
    query: str,
    *,
    ask: Callable[[str], Awaitable[str]] | None = None,
    services: Any | None = None,
    pool: Any | None = None,
    kb_root: Path | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Brave-shaped KB answer. ``ask`` injects the harness for tests.

    One harness turn retrieves and answers. When that answer uses a live
    buffer row, the same turn writes the scratch zettel and cites it.
    The engine checks the file after the reply. It does not write the
    body, and it does not create a zettel when the response has no
    buffer content. Tests that inject ``ask`` and pass no pool stay on
    the single citation call.

    ``ACPConnectionError`` becomes an empty hit list and an honest note.
    The search RPC does not abort, and nothing falls through to another
    harness or to Engine/Complete. A missing zettel is a note, not a
    synthesized hit.
    """
    from gaius.acp.client import ACPConnectionError
    from gaius.ir.buffer_zettel import review_with_pool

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
    ask_fn = ask or _default_ask
    notes: list[str] = []
    live_pool = pool if pool is not None else _pool_from_services(services)
    root = kb_root
    if live_pool is not None and root is None:
        from gaius.engine.services.agenda_notes import kb_root_from_env

        root = kb_root_from_env()
    started = now or datetime.now()
    from gaius.acp.client import local_heavy_capability

    orch = getattr(services, "orchestrator_service", None)
    pinned = False
    if orch is not None and hasattr(orch, "pin_endpoint"):
        orch.pin_endpoint(local_heavy_capability())
        pinned = True
    try:
        try:
            raw = await ask_fn(answer_prompt(q))
        except ACPConnectionError as exc:
            out["note"] = str(exc)
            return out
    finally:
        if pinned:
            orch.unpin_endpoint(local_heavy_capability())
    failure = heavy_endpoint_failure(raw)
    if failure:
        out["answer"] = " ".join((raw or "").split())[:500]
        out["note"] = failure
        return out
    prose, citations = parse_harness_reply(raw)
    hits = map_citations(prose, citations)
    if live_pool is not None and root is not None and root.is_dir():
        try:
            hits, fragment = await review_with_pool(
                live_pool, root, hits, prose, started
            )
        except Exception as exc:
            fragment = f"buffer zettel: review failed: {exc}"
        if fragment:
            notes.append(fragment)
    out["answer"] = prose
    out["hits"] = hits
    if not hits:
        notes.append("no citations")
    out["note"] = "; ".join(note for note in notes if note)
    return out
