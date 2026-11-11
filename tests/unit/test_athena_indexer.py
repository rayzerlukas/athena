from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import func, select

from athena.db.models import Event, File, Item, ItemKind, Source
from athena.indexer import index_files, is_solution, sheet_number
from athena.semester import Semester
from athena.sync import sync_semesters


@pytest.mark.parametrize(
    ("path", "number"),
    [
        ("Blatt05.pdf", 5),
        ("blatt_5_loesung.pdf", 5),
        ("Übungsblatt 12.pdf", 12),
        ("uebungsblatt-03.pdf", 3),
        ("Sheet 7.pdf", 7),
        ("exercise_02.pdf", 2),
        ("Vorlesung 05.pdf", None),
        ("Index 2.pdf", None),  # "ex" inside a word
        ("Folien Kapitel 3.pdf", None),
        ("Blatt 2025.pdf", None),  # years are not sheet numbers
        ("Blatt 3.pdf.pdf", 3),
        ("Blatt.4.pdf", 4),
        ("U\u0308bungsblatt 6.pdf", 6),  # decomposed umlaut in the file name
        # Real files (local test report, 2026-11-10).
        # Exercise-class slides, not sheets:
        ("Übung/Übungsmaterialien/Übung 1 - Zahlendarstellung.pdf", None),
        ("Übung/Übungsmaterialien/Übung 1 - Zahlendarstellung_anno.pdf", None),
        ("Übung/Übungsmaterialien/Übung 6 - Schaltnetze.pdf", None),
        ("Übungen/Uebung_01-PMK_EA_Wortgrammatiken_nichtregulaere_Sprachen.pdf", None),
        # Solutions and templates that belong to a sheet:
        ("Übung/Übungsblätter/loesung01.pdf", 1),
        ("Übung/Übungsblätter/loesung09.pdf", 9),
        ("Übung/Übungsblätter/Übungsblatt 03/loesung03.pdf", 3),
        ("Übung/Übungsblätter/Übungsblatt 03/Aufgaben.pdf", 3),
        ("Assignments/asst01-templates.tar.gz", 1),
        ("Assignments/asst01-anatomy.tar.gz", 1),
        ("Assignments/asst02-templates.tar.gz", 2),
        ("Assignment 2/Assignment 2.pdf", 2),
        ("Submission/asst01-submission.tar.gz", 1),
        # Numbers directly inside a sheet folder:
        ("Übungsblätter/03.pdf", 3),
        ("Übungsblätter/UE04.pdf", 4),
        ("Übungsblätter/Übung Nr. 9.pdf", 9),
        ("Übungen/UE04.pdf", None),  # not a sheet folder
        # Correctly ignored before, must stay ignored:
        ("Tutorium/tutorial-03-scheduling.pdf", None),
        ("Übungsblätter/tutorial-03.pdf", None),
        ("Tutorien/tutoren03.pdf", None),
        ("Tutorien/tutoren03-www.pdf", None),
        ("Übungsblätter/Merkblatt-Abgabe.pdf", None),
        ("Merkblatt-Klausur.pdf", None),
        ("Klausuren/Klausur_WS23_loesung.pdf", None),
        ("Übungsblatt 03/Klausur_2.pdf", None),
    ],
)
def test_sheet_number(path, number):
    assert sheet_number(path) == number


def test_is_solution():
    assert is_solution("Blatt05_Loesung.pdf")
    assert is_solution("solution-3.pdf")
    assert is_solution("Übungsblätter/loesung01.pdf")
    assert not is_solution("Blatt05.pdf")


async def setup_modules(session):
    sem = Semester.model_validate(
        {
            "id": "ws25",
            "label": "WS25/26",
            "start": "2025-10-13",
            "end": "2025-10-14",
            "modules": [{"id": "os", "name": "Betriebssysteme"}],
        }
    )
    await sync_semesters(session, [sem], ZoneInfo("Europe/Berlin"))


def write(path, content: bytes = b"%PDF-1.4 test"):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)


async def test_index_new_files_and_sheets(session, tmp_path):
    await setup_modules(session)
    write(tmp_path / "ws25/os/Vorlesung/VL01.pdf")
    write(tmp_path / "ws25/os/Übungen/Blatt01.pdf", b"sheet")
    write(tmp_path / "ws25/os/Übungen/Blatt01_Loesung.pdf", b"solution")
    write(tmp_path / "ws25/os/.report", b"pferd state")  # hidden: ignored
    write(tmp_path / "ws25/unknown/file.pdf")  # no such module
    write(tmp_path / "ws25/os/.cache/x.pdf")  # hidden dir: ignored

    report = await index_files(session, tmp_path)

    assert sorted(report.added) == [
        "ws25/os/Vorlesung/VL01.pdf",
        "ws25/os/Übungen/Blatt01.pdf",
        "ws25/os/Übungen/Blatt01_Loesung.pdf",
    ]
    assert report.sheets_created == ["ws25/os#1"]
    assert report.unknown_dirs == ["ws25/unknown"]

    (sheet,) = (
        await session.scalars(select(Item).where(Item.kind == ItemKind.EXERCISE_SHEET))
    ).all()
    assert sheet.number == 1
    files = (await session.scalars(select(File).where(File.item_id == sheet.id))).all()
    assert len(files) == 2
    lecture_file = await session.scalar(select(File).where(File.path.like("%VL01.pdf")))
    assert lecture_file.item_id is None
    assert lecture_file.mime_type == "application/pdf"


async def test_reindex_is_idempotent_and_detects_changes(session, tmp_path):
    await setup_modules(session)
    write(tmp_path / "ws25/os/Blatt02.pdf", b"v1")
    await index_files(session, tmp_path)

    again = await index_files(session, tmp_path)
    assert not again.changed_anything

    write(tmp_path / "ws25/os/Blatt02.pdf", b"v2 corrected")
    changed = await index_files(session, tmp_path)
    assert changed.changed == ["ws25/os/Blatt02.pdf"]
    assert changed.sheets_created == []

    events = (await session.scalars(select(Event).where(Event.action == "files_indexed"))).all()
    assert len(events) == 2
    assert await session.scalar(select(func.count()).select_from(File)) == 1


async def test_missing_data_dir_is_fine(session, tmp_path):
    await setup_modules(session)
    report = await index_files(session, tmp_path / "does-not-exist")
    assert not report.changed_anything


async def test_reindex_applies_improved_detection(session, tmp_path):
    """Files indexed under older rules are re-assigned; orphaned crawler sheets go away."""
    await setup_modules(session)
    slides = "ws25/os/Übung/Übung 1 - Zahlendarstellung.pdf"
    solution = "ws25/os/Übungsblätter/loesung02.pdf"
    write(tmp_path / slides, b"slides")
    write(tmp_path / solution, b"solution")
    write(tmp_path / "ws25/os/Übungsblätter/Blatt02.pdf", b"sheet")
    await index_files(session, tmp_path)

    # Simulate the old rules: the slides were taken for sheet 1 (with an item of their
    # own), the solution was not assigned.
    module_id = (await session.scalar(select(File).where(File.path == slides))).module_id
    wrong = Item(
        module_id=module_id,
        kind=ItemKind.EXERCISE_SHEET,
        number=1,
        title="Betriebssysteme sheet 1",
        source=Source.CRAWLER,
    )
    session.add(wrong)
    await session.flush()
    (await session.scalar(select(File).where(File.path == slides))).item_id = wrong.id
    (await session.scalar(select(File).where(File.path == solution))).item_id = None
    await session.commit()

    report = await index_files(session, tmp_path)

    assert sorted(report.reassigned) == sorted([slides, solution])
    assert report.sheets_removed == ["ws25/os#1"]
    assert report.added == report.changed == []
    sheets = (await session.scalars(select(Item).where(Item.kind == ItemKind.EXERCISE_SHEET))).all()
    assert [s.number for s in sheets] == [2]
    files = (await session.scalars(select(File).where(File.item_id == sheets[0].id))).all()
    assert sorted(f.path for f in files) == sorted([solution, "ws25/os/Übungsblätter/Blatt02.pdf"])
    assert not (await index_files(session, tmp_path)).changed_anything


async def test_reindex_keeps_sheets_with_personal_state(session, tmp_path):
    await setup_modules(session)
    slides = "ws25/os/Übung/Übung 1 - Zahlendarstellung.pdf"
    write(tmp_path / slides, b"slides")
    await index_files(session, tmp_path)
    file = await session.scalar(select(File).where(File.path == slides))
    submitted = Item(
        module_id=file.module_id,
        kind=ItemKind.EXERCISE_SHEET,
        number=1,
        source=Source.CRAWLER,
        submitted=True,
    )
    session.add(submitted)
    await session.flush()
    file.item_id = submitted.id
    await session.commit()

    report = await index_files(session, tmp_path)

    assert report.reassigned == [slides]
    assert report.sheets_removed == []
    assert await session.get(Item, submitted.id) is not None
