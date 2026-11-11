import io
from zoneinfo import ZoneInfo

from mcp import Client
from pypdf import PdfReader, PdfWriter
from sqlalchemy import select

from athena.connector.server import build_server
from athena.db.models import OutlineEntry
from athena.extract import extract_document, extract_pending
from athena.indexer import index_files
from athena.outline import OutlineItem, from_bookmarks, from_slides, from_text
from athena.search import search
from athena.semester import Semester
from athena.sync import sync_semesters

HEADER = "Betriebssysteme WS25"


def test_slide_titles_skip_running_headers_page_numbers_and_merge_animations():
    pages = [
        f"{HEADER}\nProzesse\n1",
        f"{HEADER}\nProzesse\nzweiter Animationsschritt\n2",
        f"{HEADER}\n3 / 5\nScheduling\nRound Robin",
        f"{HEADER}\nDeadlocks\n4",
        f"{HEADER}\nZusammenfassung\n5",
    ]
    assert from_slides(pages) == [
        OutlineItem("Prozesse", 1, 1, 2),
        OutlineItem("Scheduling", 1, 3, 3),
        OutlineItem("Deadlocks", 1, 4, 4),
        OutlineItem("Zusammenfassung", 1, 5, 5),
    ]


def test_running_header_in_a_short_deck():
    pages = [f"{HEADER}\nSpeicherverwaltung\nÜberblick", f"{HEADER}\nPaging\nTLB"]
    assert [i.title for i in from_slides(pages)] == ["Speicherverwaltung", "Paging"]


def test_slide_titles_need_something_to_outline():
    assert from_slides([]) == []
    assert from_slides(["Nur eine Seite"]) == []
    assert from_slides(["Kapitel"] * 3) == []  # one title for everything is no outline
    assert from_slides([f"Seite {i} Fließtext" for i in range(250)]) == []  # a book


def test_bookmarks_with_levels_get_page_ranges():
    items = from_bookmarks(
        [("1 Einleitung", 1, 1), ("1.1 Motivation", 2, 2), ("2 Prozesse", 1, 5), ("Ende", 1, 99)],
        8,
    )
    assert items == [
        OutlineItem("1 Einleitung", 1, 1, 4),
        OutlineItem("1.1 Motivation", 2, 2, 4),
        OutlineItem("2 Prozesse", 1, 5, 8),
    ]  # bookmarks pointing past the end are dropped


def test_text_headings():
    assert from_text("# Notizen\ntext\n## Paging ##\n", ".md") == [
        OutlineItem("Notizen", 1, 1, 1),
        OutlineItem("Paging", 2, 1, 1),
    ]
    assert from_text(r"\section{Intro} \subsection*{Ziele}", ".tex") == [
        OutlineItem("Intro", 1, 1, 1),
        OutlineItem("Ziele", 2, 1, 1),
    ]
    assert from_text("plain", ".txt") == []


def with_bookmarks(pdf_bytes: bytes, bookmarks: list[tuple[str, int, int | None]]) -> bytes:
    """Add (title, page index, parent index or None) bookmarks with pypdf."""
    writer = PdfWriter()
    for page in PdfReader(io.BytesIO(pdf_bytes)).pages:
        writer.add_page(page)
    created = []
    for title, page, parent in bookmarks:
        created.append(
            writer.add_outline_item(
                title, page, parent=created[parent] if parent is not None else None
            )
        )
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


def test_extract_document_reads_bookmarks(tmp_path, pdf):
    path = tmp_path / "script.pdf"
    path.write_bytes(
        with_bookmarks(
            pdf(["Einleitung", "Motivation", "Prozesse", "Threads"]),
            [("1 Einleitung", 0, None), ("1.1 Motivation", 1, 0), ("2 Prozesse", 2, None)],
        )
    )
    pages, bookmarks = extract_document(path)
    assert len(pages) == 4
    assert bookmarks == [("1 Einleitung", 1, 1), ("1.1 Motivation", 2, 2), ("2 Prozesse", 1, 3)]


async def test_outline_is_stored_searchable_and_served(sessions, tmp_path, pdf):
    sem = Semester.model_validate(
        {
            "id": "ws25",
            "label": "WS25/26",
            "start": "2025-10-13",
            "end": "2026-02-13",
            "modules": [{"id": "os", "name": "Betriebssysteme"}],
        }
    )
    os_dir = tmp_path / "ws25" / "os"
    os_dir.mkdir(parents=True)
    (os_dir / "VL03.pdf").write_bytes(
        pdf(
            [
                f"{HEADER}\nSpeicherverwaltung\nÜberblick",
                f"{HEADER}\nSeitentabellen\nVirtuelle Adressen werden übersetzt",
                f"{HEADER}\nSeitentabellen\nDer TLB cached Übersetzungen",
                f"{HEADER}\nSeitenersetzung\nLRU",
            ]
        )
    )
    async with sessions() as session:
        await sync_semesters(session, [sem], ZoneInfo("Europe/Berlin"))
        await index_files(session, tmp_path)
        await extract_pending(session, tmp_path)
        titles = (
            await session.scalars(select(OutlineEntry.title).order_by(OutlineEntry.position))
        ).all()
        assert titles == ["Speicherverwaltung", "Seitentabellen", "Seitenersetzung"]

        (hit,) = await search(session, "TLB")
        assert (hit.page, hit.chapter) == (3, "Seitentabellen")

        # re-extraction replaces the outline instead of duplicating it
        await extract_pending(session, tmp_path, force=True)
        assert len((await session.scalars(select(OutlineEntry))).all()) == 3

    async with Client(build_server(sessions)) as client:
        result = await client.call_tool("outline", {"file_id": hit.file_id})
        data = result.structured_content
        assert [(e["title"], e["first_page"], e["last_page"]) for e in data["entries"]] == [
            ("Speicherverwaltung", 1, 1),
            ("Seitentabellen", 2, 3),
            ("Seitenersetzung", 4, 4),
        ]
        hits = (await client.call_tool("search_documents", {"query": "TLB"})).structured_content
        assert hits["result"][0]["chapter"] == "Seitentabellen"
        missing = await client.call_tool("outline", {"file_id": 999999})
        assert missing.is_error
