"""Paper rebalance reads the tape. An empty window is not a hold."""

from gaius.engine.services.rebalance import paper_rebalance


def test_filing_on_the_watchlist_is_review() -> None:
    out = paper_rebalance(
        [
            {"kind": "8-K", "symbol": "SLB", "on_watch": True},
            {"kind": "news", "symbol": "XOM", "on_watch": True},
            {"kind": "insider", "symbol": "ZZZ", "on_watch": False},
        ]
    )
    assert out["review"] == ["SLB"]
    assert out["hold"] == ["XOM"]


def test_empty_tape_has_no_names() -> None:
    assert paper_rebalance([]) == {"review": [], "hold": []}
