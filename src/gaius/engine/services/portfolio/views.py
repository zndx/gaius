"""Agent views over the aperture. A view without a cited origin is dropped.

The model may endorse a name that is not in the current book. That
endorsement is a novel line when the symbol is in the prebuilt set, or
when the cited passage actually contains the ticker. The thesis may not
be a copy of the cited text. Returning no novel line is allowed when
the model rejects at least one outsider in writing. Silence is not a
rejection.
"""

from __future__ import annotations

import json
import re
from typing import Any

from gaius.engine.services.portfolio.aperture import symbol_in_text

_EXCH_PREFIX = re.compile(
    r"^(?:NYSE|NASDAQ|NASDAQGS|NASDAQGM|AMEX|NYSEARCA|NYSEMKT|TSX|EPA|PAR)\s*:\s*"
)

GURU_VIEW = (
    "Portfolio views were not usable.\n"
    "  Guru: #PF.00000002.VIEWFAIL\n"
    "  The book was not marked."
)


def parse_views(
    raw: str,
    *,
    allowed_origins: set[str],
    universe: set[str],
    held: set[str],
    origin_titles: dict[str, str],
    outsiders: list[str],
    origin_texts: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Parse the thinking JSON. Raises when the landscape was not faced."""
    data = _object(raw)
    novel_in: list[dict[str, Any]] = list(data.get("novel") or [])
    book_in: list[dict[str, Any]] = list(data.get("book_views") or [])
    rejected: list[dict[str, str]] = []
    for row in data.get("rejected") or []:
        if not isinstance(row, dict):
            continue
        symbol = _listing(str(row.get("symbol") or ""))
        reason = str(row.get("reason") or "").strip()
        if symbol and len(reason) >= 20:
            rejected.append({"symbol": symbol, "reason": reason})

    novel = [
        v
        for v in (
            _one(row, allowed_origins, universe, origin_titles, origin_texts)
            for row in novel_in
        )
        if v is not None and v["symbol"] not in held
    ]
    book_views = [
        v
        for v in (
            _one(row, allowed_origins, universe, origin_titles, origin_texts)
            for row in book_in
        )
        if v is not None and v["symbol"] in held
    ]
    if outsiders and not novel:
        covered = {r["symbol"] for r in rejected}
        if not any(sym in covered for sym in outsiders):
            raise RuntimeError(
                f"{GURU_VIEW}\n"
                "  the reading names outsiders and the reply neither "
                "endorsed one nor rejected one in writing: "
                + ", ".join(outsiders[:8])
            )
    return {"novel": novel, "book_views": book_views, "rejected": rejected}


def _one(
    row: dict[str, Any],
    allowed_origins: set[str],
    universe: set[str],
    origin_titles: dict[str, str],
    origin_texts: dict[str, str] | None = None,
) -> dict[str, Any] | None:
    if not isinstance(row, dict):
        return None
    symbol = _listing(str(row.get("symbol") or ""))
    origin = str(row.get("origin") or "").strip()
    thesis = str(row.get("thesis") or "").strip()
    if origin not in allowed_origins or not symbol:
        return None
    in_passage = bool(
        origin_texts is not None
        and symbol_in_text(symbol, origin_texts.get(origin, ""))
    )
    if symbol not in universe and not in_passage:
        return None
    if len(thesis) < 40:
        return None
    title = origin_titles.get(origin, "")
    if title and thesis.casefold() in title.casefold():
        return None
    try:
        confidence = float(row.get("confidence"))
        excess = float(row.get("excess_annual"))
    except (TypeError, ValueError):
        return None
    if not 0.0 <= confidence <= 1.0:
        return None
    excess = max(-0.5, min(0.5, excess))
    return {
        "symbol": symbol,
        "origin": origin,
        "thesis": thesis,
        "confidence": confidence,
        "excess_annual": excess,
    }


def _listing(value: str) -> str:
    """`$NET` and `NYSE: NET` are the same listing as NET."""
    raw = (value or "").strip().upper().lstrip("$")
    return _EXCH_PREFIX.sub("", raw).strip()


def _object(raw: str) -> dict[str, Any]:
    text = (raw or "").strip()
    start = text.find("{")
    end = text.rfind("}")
    if start < 0 or end <= start:
        raise RuntimeError(f"{GURU_VIEW}\n  thinking returned no JSON object")
    try:
        data = json.loads(text[start : end + 1])
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"{GURU_VIEW}\n  thinking JSON did not parse: {exc}") from exc
    if not isinstance(data, dict):
        raise RuntimeError(f"{GURU_VIEW}\n  thinking JSON was not an object")
    return data


def apply_views(mu_by_symbol: dict[str, float], views: list[dict[str, Any]]) -> dict[str, float]:
    """Blend each view into the equilibrium mean. Confidence is the weight."""
    out = dict(mu_by_symbol)
    for view in views:
        symbol = view["symbol"]
        if symbol not in out:
            continue
        c = float(view["confidence"])
        eq = out[symbol]
        tilted = eq + float(view["excess_annual"])
        out[symbol] = (1.0 - c) * eq + c * tilted
    return out
