import datetime as dt
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import select, text

from athena.assignments import open_sheets, submit_sheet
from athena.db.models import Event, Item, ItemKind
from athena.extract import extract_pending
from athena.indexer import index_files
from athena.search import search
from athena.semester import Semester
from athena.submissions import SUBMISSION_PATH_SQL, apply_submissions, is_submission
from athena.sync import sync_semesters

TZ = ZoneInfo("Europe/Berlin")


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("ws26/os/Übung/Submission/Blatt01_Tut13.pdf", True),
        ("ws26/tgi/Abgaben/blatt1.pdf", True),
        ("ws26/dt/Meine Abgaben/Blatt 3.pdf", True),
        ("ws26/os/submissions/asst01.tar.gz", True),
        ("ws26/os/Übungsblätter/Blatt01.pdf", False),
        ("ws26/os/Abgabeinfos/Merkblatt.pdf", False),
        ("ws26/os/Submission.pdf", False),  # a file, not a folder
    ],
)
async def test_is_submission_matches_sql_pattern(session, path, expected):
    assert is_submission(path) is expected
    in_sql = await session.scalar(text("SELECT :p ~* :r"), {"p": path, "r": SUBMISSION_PATH_SQL})
    assert in_sql is expected


async def setup(session, tmp_path, pdf):
    sem = Semester.model_validate(
        {
            "id": "ws26",
            "label": "WS26/27",
            "start": "2026-10-19",
            "end": "2027-02-12",
            "modules": [{"id": "os", "name": "Betriebssysteme"}],
        }
    )
    await sync_semesters(session, [sem], TZ)
    os_dir = tmp_path / "ws26" / "os"
    (os_dir / "Übung" / "Submission").mkdir(parents=True)
    (os_dir / "Blatt01.pdf").write_bytes(pdf(["Übungsblatt 1: Scheduler"]))
    (os_dir / "Blatt02.pdf").write_bytes(pdf(["Übungsblatt 2: Deadlocks"]))
    (os_dir / "Übung" / "Submission" / "Blatt01_Tut13_mueller.pdf.pdf").write_bytes(
        pdf(["Meine Lösung: Round-Robin-Scheduler mit Zeitscheibe"])
    )
    (os_dir / "Übung" / "Submission" / "notizen.pdf").write_bytes(pdf(["Notizen"]))
    await index_files(session, tmp_path)
    await extract_pending(session, tmp_path)


async def sheets(session):
    rows = await session.scalars(select(Item).where(Item.kind == ItemKind.EXERCISE_SHEET))
    return {s.number: s for s in rows.all()}


async def test_own_submission_marks_sheet_submitted(session, tmp_path, pdf):
    await setup(session, tmp_path, pdf)
    report = await apply_submissions(session)

    assert report.marked == ["ws26/os#1"]
    assert report.unmatched == ["ws26/os/Übung/Submission/notizen.pdf"]
    by_number = await sheets(session)
    assert by_number[1].submitted is True
    assert by_number[2].submitted is None
    event = await session.scalar(select(Event).where(Event.action == "sheet_submitted"))
    assert event.source.value == "crawler"
    assert event.data["file"].endswith("Blatt01_Tut13_mueller.pdf.pdf")

    # open sheets no longer list sheet 1
    open_now = await open_sheets(session, dt.datetime.now(dt.UTC), "ws26")
    assert [s.number for s in open_now] == [2]

    again = await apply_submissions(session)
    assert again.marked == []


async def test_points_from_the_bot_are_kept(session, tmp_path, pdf):
    await setup(session, tmp_path, pdf)
    await submit_sheet(session, "ws26", "os", 1, Decimal(18), Decimal(20))
    report = await apply_submissions(session)
    assert report.marked == []  # already submitted via /abgabe
    assert (await sheets(session))[1].points == 18


async def test_search_leaves_out_own_submissions(session, tmp_path, pdf):
    await setup(session, tmp_path, pdf)
    assert await search(session, "Zeitscheibe") == []
    hits = await search(session, "Zeitscheibe", include_submissions=True)
    assert [h.path.split("/")[-1] for h in hits] == ["Blatt01_Tut13_mueller.pdf.pdf"]
    # also when searching a sheet by number
    sheet_hits = await search(session, "Blatt 1")
    assert all("Submission" not in h.path for h in sheet_hits)
    assert sheet_hits
