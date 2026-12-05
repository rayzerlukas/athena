"""Dates as ILIAS shows them in deadline properties (rule-based).

PFERD's `demangle_date` handles ILIAS' own formats ("16. Nov 2026, 09:00", "Heute, 23:59");
`parse_date` is the fallback for other spellings, German and English:

    12.11.2026, 23:59 Uhr
    16. November 2026, 9:00
    November 16th, 2026 - 09:00
    2026-11-16 09:00

A date without a year is placed after `reference` (minus a week of slack); a date without
a time gets `default_time`.
"""

import datetime as dt
import re
from zoneinfo import ZoneInfo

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
_FILLER = (
    r"[\s:.\-\u2013]*(?:ist|is|bis|by|until|zum|am|on|spätestens|at\s+the\s+latest|latest"
    r"|bis\s+zum|bis\s+spätestens|der|die|das|the|:|\s|,)*"
)

_TIME = r"(?P<hour>[01]?\d|2[0-3])(?:[:.h](?P<minute>[0-5]\d))?\s*(?P<ampm>am|pm|uhr|h)?"
_TIME_PART = rf"(?:[\s,\-\u2013]*(?:um|at|,)?\s*{_TIME})?"

_DATE_FORMATS = [
    # 12.11.2026 / 12.11.26 / 12.11.
    # (a time after a year-less date is not a two-digit year: "12.11. 14:00")
    r"(?P<d1>\d{1,2})\.\s*(?P<m1>\d{1,2})\."
    r"(?:\s*(?P<y1>\d{4}|\d{2})(?!\d)(?!\s*(?:[:.h]\d|uhr\b|h\b|am\b|pm\b)))?",
    # 2026-11-12
    r"(?P<y2>\d{4})-(?P<m2>\d{2})-(?P<d2>\d{2})",
    # 16. November 2026 / 16 Nov 2026 / 16. Nov.
    rf"(?P<d3>\d{{1,2}})\.?\s*(?P<mn3>{_MONTH_NAMES})\.?(?:\s*(?P<y3>\d{{4}}))?",
    # November 16th, 2026 / Nov 16 2026
    rf"(?P<mn4>{_MONTH_NAMES})\.?\s*(?P<d4>\d{{1,2}})(?:st|nd|rd|th)?,?(?:\s*(?P<y4>\d{{4}}))?",
]
_DATE_RE = re.compile(
    rf"{_FILLER}{_WEEKDAY}(?:{'|'.join(_DATE_FORMATS)}){_TIME_PART}", re.IGNORECASE
)


def _year(raw: str | None, month: int, day: int, reference: dt.date) -> int:
    if raw:
        year = int(raw)
        return year + 2000 if year < 100 else year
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


def parse_date(
    value: str,
    tz: ZoneInfo,
    reference: dt.date,
    default_time: dt.time = dt.time(23, 59),
) -> dt.datetime | None:
    """The date (and time) at the start of `value`, or None."""
    match = _DATE_RE.match(value.strip())
    if match is None:
        return None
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
        return dt.datetime.combine(dt.date(year, month, day), _time(match, default_time), tzinfo=tz)
    except (ValueError, KeyError):
        return None
