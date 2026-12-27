"""Bookmark paging stops at the real end, and a post is stored once."""

from types import SimpleNamespace

from gaius.engine.services.x_bookmark_pages import (
    FOLDER_SILENT_CAP,
    collapse_by_tweet_id,
    folder_listing_done,
    timeline_listing_done,
)


def test_folder_page_of_twenty_without_a_token_is_not_finished() -> None:
    assert folder_listing_done(FOLDER_SILENT_CAP, None) is False
    assert folder_listing_done(FOLDER_SILENT_CAP, "next") is False


def test_short_folder_page_without_a_token_is_finished() -> None:
    assert folder_listing_done(7, None) is True
    assert folder_listing_done(0, None) is True
    assert folder_listing_done(100, None) is True


def test_timeline_ends_only_when_the_token_is_absent() -> None:
    assert timeline_listing_done(None) is True
    assert timeline_listing_done("") is True
    assert timeline_listing_done("7140dibd") is False


def test_collapse_keeps_one_row_and_the_folder_we_learned() -> None:
    first = SimpleNamespace(tweet_id="1", folder_id=None)
    again = SimpleNamespace(tweet_id="1", folder_id="folder-a")
    other = SimpleNamespace(tweet_id="2", folder_id="folder-b")
    collapsed = collapse_by_tweet_id([first, again, other, again])
    by_id = {item.tweet_id: item for item in collapsed}
    assert set(by_id) == {"1", "2"}
    assert by_id["1"].folder_id == "folder-a"
    assert by_id["2"].folder_id == "folder-b"
