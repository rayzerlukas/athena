"""Semester definitions: the static, hand-written part of athena's data.

Each `semesters/<id>.yaml` describes one semester: its modules, weekly
schedule, exercise-sheet rules, exam admission rules and lecture-free days.
Files starting with `_` (like `_example.yaml`) are templates and ignored.
"""

import datetime as dt
from enum import StrEnum
from pathlib import Path
from typing import Annotated, Self
from zoneinfo import ZoneInfo

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Weekday(StrEnum):
    MON = "mon"
    TUE = "tue"
    WED = "wed"
    THU = "thu"
    FRI = "fri"
    SAT = "sat"
    SUN = "sun"

    @property
    def number(self) -> int:
        """0 = Monday, like `date.weekday()`."""
        return list(Weekday).index(self)


class Slot(_Model):
    """A weekly recurring session (lecture or exercise class)."""

    weekday: Weekday
    time: dt.time
    duration_min: Annotated[int, Field(gt=0)] = 90
    room: str | None = None


class SheetDate(_Model):
    """Release and deadline of one sheet, for irregular sheets."""

    release: dt.date
    # `date` first: a plain date gets `due_time`, a date-time is taken as it is.
    due: dt.date | dt.datetime

    @model_validator(mode="after")
    def _check_order(self) -> Self:
        due_day = self.due.date() if isinstance(self.due, dt.datetime) else self.due
        if due_day < self.release:
            raise ValueError(f"sheet is due before its release: {self.due} < {self.release}")
        return self


class SheetRules(_Model):
    """Exercise-sheet rhythm.

    With `release_weekday`, a sheet is expected every `every_weeks` weeks on that weekday
    (starting at `first_release`, until `last_release` or the end of the lectures,
    skipping lecture-free days); sheet n is the n-th of these. Its deadline is
    `due_weeks_after` weeks after the release, moved forward to `due_weekday`, and with
    `move_due_out_of_breaks` moved on by whole weeks while it falls on a lecture-free day.

    Irregular sheets are listed in `dates` instead (sheet n = n-th entry).
    """

    release_weekday: Weekday | None = None
    every_weeks: Annotated[int, Field(ge=1, le=8)] = 1
    first_release: dt.date | None = None
    """Release date of sheet 1; default: first `release_weekday` on/after the semester start."""
    last_release: dt.date | None = None
    """No sheet is released after this day; default: the last day of lectures."""
    due_weekday: Weekday | None = None
    due_weeks_after: Annotated[int, Field(ge=0, le=8)] = 1
    due_time: dt.time = dt.time(23, 59)
    move_due_out_of_breaks: bool = False
    dates: list[SheetDate] = []

    @model_validator(mode="after")
    def _check(self) -> Self:
        if self.dates and self.release_weekday is not None:
            raise ValueError("sheets: use either release_weekday (a rhythm) or dates, not both")
        if self.first_release and self.last_release and self.last_release < self.first_release:
            raise ValueError(
                f"sheets: last_release {self.last_release} is before first_release "
                f"{self.first_release}"
            )
        return self


class Admission(_Model):
    """Requirements for being admitted to the exam."""

    min_points_percent: Annotated[float, Field(ge=0, le=100)] | None = None
    min_presentations: Annotated[int, Field(ge=0)] | None = None
    notes: str | None = None


class Exam(_Model):
    # `date` first: "2027-03-08" stays a day without time (shown without a time),
    # "2027-03-08T09:00" becomes a datetime.
    date: dt.date | dt.datetime | None = None
    registration_deadline: dt.date | None = None
    room: str | None = None


class IliasCourse(_Model):
    """One ILIAS course of a module that has several."""

    ref: int
    folder: Annotated[str, Field(pattern=r"^[^/\\.][^/\\]*$")] | None = None
    """Subfolder for this course's files; default: the ref id."""

    @property
    def folder_name(self) -> str:
        return self.folder or str(self.ref)


class Module(_Model):
    id: Annotated[str, Field(pattern=r"^[a-z0-9][a-z0-9-]*$")]
    name: str
    ects: Annotated[float, Field(gt=0)] | None = None
    ilias_ref: int | list[int | IliasCourse] | None = None
    """One ILIAS course ref_id, or a list of courses (each gets its own subfolder)."""
    lectures: list[Slot] = []
    exercises: list[Slot] = []
    sheets: SheetRules | None = None
    track_sheets: bool = True
    """False: exercise sheets of this module never show up as open (e.g. old material)."""
    admission: Admission | None = None
    exam: Exam | None = None

    @model_validator(mode="after")
    def _check_courses(self) -> Self:
        if isinstance(self.ilias_ref, list):
            if not self.ilias_ref:
                raise ValueError(f"module {self.id}: ilias_ref is an empty list")
            folders = [c.folder_name for c in self.ilias_courses]
            if len(set(folders)) != len(folders):
                raise ValueError(f"module {self.id}: ILIAS courses need distinct folders")
        return self

    @property
    def ilias_courses(self) -> list[IliasCourse]:
        """The module's ILIAS courses (empty without `ilias_ref`)."""
        if self.ilias_ref is None:
            return []
        refs = self.ilias_ref if isinstance(self.ilias_ref, list) else [self.ilias_ref]
        return [r if isinstance(r, IliasCourse) else IliasCourse(ref=r) for r in refs]


class DateRange(_Model):
    model_config = ConfigDict(extra="forbid", frozen=True, populate_by_name=True)

    start: dt.date = Field(alias="from")
    end: dt.date = Field(alias="to")

    @model_validator(mode="after")
    def _check_order(self) -> Self:
        if self.end < self.start:
            raise ValueError(f"range ends before it starts: {self.start} > {self.end}")
        return self

    def __contains__(self, day: dt.date) -> bool:
        return self.start <= day <= self.end


class Semester(_Model):
    id: Annotated[str, Field(pattern=r"^[a-z0-9][a-z0-9-]*$")]
    label: str
    """Human-readable name, e.g. "WS25/26"."""
    start: dt.date
    """First day of lectures."""
    end: dt.date
    """Last day of lectures."""
    no_lectures: list[dt.date | DateRange] = []
    """Holidays and breaks: single days or `{from: ..., to: ...}` ranges."""
    modules: list[Module] = []

    @model_validator(mode="after")
    def _check(self) -> Self:
        if self.end < self.start:
            raise ValueError(f"semester ends before it starts: {self.start} > {self.end}")
        ids = [m.id for m in self.modules]
        duplicates = sorted({i for i in ids if ids.count(i) > 1})
        if duplicates:
            raise ValueError(f"duplicate module ids: {', '.join(duplicates)}")
        return self

    def is_lecture_free(self, day: dt.date) -> bool:
        return any(day == x if isinstance(x, dt.date) else day in x for x in self.no_lectures)

    def module(self, module_id: str) -> Module:
        for m in self.modules:
            if m.id == module_id:
                return m
        raise KeyError(module_id)


class PlannedSession(_Model):
    number: int
    starts_at: dt.datetime
    ends_at: dt.datetime
    room: str | None


def planned_sessions(semester: Semester, slots: list[Slot], tz: ZoneInfo) -> list[PlannedSession]:
    """Expand weekly slots into dated, numbered sessions within the semester.

    Lecture-free days are skipped. Numbering is chronological across all slots.
    """
    by_weekday: dict[int, list[Slot]] = {}
    for slot in slots:
        by_weekday.setdefault(slot.weekday.number, []).append(slot)

    sessions: list[tuple[dt.datetime, dt.datetime, str | None]] = []
    day = semester.start
    while day <= semester.end:
        if not semester.is_lecture_free(day):
            for slot in by_weekday.get(day.weekday(), []):
                starts = dt.datetime.combine(day, slot.time, tzinfo=tz)
                sessions.append(
                    (starts, starts + dt.timedelta(minutes=slot.duration_min), slot.room)
                )
        day += dt.timedelta(days=1)

    sessions.sort(key=lambda s: s[0])
    return [
        PlannedSession(number=i, starts_at=start, ends_at=end, room=room)
        for i, (start, end, room) in enumerate(sessions, start=1)
    ]


class PlannedSheet(_Model):
    number: int
    released_on: dt.date
    due_at: dt.datetime


def sheet_due(
    rules: SheetRules, released_on: dt.date, tz: ZoneInfo, semester: Semester | None = None
) -> dt.datetime:
    """Deadline for a sheet released on `released_on` (rhythm rules)."""
    day = released_on + dt.timedelta(weeks=rules.due_weeks_after)
    if rules.due_weekday is not None:
        day += dt.timedelta(days=(rules.due_weekday.number - day.weekday()) % 7)
    if rules.move_due_out_of_breaks and semester is not None:
        for _ in range(52):  # a break never lasts a year; guards against odd files
            if not semester.is_lecture_free(day):
                break
            day += dt.timedelta(weeks=1)
    return dt.datetime.combine(day, rules.due_time, tzinfo=tz)


def _explicit_due(rules: SheetRules, due: dt.date | dt.datetime, tz: ZoneInfo) -> dt.datetime:
    if isinstance(due, dt.datetime):
        return due if due.tzinfo else due.replace(tzinfo=tz)
    return dt.datetime.combine(due, rules.due_time, tzinfo=tz)


def sheet_schedule(semester: Semester, module: Module, tz: ZoneInfo) -> list[PlannedSheet]:
    """Expected exercise sheets (number, release day, deadline); empty without rules."""
    rules = module.sheets
    if rules is None:
        return []
    if rules.dates:
        return [
            PlannedSheet(number=n, released_on=d.release, due_at=_explicit_due(rules, d.due, tz))
            for n, d in enumerate(rules.dates, start=1)
        ]
    if rules.release_weekday is None:
        return []
    day = rules.first_release or semester.start
    day += dt.timedelta(days=(rules.release_weekday.number - day.weekday()) % 7)
    last = min(semester.end, rules.last_release or semester.end)
    sheets: list[PlannedSheet] = []
    while day <= last:
        if not semester.is_lecture_free(day):
            sheets.append(
                PlannedSheet(
                    number=len(sheets) + 1,
                    released_on=day,
                    due_at=sheet_due(rules, day, tz, semester),
                )
            )
        day += dt.timedelta(weeks=rules.every_weeks)
    return sheets


def load_semester(path: Path, semester_id: str | None = None) -> Semester:
    """Load one semester file.

    The semester id is the file name without extension, unless `semester_id`
    is given (used to validate templates such as `_example.yaml`).
    """
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    if not isinstance(raw, dict):
        raise ValueError(f"{path}: expected a mapping at the top level")
    expected = semester_id or path.stem
    raw.setdefault("id", expected)
    if raw["id"] != expected:
        raise ValueError(f"{path}: id {raw['id']!r} must match the file name {expected!r}")
    if "semester" in raw and "label" not in raw:  # accept `semester:` as alias for `label:`
        raw["label"] = raw.pop("semester")
    return Semester.model_validate(raw)


def load_semesters(directory: Path) -> list[Semester]:
    """Load all semester files in a directory, ignoring templates (`_*.yaml`)."""
    files = sorted(
        p for p in directory.glob("*.y*ml") if p.suffix in {".yaml", ".yml"} and p.name[0] != "_"
    )
    return [load_semester(p) for p in files]
