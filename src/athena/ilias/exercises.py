"""Deadlines of ILIAS exercise assignments, read from pages PFERD saved while crawling.

PFERD downloads the files of exercise assignments but ignores their deadlines. With its
`dump_pages` option it saves every crawled page (`NNNN.html` plus `index.jsonl` with the
URLs) to `<data_dir>/.pferd-pages/<crawler>/<run>/`. After a crawl, athena reads the newest
run of each crawler and removes older runs.

Two kinds of ILIAS pages show deadlines; assignments are identified by their `ass_id`:

- the overview of an exercise: one `il-item` per assignment, its title links to the
  assignment (`ass_id=` in the link),
- the page of one assignment (`ass_id=` in the page URL). Its `h1` names the *exercise*
  ("Abgabe für Übungsblätter"), the assignment ("Übungsblatt 4") is the panel heading.

The overview wins if both give a deadline. The deadline is the first labelled date in the
visible text ("Abgabetermin", "Edit Until", "Beendet am" once it is over, ...).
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

from athena.ilias.dates import parse_date

DUMP_DIR = ".pferd-pages"
"""Relative to the data directory; hidden, so the indexer ignores it."""

_LABEL = re.compile(
    r"(?:abgabetermin|abgabeschluss|abgabefrist|ende\s+der\s+bearbeitungszeit"
    r"|bearbeitungszeit\s+endet|bearbeiten\s+bis|deadline|edit\s+until"
    r"|end\s+of\s+(?:the\s+)?submission\s+period|submission\s+deadline"
    r"|beendet\s+am|ended\s+on)",
    re.IGNORECASE,
)
_WEEKDAY_PREFIX = re.compile(
    r"^(?:montag|dienstag|mittwoch|donnerstag|freitag|samstag|sonntag|monday|tuesday"
    r"|wednesday|thursday|friday|saturday|sunday),?\s*",
    re.IGNORECASE,
)
_SEPARATOR = " ¦ "
_ASS_ID = re.compile(r"[?&]ass_id=(\d+)", re.IGNORECASE)


@dataclass(frozen=True)
class ExerciseDeadline:
    crawler: str
    title: str
    due_at: dt.datetime


_RELATIVE_DAY = re.compile(
    r"\b(?P<word>gestern|yesterday|heute|today|morgen|tomorrow)\b", re.IGNORECASE
)
_DAY_OFFSET = {"gestern": -1, "yesterday": -1, "heute": 0, "today": 0, "morgen": 1, "tomorrow": 1}
_MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
END_OF_DAY = dt.time(23, 59)
"""Time of a deadline that ILIAS gives as a date only."""


def _resolve_relative_days(value: str, today: dt.date) -> str:
    """Replace "Heute", "Morgen", "Gestern" by the date, relative to `today` (local).

    PFERD resolves them with `date.today()`, i.e. in the container's timezone (UTC), which
    is the wrong day between midnight and 01:00/02:00 local time.
    """

    def date_of(match: re.Match[str]) -> str:
        day = today + dt.timedelta(days=_DAY_OFFSET[match["word"].lower()])
        return f"{day.day:02d}. {_MONTHS[day.month - 1]} {day.year:04d}"

    return _RELATIVE_DAY.sub(date_of, value)


def _parse_value(value: str, tz: ZoneInfo, today: dt.date) -> dt.datetime | None:
    value = _resolve_relative_days(_WEEKDAY_PREFIX.sub("", value.strip(" :\t")), today)
    if parsed := demangle_date(value, fail_silently=True):
        if ":" not in value:  # date only (PFERD returns 00:00): due at the end of the day
            return dt.datetime.combine(parsed.date(), END_OF_DAY, tzinfo=tz)
        return parsed.replace(tzinfo=tz)
    return parse_date(value, tz, today, default_time=END_OF_DAY)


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


def _ass_id(url: str) -> str | None:
    match = _ASS_ID.search(url)
    return match.group(1) if match else None


@dataclass(frozen=True)
class Assignment:
    ass_id: str
    title: str
    due_at: dt.datetime | None


def _soup(html: str | bytes) -> BeautifulSoup:
    soup = BeautifulSoup(html, "html.parser")
    for unwanted in soup(["script", "style", "nav", "header", "footer"]):
        unwanted.decompose()
    return soup


def parse_overview_page(html: str | bytes, tz: ZoneInfo, today: dt.date) -> list[Assignment]:
    """The assignments listed on the overview of an exercise (none on other pages).

    `today` is the local date (in `tz`); it resolves "Heute", "Morgen", "Gestern".
    """
    found = []
    for item in _soup(html).select(".il-item"):
        link = item.select_one(".il-item-title a[href]")
        ass_id = _ass_id(str(link["href"])) if link else None
        if link is not None and ass_id is not None:
            title = link.get_text(" ", strip=True)
            found.append(Assignment(ass_id, title, _deadline_in(_text(item), tz, today)))
    return found


def parse_assignment_page(
    html: str | bytes, ass_id: str, tz: ZoneInfo, today: dt.date
) -> Assignment | None:
    """The assignment on its own page (`ass_id` comes from the page's URL)."""
    soup = _soup(html)
    # the h1 names the exercise, so it is only the last resort
    title_tag = soup.select_one(".panel-primary .panel-title") or soup.select_one("h1")
    if title_tag is None:
        return None
    body = soup.select_one("#ilContentContainer") or soup.body or soup
    title = title_tag.get_text(" ", strip=True)
    return Assignment(ass_id, title, _deadline_in(_text(body), tz, today))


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
        overview: dict[str, Assignment] = {}
        pages: dict[str, Assignment] = {}
        for line in index.read_text(encoding="utf-8").splitlines():
            entry = json.loads(line)
            page = run / entry["file"]
            if not page.is_file():
                continue
            html = page.read_bytes()
            if b"ass_id=" in html:
                for a in parse_overview_page(html, tz, today):
                    overview.setdefault(a.ass_id, a)
            ass_id = _ass_id(entry.get("url", "")) or _ass_id(entry.get("final_url", ""))
            # later pages of the assignment (own submission) don't replace a deadline
            known = pages.get(ass_id) if ass_id else None
            if ass_id and (known is None or known.due_at is None):
                own_page = parse_assignment_page(html, ass_id, tz, today)
                if own_page and (known is None or own_page.due_at):
                    pages[ass_id] = own_page
        for ass_id in overview | pages:
            listed, own = overview.get(ass_id), pages.get(ass_id)
            title = next(a.title for a in (listed, own) if a)
            due_at = next((a.due_at for a in (listed, own) if a and a.due_at), None)
            if due_at:
                results.append(ExerciseDeadline(crawler, title, due_at))
        if cleanup:
            for old in run.parent.iterdir():
                if old.is_dir() and old != run:
                    shutil.rmtree(old, ignore_errors=True)
    return results
