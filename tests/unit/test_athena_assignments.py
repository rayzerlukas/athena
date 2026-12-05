import datetime as dt
from zoneinfo import ZoneInfo

from sqlalchemy import update

from athena.assignments import open_sheets
from athena.db.models import Item, ItemKind
from athena.deadlines import apply_deadlines
from athena.ilias.exercises import ExerciseDeadline
from athena.indexer import index_files

TZ = ZoneInfo("Europe/Berlin")
# Wednesday, 22 Oct 2025, 08:00 local
NOW = dt.datetime(2025, 10, 22, 8, 0, tzinfo=TZ)


async def setup(session, tmp_path, add_modules):
    await add_modules(session, {"os": "Betriebssysteme", "la": "Lineare Algebra"})
    for name in ["Blatt01.pdf", "Blatt02.pdf"]:  # sheets 1 and 2 released on ILIAS
        path = tmp_path / "os" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(name.encode())
    (tmp_path / "la").mkdir(parents=True)
    (tmp_path / "la" / "Blatt1.pdf").write_bytes(b"la")
    await index_files(session, tmp_path)
    # ILIAS gives deadlines for the os sheets only (Wednesdays 23:59)
    ilias = [
        ExerciseDeadline("os", "Blatt 1", dt.datetime(2025, 10, 22, 23, 59, tzinfo=TZ)),
        ExerciseDeadline("os", "Blatt 2", dt.datetime(2025, 10, 29, 23, 59, tzinfo=TZ)),
    ]
    await apply_deadlines(session, ilias, {"os": "os"})


async def test_open_sheets_order_and_submitted(session, tmp_path, add_modules):
    await setup(session, tmp_path, add_modules)
    sheets = await open_sheets(session, NOW)
    assert [(s.module, s.number) for s in sheets] == [
        ("os", 1),  # due today 23:59
        ("os", 2),
        ("la", 1),  # no deadline known -> last
    ]
    assert sheets[0].files == 1 and sheets[0].module_name == "Betriebssysteme"

    # submitted sheets disappear
    await session.execute(update(Item).where(Item.number == 2).values(submitted=True))
    await session.commit()
    assert [(s.module, s.number) for s in await open_sheets(session, NOW)] == [
        ("os", 1),
        ("la", 1),
    ]


async def test_open_sheets_rules(session, tmp_path, add_modules):
    await setup(session, tmp_path, add_modules)
    # la sheet 1 has no deadline and appeared "now" -> open for max_age_days
    later = NOW + dt.timedelta(days=1)
    open_now = await open_sheets(session, later, max_age_days=14)
    assert ("la", 1) in [(s.module, s.number) for s in open_now]
    assert ("os", 1) not in [(s.module, s.number) for s in open_now]  # deadline passed

    # overdue sheets only on request, and marked
    with_overdue = await open_sheets(session, later, include_overdue=True)
    os1 = next(s for s in with_overdue if (s.module, s.number) == ("os", 1))
    assert os1.overdue

    # sheets without deadline expire after max_age_days
    await session.execute(
        update(Item)
        .where(Item.due_at.is_(None), Item.kind == ItemKind.EXERCISE_SHEET)
        .values(created_at=NOW - dt.timedelta(days=30))
    )
    await session.commit()
    stale = await open_sheets(session, later, max_age_days=14)
    assert ("la", 1) not in [(s.module, s.number) for s in stale]
