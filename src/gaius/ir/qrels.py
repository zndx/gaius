"""Judgments for the KB suite.

A file topic is relevant when a markdown note under its roots contains
the phrase. A ``.base`` blob is not a retrieval unit. A buffer topic is
relevant when a scratch note's ``buffer_id`` is the judged row. The
clocked filename is not the qrel key.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

_QRELS = Path(__file__).with_name("qrels.json")
_BUFFER_ID = re.compile(
    r"(?m)^buffer_id:\s*['\"]?([0-9a-fA-F-]{36})['\"]?\s*$"
)
_READ_CAP = 2 * 1024 * 1024


def load_topics(path: Path | None = None) -> list[dict[str, Any]]:
    data = json.loads((path or _QRELS).read_text(encoding="utf-8"))
    topics = data.get("topics")
    if not isinstance(topics, list) or not topics:
        raise ValueError("IR qrels have no topics")
    return topics


def hit_path(url: str) -> str | None:
    """KB path cited by a hit. A rustfs locator keeps the path after the bucket."""
    from gaius.engine.services.kb_answer import canonical_kb_path

    text = (url or "").strip()
    if text.startswith("rustfs://"):
        rest = text[len("rustfs://"):]
        bucket, sep, path = rest.partition("/")
        text = path if sep and bucket else ""
    return canonical_kb_path(text)


def _read_capped(path: Path) -> str:
    try:
        size = path.stat().st_size
    except OSError:
        return ""
    if size > _READ_CAP:
        return ""
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def buffer_id_of(text: str) -> str:
    match = _BUFFER_ID.search(text or "")
    return match.group(1).lower() if match else ""


def _under_root(path: str, root: str) -> bool:
    return path == root or path.startswith(root.rstrip("/") + "/")


def iter_markdown(kb_root: Path, roots: list[str]):
    for root in roots:
        base = kb_root / root
        if base.is_file() and base.suffix == ".md":
            yield base
            continue
        if not base.is_dir():
            continue
        for file in base.rglob("*.md"):
            if file.is_file():
                yield file


def matching_paths(topic: dict[str, Any], kb_root: Path) -> list[str]:
    """Relevant paths that exist now. Buffer notes appear only after a write."""
    if topic["family"] == "buffer":
        wanted = str(topic["buffer_id"]).lower()
        found: list[str] = []
        scratch = kb_root / "scratch"
        if not scratch.is_dir():
            return found
        for file in scratch.rglob("*.md"):
            if not file.is_file():
                continue
            if buffer_id_of(_read_capped(file)) == wanted:
                found.append(file.relative_to(kb_root).as_posix())
        return sorted(found)
    phrase = str(topic["contains"])
    roots = list(topic.get("roots") or [])
    found = []
    for file in iter_markdown(kb_root, roots):
        if phrase in _read_capped(file):
            found.append(file.relative_to(kb_root).as_posix())
    return sorted(found)


def count_relevant(topic: dict[str, Any], kb_root: Path) -> int:
    return len(matching_paths(topic, kb_root))


def is_relevant(topic: dict[str, Any], path: str | None, kb_root: Path) -> bool:
    if not path or not path.endswith(".md"):
        return False
    if topic["family"] == "buffer":
        if not _under_root(path, "scratch"):
            return False
        file = kb_root / path
        if not file.is_file():
            return False
        return buffer_id_of(_read_capped(file)) == str(topic["buffer_id"]).lower()
    if not any(_under_root(path, root) for root in topic.get("roots") or []):
        return False
    file = kb_root / path
    if not file.is_file():
        return False
    return str(topic["contains"]) in _read_capped(file)


def gains_for(topic: dict[str, Any], hits: list[dict[str, Any]], kb_root: Path) -> list[int]:
    """Binary gains in the order the peer returned. Unjudged hits are 0."""
    gains: list[int] = []
    for hit in hits:
        path = hit_path(str(hit.get("url") or ""))
        gains.append(1 if is_relevant(topic, path, kb_root) else 0)
    return gains


def require_file_topics(topics: list[dict[str, Any]], kb_root: Path) -> None:
    """A judged note that is not on disk fails the run before any trial."""
    missing = []
    for topic in topics:
        if topic["family"] == "buffer":
            continue
        if count_relevant(topic, kb_root) == 0:
            missing.append(topic["id"])
    if missing:
        raise RuntimeError(
            "Judged notes are missing for: "
            + ", ".join(missing)
            + ".\n  The IR suite does not substitute another document."
        )
