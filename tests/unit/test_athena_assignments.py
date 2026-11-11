import datetime as dt
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import select, update

from athena.assignments import (
    OpenSheet,
    UnknownModule,
    current_semester,
    next_per_module,
    open_overview,
    open_sheets,
    semester_status,
    submit_sheet,
)
from athena.db.models import Event, Item, ItemKind
from athena.indexer import index_files
from athena.semester import Semester
from athena.sync import apply_sheet_schedules, sync_semesters

TZ = ZoneInfo("Europe/Berlin")
# Wednesday, 22 Oct 2025, 08:00 local
NOW = dt.datetime(2025, 10, 22, 8, 0, tzinfo=TZ)


def semester() -> Semester:
    return Semester.model_validate(
        {
            "id": "ws25",
            "label": "WS25/26",
            "start": "2025-10-13",
            "end": "2026-02-13",
            "modules": [
                {
                    "id": "os",
                    "name": "Betriebssysteme",
                    "ects": 6,
                    # Tue release, due Wed one week later 23:59
                    "sheets": {"release_weekday": "tue", "due_weekday": "wed"},
                    "admission": {"min_points_percent": 50},
                    "exam": {"date": "2025-11-01T10:00", "registration_deadline": "2025-10-30"},
                },
                {"id": "la", "name": "Lineare Algebra", "exam": {"date": "2025-11-03"}},
            ],
        }
    )


async def setup(session, tmp_path):
    sem = semester()
    await sync_semesters(session, [sem], TZ)
    for name in ["Blatt01.pdf", "Blatt02.pdf"]:  # sheets 1 and 2 released on ILIAS
        path = tmp_path / "ws25" / "os" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(name.encode())
    (tmp_path / "ws25" / "la").mkdir(parents=True)
    (tmp_path / "ws25" / "la" / "Blatt1.pdf").write_bytes(b"la")
    await index_files(session, tmp_path)
    await apply_sheet_schedules(session, [sem], TZ)
    return sem


async def test_schedule_sets_release_and_due_on_crawled_sheets(session, tmp_path):
    await setup(session, tmp_path)
    sheets = (
        await session.scalars(
            select(Item).where(Item.kind == ItemKind.EXERCISE_SHEET).order_by(Item.title)
        )
    ).all()
    by_title = {s.title: s for s in sheets}
    os1 = by_title["Betriebssysteme sheet 1"]
    assert os1.starts_at.astimezone(TZ).date() == dt.date(2025, 10, 14)
    assert os1.due_at == dt.datetime(2025, 10, 22, 23, 59, tzinfo=TZ)
    assert by_title["Lineare Algebra sheet 1"].due_at is None  # no rhythm


async def test_current_semester(session, tmp_path):
    await setup(session, tmp_path)
    assert (await current_semester(session, dt.date(2025, 11, 1))).id == "ws25"
    assert (await current_semester(session, dt.date(2025, 1, 1))).id == "ws25"  # only one


async def test_open_overview(session, tmp_path):
    sem = await setup(session, tmp_path)
    overview = await open_overview(session, "ws25", [sem], NOW, TZ)

    # only the next sheet per module; os has one more (sheet 2, due next Wednesday)
    assert [(s.module, s.number, s.more) for s in overview.open_sheets] == [
        ("os", 1, 1),  # due today 23:59
        ("la", 1, 0),  # no deadline known -> last
    ]
    assert overview.open_sheets[0].files == 1
    # sheet 3 is expected on Tue 28.10. (within 7 days)
    (expected,) = overview.expected
    assert (expected.module, expected.number) == ("os", 3)
    assert expected.released_on == dt.date(2025, 10, 28)
    assert [(d.module, d.what, d.date_only) for d in overview.deadlines] == [
        ("os", "exam_registration", False),
        ("os", "exam", False),
        ("la", "exam", True),  # semester file gives only the day
    ]

    # submitted sheets and sheets past their deadline disappear
    await submit_sheet(session, "ws25", "os", 2)
    later = dt.datetime(2025, 10, 23, 8, 0, tzinfo=TZ)
    overview = await open_overview(session, "ws25", [sem], later, TZ)
    assert [(s.module, s.number) for s in overview.open_sheets] == [("la", 1)]


async def test_submit_sheet_creates_updates_and_logs(session, tmp_path):
    await setup(session, tmp_path)
    module, item = await submit_sheet(session, "ws25", "OS", 1, Decimal("18"), Decimal("20"))
    assert module.key == "os" and item.submitted and item.points == 18

    _, new = await submit_sheet(session, "ws25", "la", 7)  # not crawled yet
    assert new.number == 7 and new.submitted
    events = (await session.scalars(select(Event).where(Event.action == "sheet_submitted"))).all()
    assert len(events) == 2

    with pytest.raises(UnknownModule, match="Module: la, os"):
        await submit_sheet(session, "ws25", "xyz", 1)


async def test_semester_status(session, tmp_path):
    await setup(session, tmp_path)
    await submit_sheet(session, "ws25", "os", 1, Decimal("18"), Decimal("20"))
    await submit_sheet(session, "ws25", "os", 2, Decimal("7"), Decimal("20"))
    statuses = {s.module: s for s in await semester_status(session, "ws25")}

    os_status = statuses["os"]
    assert (os_status.released, os_status.submitted) == (2, 2)
    assert os_status.percent == pytest.approx(62.5)
    assert os_status.min_points_percent == 50
    assert statuses["la"].percent is None


async def test_open_sheets_rules(session, tmp_path):
    sem = await setup(session, tmp_path)
    # la sheet 1 has no deadline and appeared "now" -> open for max_age_days
    later = NOW + dt.timedelta(days=1)
    open_now = await open_sheets(session, later, "ws25", max_age_days=14)
    assert ("la", 1) in [(s.module, s.number) for s in open_now]
    assert ("os", 1) not in [(s.module, s.number) for s in open_now]  # deadline passed

    # overdue sheets only on request, and marked
    with_overdue = await open_sheets(session, later, "ws25", include_overdue=True)
    os1 = next(s for s in with_overdue if (s.module, s.number) == ("os", 1))
    assert os1.overdue

    # sheets without deadline expire after max_age_days
    await session.execute(
        update(Item)
        .where(Item.due_at.is_(None), Item.kind == ItemKind.EXERCISE_SHEET)
        .values(created_at=NOW - dt.timedelta(days=30))
    )
    await session.commit()
    stale = await open_sheets(session, later, "ws25", max_age_days=14)
    assert ("la", 1) not in [(s.module, s.number) for s in stale]

    # modules can opt out of sheet tracking
    opted_out = sem.model_copy(
        update={
            "modules": [
                m.model_copy(update={"track_sheets": False}) if m.id == "os" else m
                for m in sem.modules
            ]
        }
    )
    await sync_semesters(session, [opted_out], TZ)
    assert [s for s in await open_sheets(session, NOW, "ws25") if s.module == "os"] == []
    overview = await open_overview(session, "ws25", [opted_out], NOW, TZ)
    assert [e for e in overview.expected if e.module == "os"] == []


def test_next_per_module():
    def sheet(module, number, due_days):
        due = NOW + dt.timedelta(days=due_days) if due_days is not None else None
        return OpenSheet(module, module.upper(), number, due, 1)

    picked = next_per_module(
        [
            sheet("os", 3, 9),
            sheet("os", 2, 2),
            sheet("dt", 5, None),
            sheet("dt", 11, None),
            sheet("la", 1, 5),
        ]
    )
    assert [(s.module, s.number, s.more) for s in picked] == [
        ("os", 2, 1),  # earliest deadline
        ("la", 1, 0),
        ("dt", 11, 1),  # no deadline: newest sheet, sorted last
    ]


@pytest.mark.parametrize(
    ("exam", "expected"),
    [
        ({"date": "2027-03-08"}, dt.date(2027, 3, 8)),
        ({"date": "2027-03-08T10:00:00"}, None),  # has a time
        ({"registration_deadline": "2027-01-31"}, None),
        (None, None),
        ({"date": "not a date"}, None),
    ],
)
def test_exam_day(exam, expected):
    from athena.assignments import exam_day
    from athena.db.models import Module

    module = Module(key="os", name="OS", semester_id="ws25", config={"exam": exam} if exam else {})
    assert exam_day(module) == expected
