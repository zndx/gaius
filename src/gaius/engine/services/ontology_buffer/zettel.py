"""One scratch zettel per harvest cycle, in the thoughts-cycle multi-entry form."""

from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path
from typing import Any

_PREV = re.compile(r"^prev:[ \t]*(.*)$", re.M)
_NEXT = re.compile(r"^next:[ \t]*(.*)$", re.M)
_NOTE = re.compile(r"^\d{6}(?:_\d+)?_observations_cycle\.md$")
_FOOTER = "*This note is part of the knowledge base. Edit, link, or dismiss as you wish.*"


def latest_observation(root: Path) -> Path | None:
    """The newest harvest zettel. Cognition notes that merely end in _observation.md are not in this chain."""
    files = [
        path
        for path in root.glob("scratch/*/*_observations_cycle.md")
        if _NOTE.match(path.name) and _PREV.search(path.read_text(encoding="utf-8"))
    ]
    files.sort()
    return files[-1] if files else None


def chain_zettel(
    root: Path,
    entries: list[dict[str, Any]] | str,
    *,
    now: datetime,
) -> tuple[Path, str, str]:
    """Write one note for the cycle. Return the path, the prev link, and the next link.

    Several observations are sections of that one note, the way a cognition
    cycle files every thought under one heading sequence. The predecessor's
    next is filled when it is empty.
    """
    items = _entries(entries)
    day = root / "scratch" / now.strftime("%Y-%m-%d")
    day.mkdir(parents=True, exist_ok=True)
    path = day / f"{now.strftime('%H%M%S')}_observations_cycle.md"
    stem = 1
    while path.exists():
        path = day / f"{now.strftime('%H%M%S')}_{stem}_observations_cycle.md"
        stem += 1
    prev = latest_observation(root)
    prev_rel = prev.relative_to(root).as_posix() if prev is not None else ""
    rel = path.relative_to(root).as_posix()
    prev_link = f"[[{prev_rel}]]" if prev_rel else ""
    path.write_text(_document(items, prev_link, now), encoding="utf-8")
    if prev is not None:
        text = prev.read_text(encoding="utf-8")
        match = _NEXT.search(text)
        if match is not None and not match.group(1).strip():
            text = _NEXT.sub(f"next: [[{rel}]]", text, count=1)
            prev.write_text(text, encoding="utf-8")
    return path, prev_rel, ""


def _entries(entries: list[dict[str, Any]] | str) -> list[dict[str, Any]]:
    if isinstance(entries, str):
        prose = entries.strip()
        return [{"title": _title(prose), "prose": prose, "salience": None, "kind": "observation"}]
    if not entries:
        raise RuntimeError("an observation zettel needs at least one entry")
    return list(entries)


def _title(prose: str) -> str:
    first = prose.strip().split("\n", 1)[0].strip().lstrip("#").strip()
    return first[:80] or "Observation"


def _document(items: list[dict[str, Any]], prev_link: str, now: datetime) -> str:
    lines = [
        "[[current/aperture]]",
        f"prev: {prev_link}",
        "next:",
        "",
        f"# Observations Cycle - {now.strftime('%H:%M:%S')}",
        "",
        "---",
        f"created: {now.isoformat()}",
        f"observations: {len(items)}",
        "ontology: external/sdg-corpora/ontology/sdg-ontology.owl",
        "extensions: external/sdg-corpora/ontology/extensions",
        "---",
        "",
    ]
    for index, item in enumerate(items, start=1):
        kind = item.get("kind") or "observation"
        score = item.get("salience")
        marker = f"**Type:** {kind}"
        if score is not None:
            marker += f" | **Salience:** {float(score):.2f}"
        lines.extend([
            f"## {index}. {item.get('title') or _title(str(item.get('prose') or ''))}",
            "",
            marker,
            "",
            str(item.get("prose") or "").rstrip(),
            "",
        ])
    lines.extend(["---", "", _FOOTER, ""])
    return "\n".join(lines)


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
