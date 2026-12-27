"""What an answer trial did besides the ranking.

nDCG stays the score. These factors say whether the harness parsed a
citation fence, whether the snippet is actually in the note, and which
RLM tools the session named. A missing transcript is unknown, not a
zero count.
"""
from __future__ import annotations

import re
from pathlib import Path

TOOL_NAMES = (
    "search_kb",
    "read_kb",
    "search_buffer",
    "read_buffer",
    "create_kb",
    "update_kb",
    "rlm.bash",
    "rlm.spawn",
    "rlm.host_request",
)
_TEXT_SUFFIXES = {".json", ".jsonl", ".md", ".txt", ".log", ".toml"}
_READ_CAP = 2 * 1024 * 1024


def tool_counts(text: str) -> dict[str, int]:
    return {name: len(re.findall(re.escape(name), text)) for name in TOOL_NAMES}


def _session_files(home: Path, since: float) -> list[Path]:
    root = home / "sessions"
    if not root.is_dir():
        return []
    found: list[Path] = []
    for path in root.rglob("*"):
        if not path.is_file():
            continue
        try:
            stat = path.stat()
        except OSError:
            continue
        if stat.st_mtime + 1 < since or stat.st_size > _READ_CAP:
            continue
        found.append(path)
    return sorted(found)


def _read_text(path: Path) -> str:
    try:
        raw = path.read_bytes()
    except OSError:
        return ""
    if b"\x00" in raw[:1024]:
        return ""
    if path.suffix.lower() not in _TEXT_SUFFIXES and path.suffix:
        return ""
    return raw.decode("utf-8", errors="replace")


def live_prime_agent_pids() -> list[int]:
    """ACP prime-agent processes still running after the trial returned."""
    proc = Path("/proc")
    if not proc.is_dir():
        return []
    pids: list[int] = []
    for entry in proc.iterdir():
        if not entry.name.isdigit():
            continue
        try:
            cmd = (entry / "cmdline").read_bytes().replace(b"\x00", b" ")
        except OSError:
            continue
        text = cmd.decode("utf-8", errors="ignore")
        if "prime-agent" in text and "--mode acp" in text:
            pids.append(int(entry.name))
    return sorted(pids)


def citation_rows(
    hits: list[dict],
    kb_root: Path,
    relevant,
) -> list[dict]:
    """Per hit: judged or not, snippet support, and the character span."""
    from gaius.ir.qrels import hit_path

    rows = []
    for hit in hits:
        path = hit_path(str(hit.get("url") or ""))
        snippet = str(hit.get("snippet") or "")
        needle = snippet.replace("…", "").replace("...", "").strip()
        supported = False
        if path and needle:
            file = kb_root / path
            if file.is_file():
                try:
                    body = file.read_text(encoding="utf-8", errors="replace")
                except OSError:
                    body = ""
                supported = needle in body
        rows.append(
            {
                "path": path or "",
                "relevant": bool(path and relevant(path)),
                "snippet_supported": supported,
                "start_index": int(hit.get("start_index") or 0),
                "end_index": int(hit.get("end_index") or 0),
            }
        )
    return rows


def collect_factors(
    home: Path,
    since: float,
    *,
    hits: list[dict],
    kb_root: Path,
    relevant,
    wall_s: float,
) -> dict:
    files = _session_files(home, since)
    blob = "\n".join(_read_text(path) for path in files)
    daemon = home / "daemon.sock"
    factors: dict = {
        "wall_s": round(wall_s, 3),
        "transcripts": len(files),
        "transcript_bytes": sum(path.stat().st_size for path in files),
        "tools": tool_counts(blob) if files else None,
        "citation_fence_in_transcript": "citations" in blob if files else None,
        "citations": citation_rows(hits, kb_root, relevant),
        "daemon_socket": daemon.exists(),
        "prime_agent_pids": live_prime_agent_pids(),
    }
    return factors
