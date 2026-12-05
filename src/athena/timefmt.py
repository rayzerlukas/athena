"""Local times: German date formatting for the web app, local datetimes for the connector."""

import datetime as dt
from typing import overload
from zoneinfo import ZoneInfo

WEEKDAYS = ["Mo", "Di", "Mi", "Do", "Fr", "Sa", "So"]


def fmt_date(value: dt.date | dt.datetime, tz: ZoneInfo, with_time: bool = True) -> str:
    if isinstance(value, dt.datetime):
        local = value.astimezone(tz)
        text = f"{WEEKDAYS[local.weekday()]} {local:%d.%m.}"
        return f"{text} {local:%H:%M}" if with_time else text
    return f"{WEEKDAYS[value.weekday()]} {value:%d.%m.}"


def relative_days(when: dt.datetime, now: dt.datetime, tz: ZoneInfo) -> str:
    days = (when.astimezone(tz).date() - now.astimezone(tz).date()).days
    if days == 0:
        return "heute"
    if days == 1:
        return "morgen"
    if days == -1:
        return "gestern"
    return f"in {days} Tagen" if days > 0 else f"vor {-days} Tagen"


@overload
def local(value: dt.datetime, tz: ZoneInfo) -> dt.datetime: ...
@overload
def local(value: None, tz: ZoneInfo) -> None: ...
def local(value: dt.datetime | None, tz: ZoneInfo) -> dt.datetime | None:
    """`value` in local time; serialised with its offset (`2026-12-09T12:00:00+01:00`)."""
    return value.astimezone(tz) if value is not None else None
