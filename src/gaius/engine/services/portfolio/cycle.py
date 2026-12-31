"""One portfolio cycle over the attention schema.

Salience decides which harvested entries stay on the rings. The schema
admits a class only when the prose names one the certified TBox already
has, and HermiT has accepted the render. The book is marked from those
instances. The landscape file is a printing of that schema.
"""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta, timezone
from typing import Any, Awaitable, Callable

import numpy as np

from gaius.core.budgets import REASONING_MAX_TOKENS
from gaius.engine.services.agenda_notes import kb_root_from_env
from gaius.engine.services.buffer_store import BUFFERS
from gaius.engine.services.ontology_buffer.agent import local_complete
from gaius.engine.services.ontology_buffer.cycle import (
    advance_schema,
    schema_passages,
    write_printing,
)
from gaius.engine.services.ontology_buffer.register import entry_from_harvest
from gaius.engine.services.ontology_buffer.slices import flush_slices
from gaius.engine.services.ontology_buffer.warehouse import land as land_schema
from gaius.engine.services.portfolio.aperture import (
    NOVEL_PRICE_LIMIT,
    PASSAGE_SQL,
    carried_symbols,
    render_dossier,
    render_landscape,
    share_calendar,
    write_dossier,
)
from gaius.engine.services.portfolio.optimize import (
    CASH,
    NAME_CAP,
    NOVEL_CAP,
    BOOK_BP,
    optimize,
    risk_contributions,
    sample_moments,
    to_basis_points,
    utility,
    with_cash,
)
from gaius.engine.services.portfolio.surface import in_well, render_card, support_of
from gaius.engine.services.portfolio.universe import Candidate, outsiders
from gaius.engine.services.portfolio.views import apply_views, parse_views

GURU_PRICE = (
    "Portfolio prices are missing.\n"
    "  Guru: #PF.00000003.NOPRICE\n"
    "  A held name with no closes cannot be marked."
)

ENSURE_SQL = """
CREATE TABLE IF NOT EXISTS portfolio_books (
    id BIGSERIAL PRIMARY KEY,
    book TEXT NOT NULL DEFAULT 'paper',
    as_of DATE NOT NULL,
    lines JSONB NOT NULL,
    support TEXT[] NOT NULL,
    meta JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
)
"""

PROMPT = """You allocate a paper book across the financial and technology
landscape. You may name a symbol only when the passage you cite contains
it as $TICKER, as an exchange-qualified ticker such as NYSE: JPM,
or on a symbol: line in the passage header.
Held names are marked below. Every other symbol a passage names is an
outsider, including one that was not on the book the last time it was
marked and one that did not exist then.

For a name you do not hold, either endorse it or reject it. An endorsement
needs a thesis that adds a reason the passage does not already state, the
origin id of that passage, a confidence from 0 to 1, and an annual excess
return relative to that name's own history (between -0.5 and 0.5).
Do not rename a held name as novel. Do not invent a symbol the passages
do not contain. If you endorse none, reject at least one outsider in a
sentence of twenty characters or more.

Reply with one JSON object and nothing else:
{"novel":[{"symbol":"","excess_annual":0.0,"confidence":0.0,"origin":"","thesis":""}],
 "book_views":[{"symbol":"","excess_annual":0.0,"confidence":0.0,"origin":"","thesis":""}],
 "rejected":[{"symbol":"","reason":""}]}

Landscape:
{landscape}
"""


def mark_book(
    *,
    prices: dict[str, list[tuple[str, float]]],
    candidates: list[Any],
    views: dict[str, Any],
    held_bp: dict[str, int],
    previous_support: tuple[str, ...],
    as_of: date,
    gaps: list[str],
) -> dict[str, Any]:
    """Prices in, basis points out. No I/O."""
    symbols = [c.symbol for c in candidates if c.symbol in prices and len(prices[c.symbol]) >= 21]
    missing_held = [s for s in held_bp if s != CASH and s not in symbols]
    if missing_held:
        raise RuntimeError(f"{GURU_PRICE}\n  unpriced holdings: {', '.join(missing_held)}")
    if len(symbols) < 1:
        raise RuntimeError(f"{GURU_PRICE}\n  no name had 21 closes")
    aligned = _align(prices, symbols)
    mu, sigma, shrink = sample_moments(aligned)
    mu_map = {sym: float(mu[i]) for i, sym in enumerate(symbols)}
    all_views = list(views.get("novel") or []) + list(views.get("book_views") or [])
    mu_map = apply_views(mu_map, all_views)
    mu = np.array([mu_map[s] for s in symbols], dtype=float)
    mu_c, sigma_c = with_cash(mu, sigma)
    names = symbols + [CASH]
    novel_syms = {v["symbol"] for v in views.get("novel") or []}
    rejected = {r["symbol"] for r in views.get("rejected") or []}
    caps_list: list[float] = []
    for sym in names:
        if sym == CASH:
            caps_list.append(1.0)
        elif sym in rejected and held_bp.get(sym, 0) <= 0:
            # The agent faced this outsider and declined it. The historical
            # mean must not buy what the card says was not added.
            caps_list.append(0.0)
        elif sym in novel_syms:
            caps_list.append(NOVEL_CAP)
        else:
            caps_list.append(NAME_CAP)
    caps = np.array(caps_list, dtype=float)
    w0 = _start_weights(names, held_bp)
    chosen, decision, band = optimize(mu_c, sigma_c, w0, caps)
    lines = to_basis_points(chosen, names)
    risk = risk_contributions(chosen, sigma_c, names)
    outside = outsiders(candidates, set(held_bp) - {CASH})
    well = in_well(previous_support, lines, outside)
    prev = dict(held_bp)
    if CASH not in prev:
        prev[CASH] = BOOK_BP - sum(prev.values())
    title, body = render_card(
        as_of=as_of,
        previous=[(s, int(prev.get(s, 0))) for s in names],
        target=lines,
        decision=decision,
        band_l1=band,
        cost=0.001,
        shrink=shrink,
        risk=risk,
        novel=list(views.get("novel") or []),
        rejected=list(views.get("rejected") or []),
        in_well=well,
        gaps=gaps,
    )
    return {
        "title": title,
        "body": body,
        "lines": [{"symbol": s, "bp": bp} for s, bp in lines],
        "support": list(support_of(lines)),
        "decision": decision,
        "as_of": as_of.isoformat(),
        "in_well": well,
        "utility": utility(chosen, mu_c, sigma_c, 3.0),
    }


def _align(prices: dict[str, list[tuple[str, float]]], symbols: list[str]) -> np.ndarray:
    series = {s: {d: px for d, px in prices[s]} for s in symbols}
    days = sorted(set.intersection(*(set(series[s]) for s in symbols)))
    if len(days) < 21:
        raise RuntimeError(
            f"{GURU_PRICE}\n  only {len(days)} shared sessions across {', '.join(symbols)}"
        )
    days = days[-90:]
    closes = np.array([[series[s][d] for s in symbols] for d in days], dtype=float)
    return closes[1:] / closes[:-1] - 1.0


def _start_weights(names: list[str], held_bp: dict[str, int]) -> np.ndarray:
    if not held_bp:
        w = np.zeros(len(names))
        w[-1] = 1.0
        return w
    raw = np.array([held_bp.get(s, 0) for s in names], dtype=float)
    if raw.sum() <= 0:
        raw[-1] = 1.0
        return raw
    return raw / raw.sum()


async def run_portfolio_cycle(
    pool: Any,
    *,
    complete: Callable[[str], Awaitable[str]] | None = None,
    fetch_prices: Callable[[list[str]], Awaitable[dict[str, list[tuple[str, float]]]]] | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Read the aperture, ask thinking, mark the book, write the Agenda card."""
    now = now or datetime.now(timezone.utc)
    since = now - timedelta(days=45)
    mid = now - timedelta(days=7)
    async with pool.acquire() as conn:
        await conn.execute(ENSURE_SQL)
        rows = await conn.fetch(PASSAGE_SQL, list(BUFFERS), since, mid)
        latest = await conn.fetchrow(
            """
            SELECT lines, support, as_of
              FROM portfolio_books
             WHERE book = 'paper'
             ORDER BY id DESC
             LIMIT 1
            """
        )
    seen: set[str] = set()
    harvested = []
    sliced: list = []

    def _slice(entry) -> None:
        sliced.append(entry)
        entry.sliced = True

    for record in rows:
        if record["id"] in seen:
            continue
        seen.add(record["id"])
        harvested.append(_harvest(record, now))
    root = kb_root_from_env()
    register, _quarantine = await advance_schema(
        harvested,
        index=_sdg_index(),
        slicer=_slice,
        complete=local_complete,
        render_now=True,
        now=now,
    )
    await flush_slices(pool, sliced)
    schema_land = (
        await land_schema(register.schema.instances) if register.schema.instances else {}
    )
    write_printing(root, register.schema)
    chosen = schema_passages(register.schema)
    held_bp, previous = _held(latest)
    held = set(held_bp) - {CASH}
    if not chosen and not held:
        raise RuntimeError(
            f"{GURU_PRICE}\n  the aperture and the book named nobody"
        )
    origin_texts = {passage.origin: passage.shown for passage in chosen}
    prompt = PROMPT.replace(
        "{landscape}",
        render_landscape(chosen, held, [s for s in _carried(chosen, held) if s not in held]),
        1,
    )
    text = await (complete or _thinking)(prompt)
    try:
        parsed = parse_views(
            text,
            allowed_origins=set(origin_texts),
            universe=set(held),
            held=set(held),
            origin_titles={origin: shown[:240] for origin, shown in origin_texts.items()},
            outsiders=[s for s in _carried(chosen, held) if s not in held],
            origin_texts=origin_texts,
        )
    except RuntimeError as exc:
        excerpt = " ".join((text or "").split())[:500]
        raise RuntimeError(f"{exc}\n  reply: {excerpt}") from exc
    rejected = {row["symbol"] for row in parsed["rejected"]}
    novel = [view for view in parsed["novel"] if view["symbol"] not in rejected]
    novel.sort(key=lambda view: (-float(view["confidence"]), view["symbol"]))
    sleeve = novel[:NOVEL_PRICE_LIMIT]
    overflow = [view["symbol"] for view in novel[NOVEL_PRICE_LIMIT:]]
    parsed = {**parsed, "novel": sleeve}
    to_price = list(held) + [view["symbol"] for view in sleeve]
    prices = await (fetch_prices or _fmp_prices)(to_price) if to_price else {}
    kept, gaps = share_calendar(
        prices, list(held), [view["symbol"] for view in sleeve]
    )
    gaps = [*gaps, *overflow]
    parsed["novel"] = [view for view in sleeve if view["symbol"] in kept]
    prices = {symbol: bars for symbol, bars in prices.items() if symbol in set(kept)}
    _write_reading(root, now, chosen, held, parsed, gaps, memory=chosen)
    if not kept:
        raise RuntimeError(f"{GURU_PRICE}\n  no held or endorsed name could be priced")
    cands = [_candidate(symbol, chosen) for symbol in kept]
    priced = {
        symbol: prices[symbol]
        for symbol in kept
        if len(prices.get(symbol) or []) >= 1
    }
    as_of = _as_of(priced)
    marked = mark_book(
        prices=prices,
        candidates=cands,
        views=parsed,
        held_bp=held_bp,
        previous_support=previous,
        as_of=as_of,
        gaps=gaps,
    )
    _write_reading(
        root, now, chosen, held, parsed, gaps, memory=chosen,
        decision=marked["decision"], as_of=marked["as_of"],
    )
    warehouse = await _land_warehouse(prices, marked)
    await _persist(pool, marked, now)
    _emit(marked, now)
    return {
        "status": "completed",
        "success": True,
        "decision": marked["decision"],
        "as_of": marked["as_of"],
        "support": marked["support"],
        "in_well": marked["in_well"],
        "title": marked["title"],
        "warehouse": warehouse,
        "schema": schema_land,
    }


def _harvest(record: Any, now: datetime):
    import json as _json

    meta = record["metadata"] or {}
    if isinstance(meta, str):
        meta = _json.loads(meta or "{}")
    raw = meta.get("salience") if isinstance(meta, dict) else None
    try:
        salience = float(raw) if raw is not None else None
    except (TypeError, ValueError):
        salience = None
    at = record["created_at"] if isinstance(record["created_at"], datetime) else now
    return entry_from_harvest(
        id=str(record["id"]),
        buffer=str(record["buffer"]),
        text=str(record["content"] or ""),
        at=at,
        salience=salience,
    )


def _sdg_index():
    from gaius.agents.theta.tbox import class_verbalizations
    from gaius.engine.services.ontology_buffer.models import ClassRef

    return [
        ClassRef(iri=item.iri, label=item.label)
        for item in class_verbalizations()
        if len(item.label or "") >= 4
    ]


def _held(latest: Any) -> tuple[dict[str, int], tuple[str, ...]]:
    if latest is None:
        return {}, ()
    raw = latest["lines"]
    if isinstance(raw, str):
        raw = json.loads(raw)
    # A zero line is not a position. The next cycle does not reprice a
    # name the book does not hold; a passage can bring it back.
    lines = {
        str(row["symbol"]): int(row["bp"])
        for row in raw
        if int(row["bp"]) > 0 or str(row["symbol"]) == CASH
    }
    support = tuple(latest["support"] or [])
    return lines, support


def _carried(passages: list[Any], held: set[str]) -> list[str]:
    return carried_symbols(passages, held)


def _candidate(symbol: str, passages: list[Any]) -> Candidate:
    cand = Candidate(symbol=symbol)
    for passage in passages:
        if symbol in passage.symbols and len(cand.origins) < 4:
            cand.origins.append(passage.origin)
            if passage.kind:
                cand.kinds.add(passage.kind)
    return cand


def _write_reading(
    root: Any,
    now: datetime,
    passages: list[Any],
    held: set[str],
    views: dict[str, Any],
    gaps: list[str],
    *,
    memory: list[Any] | None = None,
    decision: str = "",
    as_of: str = "",
) -> None:
    text = render_dossier(
        now=now,
        passages=passages,
        held=held,
        views=views,
        gaps=gaps,
        decision=decision,
        as_of=as_of,
        memory=memory,
    )
    write_dossier(root, text)


def _as_of(prices: dict[str, list[tuple[str, float]]]) -> date:
    days = [d for series in prices.values() for d, _ in series]
    if not days:
        raise RuntimeError(f"{GURU_PRICE}\n  no dated closes")
    return date.fromisoformat(max(days))


async def _fmp_prices(symbols: list[str]) -> dict[str, list[tuple[str, float]]]:
    from gaius.engine.services.fmp_client import FMPClient, FMPClientConfig

    start = (datetime.now(timezone.utc) - timedelta(days=140)).strftime("%Y-%m-%d")
    out: dict[str, list[tuple[str, float]]] = {}
    async with FMPClient(FMPClientConfig(capture_enabled=False)) as client:
        for symbol in symbols:
            bars = await client.get_historical_eod(symbol, from_date=start)
            out[symbol] = [(str(b["t"]), float(b["c"])) for b in bars if b.get("c") is not None]
    return out


async def _thinking(prompt: str) -> str:
    from gaius.client import get_grpc_client
    from gaius.engine.services.cognition_logic import _validate_complete_response

    client = await get_grpc_client()
    if client is None:
        raise RuntimeError(
            "Portfolio cycle cannot reach thinking.\n"
            "  Guru: #PF.00000002.VIEWFAIL\n"
            "  Try: /gpu status thinking"
        )
    response = await client.call(
        service="Scheduler",
        action="complete",
        params={
            "prompt": prompt,
            "system_prompt": (
                "You answer with one JSON object. You name a symbol only "
                "when the cited passage contains that ticker."
            ),
            "agent": "thinking",
            "max_tokens": REASONING_MAX_TOKENS,
        },
    )
    text, _tokens = _validate_complete_response(response, context="portfolio_cycle")
    return text


async def _persist(pool: Any, marked: dict[str, Any], now: datetime) -> None:
    as_of = marked["as_of"]
    if isinstance(as_of, str):
        as_of = date.fromisoformat(as_of)
    async with pool.acquire() as conn:
        await conn.execute(
            """
            INSERT INTO portfolio_books (book, as_of, lines, support, meta)
            VALUES ('paper', $1, $2::jsonb, $3::text[], $4::jsonb)
            """,
            as_of,
            json.dumps(marked["lines"]),
            marked["support"],
            json.dumps({"decision": marked["decision"], "in_well": marked["in_well"], "title": marked["title"]}),
        )


async def _land_warehouse(
    prices: dict[str, list[tuple[str, float]]], marked: dict[str, Any]
) -> dict[str, Any]:
    """INSERT the closes and the book through impala_fdw kudu_scan.

    Iceberg is the same rows, not a substitute. A failed Kudu insert or a
    failed Iceberg append leaves the Agenda unwritten.
    """
    from gaius.hx.fmp_warehouse import land_iceberg, land_kudu_async

    now = datetime.now(timezone.utc)
    # The Kudu table keeps a short hot window. The covariance uses the
    # history in memory. The warehouse row is the session the book was
    # marked against, one bar per name.
    latest: dict[str, tuple[str, float]] = {}
    for symbol, bars in prices.items():
        if symbol == CASH or not bars:
            continue
        latest[symbol] = max(bars, key=lambda item: item[0])
    eod = [
        {
            "symbol": symbol,
            "bar_date": bar_date,
            "open": float(close),
            "high": float(close),
            "low": float(close),
            "close": float(close),
            "volume": None,
            "as_of": now,
        }
        for symbol, (bar_date, close) in latest.items()
    ]
    eod = await _eod_not_already_landed(eod)
    book_rows = [
        {
            "symbol": str(line["symbol"]),
            "book": "paper",
            "bp": int(line["bp"]),
            "decision": marked["decision"],
            "as_of": marked["as_of"],
        }
        for line in marked["lines"]
    ]
    ice_book = [{**row, "landed_at": now} for row in book_rows]
    eod_kudu = await land_kudu_async("eod", eod)
    book_kudu = await land_kudu_async("portfolio", book_rows)
    return {
        "eod": eod_kudu,
        "portfolio": book_kudu,
        "iceberg_eod": land_iceberg("eod", eod),
        "iceberg_portfolio": land_iceberg("portfolio", ice_book),
    }


async def _eod_not_already_landed(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    if not rows:
        return rows
    import asyncpg

    from gaius.engine.services.warehouse_ingest import warehouse_dsn

    symbols = sorted({r["symbol"] for r in rows})
    conn = await asyncpg.connect(warehouse_dsn(), timeout=60)
    try:
        have = await conn.fetch(
            "SELECT symbol, bar_date FROM fmp_eod_tier0 WHERE symbol = ANY($1::text[])",
            symbols,
        )
    finally:
        await conn.close()
    seen = {(r["symbol"], r["bar_date"]) for r in have}
    return [r for r in rows if (r["symbol"], r["bar_date"]) not in seen]


def _emit(marked: dict[str, Any], now: datetime) -> None:
    from gaius.engine.services.agenda_emit import upsert

    upsert(
        kind="note",
        title=marked["title"],
        body=marked["body"],
        now=now,
        tags=["portfolio", "paper-book"],
        intent="brief",
        slug="portfolio-book",
    )
