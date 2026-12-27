"""Paging and deduplication rules for an X bookmark sync.

The folder-contents endpoint currently returns at most 20 posts and omits
``next_token`` even when the folder holds more. A missing token is the end
of a timeline page. It is not the end of a folder page that came back full.
"""

from __future__ import annotations

from typing import Protocol

# X has confirmed this cap: a folder page stops at 20 and does not paginate.
FOLDER_SILENT_CAP = 20
BOOKMARK_PAGE_SIZE = 100
# Stay under the published 15-minute allowances (180 timeline, 50 folder).
BOOKMARK_PAGES_PER_RUN = 30
FOLDER_PAGES_PER_RUN = 40


class _HasIdentity(Protocol):
    tweet_id: str
    folder_id: str | None


def folder_listing_done(result_count: int, next_token: str | None) -> bool:
    """A folder listing is finished when this page is not the silent 20-post cap.

    A next token means more pages. A page of exactly 20 with no token is the
    current X behavior for a folder that still has more posts, so it stays open.
    Any other page with no token, including a full page of 100, is the end.
    """
    if next_token:
        return False
    return result_count != FOLDER_SILENT_CAP


def timeline_listing_done(next_token: str | None) -> bool:
    """The bookmark timeline is finished when the page has no next token."""
    return not next_token


def collapse_by_tweet_id(bookmarks: list[_HasIdentity]) -> list[_HasIdentity]:
    """One object per post. A later copy supplies the folder when the first has none."""
    by_id: dict[str, _HasIdentity] = {}
    for bookmark in bookmarks:
        previous = by_id.get(bookmark.tweet_id)
        if previous is None or (previous.folder_id is None and bookmark.folder_id is not None):
            by_id[bookmark.tweet_id] = bookmark
    return list(by_id.values())
