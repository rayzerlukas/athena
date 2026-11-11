from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import func, select

from athena.db.models import DocumentPage, File
from athena.extract import extract_pages, extract_pending
from athena.indexer import index_files
from athena.search import read_pages, search
from athena.semester import Semester
from athena.sync import sync_semesters


def test_extract_pages_from_pdf(tmp_path, pdf):
    path = tmp_path / "slides.pdf"
    path.write_bytes(pdf(["Seitentabellen\nund TLB", "Scheduling (Round Robin)", ""]))
    assert extract_pages(path) == ["Seitentabellen\nund TLB", "Scheduling (Round Robin)", ""]


def test_extract_text_file_strips_nul(tmp_path):
    path = tmp_path / "notes.md"
    path.write_text("# Notes\r\nline\x00 one   \r\n")
    assert extract_pages(path) == ["# Notes\nline one"]


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        # Real samples from older LaTeX PDFs (TGI/DT/GKI exams): accent as its own glyph.
        ("f ¨ur die L ¨osung", "für die Lösung"),
        ("ungl¨ucklich", "unglücklich"),
        ("Pr ¨ufen Sie, ob m ¨oglich", "Prüfen Sie, ob möglich"),
        # PDF without spurious gaps: a gap before the accent is a real word boundary.
        ("Gr¨oße, Schl¨ussel und ist ¨uber", "Größe, Schlüssel und ist über"),
        # With spurious gaps, an uppercase umlaut after a lowercase letter starts a word.
        ("die ¨Ubung f ¨ur PR ¨UFUNG", "die Übung für PRÜFUNG"),
        ("¨Ubungsblatt 3", "Übungsblatt 3"),
        ("na¨\u0131ve Citro¨en", "naïve Citroën"),
        # Ligatures and other compatibility characters.
        ("auﬁg, ﬂach, Stoﬀ, eﬃzient", "aufig, flach, Stoff, effizient"),
        ("Seite\u00a01", "Seite 1"),
        # Precomposed and combining umlauts stay umlauts; a stray accent stays as it is.
        ("Lo\u0308sung über", "Lösung über"),
        ("x ¨ 3", "x ¨ 3"),
    ],
)
def test_extract_normalizes_umlauts_and_ligatures(tmp_path, raw, expected):
    path = tmp_path / "exam.txt"
    path.write_text(raw)
    assert extract_pages(path) == [expected]


def test_extract_recombines_umlauts_in_pdf(tmp_path, pdf):
    path = tmp_path / "klausur.pdf"
    path.write_bytes(pdf(["Aufgabe 1: f ¨ur alle L ¨osungen gilt", "unver¨andert"]))
    assert extract_pages(path) == ["Aufgabe 1: für alle Lösungen gilt", "unverändert"]


async def setup(session, tmp_path, pdf):
    sem = Semester.model_validate(
        {
            "id": "ws25",
            "label": "WS25/26",
            "start": "2025-10-13",
            "end": "2025-10-14",
            "modules": [
                {"id": "os", "name": "Betriebssysteme"},
                {"id": "la", "name": "Lineare Algebra"},
            ],
        }
    )
    await sync_semesters(session, [sem], ZoneInfo("Europe/Berlin"))
    os_dir = tmp_path / "ws25" / "os"
    la_dir = tmp_path / "ws25" / "la"
    os_dir.mkdir(parents=True)
    la_dir.mkdir(parents=True)
    (os_dir / "VL03_Speicher.pdf").write_bytes(
        pdf(
            [
                "Kapitel 3: Speicherverwaltung",
                "Seitentabellen bilden virtuelle auf physische Adressen ab.\nDer TLB cached sie.",
                "Page replacement: LRU and FIFO",
            ]
        )
    )
    (os_dir / "VL04_Scheduling.pdf").write_bytes(
        pdf(["CPU scheduling algorithms: round robin, priority scheduling"])
    )
    (la_dir / "Blatt01.pdf").write_bytes(pdf(["Berechnen Sie die Determinante der Matrix A."]))
    (os_dir / "broken.pdf").write_bytes(b"%PDF-1.4 this is not really a pdf")
    (os_dir / "image.png").write_bytes(b"\x89PNG")  # not extractable, ignored
    await index_files(session, tmp_path)


async def test_extract_pending_and_search(session, tmp_path, pdf):
    await setup(session, tmp_path, pdf)

    report = await extract_pending(session, tmp_path)

    assert sorted(report.extracted) == [
        "ws25/la/Blatt01.pdf",
        "ws25/os/VL03_Speicher.pdf",
        "ws25/os/VL04_Scheduling.pdf",
    ]
    assert list(report.failed) == ["ws25/os/broken.pdf"]
    broken = await session.scalar(select(File).where(File.path.like("%broken.pdf")))
    assert broken.extraction_error

    # German stemming: singular query finds the plural on page 2
    (hit,) = await search(session, "Seitentabelle")
    assert (hit.path, hit.page, hit.page_count) == ("ws25/os/VL03_Speicher.pdf", 2, 3)
    assert hit.module_key == "os"
    assert "**Seitentabellen**" in hit.snippet

    # English stemming + ranking: "schedule" matches "scheduling"
    hits = await search(session, "schedule")
    assert [h.path for h in hits] == ["ws25/os/VL04_Scheduling.pdf"]

    # Phrase and module filters
    assert [h.page for h in await search(session, '"page replacement"')] == [3]
    assert await search(session, "Determinante", module="os") == []
    assert len(await search(session, "Determinante", module="Lineare")) == 1
    assert await search(session, "   ") == []

    pages = await read_pages(session, hit.file_id, 2, 3)
    assert [p for p, _ in pages] == [2, 3]
    assert pages[0][1].startswith("Seitentabellen")


async def test_extraction_is_incremental(session, tmp_path, pdf):
    await setup(session, tmp_path, pdf)
    await extract_pending(session, tmp_path)

    again = await extract_pending(session, tmp_path)
    assert again.extracted == [] and again.failed == {}  # broken file isn't retried

    # a changed file is re-extracted and its old pages replaced
    path = tmp_path / "ws25" / "os" / "VL04_Scheduling.pdf"
    path.write_bytes(pdf(["Completely new content about deadlocks"]))
    await index_files(session, tmp_path)
    changed = await extract_pending(session, tmp_path)
    assert changed.extracted == ["ws25/os/VL04_Scheduling.pdf"]
    assert await search(session, "round robin") == []
    assert len(await search(session, "deadlock")) == 1

    forced = await extract_pending(session, tmp_path, force=True)
    assert len(forced.extracted) == 3
    total_pages = await session.scalar(select(func.count()).select_from(DocumentPage))
    assert total_pages == 3 + 1 + 1
