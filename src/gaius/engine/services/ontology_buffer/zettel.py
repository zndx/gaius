"""Scratch zettel for an admitted observation. prev: and next: chain the notes."""

from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path

_PREV = re.compile(r"^prev:[ \t]*(.*)$", re.M)
_NEXT = re.compile(r"^next:[ \t]*(.*)$", re.M)


def latest_observation(root: Path) -> Path | None:
    files = sorted(root.glob("scratch/*/*_observation.md"))
    return files[-1] if files else None


def chain_zettel(root: Path, body: str, *, now: datetime) -> tuple[Path, str, str]:
    """Write the zettel. Return the path, the prev link, and the next link.

    The predecessor's next is filled when the session left it empty.
    """
    day = root / "scratch" / now.strftime("%Y-%m-%d")
    day.mkdir(parents=True, exist_ok=True)
    path = day / f"{now.strftime('%H%M%S')}_observation.md"
    stem = 1
    while path.exists():
        path = day / f"{now.strftime('%H%M%S')}_{stem}_observation.md"
        stem += 1
    prev = latest_observation(root)
    prev_rel = prev.relative_to(root).as_posix() if prev is not None else ""
    rel = path.relative_to(root).as_posix()
    prev_link = f"[[{prev_rel}]]" if prev_rel else ""
    path.write_text(
        f"prev: {prev_link}\nnext: \n\n{body.rstrip()}\n",
        encoding="utf-8",
    )
    if prev is not None:
        text = prev.read_text(encoding="utf-8")
        match = _NEXT.search(text)
        if match is not None and not match.group(1).strip():
            text = _NEXT.sub(f"next: [[{rel}]]", text, count=1)
            prev.write_text(text, encoding="utf-8")
    return path, prev_rel, ""


def links_of(path: Path) -> tuple[str, str]:
    text = path.read_text(encoding="utf-8")
    prev = _inner(_PREV.search(text))
    nxt = _inner(_NEXT.search(text))
    return prev, nxt


def _inner(match: re.Match[str] | None) -> str:
    if match is None:
        return ""
    raw = match.group(1).strip()
    if raw.startswith("[[") and raw.endswith("]]"):
        return raw[2:-2]
    return raw
