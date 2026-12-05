"""Outline (chapters) of a document, from its PDF bookmarks only.

Bookmarks are structured data written by the author (LaTeX beamer and most scripts have
them). Documents without bookmarks have no outline; athena does not guess one from the
text.

Each entry spans `first_page..last_page`, so a search hit can name its chapter.
"""

from dataclasses import dataclass

MAX_TITLE = 120


@dataclass(frozen=True)
class OutlineItem:
    title: str
    level: int
    first_page: int
    last_page: int


def _clean_title(text: str) -> str:
    return " ".join(text.split())[:MAX_TITLE]


def _with_ranges(entries: list[tuple[str, int, int]], page_count: int) -> list[OutlineItem]:
    """(title, level, page) sorted by page -> items with last pages.

    An entry lasts until the next entry of the same or a higher level starts.
    """
    items = []
    for i, (title, level, page) in enumerate(entries):
        end = page_count
        for _title, other_level, other_page in entries[i + 1 :]:
            if other_level <= level:
                end = max(page, other_page - 1) if other_page > page else page
                break
        items.append(OutlineItem(title, level, page, max(page, min(end, page_count))))
    return items


def from_bookmarks(bookmarks: list[tuple[str, int, int]], page_count: int) -> list[OutlineItem]:
    """`bookmarks`: (title, level starting at 1, 1-based page) in document order."""
    entries = [
        (_clean_title(t), level, page)
        for t, level, page in bookmarks
        if _clean_title(t) and 1 <= page <= max(page_count, 1)
    ]
    entries.sort(key=lambda e: e[2])
    return _with_ranges(entries, page_count)
