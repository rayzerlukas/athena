import datetime as dt
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import select, update

from athena.assignments import is_finished, open_sheets
from athena.db.models import Item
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
    """Finished by submission or deadline, whichever comes first; a sheet with neither
    counts as open for 14 days after it appeared."""
    await setup(session, tmp_path, add_modules)
    await session.execute(update(Item).values(created_at=NOW))
    await session.commit()

    async def numbers(now: dt.datetime) -> list[tuple[str, int | None]]:
        return [(s.module, s.number) for s in await open_sheets(session, now)]

    deadline = dt.datetime(2025, 10, 22, 23, 59, tzinfo=TZ)
    assert ("os", 1) in await numbers(deadline)
    assert ("os", 1) not in await numbers(deadline + dt.timedelta(minutes=1))
    assert await numbers(NOW + dt.timedelta(days=14)) == [("la", 1)]
    assert await numbers(NOW + dt.timedelta(days=14, seconds=1)) == []

    # a "not submitted" set by hand in an earlier version doesn't keep a sheet open
    await session.execute(update(Item).where(Item.number == 1).values(submitted=False))
    await session.commit()
    assert await numbers(NOW + dt.timedelta(days=14)) == [("la", 1)]

    # handed in early, before the deadline
    await session.execute(update(Item).where(Item.number == 2).values(submitted=True))
    await session.commit()
    assert await numbers(NOW) == [("os", 1), ("la", 1)]


@pytest.mark.parametrize(
    ("submitted", "due_in_days", "age_days", "finished"),
    [
        (None, None, 0, False),
        (None, None, 14, False),
        (None, None, 15, True),
        (False, None, 0, False),
        (False, None, 15, True),
        (True, None, 0, True),
        (None, 1, 15, False),  # with a deadline the age doesn't matter
        (True, 1, 0, True),
        (None, -1, 0, True),
        (False, -1, 0, True),
        (True, -1, 0, True),
    ],
)
async def test_the_rule_is_the_same_in_python_and_sql(
    session, tmp_path, add_modules, submitted, due_in_days, age_days, finished
):
    await setup(session, tmp_path, add_modules)
    due = None if due_in_days is None else NOW + dt.timedelta(days=due_in_days)
    await session.execute(
        update(Item).values(
            submitted=submitted, due_at=due, created_at=NOW - dt.timedelta(days=age_days)
        )
    )
    await session.commit()
    items = (await session.scalars(select(Item))).all()
    assert [is_finished(i, NOW, 14) for i in items] == [finished] * 3
    assert len(await open_sheets(session, NOW)) == (0 if finished else 3)
