"""The aperture keeps a ticker that a headline filter would drop."""

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from gaius.engine.services.portfolio.aperture import (
    buffer_passage,
    carried_symbols,
    choose_passages,
    clean_symbol,
    read_kb_passages,
    render_dossier,
    share_calendar,
    symbol_in_text,
    tokens_in,
    write_dossier,
)
from gaius.engine.services.portfolio.views import parse_views


NOW = datetime(2026, 12, 30, tzinfo=timezone.utc)


def _row(**kwargs):
    base = {
        "id": "1",
        "buffer": "prospects",
        "metadata": {},
        "content": "",
        "created_at": NOW,
        "compacted": False,
    }
    base.update(kwargs)
    return base


def test_dollar_and_exchange_tickers_are_kept_and_role_words_are_not() -> None:
    text = "Balance $RSP with $NET or $JPM. $EPS is not a listing. NYSE: FPI farms."
    assert tokens_in(text) == {"RSP", "NET", "JPM", "FPI"}
    assert symbol_in_text("NET", text)
    assert not symbol_in_text("NETWORK", "$NETWORK")
    assert not symbol_in_text("EPS", text)
    assert clean_symbol("ETF") == ""
    assert clean_symbol("brk.b") == "BRK.B"
    math = "stabilizes in $O(n)$ with $N$ nodes of graph $G=(V,E)$ and send $X to"
    assert tokens_in(math) == set()
    assert tokens_in("symbol: V\nNYSE: F") == {"V", "F"}


def test_a_compacted_prose_ticker_outranks_a_pile_of_headlines() -> None:
    headlines = [
        buffer_passage(_row(
            id=str(i),
            metadata={"symbol": f"N{i}", "kind": "news"},
            content="one line",
            created_at=NOW,
        ))
        for i in range(10)
    ]
    article = buffer_passage(_row(
        id="old",
        metadata={"kind": "compaction", "symbol": ""},
        content="x" * 500 + " The sleeve holds $JPM against a cash-flow ETF and $RSP.",
        created_at=NOW - timedelta(days=20),
        compacted=True,
    ))
    chosen = choose_passages([*headlines, article], [], now=NOW)
    origins = [passage.origin for passage in chosen]
    assert "buf:old" in origins
    assert "JPM" in article.symbols
    assert "RSP" in article.symbols


def test_a_cited_passage_admits_a_symbol_the_prebuilt_set_does_not_hold() -> None:
    passage = buffer_passage(_row(
        id="9",
        metadata={"kind": "article", "symbol": ""},
        content="A cash-flow ETF $RSP balanced with $NET, and $JPM on the other side.",
    ))
    raw = """{"novel":[
        {"symbol":"NET","excess_annual":0.04,"confidence":0.5,"origin":"buf:9",
         "thesis":"The passage pairs the network name with the equal-weight sleeve, which is a balance rather than a headline."},
        {"symbol":"FPI","excess_annual":0.04,"confidence":0.5,"origin":"buf:9",
         "thesis":"Organic farmland was discussed in general and this sentence invents a ticker."}
    ], "book_views":[], "rejected":[]}"""
    parsed = parse_views(
        raw,
        allowed_origins={"buf:9"},
        universe=set(),
        held=set(),
        origin_titles={"buf:9": passage.shown[:240]},
        outsiders=["RSP", "NET", "JPM"],
        origin_texts={"buf:9": passage.shown},
    )
    assert [view["symbol"] for view in parsed["novel"]] == ["NET"]


def test_a_dollar_or_exchange_prefix_still_cites_the_listing() -> None:
    passage = buffer_passage(_row(
        id="9",
        content="The sleeve holds $NET next to the bank.",
    ))
    raw = """{"novel":[{"symbol":"NYSE: NET","excess_annual":0.04,"confidence":0.5,
        "origin":"buf:9","thesis":"The passage names the network operator as a sleeve, which is a balance rather than a headline."}],
        "book_views":[],
        "rejected":[{"symbol":"$INTC","reason":"No passage in this reading gives Intel a new fact."}]}"""
    parsed = parse_views(
        raw,
        allowed_origins={"buf:9"},
        universe=set(),
        held=set(),
        origin_titles={"buf:9": passage.shown[:240]},
        outsiders=["NET", "INTC"],
        origin_texts={"buf:9": passage.shown},
    )
    assert parsed["novel"][0]["symbol"] == "NET"
    assert parsed["rejected"][0]["symbol"] == "INTC"


def test_omitting_origin_texts_still_requires_the_prebuilt_set() -> None:
    raw = """{"novel":[{"symbol":"WIDE","excess_annual":0.05,"confidence":0.4,
        "origin":"buf:9","thesis":"The plant raises contracted volume for three years, which the headline does not quantify."}],
        "book_views":[],"rejected":[]}"""
    parsed = parse_views(
        raw,
        allowed_origins={"buf:9"},
        universe={"WIDE"},
        held=set(),
        origin_titles={"buf:9": "WIDE files an 8-K about a plant"},
        outsiders=["WIDE"],
    )
    assert parsed["novel"][0]["symbol"] == "WIDE"


def test_the_dossier_carries_a_symbol_into_the_next_reading(tmp_path: Path) -> None:
    (tmp_path / "current" / "prospects" / "net").mkdir(parents=True)
    note = tmp_path / "current" / "prospects" / "net" / "synthesis.md"
    note.write_text(
        "---\nsymbol: \"NET\"\n---\n\nCloudflare sits with $RSP in the same sleeve.\n",
        encoding="utf-8",
    )
    prior = render_dossier(
        now=NOW - timedelta(days=1),
        passages=[],
        held=set(),
        views={
            "novel": [{
                "symbol": "JPM",
                "origin": "buf:1",
                "thesis": "The bank was named in the prior reading and is still in the note.",
            }],
            "rejected": [],
        },
        gaps=[],
    )
    # The prior reading's carried list is empty because no passage was
    # supplied. Stamp the symbol the way a real dossier would.
    prior = prior.replace("## Carried\n\n- (no ticker in this reading)", "## Carried\n\n- $JPM (outsider) buf:1")
    write_dossier(tmp_path, prior)
    passages = read_kb_passages(tmp_path, NOW)
    origins = {passage.origin for passage in passages}
    assert "kb:current/aperture/landscape.md" in origins
    assert "kb:current/prospects/net/synthesis.md" in origins
    symbols = {sym for passage in passages for sym in passage.symbols}
    assert {"JPM", "NET", "RSP"} <= symbols
    chosen = choose_passages([], passages, now=NOW)
    assert "JPM" in carried_symbols(chosen, set())
    missing = tmp_path / "nope"
    with pytest.raises(RuntimeError, match="NOKB"):
        read_kb_passages(missing, NOW)


def test_a_name_that_missed_the_prompt_stays_on_the_carried_list() -> None:
    shown = buffer_passage(_row(id="1", content="Held sleeve $RSP."))
    missed = buffer_passage(_row(
        id="2",
        content="Organic farmland, NYSE: FPI, was in a compacted filing.",
        compacted=True,
        created_at=NOW - timedelta(days=30),
    ))
    text = render_dossier(
        now=NOW,
        passages=[shown],
        held=set(),
        views=None,
        gaps=[],
        memory=[shown, missed],
    )
    assert "$FPI" in text
    assert "$RSP" in text
    assert "### buf:2" not in text


def test_a_new_listing_without_a_shared_calendar_is_a_gap_not_a_position() -> None:
    held_days = [(f"2026-10-{(i % 28) + 1:02d}", 10.0 + i) for i in range(30)]
    novel_days = [("2026-12-30", 5.0)]
    kept, gaps = share_calendar(
        {"HELD": held_days, "NEW": novel_days},
        ["HELD"],
        ["NEW"],
    )
    assert kept == ["HELD"]
    assert gaps == ["NEW"]
