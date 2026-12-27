"""Check a scratch zettel that prime-agent wrote for a buffer row.

prime-agent writes the note only when its IR response uses that row.
The response then cites the path. This module checks the file afterwards
and records the ledger. It does not write the note body, and it does not
create a note before the response exists.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

MIN_QUERY_CHARS = 12
QUOTE_CHARS = 80
LEDGER_NAME = ".buffer-zettels.json"
GURU_NOZETTEL = "#IR.00000001.NOZETTEL"
GURU_UNWARRANTED = "#IR.00000002.UNWARRANTED"

_SELECT_ID = """
SELECT id::text AS id, role, content, source_url
  FROM buffer_entries
 WHERE buffer = 'prospects'
   AND compacted_at IS NULL
   AND id = $1::uuid
"""

_SELECT_QUOTED = """
SELECT id::text AS id, role, content, source_url
  FROM buffer_entries
 WHERE buffer = 'prospects'
   AND compacted_at IS NULL
   AND length(content) >= 80
   AND strpos($1, left(content, 80)) > 0
 LIMIT 3
"""


def like_literal(text: str) -> str:
    """A literal substring for ILIKE ... ESCAPE '\\'."""
    return (
        text.replace("\\", "\\\\")
        .replace("%", "\\%")
        .replace("_", "\\_")
    )


@dataclass(frozen=True)
class BufferMatch:
    id: str
    role: str
    content: str
    source_url: str


def markers(buffer_id: str) -> tuple[str, str]:
    token = buffer_id.replace("-", "")
    return (
        f"----- BEGIN GAIUS BUFFER NOTE {token} -----",
        f"----- END GAIUS BUFFER NOTE {token} -----",
    )


def render_note(match: BufferMatch) -> str:
    """Exact bytes the harness is asked to write. The body is the row text."""
    title = " ".join(match.content.split())[:80] or f"FMP {match.role}"
    return (
        "---\n"
        f"title: {json.dumps(title)}\n"
        f"buffer_id: {json.dumps(match.id)}\n"
        "buffer: prospects\n"
        f"role: {json.dumps(match.role)}\n"
        f"source_url: {json.dumps(match.source_url or '')}\n"
        "---\n"
        "\n"
        f"{match.content}"
    )


def write_prompt(abs_path: str, rel_path: str, match: BufferMatch, document: str) -> str:
    """Byte picture ``file_matches`` expects. The answer path does not send it.

    prime-agent writes this shape itself, from ``read_buffer``, and only
    when the IR response uses the row.
    """
    begin, end = markers(match.id)
    return (
        "Write one scratch zettel from a live buffer row.\n"
        "Create the file with your tools. The bytes between the marker "
        "lines are the file, exactly. The marker lines are not part of "
        "the file.\n"
        f"Absolute path: {abs_path}\n"
        f"Knowledge-base path: {rel_path}\n"
        "Do not summarize the body. Do not drop the role. "
        "Do not choose a different path.\n"
        f"{begin}\n"
        f"{document}\n"
        f"{end}\n"
        "Stop when that file exists.\n"
    )


def _body_after_frontmatter(text: str) -> str:
    if text.startswith("---"):
        end = text.find("\n---", 3)
        if end != -1:
            return text[end + 4 :]
    return text


def file_matches(text: str, match: BufferMatch) -> bool:
    """Frontmatter carries the row, and the body still has the row text.

    The title may repeat the opening words. That does not count as the body.
    """
    ident = re.compile(
        rf"(?m)^buffer_id:\s*['\"]?{re.escape(match.id)}['\"]?\s*$"
    )
    role = re.compile(
        rf"(?m)^role:\s*['\"]?{re.escape(match.role)}['\"]?\s*$"
    )
    buffer = re.compile(r"(?m)^buffer:\s*['\"]?prospects['\"]?\s*$")
    return bool(
        ident.search(text)
        and role.search(text)
        and buffer.search(text)
        and match.content in _body_after_frontmatter(text)
    )


def _ledger_path(kb_root: Path) -> Path:
    return kb_root / LEDGER_NAME


def load_ledger(kb_root: Path) -> dict[str, Any]:
    path = _ledger_path(kb_root)
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError(
            f"buffer zettel ledger is not JSON ({path}): {exc}"
        ) from exc
    if not isinstance(data, dict):
        raise ValueError(f"buffer zettel ledger is not an object ({path})")
    return data


def save_ledger(kb_root: Path, ledger: dict[str, Any]) -> None:
    path = _ledger_path(kb_root)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(ledger, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def _match(row: Any) -> BufferMatch:
    return BufferMatch(
        id=str(row["id"]),
        role=str(row["role"]),
        content=str(row["content"]),
        source_url=str(row["source_url"] or ""),
    )


def fresh_buffer_notes(kb_root: Path, started: datetime) -> list[tuple[str, str]]:
    """Scratch notes from this turn whose frontmatter carries a buffer id.

    Only the day's folder is scanned. A file written before ``started``
    is an older zettel and is left alone.
    """
    from gaius.ir.qrels import buffer_id_of

    day = started.strftime("%Y-%m-%d")
    folder = kb_root / "scratch" / day
    if not folder.is_dir():
        return []
    cutoff = started.timestamp() - 2
    found: list[tuple[str, str]] = []
    for file in sorted(folder.glob("*.md")):
        try:
            if file.stat().st_mtime < cutoff:
                continue
        except OSError:
            continue
        bid = buffer_id_of(_read(file))
        if bid:
            found.append((file.relative_to(kb_root).as_posix(), bid))
    return found


def _dedupe(notes: list[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for note in notes:
        if note in seen:
            continue
        seen.add(note)
        out.append(note)
    return out


def review_buffer_response(
    kb_root: Path,
    hits: list[dict[str, Any]],
    prose: str,
    *,
    cited: list[tuple[int, str, str]],
    fresh: list[tuple[str, str]],
    rows: dict[str, BufferMatch],
    quoted: list[BufferMatch],
) -> tuple[list[dict[str, Any]], str]:
    """Keep a cited zettel that carries its live row. Note every other case.

    ``cited`` is ``(hit index, kb path, buffer id)`` for hits whose file
    already has a ``buffer_id``. ``fresh`` is files this turn wrote.
    ``quoted`` is live rows whose opening text is in the prose.

    A cited file that matches stays, and the ledger records that path.
    Buffer text in the response without that citation is
    ``#IR.00000001.NOZETTEL``. A file this turn wrote that the response
    does not use is ``#IR.00000002.UNWARRANTED``. Nothing here writes a
    note body.
    """
    drop: set[int] = set()
    accepted: dict[str, str] = {}
    cited_ids: set[str] = set()
    notes: list[str] = []
    for index, path, bid in cited:
        cited_ids.add(bid)
        match = rows.get(bid)
        text = _read(kb_root / path)
        if match is not None and file_matches(text, match):
            accepted[bid] = path
        else:
            drop.add(index)
            notes.append(f"buffer zettel: {GURU_NOZETTEL} {path}")
    for match in quoted:
        if match.id not in accepted:
            notes.append(
                f"buffer zettel: response quoted {match.id} without a zettel "
                f"({GURU_NOZETTEL})"
            )
    for rel, bid in fresh:
        if bid in accepted or bid in cited_ids:
            continue
        match = rows.get(bid)
        opening = match.content[:QUOTE_CHARS] if match is not None else ""
        used = bool(
            match is not None
            and (match.content in prose or (opening and opening in prose))
        )
        if used:
            notes.append(
                f"buffer zettel: {rel} was not cited ({GURU_NOZETTEL})"
            )
        else:
            notes.append(
                f"unwarranted buffer zettel: {rel} ({GURU_UNWARRANTED})"
            )
    if accepted:
        try:
            ledger = load_ledger(kb_root)
        except ValueError as exc:
            notes.append(f"buffer zettel: ledger failed: {exc}")
        else:
            for bid, path in accepted.items():
                match = rows[bid]
                ledger[bid] = {
                    "path": path,
                    "role": match.role,
                    "buffer": "prospects",
                    "deviation": False,
                }
                notes.append(f"buffer zettel: {path}")
            save_ledger(kb_root, ledger)
    kept = [hit for index, hit in enumerate(hits) if index not in drop]
    return kept, "; ".join(_dedupe(notes))


async def review_with_pool(
    pool: Any,
    kb_root: Path,
    hits: list[dict[str, Any]],
    prose: str,
    started: datetime | None,
) -> tuple[list[dict[str, Any]], str]:
    """Load the live rows a response touched, then review the zettels.

    A response that cites no buffer note, wrote no buffer note, and is
    too short to quote a row does not touch the database.
    """
    from gaius.ir.qrels import buffer_id_of, hit_path

    cited: list[tuple[int, str, str]] = []
    for index, hit in enumerate(hits):
        path = hit_path(str(hit.get("url") or ""))
        if not path:
            continue
        bid = buffer_id_of(_read(kb_root / path))
        if bid:
            cited.append((index, path, bid))
    fresh = fresh_buffer_notes(kb_root, started) if started is not None else []
    quote = len(prose or "") >= QUOTE_CHARS
    if not cited and not fresh and not quote:
        return hits, ""
    ids: list[str] = []
    for _index, _path, bid in cited:
        if bid not in ids:
            ids.append(bid)
    for _rel, bid in fresh:
        if bid not in ids:
            ids.append(bid)
    rows: dict[str, BufferMatch] = {}
    quoted: list[BufferMatch] = []
    async with pool.acquire() as conn:
        for bid in ids:
            row = await conn.fetchrow(_SELECT_ID, bid)
            if row is not None:
                rows[str(row["id"])] = _match(row)
        if quote:
            found = await conn.fetch(_SELECT_QUOTED, prose)
            for row in found:
                match = _match(row)
                rows.setdefault(match.id, match)
                quoted.append(match)
    return review_buffer_response(
        kb_root,
        hits,
        prose,
        cited=cited,
        fresh=fresh,
        rows=rows,
        quoted=quoted,
    )
