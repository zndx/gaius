"""The paper book is weights, a cost, and a cited outsider — or it is not a book."""

from datetime import date, datetime, timezone

import numpy as np
import pytest

from gaius.engine.services.portfolio.cycle import mark_book
from gaius.engine.services.portfolio.optimize import (
    CASH,
    optimize,
    sample_moments,
    to_basis_points,
    with_cash,
)
from gaius.engine.services.portfolio.universe import landscape
from gaius.engine.services.portfolio.views import parse_views


def _prices(symbol: str, level: float, drift: float, n: int = 40) -> list[tuple[str, float]]:
    px = level
    out = []
    for i in range(n):
        px = px * (1.0 + drift)
        out.append((f"2026-11-{(i % 27) + 1:02d}", px))
    # unique dates
    return [(f"2026-10-{(i // 27) + 1:02d}" if i >= 27 else f"2026-11-{(i % 27) + 1:02d}", p) for i, (_, p) in enumerate(
        [(d, level * ((1 + drift) ** (i + 1))) for i, d in enumerate(range(n))]
    )]


def test_one_strong_name_is_capped_and_the_rest_is_cash() -> None:
    rng = np.random.default_rng(0)
    # Stock drifts up hard; noise is small. Cash is appended inside mark/optimize.
    stock = np.cumprod(1.0 + 0.01 + rng.normal(0, 0.001, 40))
    # Build returns directly through sample_moments + optimize.
    rets = np.diff(stock) / stock[:-1]
    rets = rets.reshape(-1, 1)
    mu, sigma, _ = sample_moments(rets)
    mu_c, sigma_c = with_cash(mu, sigma)
    w0 = np.array([0.0, 1.0])
    caps = np.array([0.25, 1.0])
    w, decision, _ = optimize(mu_c, sigma_c, w0, caps, lam=3.0, cost=0.0)
    assert decision == "trade"
    assert w[0] == pytest.approx(0.25, abs=0.02)
    assert w.sum() == pytest.approx(1.0, abs=1e-6)
    points = to_basis_points(w, ["HOT", CASH])
    assert sum(bp for _, bp in points) == 10_000


def test_a_ruinous_cost_holds_cash() -> None:
    rng = np.random.default_rng(1)
    stock = np.cumprod(1.0 + 0.002 + rng.normal(0, 0.01, 40))
    rets = (np.diff(stock) / stock[:-1]).reshape(-1, 1)
    mu, sigma, _ = sample_moments(rets)
    mu_c, sigma_c = with_cash(mu, sigma)
    w0 = np.array([0.0, 1.0])
    caps = np.array([0.25, 1.0])
    w, decision, _band = optimize(mu_c, sigma_c, w0, caps, lam=8.0, cost=1.0)
    assert decision == "hold"
    assert w[1] == pytest.approx(1.0, abs=1e-6)


def test_landscape_ranks_a_broad_outsider_ahead_of_a_one_headline_name() -> None:
    now = datetime(2026, 12, 30, tzinfo=timezone.utc)
    rows = [
        {"symbol": "NEW", "kind": "news", "origin": "buf:1", "title": "one", "created_at": now},
        {"symbol": "WIDE", "kind": "news", "origin": "buf:2", "title": "a", "created_at": now},
        {"symbol": "WIDE", "kind": "8-k", "origin": "buf:3", "title": "b", "created_at": now},
        {"symbol": "HELD", "kind": "news", "origin": "buf:4", "title": "c", "created_at": now},
    ]
    cands = landscape(rows, held={"HELD"})
    assert [c.symbol for c in cands] == ["HELD", "WIDE", "NEW"]


def test_a_novel_line_must_cite_an_origin_and_face_an_outsider() -> None:
    allowed = {"buf:9"}
    universe = {"HELD", "WIDE"}
    titles = {"buf:9": "WIDE files an 8-K about a plant"}
    raw = """{"novel":[{"symbol":"WIDE","excess_annual":0.05,"confidence":0.4,
        "origin":"buf:9","thesis":"The plant raises contracted volume for three years, which the headline does not quantify."}],
        "book_views":[],"rejected":[]}"""
    parsed = parse_views(
        raw,
        allowed_origins=allowed,
        universe=universe,
        held={"HELD"},
        origin_titles=titles,
        outsiders=["WIDE"],
    )
    assert parsed["novel"][0]["symbol"] == "WIDE"
    with pytest.raises(RuntimeError, match="VIEWFAIL"):
        parse_views(
            '{"novel":[],"book_views":[],"rejected":[]}',
            allowed_origins=allowed,
            universe=universe,
            held={"HELD"},
            origin_titles=titles,
            outsiders=["WIDE"],
        )


def test_mark_book_writes_weights_that_sum_and_names_the_as_of() -> None:
    from gaius.engine.services.portfolio.universe import Candidate

    def series(level: float, drift: float) -> list[tuple[str, float]]:
        return [(f"2026-10-{(i // 1) + 1:02d}" if False else f"2026-{10 + i // 28:02d}-{(i % 28) + 1:02d}", level * ((1 + drift) ** (i + 1))) for i in range(40)]

    prices = {"HOT": series(10, 0.01), "OLD": series(10, 0.0)}
    cands = [Candidate(symbol="HOT"), Candidate(symbol="OLD")]
    views = {
        "novel": [{
            "symbol": "HOT",
            "origin": "buf:1",
            "thesis": "A second source confirms the volume guide, so this is not the same headline.",
            "confidence": 0.8,
            "excess_annual": 0.15,
        }],
        "book_views": [],
        "rejected": [],
    }
    marked = mark_book(
        prices=prices,
        candidates=cands,
        views=views,
        held_bp={"OLD": 10000},
        previous_support=("OLD",),
        as_of=date(2026, 12, 1),
        gaps=[],
    )
    assert sum(row["bp"] for row in marked["lines"]) == 10_000
    assert "Price as-of 2026-12-01" in marked["body"]


def test_a_rejected_outsider_is_not_bought_on_its_drift() -> None:
    from gaius.engine.services.portfolio.universe import Candidate

    def series(drift: float) -> list[tuple[str, float]]:
        return [
            (f"2026-{10 + i // 28:02d}-{(i % 28) + 1:02d}", 10 * ((1 + drift) ** (i + 1)))
            for i in range(40)
        ]

    marked = mark_book(
        prices={"HOT": series(0.01)},
        candidates=[Candidate(symbol="HOT")],
        views={
            "novel": [],
            "book_views": [],
            "rejected": [{"symbol": "HOT", "reason": "One congress tag is not a reason to own it."}],
        },
        held_bp={},
        previous_support=(),
        as_of=date(2026, 12, 1),
        gaps=[],
    )
    by_sym = {row["symbol"]: row["bp"] for row in marked["lines"]}
    assert by_sym["HOT"] == 0
    assert by_sym["CASH"] == 10_000
    assert "10000" in marked["body"]
    assert marked["title"]
