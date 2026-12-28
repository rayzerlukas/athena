"""The due date printed on an exercise sheet, for sheets without a deadline in ILIAS.

    Abgabetermin: 11. Januar, 13:15 Uhr
    Submission Deadline: Monday, 11.01.2027 - 09:00
    Abgabe der Programmieraufgabe 5 online bis 07. Januar 2027, 12:00 Uhr

Only a date behind a label at the start of a line counts, never any other date in the
text. A wrong date is worse than none (it would hide a sheet that is still due), so
whatever is unclear gives no date:

- several labelled dates that differ, a second date or time in the same line, or a note
  that the deadline was moved,
- a weekday that does not fit the date,
- a date outside the semester printed on the sheet ("WS 2026/27", "SS26"),
- a date without a year on a sheet that names no semester, or more than one.
"""

import datetime as dt
import re
import unicodedata
from collections.abc import Iterable
from pathlib import PurePosixPath
from zoneinfo import ZoneInfo

from athena.ilias.dates import MONTHS
from athena.indexer import is_solution
from athena.submissions import is_submission

DEFAULT_TIME = dt.time(23, 59)
"""Time of a due date printed without one (as for ILIAS deadlines)."""

_LABEL_RE = re.compile(
    r"^[\s•*\-\u2013]*(?:(?:spätester?|letzter?)\s+)?"
    r"(?P<label>abgabe(?:termin|frist|schluss|datum)?|einsendeschluss|abzugeben|fällig"
    r"|bearbeitungszeit\s+endet|ende\s+der\s+bearbeitungszeit"
    r"|(?:submission\s+)?deadline|submission(?:\s+due)?|due(?:\s+date)?"
    r"|hand[\s\-]in|submit)\b",
    re.IGNORECASE,
)

_MONTH = "|".join(sorted(MONTHS, key=len, reverse=True))
_DATE_RE = re.compile(
    # 2027-01-12
    r"(?<!\d)(?:(?P<y1>20\d{2})-(?P<m1>\d{2})-(?P<d1>\d{2})(?!\d)"
    # 12.01.2027, 12.01.27, 12.01. (a two-digit year follows directly: "12.01. 10 Uhr")
    r"|(?P<d2>\d{1,2})\.\s?(?P<m2>\d{1,2})\."
    r"(?:\s?(?P<y2>20\d{2})(?!\d)|(?P<s2>\d{2})(?![\d:]|\.\d|\s*uhr|\s*-\s*\d))?"
    # 12. Januar 2027, 12th of January 2027
    rf"|(?P<d3>\d{{1,2}})(?:\.|st|nd|rd|th)?\s*(?:of\s+)?(?P<m3>{_MONTH})\b\.?"
    r"(?:,?\s*(?P<y3>20\d{2})(?!\d))?)"
    # January 12th, 2027
    rf"|\b(?P<m4>{_MONTH})\b\.?\s*(?P<d4>\d{{1,2}})(?:st|nd|rd|th)?(?![\d:])"
    r"(?:,?\s*(?P<y4>20\d{2})(?!\d))?",
    re.IGNORECASE,
)
_SLASH_DATE_RE = re.compile(r"(?<!\d)\d{1,2}/\d{1,2}/(?:20)?\d{2}(?!\d)")
"""Day or month first? Unclear."""

# "12:00 am Institut" is German: "am" only counts at the end of a phrase.
_TIME_RE = re.compile(
    r"(?<![\d.:])(?P<hour>\d{1,2})(?:(?P<sep>[:.])(?P<minute>\d{2}))?(?![\d:]|\.\d)"
    r"\s*(?P<unit>uhr\b|h\b|p\.?m\b\.?|a\.?m\b\.?(?=\s*(?:$|[,.;:()\]]|CES?T\b|ME?S?Z\b)))?",
    re.IGNORECASE,
)
# "12 h" is a time of day only in place of one, else a duration ("Bearbeitungszeit: 2 h").
_BEFORE_HOURS_RE = re.compile(r"[\s,(:\-\u2013]*(?:(?:um|bis|spätestens|at|by)\s+)*", re.IGNORECASE)
_AFTER_DURATION_RE = re.compile(r"\s*(?:vor|before)\b", re.IGNORECASE)
# "Geb. 50.34" is neither a time nor a date.
_ROOM_RE = re.compile(
    r"\b(?:geb(?:\.|äude)?|raum|building|bldg\.?|room)\s*\d{1,2}\.\d{2,3}(?!\.?\d)\.?",
    re.IGNORECASE,
)

_WEEKDAYS = [
    ("montag", "monday", "mo", "mon"),
    ("dienstag", "tuesday", "di", "tue"),
    ("mittwoch", "wednesday", "mi", "wed"),
    ("donnerstag", "thursday", "do", "thu"),
    ("freitag", "friday", "fr", "fri"),
    ("samstag", "saturday", "sa", "sat"),
    ("sonntag", "sunday", "so", "sun"),
]
_WEEKDAY_NUMBERS = {name: i for i, names in enumerate(_WEEKDAYS) for name in names}
_FULL_WEEKDAY_RE = re.compile("|".join(n for names in _WEEKDAYS for n in names[:2]), re.I)
_SHORT_WEEKDAY_RE = re.compile(
    rf"\b(?P<day>{'|'.join(n for names in _WEEKDAYS for n in names[2:])})\b"
    r"[.,\s]*(?:(?:den|dem|der|the)\s+)?$",
    re.IGNORECASE,
)

# What may stand between label and date besides words about the sheet.
_FILLER_RE = re.compile(
    rf"(?:\s|[:,.\-\u2013(]|\b(?:ist|is|bis|by|until|zum|am|on|um|at|spätestens|latest|der"
    rf"|den|dem|the|{'|'.join(_WEEKDAY_NUMBERS)})\b)*",
    re.IGNORECASE,
)
# "Abgabe der Programmieraufgabe 5 online bis …", "Abgabe Übungsblatt 3: …"
_ABOUT_THE_SHEET_RE = re.compile(
    r"^\s*(?:(?:der|des|dieses|diesem|von|zu|zum|your|the|this|of|for|all)\s+){0,3}"
    r"(?:\w*(?:aufgabe|blatt|blätter|lösung|assignment|exercise|sheet|solution)|übung"
    r"|(?:im|in|über|via|on|online)\s+(?:ilias|moodle|bwjupyter)\b)",
    re.IGNORECASE,
)
_ABOUT_SOMETHING_ELSE_RE = re.compile(
    r"anmeld|frage|question|korrektur|correction|\bnicht\b|\bnot\b|\bkeine?\b|klausur|exam"
    r"|besprech|besproch|discuss|publish|ausgabe|rückgabe|return|regist|vorlesung|lecture"
    r"|[.;!?]",
    re.IGNORECASE,
)
_UNTIL_RE = re.compile(r"(?:\b(?:bis|by|until)\b[^:]*|:\s*)$", re.IGNORECASE)

# The next line belongs to the label only if the label's line is open: "Abgabe:", "… bis zum",
# or if the next line starts with "bis".
_OPEN_RE = re.compile(
    rf"\s*[:\-\u2013]\s*|.*\b(?:bis|by|until)\b{_FILLER_RE.pattern}", re.IGNORECASE
)
_STARTS_WITH_UNTIL_RE = re.compile(r"(?:bis|by|until)\b", re.IGNORECASE)
_PART_RE = re.compile(r"aufgabe|teil\b|exercise|assignment|\bpart\b", re.IGNORECASE)

_MOVED_RE = re.compile(
    r"verlänger|verschoben|verschieb|extended|extension|postponed|moved"
    r"|\b(?:neuer?|new)\s+(?:abgabe|frist|termin|deadline|due|submission)",
    re.IGNORECASE,
)
_DEADLINE_WORD_RE = re.compile(r"abgabe|frist|termin|deadline|submission|due\b", re.IGNORECASE)

# A line that ends like this goes on in the next one, which then starts with no label:
# "Hinweise zur / Abgabe am 12.01.2027 …"
_UNFINISHED_RE = re.compile(
    r"(?:\b(?:der|die|das|den|dem|des|dieser?|eine[rn]?|ihrer?|eurer?|zur|zum|zu|von|mit|bei"
    r"|für|nach|vor|ab|und|oder|letzten|vorigen|nächsten|ersten|previous|last|next|the|a|of|for|to|your|this|before|after|with|and|or)|,)$",
    re.IGNORECASE,
)
_CONTINUED_RE = re.compile(r"\s*(?:und|oder|bzw|sowie|and|or)\b", re.IGNORECASE)

_WINTER_RE = re.compile(
    r"(?P<word>\b(?:WS|WiSe|winter(?:semester|\s+(?:term|semester)))\s*)?"
    r"(?<!\d)(?P<century>20)?(?P<first>\d{2})\s*/\s*(?:20)?(?P<second>\d{2})(?![\d/])",
    re.IGNORECASE,
)
_SUMMER_RE = re.compile(
    r"\b(?:SS|SoSe|summer(?:\s+(?:term|semester))|sommersemester)\s*(?:20)?(?P<year>\d{2})(?!\d)",
    re.IGNORECASE,
)

_SLIDES_RE = re.compile(r"folien|slides|präsentation|presentation", re.IGNORECASE)
_SHEETS_FOLDER_RE = re.compile(r"blatt|blätter|blaetter|sheet|assignment", re.IGNORECASE)

Semester = tuple[dt.date, dt.date]
"""First and last day."""


def semesters_in(text: str) -> set[Semester]:
    """The semesters named in `text` (winter: October to March, summer: April to September)."""
    found: set[Semester] = set()
    for match in _WINTER_RE.finditer(text):
        first, second = int(match["first"]), int(match["second"])
        # "2026/27" counts on its own, "26/27" only behind "WS" (it could be a fraction)
        if second == (first + 1) % 100 and (match["century"] or match["word"]):
            found.add((dt.date(2000 + first, 10, 1), dt.date(2001 + first, 3, 31)))
    for match in _SUMMER_RE.finditer(text):
        year = 2000 + int(match["year"])
        found.add((dt.date(year, 4, 1), dt.date(year, 9, 30)))
    return found


def _day(match: re.Match[str], semesters: set[Semester]) -> dt.date | None:
    """The date of a `_DATE_RE` match; a missing year comes from the semester."""
    g = match.groupdict()
    day = int(g["d1"] or g["d2"] or g["d3"] or g["d4"])
    name = g["m3"] or g["m4"]
    month = MONTHS[name.lower()] if name else int(g["m1"] or g["m2"])
    year = g["y1"] or g["y2"] or g["y3"] or g["y4"] or (g["s2"] and f"20{g['s2']}")
    if year is None and len(semesters) != 1:
        return None
    years = {int(year)} if year else {d.year for semester in semesters for d in semester}
    for y in years:
        try:
            date = dt.date(y, month, day)
        except ValueError:
            continue
        if not semesters or any(first <= date <= last for first, last in semesters):
            return date
    return None


def _times(text: str) -> list[dt.time | None]:
    """The times in `text`; None for one that is unclear or impossible."""
    found: list[dt.time | None] = []
    for match in _TIME_RE.finditer(text):
        unit = (match["unit"] or "").lower().replace(".", "")
        if not unit and not match["sep"]:
            continue  # just a number
        hour, minute = int(match["hour"]), int(match["minute"] or 0)
        if match["sep"] == "." and not unit and hour > 24:
            continue  # a building number
        if unit == "h" and (
            not _BEFORE_HOURS_RE.fullmatch(text[: match.start()])
            or _AFTER_DURATION_RE.match(text[match.end() :])
        ):
            found.append(None)
            continue
        if unit in ("am", "pm") and 1 <= hour <= 12:
            hour = hour % 12 + (12 if unit == "pm" else 0)
        if (hour, minute) == (24, 0):
            hour, minute = 23, 59
        unclear = hour > 23 or minute > 59 or (match["sep"] == "." and not unit)
        found.append(None if unclear else dt.time(hour, minute))
    return found


def _has_date(text: str) -> bool:
    return bool(_DATE_RE.search(text) or _SLASH_DATE_RE.search(text))


def _belongs_to_label(label: str, between: str) -> bool:
    """Whether the text between label and date links the two."""
    if _FILLER_RE.fullmatch(between):
        return True
    return (
        not label.lower().startswith("due")  # "Due to …"
        and _ABOUT_THE_SHEET_RE.match(between) is not None
        and _ABOUT_SOMETHING_ELSE_RE.search(between) is None
        and _UNTIL_RE.search(between) is not None
    )


def _due_at(
    statement: str, date: re.Match[str], semesters: set[Semester], tz: ZoneInfo
) -> dt.datetime | None:
    """The due date of a statement with one date, None if something speaks against it."""
    day = _day(date, semesters)
    before, after = statement[: date.start()], statement[date.end() :]
    if day is None or _has_date(after):
        return None
    weekdays = {w.lower() for w in _FULL_WEEKDAY_RE.findall(before + " " + after)}
    if short := _SHORT_WEEKDAY_RE.search(before):
        weekdays.add(short["day"].lower())
    if any(_WEEKDAY_NUMBERS[w] != day.weekday() for w in weekdays):
        return None
    times = _times(before) + _times(after)
    if len(times) > 1 or None in times or re.search(r"\d\s*[-\u2013]\s*\d+\s*uhr", after, re.I):
        return None
    return dt.datetime.combine(day, times[0] if times and times[0] else DEFAULT_TIME, tzinfo=tz)


def _moved(lines: list[str]) -> bool:
    return any(
        _MOVED_RE.search(line)
        and (_DEADLINE_WORD_RE.search(line) or _has_date(" ".join(lines[i : i + 2])))
        for i, line in enumerate(lines)
    )


def due_dates(text: str, tz: ZoneInfo) -> set[dt.datetime | None]:
    """The labelled due dates on a page; None stands for one that is unclear."""
    semesters = semesters_in(text)
    lines = [_ROOM_RE.sub(" ", line).strip() for line in text.split("\n") if line.strip()]
    found: set[dt.datetime | None] = {None} if _moved(lines) else set()
    for i, line in enumerate(lines):
        label = _LABEL_RE.match(line)
        if label is None:
            continue
        statement = line[label.end() :]
        colon = statement.lstrip().startswith(":")
        if not colon and i > 0 and _UNFINISHED_RE.search(lines[i - 1]):
            continue
        following = lines[i + 1 :]
        if (
            not _has_date(statement)
            and following
            and (_OPEN_RE.fullmatch(statement) or _STARTS_WITH_UNTIL_RE.match(following[0]))
        ):
            statement += " " + following.pop(0)  # wrapped, or the date is below the label
        date = _DATE_RE.search(statement)
        slash = _SLASH_DATE_RE.search(statement)
        first = min((m for m in (date, slash) if m), key=lambda m: m.start(), default=None)
        if first is None:
            continue
        between = statement[: first.start()]
        # a time may come first: "bis 12:00 Uhr am 12.01.2027"
        if not _belongs_to_label(label["label"], _TIME_RE.sub(" ", between, count=1)) and (
            not _belongs_to_label(label["label"], between)
        ):
            if not _ABOUT_SOMETHING_ELSE_RE.search(between):
                found.add(None)  # maybe the deadline of another part
            continue
        below = following[0] if following else ""
        starts_with_date = _DATE_RE.match(below) and (not _has_date(line) or _PART_RE.search(below))
        time_below = not _times(statement) and re.match(r"(?:um\s+)?\d{1,2}(?::\d\d|\s*uhr)", below)
        goes_on = _CONTINUED_RE.match(below) and _has_date(below)
        if date is None or slash or starts_with_date or time_below or goes_on:
            found.add(None)
        else:
            found.add(_due_at(statement, date, semesters, tz))
    return found


def printed_due_date(pages: Iterable[str], tz: ZoneInfo) -> dt.datetime | None:
    """The one due date printed on the first pages of a sheet's files, None if unclear."""
    found: set[dt.datetime | None] = set()
    for page in pages:
        found |= due_dates(page, tz)
    return found.pop() if len(found) == 1 else None


def sheet_files(paths: Iterable[str]) -> list[str]:
    """Those files of a sheet that are the sheet itself: PDFs that are not solutions,
    slides or the user's own submissions (also as returned by the tutor: a copy with the
    submission's name next to the submission folder)."""
    paths = list(paths)

    def name(path: str) -> str:
        return PurePosixPath(unicodedata.normalize("NFC", path)).name.lower().split(".pdf")[0]

    submitted = {name(p) for p in paths if is_submission(p)}

    def is_sheet(path: str) -> bool:
        pure = PurePosixPath(unicodedata.normalize("NFC", path))
        return (
            pure.suffix.lower() == ".pdf"
            and not is_submission(path)
            and name(path) not in submitted
            and not is_solution(path)
            and not _SLIDES_RE.search(pure.name)
            and not any(
                (_SLIDES_RE.search(folder) or is_solution(folder))
                and not _SHEETS_FOLDER_RE.search(folder)
                for folder in pure.parts[1:-1]
            )
        )

    return [p for p in paths if is_sheet(p)]
