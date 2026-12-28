import datetime as dt

import pytest
from sqlalchemy import select, text

from athena.assignments import open_sheets
from athena.db.models import Event, Item, ItemKind
from athena.extract import extract_pending
from athena.indexer import index_files
from athena.modules import add_module
from athena.search import search
from athena.submissions import (
    SUBMISSION_PATH_SQL,
    apply_submissions,
    is_submission,
)


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("os/Übung/Submission/Blatt01_Tut13.pdf", True),
        ("tgi/Abgaben/blatt1.pdf", True),
        ("dt/Meine Abgaben/Blatt 3.pdf", True),
        ("os/submissions/asst01.tar.gz", True),
        ("os/Übungsblätter/Blatt01.pdf", False),
        ("os/Abgabeinfos/Merkblatt.pdf", False),
        ("os/Submission.pdf", False),  # a file, not a folder
    ],
)
async def test_is_submission_matches_sql_pattern(session, path, expected):
    assert is_submission(path) is expected
    in_sql = await session.scalar(text("SELECT :p ~* :r"), {"p": path, "r": SUBMISSION_PATH_SQL})
    assert in_sql is expected


async def setup(session, tmp_path, pdf):
    await add_module(session, "os", [1], "Betriebssysteme")
    os_dir = tmp_path / "os"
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

    assert report.marked == ["os#1"]
    assert report.unmatched == ["os/Übung/Submission/notizen.pdf"]
    by_number = await sheets(session)
    assert by_number[1].submitted is True
    assert by_number[2].submitted is None
    event = await session.scalar(select(Event).where(Event.action == "sheet_submitted"))
    assert event.source.value == "crawler"
    assert event.data["file"].endswith("Blatt01_Tut13_mueller.pdf.pdf")

    # open sheets no longer list sheet 1
    open_now = await open_sheets(session, dt.datetime.now(dt.UTC))
    assert [s.number for s in open_now] == [2]

    again = await apply_submissions(session)
    assert again.marked == []


async def test_submitted_sheets_stay_submitted(session, tmp_path, pdf):
    await setup(session, tmp_path, pdf)
    sheet = (await sheets(session))[1]
    sheet.submitted = True
    await session.commit()
    report = await apply_submissions(session)
    assert report.marked == []  # already submitted
    assert (await sheets(session))[1].submitted is True


async def test_search_leaves_out_own_submissions(session, tmp_path, pdf):
    await setup(session, tmp_path, pdf)
    assert await search(session, "Zeitscheibe") == []
    hits = await search(session, "Zeitscheibe", include_submissions=True)
    assert [h.path.split("/")[-1] for h in hits] == ["Blatt01_Tut13_mueller.pdf.pdf"]
    # also when searching a sheet by number
    sheet_hits = await search(session, "Blatt 1")
    assert all("Submission" not in h.path for h in sheet_hits)
    assert sheet_hits


async def test_marks_by_hand_from_earlier_versions(session, tmp_path, pdf):
    """Sheets could once be marked by hand: "submitted" is kept, "not submitted" gives way
    to a submission found in ILIAS."""
    await setup(session, tmp_path, pdf)
    by_number = await sheets(session)
    by_number[1].submitted, by_number[2].submitted = False, True
    await session.commit()
    assert (await apply_submissions(session)).marked == ["os#1"]
    assert [s.submitted for s in (await sheets(session)).values()] == [True, True]
