import datetime as dt
import json
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import select

from athena.db.models import Event, Item, ItemKind
from athena.deadlines import apply_deadlines
from athena.extract import extract_pending
from athena.ilias.dates import parse_date
from athena.ilias.exercises import (
    DUMP_DIR,
    ExerciseDeadline,
    parse_exercise_page,
    read_exercise_deadlines,
)
from athena.indexer import index_files
from athena.semester import Semester
from athena.sync import sync_semesters

TZ = ZoneInfo("Europe/Berlin")
REF = dt.date(2026, 11, 9)


def at(y, m, d, h=23, mi=59):
    return dt.datetime(y, m, d, h, mi, tzinfo=TZ)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("Mittwoch, 12.11.2026, 23:59 Uhr", at(2026, 11, 12)),
        ("16. November 2026, 9:00", at(2026, 11, 16, 9, 0)),
        (": Monday, November 16th, 2026 - 09:00", at(2026, 11, 16, 9, 0)),
        ("Monday, November 16th, 2026 – 09:00", at(2026, 11, 16, 9, 0)),  # noqa: RUF001
        ("2026-11-16 09:00", at(2026, 11, 16, 9, 0)),
        ("bis 18.11. um 12 Uhr", at(2026, 11, 18, 12, 0)),
        ("bis zum 18.11.2026", at(2026, 11, 18)),
        ("ist spätestens der 18.11.2026, 10:00", at(2026, 11, 18, 10, 0)),
        # a time after a year-less date is not a two-digit year (found in review)
        ("12.11. 14:00", at(2026, 11, 12, 14, 0)),
        ("12.11. 14 Uhr", at(2026, 11, 12, 14, 0)),
        ("Fr, 20.11.", at(2026, 11, 20)),
        ("Nov 30, 11:59 pm", at(2026, 11, 30)),
        ("Nov 30, 12:05 am", at(2026, 11, 30, 0, 5)),
        ("1. Dezember 2026", at(2026, 12, 1)),
        ("4.12.26 10:00", at(2026, 12, 4, 10, 0)),
        ("Upload", None),
        ("Gruppen von 2-3 Personen, 4.12.2026", None),  # only a date at the start counts
        ("31.02.2026", None),  # not a date
    ],
)
def test_parse_date(value, expected):
    assert parse_date(value, TZ, REF) == expected


def test_year_is_inferred_after_the_reference():
    december = dt.date(2026, 12, 18)
    assert parse_date("8.1.", TZ, december) == at(2027, 1, 8)
    assert parse_date("22.12.", TZ, december) == at(2026, 12, 22)
    assert parse_date("29.2.", TZ, dt.date(2025, 3, 1)) is None  # no 29 Feb in 2025/2026
    assert parse_date("29.2.", TZ, dt.date(2028, 2, 1)) == at(2028, 2, 29)


def test_default_time_is_configurable():
    when = parse_date("20.11.", TZ, REF, default_time=dt.time(12, 0))
    assert when == at(2026, 11, 20, 12, 0)


LIST_PAGE = """
<html><body><div id="ilContentContainer">
  <div class="il-item">
    <div class="il-item-title"><a href="x?ass_id=1">Übungsblatt 3</a></div>
    <div class="il-item-property-name">Abgabetermin</div>
    <div class="il-item-property-value">16. Nov 2026, 09:00</div>
  </div>
  <div class="il-item">
    <div class="il-item-title"><a href="x?ass_id=2">Übungsblatt 4</a></div>
    <div class="il-item-property-name">Ende der Bearbeitungszeit</div>
    <div class="il-item-property-value">Montag, 23. November 2026, 09:00</div>
  </div>
  <div class="il-item">
    <div class="il-item-title"><a href="x?ass_id=3">Infos</a></div>
    <div class="il-item-property-name">Status</div>
    <div class="il-item-property-value">offen</div>
  </div>
</div></body></html>
"""

DETAIL_PAGE = """
<html><head><title>ILIAS</title><script>var deadline = "1.1.2000";</script></head>
<body><h1>Assignment 2</h1><div id="ilContentContainer">
  <table><tr><td>Edit Until</td><td>Heute, 23:59</td></tr>
  <tr><td>Type</td><td>Upload</td></tr></table>
</div></body></html>
"""


def test_parse_exercise_list_page():
    assert parse_exercise_page(LIST_PAGE, TZ, REF) == [
        ("Übungsblatt 3", at(2026, 11, 16, 9, 0)),
        ("Übungsblatt 4", at(2026, 11, 23, 9, 0)),
    ]


def test_parse_exercise_detail_page():
    ((title, when),) = parse_exercise_page(DETAIL_PAGE, TZ, REF)
    assert title == "Assignment 2"
    assert when == at(2026, 11, 9)  # "Heute" = REF


def ilias_deadline(value: str, today: dt.date = REF) -> dt.datetime | None:
    page = f"""<div class="il-item"><div class="il-item-title">Blatt 1</div>
    <div>Abgabetermin</div><div>{value}</div></div>"""
    found = parse_exercise_page(page, TZ, today)
    return found[0][1] if found else None


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        # date only: due at the end of the day, not at 00:00 (PFERD returns midnight)
        ("16. Nov 2026", at(2026, 11, 16)),
        ("Montag, 16. Nov. 2026", at(2026, 11, 16)),
        ("16.11.2026", at(2026, 11, 16)),  # not PFERD's format: parse_date
        ("16. Nov 2026, 09:00", at(2026, 11, 16, 9, 0)),
        ("Heute", at(2026, 11, 9)),
        ("Morgen, 12:00", at(2026, 11, 10, 12, 0)),
        ("Gestern, 23:59", at(2026, 11, 8)),
        ("Tomorrow, 08:15", at(2026, 11, 10, 8, 15)),
    ],
)
def test_ilias_deadline_values(value, expected):
    assert ilias_deadline(value) == expected


def test_relative_days_use_the_local_date_not_utc():
    """At 00:30 in Berlin it is still the previous day in UTC (the container's timezone);
    PFERD would resolve "Heute" with that day."""
    now = dt.datetime(2026, 12, 6, 0, 30, tzinfo=TZ)
    assert now.astimezone(dt.UTC).date() == dt.date(2026, 12, 5)
    today = now.date()  # as crawl_job computes it: dt.datetime.now(tz).date()
    assert ilias_deadline("Heute, 23:59", today) == at(2026, 12, 6)
    assert ilias_deadline("Morgen, 09:00", today) == at(2026, 12, 7, 9, 0)
    assert ilias_deadline("Gestern, 10:00", today) == at(2026, 12, 5, 10, 0)


def test_page_without_deadline():
    assert (
        parse_exercise_page("<html><body><h1>Kurs</h1><p>Willkommen</p></body></html>", TZ, REF)
        == []
    )


def write_run(root, crawler, run, pages):
    run_dir = root / DUMP_DIR / crawler / run
    run_dir.mkdir(parents=True)
    with (run_dir / "index.jsonl").open("w") as index:
        for i, (url, html) in enumerate(pages, 1):
            name = f"{i:04}.html"
            (run_dir / name).write_text(html)
            index.write(json.dumps({"file": name, "url": url, "final_url": url}) + "\n")
    return run_dir


def test_read_exercise_deadlines_uses_newest_run_and_cleans_up(tmp_path):
    old = write_run(tmp_path, "ws26-os", "2026-11-01_10-00-00", [("x?ass_id=1", LIST_PAGE)])
    new = write_run(
        tmp_path,
        "ws26-os",
        "2026-11-09_10-00-00",
        [("https://ilias/goto.php?ref_id=5", LIST_PAGE), ("x?ref_id=5&ass_id=1", LIST_PAGE)],
    )
    found = read_exercise_deadlines(tmp_path, TZ, REF)
    # only the ass_id page is read; duplicates by title collapse
    assert [(d.crawler, d.title) for d in found] == [
        ("ws26-os", "Übungsblatt 3"),
        ("ws26-os", "Übungsblatt 4"),
    ]
    assert not old.exists() and new.exists()
    assert read_exercise_deadlines(tmp_path / "missing", TZ, REF) == []


def semester() -> Semester:
    return Semester.model_validate(
        {
            "id": "ws26",
            "label": "WS26/27",
            "start": "2026-10-19",
            "end": "2027-02-12",
            "modules": [{"id": "os", "name": "Betriebssysteme"}],
        }
    )


async def test_deadlines_only_from_ilias(session, tmp_path, pdf):
    await sync_semesters(session, [semester()], TZ)
    os_dir = tmp_path / "ws26" / "os"
    os_dir.mkdir(parents=True)
    # the sheet text announces a deadline; athena no longer reads it (#73)
    (os_dir / "Blatt01.pdf").write_bytes(pdf(["Übungsblatt 1\nAbgabe bis 28.10.2026, 12:00 Uhr"]))
    (os_dir / "Blatt03.pdf").write_bytes(pdf(["Übungsblatt 3\nAbgabe bis 11.11.2026 10:00"]))
    await index_files(session, tmp_path)
    await extract_pending(session, tmp_path)

    ilias = [
        ExerciseDeadline("ws26-os", "Übungsblatt 3", at(2026, 11, 12, 9, 0)),
        ExerciseDeadline("ws26-os", "Übungsblatt 5", at(2026, 11, 23, 9, 0)),  # not crawled yet
        ExerciseDeadline("ws26-os", "Bonus", at(2026, 12, 1, 9, 0)),
        ExerciseDeadline("ws99-xx", "Blatt 1", at(2026, 12, 1, 9, 0)),  # unknown crawler
    ]
    report = await apply_deadlines(session, ilias, {"ws26-os": ("ws26", "os")})

    assert report.unmatched == ["ws26-os: Bonus", "ws99-xx: Blatt 1"]
    assert report.from_ilias == 2
    sheets = {
        s.number: s
        for s in (
            await session.scalars(select(Item).where(Item.kind == ItemKind.EXERCISE_SHEET))
        ).all()
    }
    assert (sheets[1].due_at, sheets[1].due_source) == (None, None)  # deadline unknown
    assert (sheets[3].due_at, sheets[3].due_source) == (at(2026, 11, 12, 9, 0), "ilias")
    assert (sheets[5].due_at, sheets[5].due_source) == (at(2026, 11, 23, 9, 0), "ilias")

    changes = (await session.scalars(select(Event).where(Event.action == "deadline_changed"))).all()
    assert {c.data["source"] for c in changes} == {"ilias"}

    # running again changes nothing; an extended ILIAS deadline wins and is logged
    again = await apply_deadlines(session, ilias, {"ws26-os": ("ws26", "os")})
    assert again.changed == []
    extended = [ExerciseDeadline("ws26-os", "Übungsblatt 3", at(2026, 11, 15, 9, 0))]
    later = await apply_deadlines(session, extended, {"ws26-os": ("ws26", "os")})
    assert later.changed == ["ws26/os#3: 2026-11-15T09:00:00+01:00"]
