"""The forge activity log as a resource. Callers page it. They do not receive it whole."""

from __future__ import annotations

import re
from pathlib import Path

_START = re.compile(r"^(?P<at>\d{4}-\d{2}-\d{2}T\S+)\s+(?P<kind>[A-Za-z0-9_]+):\s?(?P<rest>.*)$")
HEAD_CHARS = 160
OUTLINE_LIMIT = 40
SEARCH_LIMIT = 8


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


def search(root: Path, query: str, limit: int = SEARCH_LIMIT) -> dict:
    needle = " ".join((query or "").split())
    if len(needle) < 3:
        return {"error": "query must be at least 3 characters", "results": []}
    found = []
    for index, item in enumerate(load_events(root)):
        if needle.casefold() not in item["text"].casefold():
            continue
        found.append({
            "n": index,
            "at": item["at"],
            "kind": item["kind"],
            "head": " ".join(item["text"].split())[:HEAD_CHARS],
        })
        if len(found) >= max(1, min(limit, SEARCH_LIMIT)):
            break
    return {"query": needle, "results": found}


def read(root: Path, n: int) -> dict:
    events = load_events(root)
    if n < 0 or n >= len(events):
        return {"error": f"event {n} is outside 0..{len(events) - 1}", "text": ""}
    item = events[n]
    return {"n": n, "at": item["at"], "kind": item["kind"], "text": item["text"]}
