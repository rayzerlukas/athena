import datetime as dt
from zoneinfo import ZoneInfo

from sqlalchemy import func, select

from athena.db.models import Event, Item, ItemKind, Module
from athena.semester import Semester
from athena.sync import sync_semesters

TZ = ZoneInfo("Europe/Berlin")


def semester(**module_overrides) -> Semester:
    module = {
        "id": "os",
        "name": "Betriebssysteme",
        "ects": 6,
        "lectures": [{"weekday": "mon", "time": "10:00", "room": "HS 1"}],
        "exercises": [{"weekday": "thu", "time": "14:00"}],
        "exam": {"date": "2026-02-20T10:00:00", "registration_deadline": "2026-01-31"},
    } | module_overrides
    return Semester.model_validate(
        {
            "id": "ws25",
            "label": "WS25/26",
            "start": "2025-10-13",
            "end": "2025-10-26",  # two weeks
            "modules": [module],
        }
    )


async def items(session, kind: ItemKind) -> list[Item]:
    result = await session.scalars(select(Item).where(Item.kind == kind).order_by(Item.number))
    return list(result.all())


async def test_initial_sync_creates_modules_and_sessions(session):
    report = await sync_semesters(session, [semester()], TZ)

    assert report.modules_created == 1
    module = await session.scalar(select(Module))
    assert module.key == "os"
    assert module.config["exam"]["registration_deadline"] == "2026-01-31"

    lectures = await items(session, ItemKind.LECTURE)
    assert [i.number for i in lectures] == [1, 2]
    assert lectures[0].room == "HS 1"
    assert len(await items(session, ItemKind.TUTORIAL)) == 2

    (exam,) = await items(session, ItemKind.EXAM)
    assert exam.starts_at == dt.datetime(2026, 2, 20, 10, 0, tzinfo=TZ)
    assert exam.due_at == dt.datetime(2026, 1, 31, 23, 59, tzinfo=TZ)

    assert await session.scalar(select(func.count()).select_from(Event)) == 1


async def test_resync_is_idempotent(session):
    await sync_semesters(session, [semester()], TZ)
    report = await sync_semesters(session, [semester()], TZ)

    assert not report.changed
    assert await session.scalar(select(func.count()).select_from(Event)) == 1


async def test_resync_keeps_personal_state_and_updates_schedule(session):
    await sync_semesters(session, [semester()], TZ)
    first = (await items(session, ItemKind.LECTURE))[0]
    first.attended = True
    await session.commit()

    moved = semester(lectures=[{"weekday": "mon", "time": "12:00", "room": "HS 2"}])
    report = await sync_semesters(session, [moved], TZ)

    assert report.items_updated == 2
    await session.refresh(first)
    assert first.attended is True
    assert first.room == "HS 2"
    assert first.starts_at.astimezone(TZ).hour == 12


async def test_removed_sessions_are_deleted_or_cancelled(session):
    await sync_semesters(session, [semester()], TZ)
    lectures = await items(session, ItemKind.LECTURE)
    lectures[1].attended = True  # second lecture has personal state
    await session.commit()

    report = await sync_semesters(session, [semester(lectures=[], exam=None)], TZ)

    assert report.items_cancelled == 1  # lecture 2 kept, marked cancelled
    assert report.items_deleted == 2  # lecture 1 and the exam
    (remaining,) = await items(session, ItemKind.LECTURE)
    assert remaining.number == 2
    assert remaining.cancelled is True


async def test_removed_module_is_kept_and_reported(session):
    await sync_semesters(session, [semester()], TZ)
    empty = semester().model_copy(update={"modules": []})

    report = await sync_semesters(session, [empty], TZ)

    assert report.orphaned_modules == ["ws25/os"]
    assert await session.scalar(select(func.count()).select_from(Module)) == 1


async def test_module_with_several_ilias_courses(session):
    sem = semester(ilias_ref=[{"ref": 222, "folder": "DT"}, 333])
    await sync_semesters(session, [sem], TZ)
    module = await session.scalar(select(Module))
    assert module.ilias_ref == 222  # the column holds the first course
    assert module.config["ilias_ref"] == [{"ref": 222, "folder": "DT"}, 333]
