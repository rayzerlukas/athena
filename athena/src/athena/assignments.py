"""Open exercise sheets, expected sheets, submissions and semester overview.

Used by the Telegram bot. All times are timezone-aware; "now" is passed in so the
functions are easy to test.
"""

import datetime as dt
from dataclasses import dataclass, field, replace
from decimal import Decimal
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from athena import semester as spec
from athena.db.models import Event, File, Item, ItemKind, Module, Semester, Source

FAR_FUTURE = dt.datetime.max.replace(tzinfo=dt.UTC)
"""Sort key for sheets without a deadline."""


class UnknownModule(LookupError):
    pass


def exam_day(module: Module) -> dt.date | None:
    """The exam date if the semester file gives only a day and no time (`date: 2027-03-08`).

    Such exams are stored at local midnight; this tells callers to show the day only.
    """
    raw = (module.config or {}).get("exam")
    if not raw:
        return None
    try:
        value = spec.Exam.model_validate(raw).date
    except ValueError:
        return None
    # datetime is a subclass of date: only a plain date means "no time given"
    return value if isinstance(value, dt.date) and not isinstance(value, dt.datetime) else None


async def current_semester(session: AsyncSession, today: dt.date) -> Semester | None:
    """The semester containing `today`, else the latest one that has started, else the latest."""
    semesters = (await session.scalars(select(Semester).order_by(Semester.start_date))).all()
    if not semesters:
        return None
    exam_period = dt.timedelta(days=60)
    running = [s for s in semesters if s.start_date <= today <= s.end_date + exam_period]
    started = [s for s in semesters if s.start_date <= today]
    return (running or started or semesters)[-1]


@dataclass(frozen=True)
class OpenSheet:
    module: str
    module_name: str
    number: int | None
    due_at: dt.datetime | None
    files: int
    item_id: int = 0
    semester: str = ""
    overdue: bool = False
    more: int = 0
    """In `/offen`: how many further open sheets this module has."""
    due_source: str | None = None
    """`ilias`, `text` or `rhythm` (estimated from the semester file)."""


@dataclass(frozen=True)
class ExpectedSheet:
    module: str
    module_name: str
    number: int
    released_on: dt.date
    due_at: dt.datetime


@dataclass(frozen=True)
class Deadline:
    module: str
    module_name: str
    what: str  # "exam" or "exam_registration"
    at: dt.datetime
    date_only: bool = False
    """Only the day is known (exam without a time)."""


@dataclass
class Overview:
    open_sheets: list[OpenSheet] = field(default_factory=list)
    expected: list[ExpectedSheet] = field(default_factory=list)
    deadlines: list[Deadline] = field(default_factory=list)


async def open_sheets(
    session: AsyncSession,
    now: dt.datetime,
    semester_id: str | None = None,
    max_age_days: int = 14,
    include_overdue: bool = False,
) -> list[OpenSheet]:
    """Exercise sheets that still need work. Shared by the bot and the connector.

    A sheet is open if it is not submitted, not cancelled, its module tracks sheets
    (`track_sheets`, default true) and
    - it has a deadline that is not over (or `include_overdue`; then marked `overdue`), or
    - it has no known deadline and appeared at most `max_age_days` ago.
    Sorted by deadline (unknown last), then module and number.
    """
    files = (
        select(func.count(File.id)).where(File.item_id == Item.id).correlate(Item).scalar_subquery()
    )
    stmt = (
        select(Item, Module, files)
        .join(Module, Module.id == Item.module_id)
        .where(
            Item.kind == ItemKind.EXERCISE_SHEET,
            Item.cancelled.is_(False),
            Item.submitted.is_not(True),
        )
        .order_by(Item.due_at.asc().nulls_last(), Module.key, Item.number)
    )
    if semester_id is not None:
        stmt = stmt.where(Module.semester_id == semester_id)
    cutoff = now - dt.timedelta(days=max_age_days)
    result = []
    for item, module, n_files in (await session.execute(stmt)).all():
        if not (module.config or {}).get("track_sheets", True):
            continue
        if item.due_at is None:
            if item.created_at < cutoff:
                continue
            overdue = False
        else:
            overdue = item.due_at < now
            if overdue and not include_overdue:
                continue
        result.append(
            OpenSheet(
                module.key,
                module.name,
                item.number,
                item.due_at,
                n_files,
                item_id=item.id,
                semester=module.semester_id,
                overdue=overdue,
                due_source=item.due_source,
            )
        )
    return result


def next_per_module(sheets: list[OpenSheet]) -> list[OpenSheet]:
    """One sheet per module: the earliest deadline, or (no deadline) the highest number.

    `more` counts the module's other open sheets. Keeps the deadline order.
    """
    by_module: dict[str, list[OpenSheet]] = {}
    for sheet in sheets:
        by_module.setdefault(sheet.module, []).append(sheet)
    chosen = []
    for group in by_module.values():
        with_deadline = [s for s in group if s.due_at is not None]
        pick = (
            min(with_deadline, key=lambda s: s.due_at or FAR_FUTURE)
            if with_deadline
            else max(group, key=lambda s: s.number or 0)
        )
        chosen.append(replace(pick, more=len(group) - 1))
    return sorted(chosen, key=lambda s: (s.due_at or FAR_FUTURE, s.module))


async def open_overview(
    session: AsyncSession,
    semester_id: str,
    semesters: list[spec.Semester],
    now: dt.datetime,
    tz: ZoneInfo,
    expected_days: int = 7,
    deadline_days: int = 14,
    max_age_days: int = 14,
) -> Overview:
    """What `/offen` shows.

    - per module the next open sheet (see `open_sheets` / `next_per_module`),
    - per module the next expected sheet from the rhythm, if it is released within
      `expected_days` and not known yet,
    - exam registration deadlines and exams within `deadline_days`.
    """
    overview = Overview()
    overview.open_sheets = next_per_module(
        await open_sheets(session, now, semester_id, max_age_days=max_age_days)
    )

    known = {
        (key, number)
        for key, number in (
            await session.execute(
                select(Module.key, Item.number)
                .join(Module, Module.id == Item.module_id)
                .where(Module.semester_id == semester_id, Item.kind == ItemKind.EXERCISE_SHEET)
            )
        ).all()
    }
    today = now.astimezone(tz).date()
    sem = next((s for s in semesters if s.id == semester_id), None)
    if sem is not None:
        for mod in sem.modules:
            if not mod.track_sheets:
                continue
            upcoming = [
                p
                for p in spec.sheet_schedule(sem, mod, tz)
                if (mod.id, p.number) not in known and p.due_at >= now
            ]
            if upcoming and upcoming[0].released_on <= today + dt.timedelta(days=expected_days):
                p = upcoming[0]
                overview.expected.append(
                    ExpectedSheet(mod.id, mod.name, p.number, p.released_on, p.due_at)
                )
    overview.expected.sort(key=lambda e: (e.released_on, e.module))

    horizon = now + dt.timedelta(days=deadline_days)
    exams = (
        await session.execute(
            select(Item, Module)
            .join(Module, Module.id == Item.module_id)
            .where(Module.semester_id == semester_id, Item.kind == ItemKind.EXAM)
        )
    ).all()
    for item, m in exams:
        if item.due_at and now <= item.due_at <= horizon:
            overview.deadlines.append(Deadline(m.key, m.name, "exam_registration", item.due_at))
        if item.starts_at and now <= item.starts_at <= horizon:
            overview.deadlines.append(
                Deadline(m.key, m.name, "exam", item.starts_at, date_only=exam_day(m) is not None)
            )
    overview.deadlines.sort(key=lambda d: d.at)
    return overview


async def _module(session: AsyncSession, semester_id: str, key: str) -> Module:
    key = key.lower()
    module = await session.scalar(
        select(Module).where(Module.semester_id == semester_id, Module.key == key)
    )
    if module is None:
        keys = (
            await session.scalars(
                select(Module.key).where(Module.semester_id == semester_id).order_by(Module.key)
            )
        ).all()
        raise UnknownModule(f"Unbekanntes Modul '{key}'. Module: {', '.join(keys) or '-'}")
    return module


async def submit_sheet(
    session: AsyncSession,
    semester_id: str,
    module_key: str,
    number: int,
    points: Decimal | None = None,
    max_points: Decimal | None = None,
) -> tuple[Module, Item]:
    """Mark a sheet as submitted (creating the item if athena hasn't seen it yet)."""
    module = await _module(session, semester_id, module_key)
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
            title=f"{module.name} sheet {number}",
            source=Source.BOT,
        )
        session.add(item)
    item.submitted = True
    if points is not None:
        item.points = points
    if max_points is not None:
        item.max_points = max_points
    await session.flush()
    session.add(
        Event(
            source=Source.BOT,
            action="sheet_submitted",
            entity="item",
            entity_id=str(item.id),
            data={
                "module": module.key,
                "number": number,
                "points": str(points) if points is not None else None,
                "max_points": str(max_points) if max_points is not None else None,
            },
        )
    )
    await session.commit()
    return module, item


@dataclass(frozen=True)
class ModuleStatus:
    module: str
    name: str
    ects: Decimal | None
    released: int
    submitted: int
    points: Decimal | None
    max_points: Decimal | None
    min_points_percent: float | None

    @property
    def percent(self) -> float | None:
        if self.points is None or not self.max_points:
            return None
        return float(self.points / self.max_points * 100)


async def semester_status(session: AsyncSession, semester_id: str) -> list[ModuleStatus]:
    """Per module: known sheets, submitted sheets, points so far, admission threshold."""
    modules = (
        await session.scalars(
            select(Module).where(Module.semester_id == semester_id).order_by(Module.key)
        )
    ).all()
    result = []
    for m in modules:
        sheets = (
            await session.scalars(
                select(Item).where(
                    Item.module_id == m.id,
                    Item.kind == ItemKind.EXERCISE_SHEET,
                    Item.cancelled.is_(False),
                )
            )
        ).all()
        scored = [(s.points, s.max_points) for s in sheets if s.points is not None and s.max_points]
        admission = (m.config or {}).get("admission") or {}
        result.append(
            ModuleStatus(
                module=m.key,
                name=m.name,
                ects=m.ects,
                released=len(sheets),
                submitted=sum(1 for s in sheets if s.submitted),
                points=sum((p for p, _ in scored), Decimal(0)) if scored else None,
                max_points=sum((m for _, m in scored), Decimal(0)) if scored else None,
                min_points_percent=admission.get("min_points_percent"),
            )
        )
    return result
