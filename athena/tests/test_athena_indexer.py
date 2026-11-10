from zoneinfo import ZoneInfo

import pytest
from athena.db.models import Event, File, Item, ItemKind
from athena.indexer import index_files, is_solution, sheet_number
from athena.semester import Semester
from athena.sync import sync_semesters
from sqlalchemy import func, select


@pytest.mark.parametrize(
    ("name", "number"),
    [
        ("Blatt05.pdf", 5),
        ("blatt_5_loesung.pdf", 5),
        ("Übungsblatt 12.pdf", 12),
        ("uebungsblatt-03.pdf", 3),
        ("Sheet 7.pdf", 7),
        ("exercise_02.pdf", 2),
        ("OS_UE04.pdf", 4),
        ("Übung Nr. 9.pdf", 9),
        ("Vorlesung 05.pdf", None),
        ("Index 2.pdf", None),  # "ex" inside a word
        ("Folien Kapitel 3.pdf", None),
        ("Blatt 2025.pdf", None),  # years are not sheet numbers
    ],
)
def test_sheet_number(name, number):
    assert sheet_number(name) == number


def test_is_solution():
    assert is_solution("Blatt05_Loesung.pdf")
    assert is_solution("solution-3.pdf")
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
