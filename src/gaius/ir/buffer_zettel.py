"""Turn one live prospects buffer row into a scratch zettel.

The engine selects the row, assigns the path, and asks the ACP harness
to write the note. prime-agent does that write. This module checks the
file afterwards. It does not write the note body.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

MIN_QUERY_CHARS = 12
LEDGER_NAME = ".buffer-zettels.json"
GURU_NOZETTEL = "#IR.00000001.NOZETTEL"

_SELECT = """
SELECT id::text AS id, role, content, source_url
  FROM buffer_entries
 WHERE buffer = 'prospects'
   AND compacted_at IS NULL
   AND content ILIKE $1 ESCAPE '\\'
 LIMIT 2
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


@dataclass(frozen=True)
class Verified:
    ok: bool
    path: str = ""
    deviation: bool = False
    error: str = ""


def markers(buffer_id: str) -> tuple[str, str]:
    token = buffer_id.replace("-", "")
    return (
        f"----- BEGIN GAIUS BUFFER NOTE {token} -----",
        f"----- END GAIUS BUFFER NOTE {token} -----",
    )


def assign_relative(now: datetime, role: str, buffer_id: str) -> str:
    safe_role = re.sub(r"[^a-z0-9_-]", "", (role or "").lower()) or "row"
    short = buffer_id.split("-", 1)[0]
    return (
        f"scratch/{now.strftime('%Y-%m-%d')}/"
        f"{now.strftime('%H%M%S')}_fmp_{safe_role}_{short}.md"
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


def existing_note(kb_root: Path, match: BufferMatch) -> str | None:
    """Ledger path when that file still carries this row. No scratch scan."""
    entry = load_ledger(kb_root).get(match.id)
    if not isinstance(entry, dict):
        return None
    rel = str(entry.get("path") or "")
    if not rel:
        return None
    file = kb_root / rel
    if file.is_file() and file_matches(_read(file), match):
        return rel
    return None


def find_in_day(kb_root: Path, day: str, match: BufferMatch) -> str | None:
    folder = kb_root / "scratch" / day
    if not folder.is_dir():
        return None
    for file in sorted(folder.glob("*.md")):
        if file.is_file() and file_matches(_read(file), match):
            return file.relative_to(kb_root).as_posix()
    return None


def verify(kb_root: Path, assigned: str, match: BufferMatch) -> Verified:
    """Accept the assigned path, or the same day's other file with this row."""
    assigned_file = kb_root / assigned
    if assigned_file.is_file() and file_matches(_read(assigned_file), match):
        return Verified(ok=True, path=assigned, deviation=False)
    day = assigned.split("/")[1] if assigned.startswith("scratch/") else ""
    other = find_in_day(kb_root, day, match) if day else None
    if other:
        return Verified(ok=True, path=other, deviation=True)
    return Verified(
        ok=False,
        error=(
            f"harness did not write {assigned} with buffer_id {match.id} "
            f"({GURU_NOZETTEL})"
        ),
    )


async def select_live_prospect(pool: Any, query: str) -> BufferMatch | str | None:
    """One live prospects row whose text contains the whole query.

    ``None`` means no row. A string means the lookup was ambiguous or the
    query is too short to be a buffer phrase. Short queries are ``None``
    as well: they must not start a write.
    """
    q = " ".join((query or "").split())
    if len(q) < MIN_QUERY_CHARS:
        return None
    pattern = f"%{like_literal(q)}%"
    async with pool.acquire() as conn:
        rows = await conn.fetch(_SELECT, pattern)
    if not rows:
        return None
    if len(rows) > 1:
        return f"buffer zettel: {len(rows)} live rows match; not written"
    row = rows[0]
    return BufferMatch(
        id=str(row["id"]),
        role=str(row["role"]),
        content=str(row["content"]),
        source_url=str(row["source_url"] or ""),
    )


async def materialize_buffer_note(
    pool: Any,
    query: str,
    kb_root: Path,
    ask,
    now: datetime | None = None,
) -> str:
    """Ask the harness to write a matching row. Return a note fragment.

    An empty string means this query did not select a buffer row.
    ``ask`` raises ``ACPConnectionError`` when the harness is down; the
    caller records that and does not continue to the citation prompt.
    """
    if not kb_root.is_dir():
        return "buffer zettel: knowledge base root is not a directory"
    try:
        selected = await select_live_prospect(pool, query)
    except Exception as exc:
        return f"buffer zettel: lookup failed: {exc}"
    if selected is None:
        return ""
    if isinstance(selected, str):
        return selected
    try:
        prior = existing_note(kb_root, selected)
    except ValueError as exc:
        return f"buffer zettel: {exc}"
    if prior:
        return f"buffer zettel: {prior}"
    moment = now or datetime.now()
    rel = assign_relative(moment, selected.role, selected.id)
    document = render_note(selected)
    begin, end = markers(selected.id)
    if begin in document or end in document:
        return "buffer zettel: note marker collides with buffer text"
    dest = kb_root / rel
    dest.parent.mkdir(parents=True, exist_ok=True)
    await ask(write_prompt(str(dest), rel, selected, document))
    checked = verify(kb_root, rel, selected)
    if not checked.ok:
        return f"buffer zettel: {checked.error}"
    try:
        ledger = load_ledger(kb_root)
    except ValueError as exc:
        return f"buffer zettel: wrote {checked.path} but ledger failed: {exc}"
    ledger[selected.id] = {
        "path": checked.path,
        "role": selected.role,
        "buffer": "prospects",
        "deviation": checked.deviation,
    }
    save_ledger(kb_root, ledger)
    suffix = " (deviation)" if checked.deviation else ""
    return f"buffer zettel: {checked.path}{suffix}"
