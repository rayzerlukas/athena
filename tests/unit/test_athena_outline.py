import io
from zoneinfo import ZoneInfo

from mcp import Client
from pypdf import PdfReader, PdfWriter
from sqlalchemy import select

from athena.connector.server import build_server
from athena.db.models import File, OutlineEntry
from athena.extract import extract_document, extract_pending
from athena.indexer import index_files
from athena.outline import OutlineItem, from_bookmarks
from athena.search import search
from athena.semester import Semester
from athena.sync import sync_semesters

HEADER = "Betriebssysteme WS25"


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


def with_bookmarks(pdf_bytes: bytes, bookmarks: list[tuple[str, int, int | None]]) -> bytes:
    """Add (title, page index, parent index or None) bookmarks with pypdf."""
    writer = PdfWriter()
    for page in PdfReader(io.BytesIO(pdf_bytes)).pages:
        writer.add_page(page)
    created = []
    for title, page, parent in bookmarks:
        created.append(
            writer.add_outline_item(
                title=title,
                page_number=page,
                parent=created[parent] if parent is not None else None,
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


SEMESTER = {
    "id": "ws25",
    "label": "WS25/26",
    "start": "2025-10-13",
    "end": "2026-02-13",
    "modules": [{"id": "os", "name": "Betriebssysteme"}],
}


async def test_outline_is_stored_searchable_and_served(sessions, tmp_path, pdf):
    sem = Semester.model_validate(SEMESTER)
    os_dir = tmp_path / "ws25" / "os"
    os_dir.mkdir(parents=True)
    (os_dir / "VL03.pdf").write_bytes(
        with_bookmarks(
            pdf(
                [
                    f"{HEADER}\nSpeicherverwaltung\nÜberblick",
                    f"{HEADER}\nSeitentabellen\nVirtuelle Adressen werden übersetzt",
                    f"{HEADER}\nSeitentabellen\nDer TLB cached Übersetzungen",
                    f"{HEADER}\nSeitenersetzung\nLRU",
                ]
            ),
            [
                ("1 Speicherverwaltung", 0, None),
                ("1.1 Seitentabellen", 1, 0),
                ("2 Seitenersetzung", 3, None),
            ],
        )
    )
    async with sessions() as session:
        await sync_semesters(session, [sem], ZoneInfo("Europe/Berlin"))
        await index_files(session, tmp_path)
        await extract_pending(session, tmp_path)
        titles = (
            await session.scalars(select(OutlineEntry.title).order_by(OutlineEntry.position))
        ).all()
        assert titles == ["1 Speicherverwaltung", "1.1 Seitentabellen", "2 Seitenersetzung"]

        (hit,) = await search(session, "TLB")
        assert (hit.page, hit.chapter) == (3, "1.1 Seitentabellen")

        # re-extraction replaces the outline instead of duplicating it
        await extract_pending(session, tmp_path, force=True)
        assert len((await session.scalars(select(OutlineEntry))).all()) == 3

    async with Client(build_server(sessions)) as client:
        result = await client.call_tool("outline", {"file_id": hit.file_id})
        data = result.structured_content
        assert [
            (e["title"], e["level"], e["first_page"], e["last_page"]) for e in data["entries"]
        ] == [
            ("1 Speicherverwaltung", 1, 1, 3),
            ("1.1 Seitentabellen", 2, 2, 3),
            ("2 Seitenersetzung", 1, 4, 4),
        ]
        assert data["note"] is None
        hits = (await client.call_tool("search_documents", {"query": "TLB"})).structured_content
        assert hits["result"][0]["chapter"] == "1.1 Seitentabellen"
        missing = await client.call_tool("outline", {"file_id": 999999})
        assert missing.is_error


async def test_documents_without_bookmarks_have_no_outline(sessions, tmp_path, pdf):
    """No outline is guessed from slide titles or Markdown/LaTeX headings (#75)."""
    sem = Semester.model_validate(SEMESTER)
    os_dir = tmp_path / "ws25" / "os"
    os_dir.mkdir(parents=True)
    (os_dir / "VL04.pdf").write_bytes(
        pdf(
            [
                f"{HEADER}\nProzesse\nÜberblick",
                f"{HEADER}\nScheduling\nRound Robin mit Zeitscheiben",
                f"{HEADER}\nDeadlocks\nBankiersalgorithmus",
            ]
        )
    )
    (os_dir / "notizen.md").write_text("# Notizen\n\n## Paging\n\nDer Seitenfehler\n")
    (os_dir / "skript.tex").write_text("\\section{Intro}\nDer Seitenfehler wird behandelt\n")
    async with sessions() as session:
        await sync_semesters(session, [sem], ZoneInfo("Europe/Berlin"))
        await index_files(session, tmp_path)
        await extract_pending(session, tmp_path)
        assert (await session.scalars(select(OutlineEntry))).all() == []
        (hit,) = await search(session, "Zeitscheiben")
        assert hit.chapter is None

    async with Client(build_server(sessions)) as client:
        data = (await client.call_tool("outline", {"file_id": hit.file_id})).structured_content
        assert data["entries"] == []
        assert "no PDF bookmarks" in data["note"]
        hits = (
            await client.call_tool("search_documents", {"query": "Seitenfehler"})
        ).structured_content
        assert len(hits["result"]) == 2
        assert all(h["chapter"] is None for h in hits["result"])


async def test_outline_notes_explain_missing_outlines(sessions):
    files = {
        "pending.pdf": File(path="ws25/os/pending.pdf", sha256="a", size_bytes=1),
        "broken.pdf": File(
            path="ws25/os/broken.pdf",
            sha256="b",
            size_bytes=1,
            text_sha256="b",
            extraction_error="PdfReadError: EOF marker not found",
        ),
        "slides.pptx": File(path="ws25/os/slides.pptx", sha256="c", size_bytes=1),
        "notes.md": File(path="ws25/os/notes.md", sha256="d", size_bytes=1, text_sha256="d"),
        "plain.pdf": File(path="ws25/os/plain.pdf", sha256="e", size_bytes=1, text_sha256="e"),
    }
    async with sessions() as session:
        session.add_all(files.values())
        await session.commit()

    async with Client(build_server(sessions)) as client:

        async def note(tool: str, name: str) -> str:
            result = await client.call_tool(tool, {"file_id": files[name].id})
            return result.structured_content["note"]

        assert await note("outline", "pending.pdf") == "Text has not been extracted yet."
        assert "EOF marker not found" in await note("outline", "broken.pdf")
        assert "does not extract text from this file type (.pptx)" in await note(
            "outline", "slides.pptx"
        )
        assert "only for PDFs with bookmarks" in await note("outline", "notes.md")
        assert "has no PDF bookmarks" in await note("outline", "plain.pdf")
        assert "does not extract text" in await note("read_document", "slides.pptx")
        assert await note("read_document", "pending.pdf") == "Text has not been extracted yet."
