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
    parse_assignment_page,
    parse_overview_page,
    read_exercise_deadlines,
)
from athena.indexer import index_files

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


EXERCISE_URL = "https://ilias.invalid/ilias.php?baseClass=ilexercisehandlergui&ref_id=5"
ASSIGNMENT_URL = "ilias.php?cmdClass=ilassignmentpresentationgui&ref_id=5&ass_id={}"


def overview_item(ass_id: int, title: str, label: str, value: str) -> str:
    """One assignment on an exercise's overview, in the markup of ILIAS 10
    (UI/src/templates/default/Item/tpl.item_standard.html, Exercise ItemBuilderUI)."""
    return f"""<div class="il-item il-std-item"><div class="row">
      <div class="col-sm-3">Beendet </div><div class="col-sm-9">
      <h4 class="il-item-title"><a href="{ASSIGNMENT_URL.format(ass_id)}">{title}</a></h4>
      <hr class="il-item-divider" /><div class="row">
      <div class="col-md-6 il-multi-line-cap-3"><span class="il-item-property-name">{label}</span
      ><span class="il-item-property-value">{value}</span></div>
      <div class="col-md-6 il-multi-line-cap-3"><span class="il-item-property-name">Letzte Abgabe
      </span><span class="il-item-property-value">14. Nov 2026, 10:00</span></div>
      </div></div></div></div>"""


def overview_page(*items: str) -> str:
    return f"""<html><head><title>Abgabe</title></head><body>
    <h1 class="il-page-content-header">Abgabe für Übungsblätter</h1>
    <div id="ilContentContainer">{"".join(items)}</div></body></html>"""


def assignment_page(title: str, schedule: str) -> str:
    """The page of one assignment in ILIAS 10 (Exercise PanelBuilderUI): the h1 is the title
    of the exercise object, the assignment is the panel heading."""
    return f"""<html><head><title>Abgabe</title><script>var deadline = "1.1.2000";</script></head>
    <body><h1 class="il-page-content-header">Abgabe für Übungsblätter</h1>
    <div id="ilContentContainer"><div class="panel panel-primary panel-flex">
      <div class="panel-heading ilHeader"><div class="panel-title"><h2>{title}</h2></div></div>
      <div class="panel-body"><div class="panel panel-sub panel-flex">
        <div class="panel-heading ilBlockHeader"><h3>Arbeitsanweisung</h3></div>
        <div class="panel-body"><div class="row"><div class="col-sm-8">Bitte als PDF.</div>
        <div class="col-sm-4"><div class="il-card thumbnail">
          <div class="card-highlight"></div><div class="caption">Terminplan</div>
          <div class="caption">{schedule}</div></div></div></div></div>
    </div></div></div></div></body></html>"""


LIST_PAGE = overview_page(
    overview_item(1, "Übungsblatt 3", "Beendet am", "Gestern, 09:00"),
    overview_item(2, "Übungsblatt 4", "Abgabetermin", "23. Nov 2026, 09:00"),
    overview_item(3, "Infos", "Abgabetermin", "Keine Abgabefrist"),
)


def test_parse_overview_page():
    """Regression: over assignments ("Beendet am") had no deadline."""
    found = [(a.ass_id, a.title, a.due_at) for a in parse_overview_page(LIST_PAGE, TZ, REF)]
    assert found == [
        ("1", "Übungsblatt 3", at(2026, 11, 8, 9, 0)),
        ("2", "Übungsblatt 4", at(2026, 11, 23, 9, 0)),
        ("3", "Infos", None),
    ]


def test_parse_assignment_page_is_named_after_the_assignment():
    """Regression: the title was the h1, i.e. the exercise ("Abgabe für Übungsblätter")."""
    page = assignment_page("Übungsblatt 4", "Abgabetermin: Heute, 23:59")
    found = parse_assignment_page(page, "2", TZ, REF)
    assert found is not None
    assert (found.title, found.due_at) == ("Übungsblatt 4", at(2026, 11, 9))  # "Heute" = REF


def ilias_deadline(value: str, today: dt.date = REF) -> dt.datetime | None:
    page = overview_page(overview_item(1, "Blatt 1", "Abgabetermin", value))
    return parse_overview_page(page, TZ, today)[0].due_at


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


def test_pages_without_assignments_or_deadline():
    course = "<html><body><h1>Kurs</h1><p>Willkommen</p></body></html>"
    assert parse_overview_page(course, TZ, REF) == []
    found = parse_assignment_page(course, "1", TZ, REF)
    assert found is not None and found.due_at is None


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
    old = write_run(tmp_path, "os", "2026-11-01_10-00-00", [(EXERCISE_URL, LIST_PAGE)])
    new = write_run(
        tmp_path,
        "os",
        "2026-11-09_10-00-00",
        [("https://ilias/goto.php?ref_id=5", LIST_PAGE), (EXERCISE_URL, LIST_PAGE)],
    )
    found = read_exercise_deadlines(tmp_path, TZ, REF)
    # duplicates collapse
    assert [(d.crawler, d.title) for d in found] == [
        ("os", "Übungsblatt 3"),
        ("os", "Übungsblatt 4"),
    ]
    assert not old.exists() and new.exists()
    assert read_exercise_deadlines(tmp_path / "missing", TZ, REF) == []


def test_every_assignment_of_an_exercise_keeps_its_deadline(tmp_path):
    """Regression: all assignment pages of an exercise share one h1, so only the first
    deadline per course survived, under a title without a sheet number."""
    pages = [
        (ASSIGNMENT_URL.format(n), assignment_page(f"Übungsblatt {n}", f"Abgabetermin: {when}"))
        for n, when in [(4, "12. Jan 2027, 11:00"), (5, "26. Jan 2027, 11:00")]
    ]
    submission = "<html><body><h1>Abgabe für Übungsblätter</h1>Datei</body></html>"
    pages.append((ASSIGNMENT_URL.format(4) + "&cmdClass=ilExSubmissionFileGUI", submission))
    write_run(tmp_path, "tgi", "2026-12-28_12-00-00", pages)
    found = read_exercise_deadlines(tmp_path, TZ, dt.date(2026, 12, 28))
    assert [(d.title, d.due_at) for d in found] == [
        ("Übungsblatt 4", at(2027, 1, 12, 11, 0)),
        ("Übungsblatt 5", at(2027, 1, 26, 11, 0)),
    ]


def test_overview_wins_over_the_assignment_page(tmp_path):
    overview = overview_page(overview_item(7, "Blatt 7", "Abgabetermin", "11. Jan 2027, 13:15"))
    page = assignment_page("Blatt 7", "Abgabetermin: 4. Jan 2027, 13:15")  # e.g. in the text
    write_run(
        tmp_path,
        "ti",
        "2026-12-28_12-00-00",
        [(EXERCISE_URL, overview), (ASSIGNMENT_URL.format(7), page)],
    )
    (found,) = read_exercise_deadlines(tmp_path, TZ, dt.date(2026, 12, 28))
    assert (found.title, found.due_at) == ("Blatt 7", at(2027, 1, 11, 13, 15))


async def test_same_sheet_number_in_two_courses_keeps_the_latest_deadline(session, add_modules):
    """A module can have two ILIAS courses that both have a sheet 7; the deadline must not
    flip between them on every crawl."""
    await add_modules(session, {"ti": "Technische Informatik"})
    crawlers = {"ti.1": "ti", "ti.2": "ti"}
    current = ExerciseDeadline("ti.1", "Übungsblatt 7", at(2027, 1, 11, 13, 15))
    previous = ExerciseDeadline("ti.2", "Übungsblatt 7", at(2026, 6, 22, 13, 15))
    report = await apply_deadlines(session, [current, previous], crawlers)
    assert report.changed == ["ti#7: 2027-01-11T13:15:00+01:00 (ilias)"]
    assert (await apply_deadlines(session, [previous, current], crawlers)).changed == []


async def test_deadlines_from_ilias(session, tmp_path, pdf, add_modules):
    await add_modules(session, {"os": "Betriebssysteme"})
    os_dir = tmp_path / "os"
    os_dir.mkdir(parents=True)
    # the sheet text announces a deadline; `apply_deadlines` leaves it to the next step
    (os_dir / "Blatt01.pdf").write_bytes(pdf(["Übungsblatt 1\nAbgabe bis 28.10.2026, 12:00 Uhr"]))
    (os_dir / "Blatt03.pdf").write_bytes(pdf(["Übungsblatt 3\nAbgabe bis 11.11.2026 10:00"]))
    await index_files(session, tmp_path)
    await extract_pending(session, tmp_path)

    ilias = [
        ExerciseDeadline("os", "Übungsblatt 3", at(2026, 11, 12, 9, 0)),
        ExerciseDeadline("os", "Übungsblatt 5", at(2026, 11, 23, 9, 0)),  # not crawled yet
        ExerciseDeadline("os", "Bonus", at(2026, 12, 1, 9, 0)),
        ExerciseDeadline("xx", "Blatt 1", at(2026, 12, 1, 9, 0)),  # unknown crawler
        ExerciseDeadline("xx", "Blatt 2", at(2026, 12, 8, 9, 0)),
    ]
    report = await apply_deadlines(session, ilias, {"os": "os"})

    assert report.unmatched == ["os: Bonus"]
    assert report.unknown_crawlers == ["xx"]  # reported once, not per assignment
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
    again = await apply_deadlines(session, ilias, {"os": "os"})
    assert again.changed == []
    extended = [ExerciseDeadline("os", "Übungsblatt 3", at(2026, 11, 15, 9, 0))]
    later = await apply_deadlines(session, extended, {"os": "os"})
    assert later.changed == ["os#3: 2026-11-15T09:00:00+01:00 (ilias)"]
