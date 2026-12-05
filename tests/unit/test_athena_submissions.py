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
    SubmissionError,
    apply_submissions,
    ilias_submitted,
    is_submission,
    mark_submitted,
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


async def test_manual_mark_holds_until_an_ilias_submission_wins(session, tmp_path, pdf):
    """Precedence (#88): a manual mark holds; an ILIAS submission found by a crawl wins."""
    await setup(session, tmp_path, pdf)
    by_number = await sheets(session)
    first, second = by_number[1].id, by_number[2].id

    await mark_submitted(session, second, True)
    assert (await apply_submissions(session)).marked == ["os#1"]  # a crawl
    assert (await sheets(session))[2].submitted is True  # the manual mark holds
    await mark_submitted(session, second, False)
    await apply_submissions(session)
    assert (await sheets(session))[2].submitted is False  # also "not submitted"

    # sheet 1 has an ILIAS submission: "not submitted" would be undone at the next crawl
    assert await ilias_submitted(session) == {first}
    with pytest.raises(SubmissionError, match="in ILIAS eine Abgabe vor"):
        await mark_submitted(session, first, False)
    await mark_submitted(session, first, True)  # what it is already: nothing happens

    # a sheet marked "not submitted" by hand gets an ILIAS submission later: it wins
    folder = tmp_path / "os" / "Übung" / "Submission"
    (folder / "Blatt02_Tut13.pdf").write_bytes(pdf(["Lösung 2"]))
    await index_files(session, tmp_path)
    assert (await apply_submissions(session)).marked == ["os#2"]
    assert (await sheets(session))[2].submitted is True

    marks = (
        await session.scalars(
            select(Event).where(Event.action == "sheet_marked").order_by(Event.id)
        )
    ).all()
    assert [(e.source.value, e.data) for e in marks] == [
        ("web", {"sheet": "os#2", "submitted": True}),
        ("web", {"sheet": "os#2", "submitted": False}),
    ]
    with pytest.raises(SubmissionError, match="gibt es nicht"):
        await mark_submitted(session, 99999, True)


async def test_mark_submitted_locks_the_sheet(sessions, tmp_path, pdf):
    """The sheet row is locked before the check (`SELECT … FOR UPDATE`): a crawl writing
    the same sheet can't slip in between check and mark."""
    from sqlalchemy.exc import DBAPIError

    async with sessions() as session:
        await setup(session, tmp_path, pdf)
        second = (await sheets(session))[2].id
    async with sessions() as crawl, sessions() as web:
        await crawl.get(Item, second, with_for_update=True)  # a crawl holds the row
        await web.execute(text("SET lock_timeout = '50ms'"))
        # "not submitted" for a sheet that is not submitted writes nothing; it still waits
        # for the lock (here: until the lock timeout) instead of deciding on stale data
        with pytest.raises(DBAPIError, match="lock"):
            await mark_submitted(web, second, False)
        await web.rollback()
        await crawl.commit()
        await web.execute(text("SET lock_timeout = 0"))
        assert (await mark_submitted(web, second, True)).submitted is True
