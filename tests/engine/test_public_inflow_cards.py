"""Public landing cards come from feed URLs, never KB paths."""

from datetime import date

from gaius.engine.services.collection_service import (
    OPTIONAL_CARD_SUMMARIES,
    REQUIRED_CARD_SUMMARY,
    inflow_should_admit,
    public_card_source_type,
)


def test_public_card_source_type_arxiv() -> None:
    assert public_card_source_type("arxiv") == "arxiv"
    assert public_card_source_type("biorxiv") == "arxiv"
    assert public_card_source_type("rss") == "web"
    assert public_card_source_type("docs") == "web"


def test_inflow_admits_when_the_feed_is_newer_than_the_ready_pool() -> None:
    dec10 = date(2026, 12, 10)
    dec13 = date(2026, 12, 13)
    assert inflow_should_admit(8, dec10, dec13) is True
    assert inflow_should_admit(8, dec13, dec13) is False
    assert inflow_should_admit(0, None, None) is True
    assert inflow_should_admit(4, dec10, None) is False
    assert inflow_should_admit(0, None, dec13) is True


def test_card_page_requires_local_open_weights() -> None:
    """LuxCore + local OW are mandatory; Brave/Cerebras vary with API/budget."""
    assert REQUIRED_CARD_SUMMARY == "open_weights"
    # 2026-09-06: Cerebras is reserved for interactive agent-rtc workloads; the
    # non-interactive pipeline produces only the Brave frontier panel as optional.
    assert OPTIONAL_CARD_SUMMARIES == ("frontier",)
    assert REQUIRED_CARD_SUMMARY not in OPTIONAL_CARD_SUMMARIES
