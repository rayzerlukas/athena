"""Exercise-sheet deadlines from the sheet text (rule-based, no AI).

`deadline_from_text` finds phrases like

    Abgabe bis Mittwoch, 12.11.2026, 23:59 Uhr
    Abgabetermin: 16. November 2026, 9:00
    Deadline: Monday, November 16th, 2026 - 09:00
    Due: 2026-11-16 09:00

A date without a year is placed after the sheet's release; a date without a time gets
the module's `due_time` (default 23:59). If several deadlines appear, the first one
after a deadline keyword wins.
"""

import datetime as dt
import re
from dataclasses import dataclass, field
from typing import TYPE_CHECKING
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from athena.db.models import DocumentPage, Event, File, Item, ItemKind, Module, Source
from athena.indexer import is_solution, sheet_number

if TYPE_CHECKING:
    from athena.ilias.exercises import ExerciseDeadline

GERMAN_MONTHS = {
    "januar": 1, "jan": 1, "jänner": 1, "februar": 2, "feb": 2, "märz": 3, "maerz": 3,
    "mär": 3, "mrz": 3, "april": 4, "apr": 4, "mai": 5, "juni": 6, "jun": 6, "juli": 7,
    "jul": 7, "august": 8, "aug": 8, "september": 9, "sept": 9, "sep": 9, "oktober": 10,
    "okt": 10, "november": 11, "nov": 11, "dezember": 12, "dez": 12,
}  # fmt: skip
ENGLISH_MONTHS = {
    "january": 1, "jan": 1, "february": 2, "feb": 2, "march": 3, "mar": 3, "april": 4,
    "apr": 4, "may": 5, "june": 6, "jun": 6, "july": 7, "jul": 7, "august": 8, "aug": 8,
    "september": 9, "sept": 9, "sep": 9, "october": 10, "oct": 10, "november": 11,
    "nov": 11, "december": 12, "dec": 12,
}  # fmt: skip
MONTHS = GERMAN_MONTHS | ENGLISH_MONTHS
_MONTH_NAMES = "|".join(sorted(MONTHS, key=len, reverse=True))
_WEEKDAY = r"(?:(?:mo|di|mi|do|fr|sa|so|mon|tue|wed|thu|fri|sat|sun)[a-z]*\.?,?\s*)?"

# Words that introduce a deadline, German and English.
_KEYWORD = (
    r"(?:abgabe(?:termin|frist|schluss|datum)?|einsendeschluss|bearbeitungszeit\s+endet"
    r"|ende\s+der\s+bearbeitungszeit|abzugeben|deadline|due(?:\s+date)?|submission\s+deadline"
    r"|hand\s+in(?:\s+by)?|submit\s+by)"
)
_FILLER = (
    r"[\s:.\-\u2013]*(?:ist|is|bis|by|until|zum|am|on|spätestens|at\s+the\s+latest|latest|bis\s+zum"
    r"|bis\s+spätestens|der|die|das|the|:|\s|,)*"
)

_TIME = r"(?P<hour>[01]?\d|2[0-3])(?:[:.h](?P<minute>[0-5]\d))?\s*(?P<ampm>am|pm|uhr|h)?"
_TIME_PART = rf"(?:[\s,\-\u2013]*(?:um|at|,)?\s*{_TIME})?"

_DATE_FORMATS = [
    # 12.11.2026 / 12.11.26 / 12.11.
    r"(?P<d1>\d{1,2})\.\s*(?P<m1>\d{1,2})\.(?:\s*(?P<y1>\d{4}|\d{2})(?!\d))?",
    # 2026-11-12
    r"(?P<y2>\d{4})-(?P<m2>\d{2})-(?P<d2>\d{2})",
    # 16. November 2026 / 16 Nov 2026 / 16. Nov.
    rf"(?P<d3>\d{{1,2}})\.?\s*(?P<mn3>{_MONTH_NAMES})\.?(?:\s*(?P<y3>\d{{4}}))?",
    # November 16th, 2026 / Nov 16 2026
    rf"(?P<mn4>{_MONTH_NAMES})\.?\s*(?P<d4>\d{{1,2}})(?:st|nd|rd|th)?,?(?:\s*(?P<y4>\d{{4}}))?",
]
_DEADLINE_RE = re.compile(
    rf"{_KEYWORD}{_FILLER}{_WEEKDAY}(?:{'|'.join(_DATE_FORMATS)}){_TIME_PART}",
    re.IGNORECASE,
)


def _year(raw: str | None, month: int, day: int, reference: dt.date) -> int:
    if raw:
        year = int(raw)
        return year + 2000 if year < 100 else year
    # No year: the first such day on or after the reference (minus a week of slack,
    # in case the sheet was published late).
    start = reference - dt.timedelta(days=7)
    for year in (start.year, start.year + 1):
        try:
            if dt.date(year, month, day) >= start:
                return year
        except ValueError:
            continue
    return start.year + 1


def _time(match: re.Match[str], default: dt.time) -> dt.time:
    hour = match["hour"]
    if hour is None:
        return default
    h, minute = int(hour), int(match["minute"] or 0)
    ampm = (match["ampm"] or "").lower()
    if ampm == "pm" and h < 12:
        h += 12
    if ampm == "am" and h == 12:
        h = 0
    if not match["minute"] and not ampm:
        return default  # a lone number is more likely something else than an hour
    return dt.time(h, minute)


def deadline_from_text(
    text: str,
    tz: ZoneInfo,
    reference: dt.date,
    default_time: dt.time = dt.time(23, 59),
) -> dt.datetime | None:
    """First deadline announced in `text`, or None.

    `reference` is roughly when the sheet was released; it decides the year of dates
    without one.
    """
    for match in _DEADLINE_RE.finditer(text):
        groups = match.groupdict()
        try:
            if groups["d1"]:
                day, month, year_raw = int(groups["d1"]), int(groups["m1"]), groups["y1"]
            elif groups["y2"]:
                day, month, year_raw = int(groups["d2"]), int(groups["m2"]), groups["y2"]
            elif groups["d3"]:
                day = int(groups["d3"])
                month, year_raw = MONTHS[groups["mn3"].lower()], groups["y3"]
            else:
                day = int(groups["d4"])
                month, year_raw = MONTHS[groups["mn4"].lower()], groups["y4"]
            year = _year(year_raw, month, day, reference)
            when = dt.datetime.combine(
                dt.date(year, month, day), _time(match, default_time), tzinfo=tz
            )
        except (ValueError, KeyError):
            continue
        return when
    return None


# --- applying deadlines to sheet items -------------------------------------------------

_SUBMISSION_FOLDER = re.compile(r"^(?:submissions?|abgaben?|meine\s+abgaben?)$", re.IGNORECASE)
TEXT_PAGES = 2
"""Pages of a sheet searched for its deadline (it is announced at the top)."""


@dataclass
class DeadlineReport:
    from_ilias: int = 0
    from_text: int = 0
    changed: list[str] = field(default_factory=list)
    unmatched: list[str] = field(default_factory=list)
    """ILIAS assignments whose title names no sheet number."""


def is_submission(path: str) -> bool:
    """Own uploads (ILIAS submission folders), not material of the course."""
    return any(_SUBMISSION_FOLDER.match(part.strip()) for part in path.split("/")[:-1])


async def _update(
    session: AsyncSession,
    item: Item,
    module: Module,
    due_at: dt.datetime,
    source: str,
    report: DeadlineReport,
) -> None:
    if item.due_at == due_at and item.due_source == source:
        return
    label = f"{module.semester_id}/{module.key}#{item.number}"
    session.add(
        Event(
            source=Source.CRAWLER,
            action="deadline_changed",
            entity="item",
            entity_id=str(item.id),
            data={
                "sheet": label,
                "old": item.due_at.isoformat() if item.due_at else None,
                "new": due_at.isoformat(),
                "source": source,
            },
        )
    )
    item.due_at, item.due_source = due_at, source
    report.changed.append(f"{label}: {due_at.isoformat()} ({source})")


async def _sheet(session: AsyncSession, module: Module, number: int, title: str) -> Item:
    item = await session.scalar(
        select(Item).where(
            Item.module_id == module.id,
            Item.kind == ItemKind.EXERCISE_SHEET,
            Item.number == number,
        )
    )
    if item is None:
        item = Item(
            module_id=module.id,
            kind=ItemKind.EXERCISE_SHEET,
            number=number,
            title=title,
            source=Source.CRAWLER,
        )
        session.add(item)
        await session.flush()
    return item


async def apply_deadlines(
    session: AsyncSession,
    exercise_deadlines: "list[ExerciseDeadline]",
    crawler_modules: dict[str, tuple[str, str]],
    tz: ZoneInfo,
) -> DeadlineReport:
    """Set sheet deadlines from ILIAS assignments, then from the sheet text; commit.

    ILIAS wins over the text; both win over the semester-file rhythm, which is applied
    afterwards (`sync.apply_sheet_schedules`) and only fills sheets without a better
    source. `crawler_modules` maps PFERD crawler names to (semester id, module id).
    """
    report = DeadlineReport()
    modules = {(m.semester_id, m.key): m for m in (await session.scalars(select(Module))).all()}

    for d in exercise_deadlines:
        key = crawler_modules.get(d.crawler)
        module = modules.get(key) if key else None
        number = sheet_number(d.title)
        if module is None or number is None:
            report.unmatched.append(f"{d.crawler}: {d.title}")
            continue
        item = await _sheet(session, module, number, d.title)
        await _update(session, item, module, d.due_at, "ilias", report)
        report.from_ilias += 1

    rows = (
        await session.execute(
            select(Item, Module)
            .join(Module, Module.id == Item.module_id)
            .where(Item.kind == ItemKind.EXERCISE_SHEET, Item.cancelled.is_(False))
            .where((Item.due_source.is_(None)) | (Item.due_source != "ilias"))
        )
    ).all()
    for item, module in rows:
        files = (await session.scalars(select(File).where(File.item_id == item.id))).all()
        sheet_files = [f for f in files if not is_solution(f.path) and not is_submission(f.path)]
        if not sheet_files:
            continue
        pages = (
            await session.execute(
                select(DocumentPage.text)
                .where(
                    DocumentPage.file_id.in_([f.id for f in sheet_files]),
                    DocumentPage.page <= TEXT_PAGES,
                )
                .order_by(DocumentPage.file_id, DocumentPage.page)
            )
        ).scalars()
        released = item.starts_at or item.created_at or dt.datetime.now(tz)
        due_time = _due_time(module)
        when = deadline_from_text("\n".join(pages), tz, released.astimezone(tz).date(), due_time)
        if when is not None:
            await _update(session, item, module, when, "text", report)
            report.from_text += 1

    await session.commit()
    return report


def _due_time(module: Module) -> dt.time:
    raw = ((module.config or {}).get("sheets") or {}).get("due_time")
    return dt.time.fromisoformat(raw) if raw else dt.time(23, 59)
