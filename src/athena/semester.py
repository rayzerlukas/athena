"""Semester definitions: the static, hand-written part of athena's data.

Each `semesters/<id>.yaml` describes one semester: its modules, weekly
schedule, exam admission rules and lecture-free days.
Files starting with `_` (like `_example.yaml`) are templates and ignored.
"""

import datetime as dt
from enum import StrEnum
from pathlib import Path
from typing import Annotated, Any, Self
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
    track_sheets: bool = True
    """False: exercise sheets of this module never show up as open (e.g. old material)."""
    admission: Admission | None = None
    exam: Exam | None = None

    @model_validator(mode="before")
    @classmethod
    def _drop_sheets(cls, data: Any) -> Any:
        # `sheets` (the sheet rhythm) was removed; old files still load, the key is ignored.
        if isinstance(data, dict) and "sheets" in data:
            data = {k: v for k, v in data.items() if k != "sheets"}
        return data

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
