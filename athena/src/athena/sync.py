"""Sync semester definitions (YAML) into the database.

Idempotent: running it again with unchanged files changes nothing. Re-syncing
updates names, times and rooms but never touches personal state (attended,
submitted, points, ...). Sessions that disappear from the schedule are deleted
if they carry no personal state, otherwise they are marked as cancelled.
Modules removed from a YAML file are kept (with their data) and reported.
"""

import datetime as dt
from dataclasses import dataclass, field
from decimal import Decimal
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from athena import semester as spec
from athena.db.models import Event, Item, ItemKind, Module, Semester, Source


@dataclass
class SyncReport:
    semesters: int = 0
    modules_created: int = 0
    modules_updated: int = 0
    items_created: int = 0
    items_updated: int = 0
    items_deleted: int = 0
    items_cancelled: int = 0
    orphaned_modules: list[str] = field(default_factory=list)

    @property
    def changed(self) -> bool:
        return any(
            (
                self.modules_created,
                self.modules_updated,
                self.items_created,
                self.items_updated,
                self.items_deleted,
                self.items_cancelled,
            )
        )


@dataclass(frozen=True)
class _Planned:
    """Target values for one schedule-generated item."""

    number: int
    starts_at: dt.datetime | None = None
    ends_at: dt.datetime | None = None
    due_at: dt.datetime | None = None
    room: str | None = None
    title: str | None = None


def _set(obj: object, values: dict[str, object]) -> bool:
    """Assign changed attributes; return True if anything changed."""
    changed = False
    for name, value in values.items():
        if getattr(obj, name) != value:
            setattr(obj, name, value)
            changed = True
    return changed


def _planned_items(
    sem: spec.Semester, mod: spec.Module, tz: ZoneInfo
) -> dict[ItemKind, list[_Planned]]:
    planned: dict[ItemKind, list[_Planned]] = {
        ItemKind.LECTURE: [
            _Planned(s.number, s.starts_at, s.ends_at, room=s.room)
            for s in spec.planned_sessions(sem, mod.lectures, tz)
        ],
        ItemKind.TUTORIAL: [
            _Planned(s.number, s.starts_at, s.ends_at, room=s.room)
            for s in spec.planned_sessions(sem, mod.exercises, tz)
        ],
        ItemKind.EXAM: [],
    }
    exam = mod.exam
    if exam and (exam.date or exam.registration_deadline):
        starts_at = None
        if isinstance(exam.date, dt.datetime):
            starts_at = exam.date if exam.date.tzinfo else exam.date.replace(tzinfo=tz)
        elif isinstance(exam.date, dt.date):
            starts_at = dt.datetime.combine(exam.date, dt.time(0, 0), tzinfo=tz)
        due_at = None
        if exam.registration_deadline:
            due_at = dt.datetime.combine(exam.registration_deadline, dt.time(23, 59), tzinfo=tz)
        planned[ItemKind.EXAM].append(
            _Planned(
                1, starts_at=starts_at, due_at=due_at, room=exam.room, title=f"{mod.name} exam"
            )
        )
    return planned


async def _sync_items(
    session: AsyncSession,
    module: Module,
    planned: dict[ItemKind, list[_Planned]],
    report: SyncReport,
) -> None:
    existing = (
        await session.scalars(
            select(Item).where(Item.module_id == module.id, Item.source == Source.SCHEDULE)
        )
    ).all()
    by_key = {(i.kind, i.number): i for i in existing}

    for kind, targets in planned.items():
        wanted = {t.number for t in targets}
        for t in targets:
            values = {
                "starts_at": t.starts_at,
                "ends_at": t.ends_at,
                "due_at": t.due_at,
                "room": t.room,
                "title": t.title,
                "cancelled": False,
            }
            item = by_key.get((kind, t.number))
            if item is None:
                session.add(
                    Item(
                        module_id=module.id,
                        kind=kind,
                        number=t.number,
                        source=Source.SCHEDULE,
                        **values,
                    )
                )
                report.items_created += 1
            elif _set(item, values):
                report.items_updated += 1

        for (k, number), item in by_key.items():
            if k != kind or number in wanted:
                continue
            if item.has_personal_state:
                if not item.cancelled:
                    item.cancelled = True
                    report.items_cancelled += 1
            else:
                await session.delete(item)
                report.items_deleted += 1


async def apply_sheet_schedule(
    session: AsyncSession, module: Module, sem: spec.Semester, mod: spec.Module, tz: ZoneInfo
) -> int:
    """Set release (`starts_at`) and deadline (`due_at`) of existing exercise-sheet items
    from the module's sheet rhythm. Returns the number of updated items."""
    planned = {p.number: p for p in spec.sheet_schedule(sem, mod, tz)}
    if not planned:
        return 0
    sheets = (
        await session.scalars(
            select(Item).where(Item.module_id == module.id, Item.kind == ItemKind.EXERCISE_SHEET)
        )
    ).all()
    updated = 0
    for item in sheets:
        p = planned.get(item.number) if item.number is not None else None
        if p is None:
            continue
        values: dict[str, object] = {
            "starts_at": dt.datetime.combine(p.released_on, dt.time(0, 0), tzinfo=tz)
        }
        # Deadlines from ILIAS or the sheet text are more reliable than the rhythm.
        if item.due_source in (None, "rhythm"):
            values |= {"due_at": p.due_at, "due_source": "rhythm"}
        if _set(item, values):
            updated += 1
    return updated


async def apply_sheet_schedules(
    session: AsyncSession, semesters: list[spec.Semester], tz: ZoneInfo
) -> int:
    """Apply sheet rhythms of all semesters (e.g. after the indexer created new sheets)."""
    updated = 0
    for sem in semesters:
        modules = {
            m.key: m
            for m in (
                await session.scalars(select(Module).where(Module.semester_id == sem.id))
            ).all()
        }
        for mod in sem.modules:
            if mod.id in modules:
                updated += await apply_sheet_schedule(session, modules[mod.id], sem, mod, tz)
    await session.commit()
    return updated


async def sync_semester(
    session: AsyncSession, sem: spec.Semester, tz: ZoneInfo, report: SyncReport | None = None
) -> SyncReport:
    """Sync one semester. The caller commits."""
    report = report or SyncReport()
    report.semesters += 1

    db_sem = await session.get(Semester, sem.id)
    sem_values = {"label": sem.label, "start_date": sem.start, "end_date": sem.end}
    if db_sem is None:
        db_sem = Semester(id=sem.id, **sem_values)
        session.add(db_sem)
    else:
        _set(db_sem, sem_values)

    modules = {
        m.key: m
        for m in (await session.scalars(select(Module).where(Module.semester_id == sem.id))).all()
    }
    for mod in sem.modules:
        values = {
            "name": mod.name,
            "ects": Decimal(str(mod.ects)) if mod.ects is not None else None,
            "ilias_ref": mod.ilias_courses[0].ref if mod.ilias_courses else None,
            "config": mod.model_dump(mode="json"),
        }
        db_mod = modules.get(mod.id)
        if db_mod is None:
            db_mod = Module(semester_id=sem.id, key=mod.id, **values)
            session.add(db_mod)
            await session.flush()
            report.modules_created += 1
        elif _set(db_mod, values):
            report.modules_updated += 1
        await _sync_items(session, db_mod, _planned_items(sem, mod, tz), report)
        report.items_updated += await apply_sheet_schedule(session, db_mod, sem, mod, tz)

    report.orphaned_modules += sorted(
        f"{sem.id}/{key}" for key in modules.keys() - {m.id for m in sem.modules}
    )
    await session.flush()
    return report


async def sync_semesters(
    session: AsyncSession, semesters: list[spec.Semester], tz: ZoneInfo
) -> SyncReport:
    """Sync all semesters, log an event if anything changed, and commit."""
    report = SyncReport()
    for sem in semesters:
        await sync_semester(session, sem, tz, report)
    if report.changed:
        session.add(
            Event(
                source=Source.SCHEDULE,
                action="semesters_synced",
                data={k: v for k, v in vars(report).items()},
            )
        )
    await session.commit()
    return report
