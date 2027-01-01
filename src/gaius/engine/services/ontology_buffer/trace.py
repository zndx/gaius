"""Resources for one Overwatch harvest consult.

The activity log, the aperture tree, and the gate modules are read a page
at a time. The consult writes a draft opening and nothing else.

Rough implementation. A near-future refinement pass will widen this
workspace so subscription Grok can fully optimize prime-agent operations
on tiered buffer understanding and ontology enhancements.
"""

from __future__ import annotations

import re
from pathlib import Path

_START = re.compile(r"^(?P<at>\d{4}-\d{2}-\d{2}T\S+)\s+(?P<kind>[A-Za-z0-9_]+):\s?(?P<rest>.*)$")
HEAD_CHARS = 160
OUTLINE_LIMIT = 40
SEARCH_LIMIT = 20
PAGE_LINES = 200
PAGE_CHARS = 12000
GATE_MODULES = frozenset({
    "alert.py",
    "cycle.py",
    "forge.py",
    "ground.py",
    "hermit.py",
    "models.py",
    "observe.py",
    "verify.py",
    "zettel.py",
})


def trace_mcp_config(cwd: str) -> dict[str, dict]:
    """Stdio MCP that only pages the forge activity log."""
    import os

    python = Path(cwd) / ".devenv" / "state" / "venv" / "bin" / "python"
    if python.is_file():
        command = str(python)
        args = ["-m", "gaius.trace_mcp"]
    else:
        command = "uv"
        args = ["run", "--no-sync", "python", "-m", "gaius.trace_mcp"]
    env = [
        {"name": key, "value": os.environ[key]}
        for key in ("PATH", "HOME", "LANG", "LD_LIBRARY_PATH", "GAIUS_KB_ROOT")
        if os.environ.get(key)
    ]
    return {"forge-trace": {"command": command, "args": args, "cwd": cwd, "env": env}}


def trace_path(root: Path) -> Path:
    return root / "current" / "aperture" / "forge" / "activity.md"


def load_events(root: Path) -> list[dict[str, str]]:
    path = trace_path(root)
    if not path.is_file():
        return []
    events: list[dict[str, str]] = []
    current: dict[str, str] | None = None
    for line in path.read_text(encoding="utf-8").splitlines():
        match = _START.match(line)
        if match:
            if current is not None:
                events.append(current)
            current = {
                "at": match.group("at"),
                "kind": match.group("kind"),
                "text": match.group("rest"),
            }
            continue
        if current is not None:
            current["text"] += "\n" + line
    if current is not None:
        events.append(current)
    return events


def outline(root: Path, limit: int = OUTLINE_LIMIT, offset: int = 0) -> dict:
    events = load_events(root)
    start = max(0, offset)
    window = events[start : start + max(1, min(limit, OUTLINE_LIMIT))]
    return {
        "events": len(events),
        "offset": start,
        "results": [
            {
                "n": start + index,
                "at": item["at"],
                "kind": item["kind"],
                "head": " ".join(item["text"].split())[:HEAD_CHARS],
            }
            for index, item in enumerate(window)
        ],
    }


def search(
    root: Path,
    query: str,
    limit: int = SEARCH_LIMIT,
    offset: int = 0,
) -> dict:
    needle = " ".join((query or "").split())
    if len(needle) < 3:
        return {"error": "query must be at least 3 characters", "results": []}
    start = max(0, offset)
    cap = max(1, min(limit, SEARCH_LIMIT))
    found = []
    seen = 0
    for index, item in enumerate(load_events(root)):
        if needle.casefold() not in item["text"].casefold():
            continue
        if seen < start:
            seen += 1
            continue
        seen += 1
        found.append({
            "n": index,
            "at": item["at"],
            "kind": item["kind"],
            "head": " ".join(item["text"].split())[:HEAD_CHARS],
        })
        if len(found) >= cap:
            break
    return {"query": needle, "offset": start, "results": found}


def read(root: Path, n: int) -> dict:
    events = load_events(root)
    if n < 0 or n >= len(events):
        return {"error": f"event {n} is outside 0..{len(events) - 1}", "text": ""}
    item = events[n]
    return {"n": n, "at": item["at"], "kind": item["kind"], "text": item["text"]}


def read_roots(repo: Path, kb: Path) -> list[Path]:
    """Directories and files the harvest judge may read."""
    candidates = (
        kb / "current" / "aperture",
        repo / "src" / "gaius" / "engine" / "services" / "ontology_buffer",
        repo / "external" / "sdg-corpora" / "ontology",
        repo / "tests" / "engine" / "test_ontology_buffer.py",
    )
    return [path for path in candidates if path.exists()]


def _page(path: Path, offset: int, limit: int) -> dict:
    lines = path.read_text(encoding="utf-8").splitlines()
    start = max(0, offset)
    window = lines[start : start + max(1, min(limit, PAGE_LINES))]
    text = "\n".join(window)
    clipped = False
    if len(text) > PAGE_CHARS:
        text = text[:PAGE_CHARS]
        clipped = True
    next_offset = start + len(window)
    return {
        "path": str(path),
        "offset": start,
        "lines": len(lines),
        "next_offset": next_offset,
        "truncated": clipped or next_offset < len(lines),
        "text": text,
    }


def _under(base: Path, path: Path) -> bool:
    resolved = path.resolve()
    root = base.resolve()
    return resolved == root or root in resolved.parents


def aperture_list(root: Path, limit: int = 200) -> dict:
    base = root / "current" / "aperture"
    if not base.is_dir():
        return {"error": "current/aperture is not a directory", "results": []}
    rows = []
    for path in sorted(item for item in base.rglob("*") if item.is_file()):
        rel = path.relative_to(base).as_posix()
        row: dict[str, object] = {"path": rel, "bytes": path.stat().st_size}
        if rel == "forge/activity.md":
            row["page"] = "trace_read"
        rows.append(row)
        if len(rows) >= max(1, min(limit, 200)):
            break
    return {"results": rows}


def aperture_read(root: Path, rel: str, offset: int = 0, limit: int = PAGE_LINES) -> dict:
    """One file under current/aperture. The activity log stays on trace_read."""
    raw = (rel or "").strip()
    if not raw or raw.startswith("/") or ".." in Path(raw).parts:
        return {"error": "path must stay under current/aperture", "text": ""}
    base = root / "current" / "aperture"
    path = base / raw
    if not _under(base, path):
        return {"error": "path must stay under current/aperture", "text": ""}
    if Path(raw).as_posix() == "forge/activity.md":
        return {"error": "forge/activity.md is paged with trace_read", "text": ""}
    if not path.is_file():
        return {"error": f"{raw} is not a file", "text": ""}
    return _page(path, offset, limit)


def gate_read(name: str, offset: int = 0, limit: int = PAGE_LINES) -> dict:
    """One ontology-buffer module. The name is a file on the allowlist."""
    base = Path(name or "").name
    if base not in GATE_MODULES or base != (name or "").strip():
        listed = ", ".join(sorted(GATE_MODULES))
        return {"error": f"gate module must be one of: {listed}", "text": ""}
    from gaius.engine.services.ontology_buffer.ground import repo_root

    path = repo_root() / "src" / "gaius" / "engine" / "services" / "ontology_buffer" / base
    if not path.is_file():
        return {"error": f"{base} is not in the tree", "text": ""}
    return _page(path, offset, limit)


def opening_view(root: Path) -> dict:
    """The code opening, and the sealed opening when one is already installed."""
    from gaius.engine.services.ontology_buffer.alert import applied_opening
    from gaius.engine.services.ontology_buffer.forge import FORGE_PROMPT

    forge = root / "current" / "aperture" / "forge"
    try:
        applied = applied_opening(forge) or ""
    except RuntimeError as exc:
        return {"error": str(exc), "code_opening": FORGE_PROMPT, "applied_opening": ""}
    return {
        "code_opening": FORGE_PROMPT,
        "applied_opening": applied,
        "applied": bool(applied),
    }


def write_opening(root: Path, text: str) -> dict:
    from gaius.engine.services.ontology_buffer.alert import store_opening_draft

    return store_opening_draft(root, text)
