"""Deadlines of ILIAS exercise assignments, read from pages PFERD saved while crawling.

PFERD downloads the files of exercise assignments but ignores their deadlines. With its
`dump_pages` option it saves every crawled page (`NNNN.html` plus `index.jsonl` with the
URLs) to `<data_dir>/.pferd-pages/<crawler>/<run>/`. After a crawl, athena reads the pages
of exercise assignments (`ass_id=` in the URL) from the newest run of each crawler and
removes older runs.

The parser is deliberately tolerant: it looks for an assignment title and a labelled
deadline ("Abgabetermin", "Ende der Bearbeitungszeit", "Deadline", "Edit Until", ...)
in the visible text, either per list item (ILIAS UI `il-item`) or for the whole page.
"""

import datetime as dt
import json
import re
import shutil
from dataclasses import dataclass
from pathlib import Path
from zoneinfo import ZoneInfo

from bs4 import BeautifulSoup, Tag
from PFERD.crawl.ilias.kit_ilias_html import demangle_date

from athena.deadlines import deadline_from_text

DUMP_DIR = ".pferd-pages"
"""Relative to the data directory; hidden, so the indexer ignores it."""

_LABEL = re.compile(
    r"(?:abgabetermin|abgabeschluss|abgabefrist|ende\s+der\s+bearbeitungszeit"
    r"|bearbeitungszeit\s+endet|bearbeiten\s+bis|deadline|edit\s+until"
    r"|end\s+of\s+(?:the\s+)?submission\s+period|submission\s+deadline)",
    re.IGNORECASE,
)
_WEEKDAY_PREFIX = re.compile(
    r"^(?:montag|dienstag|mittwoch|donnerstag|freitag|samstag|sonntag|monday|tuesday"
    r"|wednesday|thursday|friday|saturday|sunday),?\s*",
    re.IGNORECASE,
)
_SEPARATOR = " ¦ "


@dataclass(frozen=True)
class ExerciseDeadline:
    crawler: str
    title: str
    due_at: dt.datetime


def _parse_value(value: str, tz: ZoneInfo, today: dt.date) -> dt.datetime | None:
    value = _WEEKDAY_PREFIX.sub("", value.strip(" :\t"))
    if parsed := demangle_date(value, fail_silently=True):
        return parsed.replace(tzinfo=tz)
    return deadline_from_text(f"Deadline: {value}", tz, today)


def _deadline_in(text: str, tz: ZoneInfo, today: dt.date) -> dt.datetime | None:
    for match in _LABEL.finditer(text):
        rest = text[match.end() :]
        # value: up to the next separator (next label / property), at most 80 chars
        value = rest.split(_SEPARATOR, 2)
        candidates = [value[0], value[1] if len(value) > 1 else ""]
        for candidate in candidates:
            candidate = candidate.strip()[:80]
            if candidate and (when := _parse_value(candidate, tz, today)):
                return when
    return None


def _text(tag: Tag) -> str:
    return " ".join(tag.get_text(_SEPARATOR, strip=True).split(" "))


def parse_exercise_page(
    html: str | bytes, tz: ZoneInfo, today: dt.date
) -> list[tuple[str, dt.datetime]]:
    """(title, deadline) of the assignments on one ILIAS page."""
    soup = BeautifulSoup(html, "html.parser")
    for unwanted in soup(["script", "style", "nav", "header", "footer"]):
        unwanted.decompose()

    found: list[tuple[str, dt.datetime]] = []
    for item in soup.select(".il-item"):
        title_tag = item.select_one(".il-item-title")
        if title_tag is None:
            continue
        if when := _deadline_in(_text(item), tz, today):
            found.append((title_tag.get_text(" ", strip=True), when))
    if found:
        return found

    title_tag = soup.select_one("h1") or soup.select_one("title")
    body = soup.select_one("#ilContentContainer") or soup.body or soup
    if title_tag is not None and (when := _deadline_in(_text(body), tz, today)):
        return [(title_tag.get_text(" ", strip=True), when)]
    return []


def _latest_runs(dump_root: Path) -> dict[str, Path]:
    runs = {}
    if not dump_root.is_dir():
        return runs
    for crawler_dir in sorted(p for p in dump_root.iterdir() if p.is_dir()):
        candidates = sorted(p for p in crawler_dir.iterdir() if p.is_dir())
        if candidates:
            runs[crawler_dir.name] = candidates[-1]
    return runs


def read_exercise_deadlines(
    data_dir: Path, tz: ZoneInfo, today: dt.date, cleanup: bool = True
) -> list[ExerciseDeadline]:
    """Deadlines from the newest dumped run of every crawler (older runs are deleted)."""
    dump_root = data_dir / DUMP_DIR
    results: list[ExerciseDeadline] = []
    for crawler, run in _latest_runs(dump_root).items():
        index = run / "index.jsonl"
        if not index.is_file():
            continue
        seen: set[str] = set()
        for line in index.read_text(encoding="utf-8").splitlines():
            entry = json.loads(line)
            urls = f"{entry.get('url', '')} {entry.get('final_url', '')}"
            if "ass_id=" not in urls.lower():
                continue
            page = run / entry["file"]
            if not page.is_file():
                continue
            for title, when in parse_exercise_page(page.read_bytes(), tz, today):
                if title not in seen:
                    seen.add(title)
                    results.append(ExerciseDeadline(crawler, title, when))
        if cleanup:
            for old in run.parent.iterdir():
                if old.is_dir() and old != run:
                    shutil.rmtree(old, ignore_errors=True)
    return results
