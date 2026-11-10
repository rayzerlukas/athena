import datetime as dt
import json
from zoneinfo import ZoneInfo

import pytest
from athena.db.models import Event, Item, ItemKind
from athena.deadlines import apply_deadlines, deadline_from_text, is_submission
from athena.extract import extract_pending
from athena.ilias.exercises import (
    DUMP_DIR,
    ExerciseDeadline,
    parse_exercise_page,
    read_exercise_deadlines,
)
from athena.indexer import index_files
from athena.semester import Semester
from athena.sync import apply_sheet_schedules, sync_semesters
from sqlalchemy import select

TZ = ZoneInfo("Europe/Berlin")
REF = dt.date(2026, 11, 9)


def at(y, m, d, h=23, mi=59):
    return dt.datetime(y, m, d, h, mi, tzinfo=TZ)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Abgabe bis Mittwoch, 12.11.2026, 23:59 Uhr", at(2026, 11, 12)),
        ("Abgabetermin: 16. November 2026, 9:00", at(2026, 11, 16, 9, 0)),
        ("Deadline: Monday, November 16th, 2026 - 09:00", at(2026, 11, 16, 9, 0)),
        ("Deadline: Monday, November 16th, 2026 – 09:00", at(2026, 11, 16, 9, 0)),  # noqa: RUF001
        ("Due: 2026-11-16 09:00", at(2026, 11, 16, 9, 0)),
        ("Abgabe: bis 18.11. um 12 Uhr im Briefkasten", at(2026, 11, 18, 12, 0)),
        ("Abgabe bis spätestens Freitag, 20.11.", at(2026, 11, 20)),
        ("Submission deadline: Nov 30, 11:59 pm", at(2026, 11, 30)),
        ("Bearbeitungszeit endet am 1. Dezember 2026", at(2026, 12, 1)),
        ("Abgabe in Gruppen von 2-3 Personen. Abgabe bis 4.12.2026 10:00", at(2026, 12, 4, 10, 0)),
        ("Aufgabe 1 (12 Punkte) Lesen Sie Kapitel 3.", None),
        ("Abgabe bis 31.02.2026", None),  # not a date
    ],
)
def test_deadline_from_text(text, expected):
    assert deadline_from_text(text, TZ, REF) == expected


def test_year_is_inferred_after_the_release():
    december = dt.date(2026, 12, 18)
    assert deadline_from_text("Abgabe bis 8.1.", TZ, december) == at(2027, 1, 8)
    assert deadline_from_text("Abgabe bis 22.12.", TZ, december) == at(2026, 12, 22)


def test_default_time_is_configurable():
    when = deadline_from_text("Abgabe bis 20.11.", TZ, REF, default_time=dt.time(12, 0))
    assert when == at(2026, 11, 20, 12, 0)


def test_is_submission():
    assert is_submission("os/Übung/Submission/Blatt01_Tut13.pdf")
    assert is_submission("tgi/Abgaben/blatt1.pdf")
    assert not is_submission("os/Übungsblätter/Blatt01.pdf")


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
    assert when.date() == dt.date.today() and (when.hour, when.minute) == (23, 59)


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
            "modules": [
                {
                    "id": "os",
                    "name": "Betriebssysteme",
                    "sheets": {
                        "release_weekday": "mon",
                        "due_weekday": "mon",
                        "first_release": "2026-10-19",
                    },
                }
            ],
        }
    )


async def test_sources_ilias_over_text_over_rhythm(session, tmp_path, pdf):
    sem = semester()
    await sync_semesters(session, [sem], TZ)
    os_dir = tmp_path / "ws26" / "os"
    (os_dir / "Submission").mkdir(parents=True)
    (os_dir / "Blatt01.pdf").write_bytes(pdf(["Übungsblatt 1\nAbgabe bis 28.10.2026, 12:00 Uhr"]))
    (os_dir / "Blatt02.pdf").write_bytes(pdf(["Übungsblatt 2\nAufgabe 1: Prozesse"]))
    (os_dir / "Blatt03.pdf").write_bytes(pdf(["Übungsblatt 3\nAbgabe bis 11.11.2026 10:00"]))
    # own submission mentions a date, must not count as the sheet's deadline
    (os_dir / "Submission" / "Blatt02_abgabe.pdf").write_bytes(
        pdf(["Meine Abgabe. Abgabe bis 1.1.2027"])
    )
    await index_files(session, tmp_path)
    await extract_pending(session, tmp_path)

    ilias = [
        ExerciseDeadline("ws26-os", "Übungsblatt 3", at(2026, 11, 12, 9, 0)),
        ExerciseDeadline("ws26-os", "Übungsblatt 5", at(2026, 11, 23, 9, 0)),  # not crawled yet
        ExerciseDeadline("ws26-os", "Bonus", at(2026, 12, 1, 9, 0)),
    ]
    report = await apply_deadlines(session, ilias, {"ws26-os": ("ws26", "os")}, TZ)
    await apply_sheet_schedules(session, [sem], TZ)

    assert report.unmatched == ["ws26-os: Bonus"]
    sheets = {
        s.number: s
        for s in (
            await session.scalars(select(Item).where(Item.kind == ItemKind.EXERCISE_SHEET))
        ).all()
    }
    assert (sheets[1].due_at, sheets[1].due_source) == (at(2026, 10, 28, 12, 0), "text")
    assert sheets[2].due_source == "rhythm"  # no text deadline, submission ignored
    assert sheets[2].due_at == at(2026, 11, 2)  # released Mon 26.10. + 1 week
    assert (sheets[3].due_at, sheets[3].due_source) == (at(2026, 11, 12, 9, 0), "ilias")
    assert (sheets[5].due_at, sheets[5].due_source) == (at(2026, 11, 23, 9, 0), "ilias")

    changes = (await session.scalars(select(Event).where(Event.action == "deadline_changed"))).all()
    assert {c.data["source"] for c in changes} == {"ilias", "text"}

    # running again changes nothing; an extended ILIAS deadline wins and is logged
    again = await apply_deadlines(session, ilias, {"ws26-os": ("ws26", "os")}, TZ)
    assert again.changed == []
    extended = [ExerciseDeadline("ws26-os", "Übungsblatt 3", at(2026, 11, 15, 9, 0))]
    later = await apply_deadlines(session, extended, {"ws26-os": ("ws26", "os")}, TZ)
    assert later.changed == ["ws26/os#3: 2026-11-15T09:00:00+01:00 (ilias)"]
