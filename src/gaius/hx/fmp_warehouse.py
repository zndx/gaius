"""Typed FMP warehouse tables (THS: Kudu ``fmp_*_tier0`` + Postgres views).

Not ``raw.fmp_exchange`` JSON blobs. Starter Annual columns only.
Scratch IRIs until Aegir admits them into sdg-corpora (K15).
Kudu INSERT via impala_fdw ``kudu_scan`` is the land path; Polarisfork
Iceberg ``gaius.fmp.*`` is a best-effort copy. Metabase reads
``warehouse.v_fmp_*`` (not Gaius :3100 ``meta.*``).
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any

log = logging.getLogger("gaius.hx.fmp_warehouse")

GURU = "#FMP.00000010.WAREHOUSE"
NAMESPACE = "gaius.fmp"
VIEW_NAMESPACE = "warehouse"

# Scratch SDG-shaped IRIs — not Aegir-admitted. Projector writes these
# into Metabase field settings.scientific; do not pretend they are OWL TBox.
COLUMN_IRIS: dict[str, dict[str, str]] = {
    "profile": {
        "symbol": "https://signals.zndx.org/sdg#TickerSymbol",
        "name": "https://signals.zndx.org/sdg#OrganizationName",
        "exchange": "https://signals.zndx.org/sdg#MarketExchange",
        "sector": "https://signals.zndx.org/sdg#IndustrySector",
        "industry": "https://signals.zndx.org/sdg#IndustryClassification",
        "market_cap": "https://signals.zndx.org/sdg#MarketCapitalization",
        "as_of": "https://signals.zndx.org/sdg#ObservationTime",
    },
    "filings": {
        "symbol": "https://signals.zndx.org/sdg#TickerSymbol",
        "form": "https://signals.zndx.org/sdg#SecFormType",
        "filed": "https://signals.zndx.org/sdg#SecFilingDate",
        "url": "https://signals.zndx.org/sdg#SecFilingUrl",
        "as_of": "https://signals.zndx.org/sdg#ObservationTime",
    },
    "earnings": {
        "symbol": "https://signals.zndx.org/sdg#TickerSymbol",
        "announced": "https://signals.zndx.org/sdg#EarningsAnnouncementDate",
        "eps": "https://signals.zndx.org/sdg#EarningsPerShare",
        "eps_estimated": "https://signals.zndx.org/sdg#EarningsPerShareEstimate",
        "as_of": "https://signals.zndx.org/sdg#ObservationTime",
    },
    "quote": {
        "symbol": "https://signals.zndx.org/sdg#TickerSymbol",
        "price": "https://signals.zndx.org/sdg#LastTradePrice",
        "change": "https://signals.zndx.org/sdg#PriceChange",
        "change_percent": "https://signals.zndx.org/sdg#PriceChangePercent",
        "volume": "https://signals.zndx.org/sdg#TradeVolume",
        "as_of": "https://signals.zndx.org/sdg#ObservationTime",
    },
    "eod": {
        "symbol": "https://signals.zndx.org/sdg#TickerSymbol",
        "bar_date": "https://signals.zndx.org/sdg#TradingSessionDate",
        "open": "https://signals.zndx.org/sdg#SessionOpenPrice",
        "high": "https://signals.zndx.org/sdg#SessionHighPrice",
        "low": "https://signals.zndx.org/sdg#SessionLowPrice",
        "close": "https://signals.zndx.org/sdg#SessionClosePrice",
        "volume": "https://signals.zndx.org/sdg#TradeVolume",
        "as_of": "https://signals.zndx.org/sdg#ObservationTime",
    },
}

# Metabase / Postgres face. Last path segment is what ProjectWarehouse matches.
VIEW_NAMES = {
    "profile": f"{VIEW_NAMESPACE}.v_fmp_profile",
    "filings": f"{VIEW_NAMESPACE}.v_fmp_filings",
    "earnings": f"{VIEW_NAMESPACE}.v_fmp_earnings",
    "quote": f"{VIEW_NAMESPACE}.v_fmp_quote",
    "eod": f"{VIEW_NAMESPACE}.v_fmp_eod",
    "portfolio": f"{VIEW_NAMESPACE}.v_fmp_portfolio",
}

KUDU_TABLES = {
    "profile": "fmp_profile_tier0",
    "filings": "fmp_filings_tier0",
    "earnings": "fmp_earnings_tier0",
    "quote": "fmp_quote_tier0",
    "eod": "fmp_eod_tier0",
    "portfolio": "fmp_portfolio_tier0",
}

INSERT_SQL = {
    "profile": """
        INSERT INTO fmp_profile_tier0 (
            epoch_hour, ts_ns, symbol, name, exchange, sector, industry,
            market_cap, website, description
        ) VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10)
        """,
    "filings": """
        INSERT INTO fmp_filings_tier0 (
            epoch_hour, ts_ns, symbol, form, filed, url
        ) VALUES ($1, $2, $3, $4, $5, $6)
        """,
    "earnings": """
        INSERT INTO fmp_earnings_tier0 (
            epoch_hour, ts_ns, symbol, announced, eps, eps_estimated
        ) VALUES ($1, $2, $3, $4, $5, $6)
        """,
    "quote": """
        INSERT INTO fmp_quote_tier0 (
            epoch_hour, ts_ns, symbol, name, exchange, price, change,
            change_percent, volume, day_low, day_high
        ) VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)
        """,
    "eod": """
        INSERT INTO fmp_eod_tier0 (
            epoch_hour, ts_ns, symbol, bar_date, open, high, low, close, volume
        ) VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9)
        """,
    "portfolio": """
        INSERT INTO fmp_portfolio_tier0 (
            epoch_hour, ts_ns, symbol, book, bp, decision, as_of
        ) VALUES ($1, $2, $3, $4, $5, $6, $7)
        """,
}

# ServerQuery stream → warehouse table (projection on the wire; SoR is Kudu).
STREAM_TABLE = {
    "quote": "quote",
    "eod": "eod",
    "price": "eod",
    "profile": "profile",
    "filings": "filings",
    "eight_k": "filings",
    "8k": "filings",
    "earnings": "earnings",
    "calendar": "earnings",
}


def _schema_profile():
    from pyiceberg.schema import Schema
    from pyiceberg.types import DoubleType, NestedField, StringType, TimestamptzType

    return Schema(
        NestedField(1, "symbol", StringType(), required=True),
        NestedField(2, "name", StringType(), required=False),
        NestedField(3, "exchange", StringType(), required=False),
        NestedField(4, "sector", StringType(), required=False),
        NestedField(5, "industry", StringType(), required=False),
        NestedField(6, "market_cap", DoubleType(), required=False),
        NestedField(7, "website", StringType(), required=False),
        NestedField(8, "description", StringType(), required=False),
        NestedField(9, "as_of", TimestamptzType(), required=True),
    )


def _schema_filings():
    from pyiceberg.schema import Schema
    from pyiceberg.types import NestedField, StringType, TimestamptzType

    return Schema(
        NestedField(1, "symbol", StringType(), required=True),
        NestedField(2, "form", StringType(), required=False),
        NestedField(3, "filed", StringType(), required=False),
        NestedField(4, "url", StringType(), required=False),
        NestedField(5, "as_of", TimestamptzType(), required=True),
    )


def _schema_earnings():
    from pyiceberg.schema import Schema
    from pyiceberg.types import DoubleType, NestedField, StringType, TimestamptzType

    return Schema(
        NestedField(1, "symbol", StringType(), required=True),
        NestedField(2, "date", StringType(), required=False),
        NestedField(3, "eps", DoubleType(), required=False),
        NestedField(4, "eps_estimated", DoubleType(), required=False),
        NestedField(5, "as_of", TimestamptzType(), required=True),
    )


def _schema_quote():
    from pyiceberg.schema import Schema
    from pyiceberg.types import DoubleType, LongType, NestedField, StringType, TimestamptzType

    return Schema(
        NestedField(1, "symbol", StringType(), required=True),
        NestedField(2, "name", StringType(), required=False),
        NestedField(3, "exchange", StringType(), required=False),
        NestedField(4, "price", DoubleType(), required=False),
        NestedField(5, "change", DoubleType(), required=False),
        NestedField(6, "change_percent", DoubleType(), required=False),
        NestedField(7, "volume", LongType(), required=False),
        NestedField(8, "day_low", DoubleType(), required=False),
        NestedField(9, "day_high", DoubleType(), required=False),
        NestedField(10, "as_of", TimestamptzType(), required=True),
    )


def _schema_eod():
    from pyiceberg.schema import Schema
    from pyiceberg.types import DoubleType, LongType, NestedField, StringType, TimestamptzType

    return Schema(
        NestedField(1, "symbol", StringType(), required=True),
        NestedField(2, "bar_date", StringType(), required=True),
        NestedField(3, "open", DoubleType(), required=False),
        NestedField(4, "high", DoubleType(), required=False),
        NestedField(5, "low", DoubleType(), required=False),
        NestedField(6, "close", DoubleType(), required=False),
        NestedField(7, "volume", LongType(), required=False),
        NestedField(8, "as_of", TimestamptzType(), required=True),
    )


def _schema_portfolio():
    from pyiceberg.schema import Schema
    from pyiceberg.types import IntegerType, NestedField, StringType, TimestamptzType

    return Schema(
        NestedField(1, "symbol", StringType(), required=True),
        NestedField(2, "book", StringType(), required=True),
        NestedField(3, "bp", IntegerType(), required=True),
        NestedField(4, "decision", StringType(), required=False),
        NestedField(5, "as_of", StringType(), required=True),
        NestedField(6, "landed_at", TimestamptzType(), required=True),
    )


SCHEMAS = {
    "profile": _schema_profile,
    "filings": _schema_filings,
    "earnings": _schema_earnings,
    "quote": _schema_quote,
    "eod": _schema_eod,
    "portfolio": _schema_portfolio,
}


def _now() -> datetime:
    return datetime.now(timezone.utc)


def flatten_profile(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    now = _now()
    out = []
    for row in items:
        cap = row.get("market_cap")
        try:
            cap_f = float(cap) if cap is not None else None
        except (TypeError, ValueError):
            cap_f = None
        out.append(
            {
                "symbol": str(row.get("symbol") or "").upper(),
                "name": str(row.get("name") or "") or None,
                "exchange": str(row.get("exchange") or "") or None,
                "sector": str(row.get("sector") or "") or None,
                "industry": str(row.get("industry") or "") or None,
                "market_cap": cap_f,
                "website": str(row.get("website") or "") or None,
                "description": str(row.get("description") or "") or None,
                "as_of": now,
            }
        )
    return [r for r in out if r["symbol"]]


def flatten_filings(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    now = _now()
    out = []
    for row in items:
        out.append(
            {
                "symbol": str(row.get("symbol") or "").upper(),
                "form": str(row.get("form") or "") or None,
                "filed": str(row.get("filed") or "") or None,
                "url": str(row.get("url") or "") or None,
                "as_of": now,
            }
        )
    return [r for r in out if r["symbol"]]


def flatten_earnings(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    now = _now()
    out = []
    for row in items:
        def _f(key: str) -> float | None:
            v = row.get(key)
            if v is None:
                v = row.get("epsEstimated") if key == "eps_estimated" else v
            try:
                return float(v) if v is not None and v != "" else None
            except (TypeError, ValueError):
                return None

        announced = str(row.get("announced") or row.get("date") or row.get("epsDate") or "") or None
        out.append(
            {
                "symbol": str(row.get("symbol") or "").upper(),
                "announced": announced,
                "date": announced,
                "eps": _f("eps"),
                "eps_estimated": _f("eps_estimated") or _f("epsEstimated"),
                "as_of": now,
            }
        )
    return [r for r in out if r["symbol"]]


def _fnum(row: dict[str, Any], *keys: str) -> float | None:
    for key in keys:
        v = row.get(key)
        if v in (None, ""):
            continue
        try:
            return float(v)
        except (TypeError, ValueError):
            continue
    return None


def flatten_quote(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    now = _now()
    out = []
    for row in items:
        price = _fnum(row, "price", "close")
        vol = _fnum(row, "volume")
        out.append(
            {
                "symbol": str(row.get("symbol") or "").upper(),
                "name": str(row.get("name") or row.get("title") or "") or None,
                "exchange": str(row.get("exchange") or "") or None,
                "price": price,
                "change": _fnum(row, "change"),
                "change_percent": _fnum(row, "change_percent", "changesPercentage"),
                "volume": int(vol) if vol is not None else None,
                "day_low": _fnum(row, "day_low", "dayLow"),
                "day_high": _fnum(row, "day_high", "dayHigh"),
                "as_of": now,
            }
        )
    return [r for r in out if r["symbol"] and r["price"] is not None]


def flatten_eod(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    now = _now()
    out = []
    for row in items:
        bar = str(row.get("bar_date") or row.get("as_of") or row.get("title") or row.get("date") or "")[:10]
        close = _fnum(row, "close", "c", "price")
        vol = _fnum(row, "volume")
        out.append(
            {
                "symbol": str(row.get("symbol") or "").upper(),
                "bar_date": bar or None,
                "open": _fnum(row, "open", "o"),
                "high": _fnum(row, "high", "h"),
                "low": _fnum(row, "low", "l"),
                "close": close,
                "volume": int(vol) if vol is not None else None,
                "as_of": now,
            }
        )
    return [r for r in out if r["symbol"] and r["bar_date"] and r["close"] is not None]


FLATTEN = {
    "profile": flatten_profile,
    "quote": flatten_quote,
    "filings": flatten_filings,
    "earnings": flatten_earnings,
    "calendar": flatten_earnings,
    "eod": flatten_eod,
    "price": flatten_eod,
}


def ensure_table(catalog: Any, name: str) -> Any:
    if name not in SCHEMAS:
        raise RuntimeError(f"{GURU} unknown warehouse table {name!r}")
    table_id = f"{NAMESPACE}.{name}"
    try:
        return catalog.load_table(table_id)
    except Exception:
        try:
            catalog.create_namespace(NAMESPACE)
        except Exception:
            pass
        return catalog.create_table(table_id, schema=SCHEMAS[name]())


def kudu_rows(name: str, rows: list[dict[str, Any]]) -> list[tuple[Any, ...]]:
    """THS tuples for ``fmp_*_tier0``. Unique ts_ns per row (PK)."""
    if name not in KUDU_TABLES:
        raise RuntimeError(f"{GURU} unknown warehouse table {name!r}")
    now = _now()
    ts0 = int(now.timestamp() * 1_000_000_000)
    eh = int(now.timestamp()) // 3600
    out: list[tuple[Any, ...]] = []
    for i, row in enumerate(rows):
        ts_ns = ts0 + i
        symbol = str(row.get("symbol") or "").upper()
        if not symbol:
            continue
        if name == "profile":
            out.append(
                (
                    eh,
                    ts_ns,
                    symbol,
                    row.get("name"),
                    row.get("exchange"),
                    row.get("sector"),
                    row.get("industry"),
                    row.get("market_cap"),
                    row.get("website"),
                    row.get("description"),
                )
            )
        elif name == "filings":
            out.append(
                (
                    eh,
                    ts_ns,
                    symbol,
                    row.get("form"),
                    row.get("filed"),
                    row.get("url"),
                )
            )
        elif name == "quote":
            out.append(
                (
                    eh,
                    ts_ns,
                    symbol,
                    row.get("name"),
                    row.get("exchange"),
                    row.get("price"),
                    row.get("change"),
                    row.get("change_percent"),
                    row.get("volume"),
                    row.get("day_low"),
                    row.get("day_high"),
                )
            )
        elif name == "portfolio":
            out.append(
                (
                    eh,
                    ts_ns,
                    symbol,
                    str(row.get("book") or "paper"),
                    int(row.get("bp") or 0),
                    row.get("decision"),
                    str(row.get("as_of") or "")[:10],
                )
            )
        elif name == "eod":
            bar = str(row.get("bar_date") or "")[:10]
            try:
                day = datetime.strptime(bar, "%Y-%m-%d").replace(tzinfo=timezone.utc)
                eh_bar = int(day.timestamp()) // 3600
                ts_bar = int(day.timestamp() * 1_000_000_000) + i
            except ValueError:
                eh_bar, ts_bar = eh, ts_ns
            # Hot ranges cover a few days. An older session is recorded in
            # the current hour; bar_date still names the session.
            if abs(eh_bar - eh) > 4 * 24:
                eh_bar, ts_bar = eh, ts_ns
            out.append(
                (
                    eh_bar,
                    ts_bar,
                    symbol,
                    bar,
                    row.get("open"),
                    row.get("high"),
                    row.get("low"),
                    row.get("close"),
                    row.get("volume"),
                )
            )
        else:
            out.append(
                (
                    eh,
                    ts_ns,
                    symbol,
                    row.get("announced") or row.get("date"),
                    row.get("eps"),
                    row.get("eps_estimated"),
                )
            )
    return out


def _result(name: str, n: int, **extra: Any) -> dict[str, Any]:
    return {
        "ok": True,
        "table": VIEW_NAMES[name],
        "kudu_table": KUDU_TABLES[name],
        "rows": n,
        "iris": dict(COLUMN_IRIS.get(name, {})),
        **extra,
    }


async def _ensure_day_partitions(conn: Any, hour: int, table: str) -> None:
    """Add the day range on the table being inserted.

    Impala DDL is not required for a kudu_scan insert when
    ``signals_kudu_create`` already ranged the tablets. A missing Impala
    name must not block the other FMP tables.
    """
    from gaius.engine.services.warehouse_ingest import HOURS_PER_DAY, day_floor

    day0 = day_floor(hour)
    for d in (day0, day0 + HOURS_PER_DAY):
        add = (
            f"ALTER TABLE signals_dataproducts.{table} "
            f"ADD RANGE PARTITION {d} <= VALUES < {d + HOURS_PER_DAY}"
        )
        try:
            await conn.fetchval("SELECT impala_fdw_exec($1, $2)", "impala_kudu_srv", add)
        except Exception as e:
            msg = " ".join(str(e).split()).lower()
            if any(
                tok in msg
                for tok in ("already", "overlap", "conflict", "could not resolve")
            ):
                continue
            raise RuntimeError(
                f"{GURU} ADD RANGE PARTITION {table} failed: {e}\n"
                "  Create via signals_kudu_create (libkudu_client), "
                "register catalog_tables, then "
                "gaius scripts/warehouse/fmp-fdw.sql. "
                "Do not Python-impyla HS2 CREATE."
            ) from e


async def land_kudu_async(name: str, rows: list[dict[str, Any]], *, conn: Any | None = None) -> dict[str, Any]:
    payload = kudu_rows(name, rows)
    if not payload:
        return _result(name, 0)
    sql = INSERT_SQL[name]
    own = conn is None
    if own:
        import asyncpg
        from gaius.engine.services.warehouse_ingest import warehouse_dsn

        try:
            conn = await asyncpg.connect(warehouse_dsn(), timeout=60)
        except Exception as e:
            raise RuntimeError(
                f"{GURU} warehouse DSN unavailable: {e}\n"
                "  Gaius :5444 impala_fdw is the land path. "
                "Do not write meta.* on :3100."
            ) from e
    try:
        await _ensure_day_partitions(conn, int(payload[0][0]), KUDU_TABLES[name])
        await conn.executemany(sql, payload)
    except Exception as e:
        raise RuntimeError(
            f"{GURU} INSERT {KUDU_TABLES[name]} failed: {e}\n"
            "  Need signals_kudu_create + catalog_tables + "
            "scripts/warehouse/fmp-fdw.sql on :5444 (impala_fdw kudu_scan)."
        ) from e
    finally:
        if own and conn is not None:
            await conn.close()
    return _result(name, len(payload))


def land_kudu(
    name: str,
    rows: list[dict[str, Any]],
    *,
    execute: Any | None = None,
) -> dict[str, Any]:
    """INSERT typed rows into Kudu ``fmp_*_tier0`` via impala_fdw. Fail-closed."""
    if name not in KUDU_TABLES:
        raise RuntimeError(f"{GURU} unknown warehouse table {name!r}")
    if not rows:
        return _result(name, 0)
    payload = kudu_rows(name, rows)
    if execute is not None:
        execute(INSERT_SQL[name], payload)
        return _result(name, len(payload))
    import asyncio

    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(land_kudu_async(name, rows))
    raise RuntimeError(
        f"{GURU} land_kudu called from a running loop; use land_kudu_async"
    )


def land_iceberg(name: str, rows: list[dict[str, Any]], *, catalog: Any | None = None) -> dict[str, Any]:
    """Append typed rows to Polarisfork Iceberg ``gaius.fmp.<name>`` (copy)."""
    if name not in SCHEMAS:
        raise RuntimeError(f"{GURU} unknown warehouse table {name!r}")
    if not rows:
        return {"table": f"{NAMESPACE}.{name}", "rows": 0, "ok": True}
    if catalog is None:
        from gaius.hx.catalog import get_catalog

        try:
            catalog = get_catalog()
        except Exception as e:
            raise RuntimeError(
                f"{GURU} Polarisfork catalog unavailable: {e}\n"
                "  Iceberg REST is the copy path. Kudu via FDW is the land path."
            ) from e
    import pyarrow as pa

    table = ensure_table(catalog, name)
    ice_rows = [{k: v for k, v in r.items() if k != "announced"} for r in rows]
    arrow = pa.Table.from_pylist(ice_rows, schema=table.schema().as_arrow())
    table.append(arrow)
    snap = table.current_snapshot()
    return {
        "ok": True,
        "table": f"{NAMESPACE}.{name}",
        "rows": len(rows),
        "snapshot_id": getattr(snap, "snapshot_id", None),
        "iris": dict(COLUMN_IRIS.get(name, {})),
    }


def land(
    name: str,
    rows: list[dict[str, Any]],
    *,
    catalog: Any | None = None,
    execute: Any | None = None,
) -> dict[str, Any]:
    """Kudu FDW INSERT (required). Polarisfork Iceberg is a best-effort copy."""
    if name not in SCHEMAS:
        raise RuntimeError(f"{GURU} unknown warehouse table {name!r}")
    result = land_kudu(name, rows, execute=execute)
    if execute is not None:
        return result
    try:
        result["iceberg"] = land_iceberg(name, rows, catalog=catalog)
    except Exception as e:
        log.warning("polarisfork copy skipped: %s", e)
        result["iceberg"] = {"ok": False, "error": str(e)[:200]}
    return result
