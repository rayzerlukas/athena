"""Due dates printed on exercise sheets (all sheet texts here are invented)."""

import datetime as dt
import unicodedata
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import select

from athena.db.models import Event, Item
from athena.deadlines import apply_deadlines, apply_sheet_deadlines
from athena.extract import extract_pending
from athena.ilias.exercises import ExerciseDeadline
from athena.indexer import index_files
from athena.sheet_text import printed_due_date, semesters_in, sheet_files

TZ = ZoneInfo("Europe/Berlin")
WS = "Kaffeekunde im WS 2026/27\n"


def at(y, m, d, h=23, mi=59):
    return dt.datetime(y, m, d, h, mi, tzinfo=TZ)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Abgabe: 12.01.2027, 11:00 Uhr", at(2027, 1, 12, 11, 0)),
        ("Submission Deadline: Monday, 11.01.2027 - 09:00", at(2027, 1, 11, 9, 0)),
        ("Submission Deadline: Monday, November 23th, 2026 - 09:00", at(2026, 11, 23, 9, 0)),
        ("  • Due date: 2027-01-11 09:00", at(2027, 1, 11, 9, 0)),
        ("Späteste Abgabe am Montag, 11.01.2027", at(2027, 1, 11)),  # no time: end of the day
        ("Abgabetermin:\n12.01.2027, 11:00 Uhr", at(2027, 1, 12, 11, 0)),
        # words between label and date, also over a line break
        (
            "Abgabe der Programmieraufgabe (Aufgabe 4, siehe Notebook) online\n"
            "bis 7. Januar 2027, 12:00 Uhr. Aufgabe 1 wird nicht abgegeben.",
            at(2027, 1, 7, 12, 0),
        ),
        ("Submit your solutions by January 7, 2027, 12:00", at(2027, 1, 7, 12, 0)),
        # the year comes from the semester on the sheet, never from today's date
        (WS + "Abgabetermin: 11. Januar, 13:15 Uhr", at(2027, 1, 11, 13, 15)),
        (WS + "Abgabetermin: 16. November, 13:15 Uhr", at(2026, 11, 16, 13, 15)),
        ("Kaffeekunde im SS26\nAbgabetermin: 8. Juni, 13:15 Uhr", at(2026, 6, 8, 13, 15)),
        # found in review: the next line is no time, "10" is no year, German "am"
        ("Abgabe: 12.01.2027\n14.01.2027 Besprechung", at(2027, 1, 12)),
        ("Abgabe: 12.01.2027\n1.10 Aufgabe", at(2027, 1, 12)),
        (WS + "Abgabe: 12.01.\n20 Punkte", at(2027, 1, 12)),
        ("Abgabe: 12.01.2027, 12:00 am Institut", at(2027, 1, 12, 12, 0)),
        ("Deadline: January 12, 2027, 1:30 p.m.", at(2027, 1, 12, 13, 30)),
        ("Deadline: 12th of January 2027, 12:15 am", at(2027, 1, 12, 0, 15)),
        ("Abgabe: Dienstag, den 12. Januar 2027, 11:00 Uhr", at(2027, 1, 12, 11, 0)),
        ("Abgabe: Di, 12.01.27 (11.30 Uhr)", at(2027, 1, 12, 11, 30)),
        ("Abgabe bis 12:00 Uhr am 12.01.2027", at(2027, 1, 12, 12, 0)),
        ("Abgabe: 12.01.2027, spätestens 24:00 Uhr", at(2027, 1, 12)),
        ("Summer Semester 2026\nDeadline: June 8, 13:15", at(2026, 6, 8, 13, 15)),
        ("Hand-in: 12.01.2027", at(2027, 1, 12)),
        ("Abgabe im ILIAS bis 12.01.2027, 10:00", at(2027, 1, 12, 10, 0)),
        ("Abgabe Übungsblatt 3: 12.01.2027", at(2027, 1, 12)),
        ("Deadline: 12.01.2027, 11:59 pm on ILIAS", at(2027, 1, 12, 23, 59)),
        ("Deadline: 12.01.2027, 5:00 pm Berlin time", at(2027, 1, 12, 17, 0)),
        ("Abgabe: 12.01.2027, 12 h", at(2027, 1, 12, 12, 0)),
        ("Abgabe: 12.01.2027, 11:30 Uhr, Geb. 50.34", at(2027, 1, 12, 11, 30)),
        ("Abgabe: 12.01.2027 im Briefkasten, Gebäude 20.30.", at(2027, 1, 12)),
        ("Abgabe: 12.01.2027, Briefkasten 50.34", at(2027, 1, 12)),
        ("Abgabe der Aufgaben bis zum\n12.01.2027", at(2027, 1, 12)),
        ("Abgabe: 12.01.2027\nAbgabe der Anmeldung bis 19.01.2027", at(2027, 1, 12)),
        # the same date twice is not a contradiction
        ("Abgabe: 12.01.2027\nText\nAbgabe: 12.01.2027", at(2027, 1, 12)),
    ],
)
def test_labelled_due_date(text, expected):
    assert printed_due_date([text], TZ) == expected


@pytest.mark.parametrize(
    "text",
    [
        "Blatt 3, ausgegeben am 12.01.2027",
        "Die Klausur ist am 12.01.2027. Hinweise zur Abgabe folgen.",
        "Der Dateiname zur Abgabe: 12.01.2027",  # label not at the start of the line
        "Abgabe in Zweiergruppen\n12.01.2027 Vorlesung",
        "Abgabe\n12.01.2027 Vorlesung",
        "Abgabe der Gruppenanmeldung bis 12.01.2027",  # not about the sheet
        "Due to illness the lecture on 12.01.2027 is cancelled",
        "Abgabeform: 12.01.2027",
        "Abgabetermin: siehe ILIAS",
        "Abgabe: 31.02.2027",
        "Abgabe: 05.01.2027 bis 12.01.2027",
        "Abgabe: 12.01.2027 (verlängert auf 19.01.2027)",
        "Abgabe: 12.01.2027\nDie Frist wurde bis zum 19.01.2027 verschoben auf 20.01.2027",
        "Abgabe vom 5.1. der Aufgaben bis 12.01.2027",
        "Abgabe: 12.01.2027\nDeadline: 13.01.2027",
        "Abgabe: Montag, 12.01.2027",  # a Tuesday
        "Abgabe: 11. Januar, 13:15 Uhr",  # no year, no semester
        "WS 2025/26 und WS 2026/27\nAbgabe: 11. Januar",
        WS + "Abgabe: 12.01.2026, 11:00 Uhr",  # last year's date left on the sheet
        WS + "Abgabe: 8. Juni",
        # found in review
        WS + "Ausgabe:\nAbgabe:\n05.01.2027\n12.01.2027",
        "Abgabe: 12.01.2027 - 13.01.2027",
        WS + "Abgabe: 12.01. 10-12 Uhr",
        "Abgabe: 12.01. 10-12 Uhr",
        "Abgabe: 12/01/2027",
        "Abgabe: 12.01.2027\n11:00 Uhr",
        "Abgabe: 12.01.2027, 11.00",
        "Abgabe: 12.01.2027\nDie Abgabefrist wurde auf den 19.01.2027 verlängert.",
        "Abgabe: 12.01.2027\nDie Frist wurde verlängert\nauf den 19.01.2027",
        "Abgabe: 12.01.2027\nVerlängerung bis 19.01.2027",
        "Abgabe: 12.01.2027\nNeue Abgabefrist: 19.01.2027",
        "Due to the holidays, exercise 3 is discussed by 12.01.2027",
        "Submit questions about the exercise by 12.01.2027",
        "Abgabe der Anmeldung zu den Übungen bis 12.01.2027",
        "Abgabe der Übungsblätter freiwillig, Anmeldung zur Klausur bis 12.01.2027",
        "Hinweis: Die Besprechung der\nAbgabe am 19.01.2027 erfolgt im Tutorium.",
        "Abgabe der Theorieaufgaben: 12.01.2027\nAbgabe der Programmieraufgaben bis 19.01.2027",
        # found in the second review: a date below that is about something else, part
        # deadlines in other words, durations
        "Abgabe: Montag, 12:00 Uhr\n04.01.2027",
        "Abgabe Übungsblatt 3\nDatum: 05.01.2027",
        "Submission via ILIAS\nReleased: 05.01.2027",
        "Abgabe der Lösungen über ILIAS\nTutorium: 12.01.2027",
        "Abgabe: 12.01.2027\nAbgabe Programmierteil: 19.01.2027",
        "Abgabe: 12.01.2027\nAbgabe (Programmieraufgaben): 19.01.2027",
        "Deadline: 12.01.2027\nDeadline for programming exercises: 19.01.2027",
        "Abgabe: 12.01.2027 (Theorie)\n19.01.2027 (Programmieraufgaben)",
        "Abgabe: 12.01.2027 (Bearbeitungszeit: 2 h)",
        "Abgabe: 12.01.2027, Bearbeitungsaufwand ca. 3h",
        "Abgabe: 12.01.2027, 2 h vor der Übung",
        "Die Punkte der letzten\nAbgabe bis 12.01.2027",
        "Abgabe der Theorieaufgaben bis 12.01.2027\nund der Programmieraufgaben bis 19.01.2027",
    ],
)
def test_unclear_or_unlabelled_dates_are_ignored(text):
    assert printed_due_date([text], TZ) is None


def test_files_of_a_sheet_must_agree():
    first, second = "Abgabe: 12.01.2027", "Abgabe: 19.01.2027"
    assert printed_due_date([first, "Aufgabe 1", first], TZ) == at(2027, 1, 12)
    assert printed_due_date([first, second], TZ) is None
    assert printed_due_date([], TZ) is None


def test_semesters():
    winter = (dt.date(2026, 10, 1), dt.date(2027, 3, 31))
    for text in ("WS 2026/27", "Wintersemester 26/27", "WiSe 2026/2027", "Systems 2026/27"):
        assert semesters_in(text) == {winter}, text
    for text in ("SS26", "SoSe 2026", "Sommersemester 2026"):
        assert semesters_in(text) == {(dt.date(2026, 4, 1), dt.date(2026, 9, 30))}, text
    assert semesters_in("Seite 26/27, Anteil 11/12, WS 2026/28") == set()


def test_only_the_sheet_itself_is_read():
    folder = "bt/Tutorium/Übungsblatt 01"
    assert sheet_files(
        [
            "bt/Übungsblätter und Lösungen/blatt01.pdf",
            "bt/Übungsblätter und Lösungen/blatt01_solution.pdf",
            "bt/Übung 1/ex_01_grundlagen.pdf",
            "bt/Übung 1/Lösungen und Folien/ex_01_orga.pdf",
            "bt/Übung 1/ex_01_slides.pdf",
            f"{folder}/loesung01.pdf",
            f"{folder}/sol01.pdf",
            f"{folder}/blatt01_lsg.pdf",
            unicodedata.normalize("NFD", f"{folder}/Blatt01_Lösung.pdf"),
            f"{folder}/Submission/Blatt01_Tut1.pdf",
            f"{folder}/Blatt01_Tut1.pdf.pdf",  # returned by the tutor
            f"{folder}/feedback.txt",
            f"{folder}/aufgabe01.c",
        ]
    ) == ["bt/Übungsblätter und Lösungen/blatt01.pdf", "bt/Übung 1/ex_01_grundlagen.pdf"]


async def test_ilias_wins_and_the_sheet_fills_the_gap(session, tmp_path, pdf, add_modules):
    await add_modules(session, {"bt": "Biertechnik"})
    folder = tmp_path / "bt"
    (folder / "Submission").mkdir(parents=True)
    sheet = folder / "Blatt01.pdf"
    sheet.write_bytes(pdf(["Abgabe: 12.01.2027, 11:00 Uhr", "Abgabe: 01.02.2027"]))  # page 1 only
    (folder / "Blatt01_solution.pdf").write_bytes(pdf(["Abgabe: 13.01.2027"]))
    (folder / "Submission" / "Blatt01_ich.pdf").write_bytes(pdf(["Abgabe: 14.01.2027"]))
    (folder / "Blatt02.pdf").write_bytes(pdf(["Aufgabe 1"]))

    async def crawl(*ilias: ExerciseDeadline) -> tuple[list[str], list[tuple]]:
        await index_files(session, tmp_path)
        await extract_pending(session, tmp_path)
        report = await apply_deadlines(session, list(ilias), {"bt": "bt"})
        await apply_sheet_deadlines(session, TZ, report)
        items = (await session.scalars(select(Item).order_by(Item.number))).all()
        return report.changed, [(i.number, i.due_at, i.due_source) for i in items]

    printed = at(2027, 1, 12, 11, 0)
    changed, items = await crawl()
    assert changed == [f"bt#1: {printed.isoformat()} (sheet)"]
    assert items == [(1, printed, "sheet"), (2, None, None)]
    assert (await crawl())[0] == []  # nothing new, nothing logged

    # a corrected sheet is followed, also if the date is gone
    sheet.write_bytes(pdf(["Abgabe: 19.01.2027, 11:00 Uhr"]))
    assert (await crawl())[1][0] == (1, at(2027, 1, 19, 11, 0), "sheet")
    sheet.write_bytes(pdf(["Abgabe: siehe ILIAS"]))
    assert (await crawl()) == (["bt#1: none"], [(1, None, None), (2, None, None)])
    sheet.write_bytes(pdf(["Abgabe: 12.01.2027, 11:00 Uhr"]))
    await crawl()

    # ILIAS gives a deadline later: it wins, and stays when the page has none any more
    ilias = ExerciseDeadline("bt", "Blatt 1", at(2027, 1, 15, 9, 0))
    assert (await crawl(ilias))[1][0] == (1, at(2027, 1, 15, 9, 0), "ilias")
    assert (await crawl())[1][0] == (1, at(2027, 1, 15, 9, 0), "ilias")

    events = await session.scalars(
        select(Event).where(Event.action == "deadline_changed").order_by(Event.id)
    )
    assert [e.data["source"] for e in events] == ["sheet", "sheet", None, "sheet", "ilias"]
