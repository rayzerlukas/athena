"""Outline (chapters / slide titles) of a document, rule-based.

In this order:

1. PDF bookmarks, if the PDF has any (typical for LaTeX beamer and many scripts),
2. otherwise slide titles: the first meaningful line of each page. Lines that start many
   pages (running headers such as the course name) and bare page numbers are skipped;
   consecutive pages with the same title (animation steps) become one entry,
3. for Markdown/LaTeX text files: `#` headings and `\\section{...}` commands.

Each entry spans `first_page..last_page`, so a search hit can name its chapter.
"""

import re
from collections import Counter
from dataclasses import dataclass

MAX_TITLE = 120
MAX_SLIDE_PAGES = 200
"""Documents longer than this without bookmarks are books/manuals; first lines there are
running text, not titles."""
HEADER_SHARE = 0.3
_PAGE_NUMBER = re.compile(r"^\(?\s*\d{1,4}\s*(?:/|of|von)?\s*\d{0,4}\s*\)?$", re.IGNORECASE)
_MD_HEADING = re.compile(r"^(#{1,4})\s+(.+?)\s*#*$", re.MULTILINE)
_TEX_HEADING = re.compile(r"\\(chapter|section|subsection|subsubsection)\*?\{([^}]*)\}")
_TEX_LEVEL = {"chapter": 1, "section": 1, "subsection": 2, "subsubsection": 3}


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


def _candidates(page: str) -> list[str]:
    lines = []
    for line in page.splitlines():
        line = _clean_title(line)
        if len(line) < 3 or _PAGE_NUMBER.match(line):
            continue
        lines.append(line)
        if len(lines) == 4:
            break
    return lines


def from_slides(pages: list[str]) -> list[OutlineItem]:
    """Slide titles; empty for long documents or pages without text."""
    if not pages or len(pages) > MAX_SLIDE_PAGES:
        return []
    candidates = [_candidates(p) for p in pages]
    counts = Counter(line for lines in candidates for line in set(lines))
    # a line starting every page of a short deck, or >= 30 % of a longer one
    threshold = max(min(3, len(pages)), HEADER_SHARE * len(pages))
    running = {line for line, n in counts.items() if n >= threshold}

    entries: list[tuple[str, int, int]] = []
    for page_no, lines in enumerate(candidates, start=1):
        title = next((line for line in lines if line not in running), None)
        if title is None:
            continue
        if entries and entries[-1][0] == title:
            continue  # animation step of the previous slide
        entries.append((title, 1, page_no))
    if len(entries) < 2:
        return []
    return _with_ranges(entries, len(pages))


def from_text(text: str, suffix: str) -> list[OutlineItem]:
    """Headings of a Markdown or LaTeX file (one page)."""
    entries: list[tuple[str, int, int]] = []
    if suffix == ".md":
        entries = [(_clean_title(m[2]), len(m[1]), 1) for m in _MD_HEADING.finditer(text)]
    elif suffix == ".tex":
        entries = [(_clean_title(m[2]), _TEX_LEVEL[m[1]], 1) for m in _TEX_HEADING.finditer(text)]
    return [OutlineItem(t, level, 1, 1) for t, level, _ in entries if t]


def build_outline(
    pages: list[str], bookmarks: list[tuple[str, int, int]], suffix: str
) -> list[OutlineItem]:
    if bookmarks:
        return from_bookmarks(bookmarks, len(pages))
    if suffix == ".pdf":
        return from_slides(pages)
    return from_text(pages[0] if pages else "", suffix)
