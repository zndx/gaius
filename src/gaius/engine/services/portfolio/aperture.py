"""Aperture over the buffers and the knowledge base.

The portfolio cycle does not pre-rank a symbol list. It re-reads what
the buffers actually hold, including rows compaction has already closed,
and the notes that landed in the knowledge base. A symbol is available
when a passage the agent can cite contains it as ``$TICKER`` or as an
exchange-qualified ticker. The dossier written back to
``current/aperture/landscape.md`` is itself a passage on the next cycle,
so a name that showed up once stays visible while some passage still
names it.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

DOSSIER_REL = "current/aperture/landscape.md"
WINDOW_DAYS = 45
NOVEL_PRICE_LIMIT = 8
CARRY_LIMIT = 40
_BUFFER_LIMIT = 24
_KB_LIMIT = 12
_EXCERPT = 700

GURU_APERTURE = (
    "Portfolio aperture could not read or write the knowledge base.\n"
    "  Guru: #PF.00000006.NOKB\n"
    "  Confirm GAIUS_KB_ROOT. The book was not marked."
)

# Role, currency, and macro tokens that show up beside a dollar sign
# and are not listings. A real ticker of the same spelling would still
# have to arrive as metadata or an exchange-qualified form to be held;
# these spellings are refused from prose so "$EPS" cannot become a line.
_NOT_TICKERS = frozenset({
    "CEO", "CFO", "COO", "CTO", "CIO", "ETF", "REIT", "USD", "EUR", "GBP",
    "JPY", "IPO", "SEC", "FDA", "GDP", "CPI", "EPS", "YOY", "QOQ", "FMP",
    "USA", "NYSE", "NASDAQ", "AMEX", "OTC", "THE", "AND", "FOR", "INC",
    "LLC", "LTD", "PLC", "YTD", "ESG", "FED", "ECB", "IMF", "GAAP",
})

_TICKER = re.compile(r"^[A-Z]{1,5}(?:\.[A-Z]{1,2})?$")
# Two letters minimum. A single letter after a dollar sign is math or a
# placeholder ($O(n)$, $N$, send $X), not a listing. The character after
# the token has to end the token, so $RSP. counts and $RHO inside \RHO
# does not.
_DOLLAR = re.compile(
    r"\$([A-Z]{2,5}(?:\.[A-Z]{1,2})?)(?=[\s,.;:!?\)\]\"']|$)"
)
_EXCH = re.compile(
    r"\b(?:NYSE|NASDAQ|NASDAQGS|NASDAQGM|AMEX|NYSEARCA|NYSEMKT|TSX|EPA|PAR)\s*:\s*"
    r"([A-Z]{1,5}(?:\.[A-Z]{1,2})?)(?![A-Z0-9])"
)
_FRONT_SYMBOL = re.compile(r"(?im)^symbol:\s*\"?([A-Za-z0-9.]+)\"?\s*$")
# tokens_ordered searches the uppercased passage, so the label is SYMBOL.
_SYMBOL_LINE = re.compile(
    r"(?m)^SYMBOL:\s*([A-Z]{1,5}(?:\.[A-Z]{1,2})?)\s*$"
)

# Index-ordered slices. Newest headlines, long-form and compaction
# summaries, an earlier slice of that long-form, and rows whose prose
# already contains a ticker. Compacted rows are included: compaction
# stamps the row, it does not delete it.
PASSAGE_SQL = r"""
SELECT id::text AS id,
       buffer,
       metadata,
       left(content, 6000) AS content,
       created_at,
       (compacted_at IS NOT NULL) AS compacted
  FROM (
    SELECT e.id, e.buffer, e.metadata, e.content, e.created_at, e.compacted_at
      FROM unnest($1::text[]) AS name(buffer)
      JOIN LATERAL (
        SELECT id, buffer, metadata, content, created_at, compacted_at
          FROM buffer_entries
         WHERE buffer = name.buffer AND created_at > $2
         ORDER BY created_at DESC
         LIMIT 20
      ) e ON true
    UNION ALL
    SELECT e.id, e.buffer, e.metadata, e.content, e.created_at, e.compacted_at
      FROM unnest($1::text[]) AS name(buffer)
      JOIN LATERAL (
        SELECT id, buffer, metadata, content, created_at, compacted_at
          FROM buffer_entries
         WHERE buffer = name.buffer
           AND created_at > $2
           AND coalesce(metadata->>'kind', '') IN ('article', 'compaction')
         ORDER BY created_at DESC
         LIMIT 12
      ) e ON true
    UNION ALL
    SELECT e.id, e.buffer, e.metadata, e.content, e.created_at, e.compacted_at
      FROM unnest($1::text[]) AS name(buffer)
      JOIN LATERAL (
        SELECT id, buffer, metadata, content, created_at, compacted_at
          FROM buffer_entries
         WHERE buffer = name.buffer
           AND created_at > $2
           AND created_at <= $3
           AND (
             coalesce(metadata->>'kind', '') IN ('article', 'compaction')
             OR length(content) > 800
           )
         ORDER BY created_at DESC
         LIMIT 8
      ) e ON true
    UNION ALL
    SELECT e.id, e.buffer, e.metadata, e.content, e.created_at, e.compacted_at
      FROM unnest($1::text[]) AS name(buffer)
      JOIN LATERAL (
        SELECT id, buffer, metadata, content, created_at, compacted_at
          FROM buffer_entries
         WHERE buffer = name.buffer
           AND created_at > $2
           AND (
             content ~ '\$[A-Z]{1,5}([^A-Z0-9]|$)'
             OR content ~* '(NYSE|NASDAQ|AMEX|NYSEARCA)\s*:'
           )
         ORDER BY created_at DESC
         LIMIT 12
      ) e ON true
  ) s
"""

_QUOTA = {"prospects": 8, "ambient": 6, "publishing": 6, "cognition": 4}


@dataclass(frozen=True)
class Passage:
    origin: str
    buffer: str
    kind: str
    when: datetime | None
    compacted: bool
    shown: str
    symbols: tuple[str, ...]


def clean_symbol(value: str) -> str:
    """A listing token, or empty when the spelling is not one."""
    sym = (value or "").strip().upper()
    if not _TICKER.fullmatch(sym) or sym in _NOT_TICKERS:
        return ""
    return sym


def tokens_ordered(text: str) -> list[str]:
    """Dollar and exchange tickers, first occurrence first."""
    raw = (text or "").upper()
    hits = [
        *_DOLLAR.finditer(raw),
        *_EXCH.finditer(raw),
        *_SYMBOL_LINE.finditer(raw),
    ]
    hits.sort(key=lambda match: match.start())
    out: list[str] = []
    seen: set[str] = set()
    for match in hits:
        sym = match.group(1)
        if sym in _NOT_TICKERS or sym in seen:
            continue
        seen.add(sym)
        out.append(sym)
    return out


def tokens_in(text: str) -> set[str]:
    return set(tokens_ordered(text))


def symbol_in_text(symbol: str, text: str) -> bool:
    sym = clean_symbol(symbol)
    return bool(sym) and sym in tokens_in(text)


def buffer_passage(row: dict[str, Any]) -> Passage:
    """One buffer row, compacted or live, as a citable passage."""
    meta = row.get("metadata") or {}
    if isinstance(meta, str):
        import json
        meta = json.loads(meta or "{}")
    meta = dict(meta or {})
    kind = str(meta.get("kind") or "").strip().lower()
    title = str(meta.get("title") or meta.get("headline") or "").strip()
    when = row.get("created_at")
    if not isinstance(when, datetime):
        when = None
    tagged = clean_symbol(str(meta.get("symbol") or ""))
    body = row.get("content") or ""
    if title:
        body = title + "\n" + body
    stamps = tokens_ordered(body)
    if tagged and tagged not in stamps:
        stamps.insert(0, tagged)
    stamps = stamps[:16]
    shown = _shown(
        buffer=str(row.get("buffer") or ""),
        kind=kind,
        when=when,
        compacted=bool(row.get("compacted")),
        stamps=stamps,
        body=body,
    )
    return Passage(
        origin=f"buf:{row.get('id')}",
        buffer=str(row.get("buffer") or ""),
        kind=kind,
        when=when,
        compacted=bool(row.get("compacted")),
        shown=shown,
        symbols=tuple(tokens_ordered(shown)),
    )


def thought_passage(row: dict[str, Any]) -> Passage:
    when = row.get("created_at")
    if not isinstance(when, datetime):
        when = None
    body = str(row.get("content") or "")
    stamps = tokens_ordered(body)[:16]
    shown = _shown(
        buffer="cognition",
        kind="thought",
        when=when,
        compacted=False,
        stamps=stamps,
        body=body,
    )
    return Passage(
        origin=f"thought:{row.get('id')}",
        buffer="cognition",
        kind="thought",
        when=when,
        compacted=False,
        shown=shown,
        symbols=tuple(tokens_ordered(shown)),
    )


def choose_passages(
    buffer_passages: list[Passage],
    kb_passages: list[Passage],
    *,
    now: datetime,
) -> list[Passage]:
    """Each buffer keeps a quota. The dossier is always kept."""
    by_buffer: dict[str, list[Passage]] = {}
    for passage in buffer_passages:
        by_buffer.setdefault(passage.buffer, []).append(passage)
    chosen: list[Passage] = []
    seen: set[str] = set()
    for name, quota in _QUOTA.items():
        ranked = sorted(by_buffer.get(name, []), key=lambda p: _score(p, now), reverse=True)
        for passage in ranked[:quota]:
            if passage.origin not in seen:
                chosen.append(passage)
                seen.add(passage.origin)
    rest = [p for p in buffer_passages if p.origin not in seen]
    rest.sort(key=lambda p: _score(p, now), reverse=True)
    for passage in rest:
        if len(chosen) >= _BUFFER_LIMIT:
            break
        chosen.append(passage)
        seen.add(passage.origin)
    dossier = [
        p for p in kb_passages
        if p.origin == f"kb:{DOSSIER_REL}" or p.origin.endswith("/landscape.md")
    ]
    others = [p for p in kb_passages if p not in dossier]
    others.sort(key=lambda p: _score(p, now), reverse=True)
    kb_chosen = dossier[:1] + others[: _KB_LIMIT - (1 if dossier else 0)]
    return chosen + kb_chosen


def carried_symbols(passages: list[Passage], held: set[str], *, limit: int = CARRY_LIMIT) -> list[str]:
    """Held names, then the symbols the passages name most often."""
    counts: dict[str, int] = {}
    for passage in passages:
        for symbol in passage.symbols:
            counts[symbol] = counts.get(symbol, 0) + 1
    ranked = sorted(counts, key=lambda sym: (sym in held, counts[sym], sym), reverse=True)
    for symbol in sorted(held):
        if symbol and symbol != "CASH" and symbol not in ranked:
            ranked.insert(0, symbol)
    return [sym for sym in ranked if sym != "CASH"][:limit]


def render_landscape(passages: list[Passage], held: set[str], outsiders: list[str]) -> str:
    lines: list[str] = []
    if held:
        lines.append("Held: " + ", ".join(f"${sym}" for sym in sorted(held)))
    if outsiders:
        lines.append("Outsiders named by these passages:")
        lines.append(", ".join(f"${sym}" for sym in outsiders))
    lines.append("")
    lines.append("Passages:")
    for passage in passages:
        lines.append(f"--- {passage.origin}")
        lines.append(passage.shown)
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def render_dossier(
    *,
    now: datetime,
    passages: list[Passage],
    held: set[str],
    views: dict[str, Any] | None,
    gaps: list[str],
    decision: str = "",
    as_of: str = "",
    memory: list[Passage] | None = None,
) -> str:
    """The note the next cycle re-reads. Carried tickers are dollar-form.

    ``passages`` are the ones reprinted in the reading. ``memory`` is the
    wider set that was fetched, so a name that did not fit the prompt
    still stays on the carried list.
    """
    source = memory if memory is not None else passages
    carried = carried_symbols(source, held)
    origin_of: dict[str, str] = {}
    for passage in source:
        for symbol in passage.symbols:
            origin_of.setdefault(symbol, passage.origin)
    lines = [
        "# Aperture",
        "",
        f"Written {now.astimezone(timezone.utc).isoformat()}.",
        "The next portfolio cycle re-reads this note together with the buffers",
        "and the other notes in the knowledge base. A symbol stays available",
        "while a passage still names it.",
        "",
        "## Carried",
    ]
    if not carried:
        lines.append("- (no ticker in this reading)")
    for symbol in carried:
        origin = origin_of.get(symbol, "book")
        state = "held" if symbol in held else "outsider"
        lines.append(f"- ${symbol} ({state}) {origin}")
    lines.append("")
    lines.append("## Reading")
    for passage in passages:
        lines.append(f"### {passage.origin}")
        lines.append(passage.shown)
        lines.append("")
    if views:
        lines.append("## Agent")
        for view in list(views.get("novel") or []):
            lines.append(
                f"- endorse ${view['symbol']} origin {view['origin']}: {view['thesis']}"
            )
        for row in list(views.get("rejected") or []):
            lines.append(f"- reject ${row['symbol']}: {row['reason']}")
        lines.append("")
    if gaps:
        lines.append("## Not priced this cycle")
        for symbol in gaps:
            lines.append(f"- ${clean_symbol(symbol) or symbol}")
        lines.append("")
    if decision:
        lines.append(f"Decision: {decision}. Price as-of {as_of}.")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def read_kb_passages(root: Path, now: datetime) -> list[Passage]:
    """Dossier, prospect syntheses, recent prospect notes, recent scratch."""
    root = root.resolve()
    if not root.is_dir():
        raise RuntimeError(f"{GURU_APERTURE}\n  missing {root}")
    found: list[Passage] = []
    dossier = root / DOSSIER_REL
    if dossier.is_file():
        found.append(_file_passage(root, dossier, now))
    prospects = root / "current" / "prospects"
    if prospects.is_dir():
        syntheses = sorted(prospects.rglob("synthesis.md"))
        for path in syntheses:
            found.append(_file_passage(root, path, now))
        cutoff = (now - _days(WINDOW_DAYS)).timestamp()
        others = [p for p in prospects.rglob("*.md") if p.name != "synthesis.md" and p.is_file()]
        others.sort(key=lambda path: path.stat().st_mtime, reverse=True)
        kept = 0
        for path in others:
            if path.stat().st_mtime < cutoff:
                continue
            found.append(_file_passage(root, path, now))
            kept += 1
            if kept >= 8:
                break
    scratch = root / "scratch"
    if scratch.is_dir():
        files: list[Path] = []
        for age in range(14):
            day = scratch / (now - _days(age)).astimezone(timezone.utc).strftime("%Y-%m-%d")
            if day.is_dir():
                files.extend(p for p in day.glob("*.md") if p.is_file())
        files.sort(key=lambda path: ("portfolio" in path.name, path.stat().st_mtime), reverse=True)
        added = 0
        for path in files[:40]:
            if "portfolio" not in path.name and not tokens_in(_read_head(path, 2000)):
                continue
            found.append(_file_passage(root, path, now))
            added += 1
            if added >= 6:
                break
    return found


def write_dossier(root: Path, text: str) -> Path:
    root = root.resolve()
    if not root.is_dir():
        raise RuntimeError(f"{GURU_APERTURE}\n  missing {root}")
    path = root / DOSSIER_REL
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def share_calendar(
    prices: dict[str, list[tuple[str, float]]],
    held: list[str],
    novel: list[str],
    *,
    min_days: int = 21,
) -> tuple[list[str], list[str]]:
    """Held names stay. A new name stays when it shares a session calendar.

    A listing that did not exist for the whole window is reported in the
    gap list. It is not dropped from the dossier.
    """
    gaps: list[str] = []
    base: set[str] | None = None
    for symbol in held:
        days = _days_of(prices.get(symbol) or [])
        if len(days) >= min_days:
            base = days if base is None else base & days
    priced: list[str] = []
    for symbol in novel:
        days = _days_of(prices.get(symbol) or [])
        if len(days) < min_days:
            gaps.append(symbol)
            continue
        if base is None:
            base = days
            priced.append(symbol)
            continue
        shared = base & days
        if len(shared) >= min_days:
            base = shared
            priced.append(symbol)
        else:
            gaps.append(symbol)
    return list(held) + priced, gaps


def _shown(
    *,
    buffer: str,
    kind: str,
    when: datetime | None,
    compacted: bool,
    stamps: list[str],
    body: str,
) -> str:
    when_text = when.astimezone(timezone.utc).isoformat() if when else ""
    header = [
        f"buffer: {buffer}",
        f"kind: {kind or '-'}",
        f"when: {when_text}",
        f"compacted: {'yes' if compacted else 'no'}",
    ]
    multi = [sym for sym in stamps if not _single(sym)]
    singles = [sym for sym in stamps if _single(sym)]
    if multi:
        header.append(" ".join(f"${sym}" for sym in multi))
    for sym in singles:
        header.append(f"symbol: {sym}")
    return "\n".join(header + [_excerpt(body)])


def _single(symbol: str) -> bool:
    return "." not in symbol and len(symbol) == 1


def _excerpt(body: str) -> str:
    text = body or ""
    if len(text) <= _EXCERPT:
        return text
    ordered = tokens_ordered(text)
    if not ordered:
        return text[:_EXCERPT]
    # Keep a window around the first ticker and one around a later one
    # so a preamble does not hide the name the row is about.
    raw = text.upper()
    cuts = [0]
    for symbol in (ordered[0], ordered[len(ordered) // 2]):
        marker = f"${symbol}"
        at = raw.find(marker)
        if at < 0:
            at = raw.find(symbol)
        if at >= 0:
            cuts.append(max(0, at - 80))
    chunks: list[str] = []
    used = 0
    for start in cuts:
        chunk = text[start : start + 280].strip()
        if not chunk:
            continue
        chunks.append(chunk)
        used += len(chunk)
        if used >= _EXCERPT or len(chunks) >= 3:
            break
    return "\n...\n".join(chunks)[:_EXCERPT]


def _score(passage: Passage, now: datetime) -> tuple[int, float]:
    age_days = 0
    if passage.when is not None:
        age_days = max(0, (now - passage.when).days)
    points = 0
    if passage.symbols:
        points += 2
    if len(passage.shown) >= 400:
        points += 2
    if passage.compacted:
        points += 1
    if age_days >= 7:
        points += 1
    if passage.kind in {"article", "summary", "compaction"}:
        points += 2
    stamp = passage.when.timestamp() if passage.when else 0.0
    return points, stamp


def _file_passage(root: Path, path: Path, now: datetime) -> Passage:
    rel = path.relative_to(root).as_posix()
    try:
        raw = _read_head(path, 20000)
    except OSError as exc:
        raise RuntimeError(f"{GURU_APERTURE}\n  {path}: {exc}") from exc
    when = datetime.fromtimestamp(path.stat().st_mtime, tz=timezone.utc)
    path_symbol = _symbol_from_path(rel)
    front = ""
    match = _FRONT_SYMBOL.search(raw)
    if match:
        front = clean_symbol(match.group(1))
    stamps = tokens_ordered(raw)
    for extra in (path_symbol, front):
        if extra and extra not in stamps:
            stamps.insert(0, extra)
    # The dossier's job is to keep the carried set visible. Other notes
    # stay capped so one filing does not crowd the passage.
    stamps = stamps[: CARRY_LIMIT if rel == DOSSIER_REL else 16]
    shown = _shown(
        buffer="kb",
        kind="note",
        when=when,
        compacted=False,
        stamps=stamps,
        body=raw[:4000],
    )
    return Passage(
        origin=f"kb:{rel}",
        buffer="kb",
        kind="note",
        when=when if when <= now else now,
        compacted=False,
        shown=shown,
        symbols=tuple(tokens_ordered(shown)),
    )


def _symbol_from_path(rel: str) -> str:
    parts = rel.split("/")
    if len(parts) >= 4 and parts[0] == "current" and parts[1] == "prospects":
        return clean_symbol(parts[2])
    return ""


def _read_head(path: Path, limit: int) -> str:
    with path.open("r", encoding="utf-8") as handle:
        return handle.read(limit)


def _days(count: int) -> timedelta:
    return timedelta(days=count)


def _days_of(series: list[tuple[str, float]]) -> set[str]:
    return {day for day, _px in series}
