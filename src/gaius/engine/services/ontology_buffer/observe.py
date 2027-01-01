"""A harvest wave opens one forge session on one context-sized FIFO slice."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from gaius.core.budgets import AGENT_TURN_MAX_TOKENS, THINKING_CONTEXT_WINDOW
from gaius.engine.services.ontology_buffer.alert import OBJECTIVE_TEXT, alert_failed_wave, record_outcome
from gaius.engine.services.ontology_buffer.cycle import advance_schema
from gaius.engine.services.ontology_buffer.models import GURU_NOCONSOLIDATE, Instance, RawEntry
from gaius.engine.services.ontology_buffer.register import entry_from_harvest

SLICE_BUDGET = THINKING_CONTEXT_WINDOW - AGENT_TURN_MAX_TOKENS
_wave = asyncio.Lock()
_judged: set[str] = set()


def estimate_tokens(text: str) -> int:
    return max(1, len(text) // 4)


def pack_slice(entries: list[RawEntry], *, budget: int = SLICE_BUDGET) -> list[RawEntry]:
    """Oldest first, one buffer, stop before the next entry would exceed the budget.

    An entry is never split. A single entry longer than the budget is its own slice.
    """
    ordered = sorted(entries, key=lambda item: item.at)
    if ordered and len({item.buffer for item in ordered}) > 1:
        raise RuntimeError("a salience slice is one buffer, not a mix of rings")
    chosen: list[RawEntry] = []
    used = 0
    for entry in ordered:
        cost = estimate_tokens(entry.text)
        if not chosen and cost > budget:
            return [entry]
        if chosen and used + cost > budget:
            break
        chosen.append(entry)
        used += cost
    return chosen


def should_observe(result: dict[str, Any]) -> bool:
    return result.get("status") == "completed"


async def observe_after(pool: Any, buffer: str, result: dict[str, Any]) -> dict[str, Any]:
    if pool is None or not should_observe(result):
        return result
    result = dict(result)
    result["observations"] = await observe_wave(pool, buffer)
    return result


async def observe_wave(
    pool: Any,
    buffer: str,
    *,
    entries: list[RawEntry] | None = None,
    session: object | None = None,
    forge_root=None,
    index=None,
    reasoner=None,
    budget: int = SLICE_BUDGET,
    alert=None,
) -> dict[str, Any]:
    """Judge one slice and prompt observations. A busy session defers the wave.

    A cycle is observed only when the session wrote the observations it
    warranted and HermiT accepted the schema. Any other finish is a failed
    consolidation and alerts subscription Overwatch.
    """
    if _wave.locked():
        return {"status": "busy", "buffer": buffer}
    root = _root(forge_root)
    async with _wave:
        _status(buffer, "started", f"opening one {buffer} slice")
        rows = entries if entries is not None else await _load(pool, buffer)
        fresh = [row for row in rows if row.id not in _judged and not row.judged]
        slice_rows = pack_slice(fresh, budget=budget)
        if not slice_rows:
            _status(buffer, "empty", f"no unjudged {buffer} rows", terminal=True)
            return {"status": "empty", "buffer": buffer}
        tokens = sum(estimate_tokens(row.text) for row in slice_rows)
        _status(
            buffer,
            "packed",
            f"{len(slice_rows)} entries, {tokens} tokens, budget {budget}",
        )
        if index is None:
            from gaius.engine.services.portfolio.cycle import _sdg_index

            index = _sdg_index()
        prior = [(row, row.judged, row.salience) for row in slice_rows]
        try:
            register, _ignored = await advance_schema(
                slice_rows,
                index=index,
                session=session,
                use_acp=session is None,
                forge_root=root,
                reasoner=reasoner,
            )
        except Exception as exc:
            _restore(prior)
            return await _fail(pool, root, buffer, slice_rows, [], [], str(exc), alert)
        admitted = list(register.schema.instances)
        labels = {item.class_label.casefold() for item in admitted}
        observations = _ready_observations(root, labels)
        stalls = _stalls(root)
        if stalls or not admitted or not observations:
            _restore(prior)
            why = _why(stalls, admitted, observations)
            return await _fail(pool, root, buffer, slice_rows, admitted, observations, why, alert)
        for row in slice_rows:
            if row.judged:
                _judged.add(row.id)
        _chain(root, admitted, observations)
        record = _body(root, buffer, slice_rows, "observed", "", admitted, observations)
        await record_outcome(pool, root, record)
        _harvest(buffer, observations)
        _status(
            buffer,
            "observed",
            f"admitted {len(admitted)} across {len(observations)} observations",
            terminal=True,
            admitted=len(admitted),
            observations=len(observations),
        )
        return _public(record)


def wave_busy() -> bool:
    return _wave.locked()


def unread_observations(root: Path, seen: dict[str, float]) -> list[str]:
    """Observation prose written since the last look. Short files are skipped."""
    from gaius.engine.services.ontology_buffer.forge import FORGE_REL, _split, observation_files

    found: list[str] = []
    for path in observation_files(root / FORGE_REL):
        stamp = path.stat().st_mtime
        key = str(path)
        if seen.get(key) == stamp:
            continue
        seen[key] = stamp
        header, body = _split(path.read_text(encoding="utf-8"))
        if len(body) < 40:
            continue
        found.append(f"{header.get('type', '').strip()}: {body[:1500]}")
    return found


def _status(
    buffer: str,
    phase: str,
    text: str,
    *,
    terminal: bool = False,
    admitted: int = 0,
    observations: int = 0,
    guru: str = "",
) -> None:
    from gaius.engine.services.ontology_buffer.stream import publish

    publish(
        kind="status",
        buffer=buffer,
        phase=phase,
        text=text,
        terminal=terminal,
        admitted=admitted,
        observations=observations,
        guru=guru,
    )


def _harvest(buffer: str, observations: list[Path]) -> None:
    from gaius.engine.services.ontology_buffer.forge import _split
    from gaius.engine.services.ontology_buffer.stream import publish

    for path in observations:
        header, body = _split(path.read_text(encoding="utf-8"))
        publish(
            kind="harvest",
            buffer=buffer,
            phase="observation",
            text=f"{header.get('type', '').strip()}: {body[:1500]}",
        )


def _root(forge_root) -> Path:
    if forge_root is not None:
        return Path(forge_root)
    from gaius.engine.services.agenda_notes import kb_root_from_env

    return kb_root_from_env()


def _restore(prior: list[tuple[RawEntry, bool, float]]) -> None:
    for row, judged, salience in prior:
        row.judged = judged
        row.salience = salience


def _ready_observations(root: Path, labels: set[str]) -> list[Path]:
    from gaius.engine.services.ontology_buffer.forge import FORGE_REL, _split, observation_files, observation_ready

    ready: list[Path] = []
    for path in observation_files(root / FORGE_REL):
        if not observation_ready(path):
            continue
        header, _body = _split(path.read_text(encoding="utf-8"))
        if header.get("type", "").strip().casefold() not in labels:
            continue
        ready.append(path)
    return ready


def _stalls(root: Path) -> list[str]:
    from gaius.engine.services.ontology_buffer.forge import FORGE_REL, stall_markers

    forge = root / FORGE_REL
    text = "\n".join(
        path.read_text(encoding="utf-8")
        for path in (forge / "session_reply.txt", forge / "activity.md")
        if path.is_file()
    )
    return stall_markers(text)


def _why(stalls: list[str], admitted: list[Instance], observations: list[Path]) -> str:
    parts = []
    if stalls:
        parts.append("session stalled: " + ", ".join(stalls))
    if not admitted:
        parts.append("HermiT accepted no individuals")
    if not observations:
        parts.append("the session wrote no observation whose salience reason is in the prose")
    return "; ".join(parts) or GURU_NOCONSOLIDATE


def _body(
    root: Path,
    buffer: str,
    slice_rows: list[RawEntry],
    status: str,
    why: str,
    admitted: list[Instance],
    observations: list[Path],
) -> dict[str, Any]:
    ids = [row.id for row in slice_rows]
    tokens = sum(estimate_tokens(row.text) for row in slice_rows)
    detail = (
        f"{OBJECTIVE_TEXT}\n"
        f"buffer={buffer} slice_head={ids[0] if ids else ''} "
        f"slice_tail={ids[-1] if ids else ''} tokens={tokens} "
        f"budget={SLICE_BUDGET} admitted={len(admitted)} "
        f"observations={len(observations)}\n{why}"
    )
    names = [path.relative_to(root).as_posix() for path in observations]
    return {
        "status": status,
        "buffer": buffer,
        "guru": "" if status == "observed" else GURU_NOCONSOLIDATE,
        "slice": ids,
        "slice_head": ids[0] if ids else "",
        "slice_tail": ids[-1] if ids else "",
        "tokens": tokens,
        "budget": SLICE_BUDGET,
        "admitted": len(admitted),
        "observations": names,
        "detail": detail.strip(),
        "at": datetime.now(timezone.utc).isoformat(),
    }


def _public(record: dict[str, Any]) -> dict[str, Any]:
    out = {
        "status": record["status"],
        "buffer": record["buffer"],
        "slice": record["slice"],
        "admitted": record["admitted"],
        "observations": len(record["observations"]),
    }
    if record["status"] != "observed":
        out["guru"] = record["guru"]
    return out


async def _fail(
    pool,
    root: Path,
    buffer: str,
    slice_rows,
    admitted: list[Instance],
    observations: list[Path],
    why: str,
    alert,
) -> dict[str, Any]:
    record = _body(root, buffer, slice_rows, "failed", why, admitted, observations)
    if alert is not None:
        from gaius.engine.services.ontology_buffer.alert import write_wave

        write_wave(root, record)
        await alert(record)
    else:
        await alert_failed_wave(pool, root, record)
    _status(
        buffer,
        "failed",
        why,
        terminal=True,
        admitted=len(admitted),
        observations=len(observations),
        guru=record["guru"],
    )
    return _public(record)


def _chain(root: Path, instances: list[Instance], observations: list[Path]) -> None:
    from gaius.engine.services.ontology_buffer.zettel import chain_zettel, links_of

    moment = datetime.now(timezone.utc)
    entries = [_entry(path) for path in observations]
    zettel, _prev, _nxt = chain_zettel(root, entries, now=moment)
    prev, nxt = links_of(zettel)
    for item in instances:
        item.prev_path = prev
        item.next_path = nxt


def _entry(path: Path) -> dict[str, Any]:
    from gaius.engine.services.ontology_buffer.forge import _split

    header, body = _split(path.read_text(encoding="utf-8"))
    try:
        salience: float | None = float(header.get("salience", ""))
    except ValueError:
        salience = None
    first = body.strip().split("\n", 1)[0].strip()
    return {
        "title": first[:80] or header.get("id") or path.stem,
        "prose": body,
        "salience": salience,
        "kind": header.get("type", "").strip(),
    }


async def _load(pool: Any, buffer: str) -> list[RawEntry]:
    async with pool.acquire() as conn:
        records = await conn.fetch(
            """
            SELECT id::text AS id, buffer, content, created_at
              FROM buffer_entries
             WHERE buffer = $1
               AND compacted_at IS NULL
             ORDER BY created_at ASC
             LIMIT 400
            """,
            buffer,
        )
    rows = []
    for record in records:
        at = record["created_at"]
        if not isinstance(at, datetime):
            at = datetime.now(timezone.utc)
        rows.append(entry_from_harvest(
            id=record["id"],
            buffer=record["buffer"],
            text=record["content"] or "",
            at=at,
        ))
    return rows
