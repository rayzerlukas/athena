"""Local times: dates as the web app shows them, local datetimes for the connector."""

import datetime as dt
from typing import overload
from zoneinfo import ZoneInfo

WEEKDAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
"""Fixed names: `strftime` would use the locale of the container."""
YEAR_AFTER = dt.timedelta(days=180)
"""A date further away than this is shown with its year."""


def fmt_day(value: dt.datetime, now: dt.datetime, tz: ZoneInfo) -> str:
    """`Today`, `Tomorrow`, `Yesterday`, else `Thu 14 Jan`."""
    day, today = value.astimezone(tz).date(), now.astimezone(tz).date()
    names = {0: "Today", 1: "Tomorrow", -1: "Yesterday"}
    if name := names.get((day - today).days):
        return name
    text = f"{WEEKDAYS[day.weekday()]} {day.day} {MONTHS[day.month - 1]}"
    return f"{text} {day.year}" if abs(day - today) > YEAR_AFTER else text


def fmt_when(value: dt.datetime, now: dt.datetime, tz: ZoneInfo) -> str:
    """`Tomorrow, 12:00`."""
    return f"{fmt_day(value, now, tz)}, {value.astimezone(tz):%H:%M}"


def fmt_past(value: dt.datetime, now: dt.datetime, tz: ZoneInfo) -> str:
    """`09:12` for a time today, else like `fmt_when`."""
    text = fmt_when(value, now, tz)
    return text.removeprefix("Today, ")


@overload
def local(value: dt.datetime, tz: ZoneInfo) -> dt.datetime: ...
@overload
def local(value: None, tz: ZoneInfo) -> None: ...
def local(value: dt.datetime | None, tz: ZoneInfo) -> dt.datetime | None:
    """`value` in local time; serialised with its offset (`2026-12-09T12:00:00+01:00`)."""
    return value.astimezone(tz) if value is not None else None
