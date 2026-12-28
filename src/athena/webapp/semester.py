"""The semester (`/semester`): every exercise sheet on a map of weeks and modules.

athena knows no semester dates, so the weeks span the sheets' deadlines. `?sheet=<id>`
selects a sheet; with JavaScript a click selects it without loading the page."""

import datetime as dt
from dataclasses import dataclass, field
from zoneinfo import ZoneInfo

from starlette.requests import Request
from starlette.responses import Response

from athena.assignments import is_finished
from athena.db.models import Item, Module
from athena.timefmt import MONTHS, fmt_when
from athena.webapp.dashboard import load_sheets, sheet_label
from athena.webapp.site import Site

WEEK = dt.timedelta(days=7)
MAX_WEEKS = 24
"""Columns that still fit on a screen; sheets due earlier share one column."""
NEAR = 4 * WEEK
"""The current week is on the map if it is at most this far from the sheets."""


@dataclass(frozen=True)
class SheetMark:
    id: int
    number: str
    title: str
    due: str
    state: str
    """`Open` or `Finished`."""
    eye: str
    """`n` (next deadline), `o` (open) or `d` (finished)."""


@dataclass
class Column:
    day: str
    """Day of the week's Monday, or the name of a column without a week."""
    month: str = ""
    now: bool = False


@dataclass
class Row:
    key: str
    name: str
    finished: int
    total: int
    cells: list[list[SheetMark]] = field(default_factory=list[list[SheetMark]])


def monday(value: dt.datetime, tz: ZoneInfo) -> dt.date:
    day = value.astimezone(tz).date()
    return day - dt.timedelta(days=day.weekday())


def weeks(due: list[dt.datetime], now: dt.datetime, tz: ZoneInfo) -> list[dt.date]:
    """The Mondays from the first to the last deadline, with the current week if it is
    near; at most `MAX_WEEKS`, the latest ones."""
    if not due:
        return []
    first, last, current = monday(min(due), tz), monday(max(due), tz), monday(now, tz)
    if first - NEAR <= current <= last + NEAR:
        first, last = min(first, current), max(last, current)
    count = (last - first).days // 7 + 1
    first = max(first, last - (MAX_WEEKS - 1) * WEEK)
    return [first + i * WEEK for i in range(min(count, MAX_WEEKS))]


def semester_map(
    sheets: list[tuple[Module, list[Item]]], now: dt.datetime, tz: ZoneInfo
) -> tuple[list[Column], list[Row], SheetMark | None]:
    """Columns, a row per module with one cell per column, and the sheet to show first:
    the next open one, else the last finished one."""
    with_sheets = [(module, items) for module, items in sheets if items]
    items = [i for _, found in with_sheets for i in found]
    due = [i.due_at for i in items if i.due_at]
    mondays = weeks(due, now, tz)
    earlier = any(monday(d, tz) < mondays[0] for d in due)
    undated = len(due) < len(items)

    columns = [Column("Earlier")] if earlier else []
    current = monday(now, tz)
    columns += [Column(str(m.day), MONTHS[m.month - 1], m == current) for m in mondays]
    if undated:
        columns.append(Column("No date"))

    def position(item: Item) -> int:
        if item.due_at is None:
            return len(columns) - 1
        week = (monday(item.due_at, tz) - mondays[0]).days // 7
        return max(week, -1) + earlier

    still_open = [i for i in items if not is_finished(i, now)]
    upcoming = min((i for i in still_open if i.due_at), key=lambda i: i.due_at or now, default=None)
    names = {module.id: module.key.upper() for module, _ in with_sheets}

    def mark(item: Item) -> SheetMark:
        finished = is_finished(item, now)
        return SheetMark(
            id=item.id,
            number=str(item.number) if item.number is not None else "?",
            title=f"{names[item.module_id]} {sheet_label(item)}",
            due=fmt_when(item.due_at, now, tz) if item.due_at else "No date",
            state="Finished" if finished else "Open",
            eye="d" if finished else "n" if item is upcoming else "o",
        )

    rows = []
    for module, found in with_sheets:
        finished = sum(is_finished(i, now) for i in found)
        row = Row(module.key, module.name, finished, len(found), [[] for _ in columns])
        for item in found:
            row.cells[position(item)].append(mark(item))
        rows.append(row)

    dated = [i for i in items if i.due_at]
    latest = max(dated, key=lambda i: i.due_at or now, default=None)
    first = upcoming or next(iter(still_open), None) or latest or next(iter(items), None)
    return columns, rows, mark(first) if first is not None else None


async def semester_page(site: Site, request: Request) -> Response:
    async with site.sessions() as session:
        sheets = await load_sheets(session)
    columns, rows, selected = semester_map(sheets, site.now(), site.tz)
    wanted = request.query_params.get("sheet")
    marks = (mark for row in rows for cell in row.cells for mark in cell)
    selected = next((m for m in marks if str(m.id) == wanted), selected)
    return await site.render(
        request,
        "semester.html",
        {"active": "semester", "columns": columns, "rows": rows, "selected": selected},
    )
