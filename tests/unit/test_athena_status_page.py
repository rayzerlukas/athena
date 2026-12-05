import datetime as dt
from zoneinfo import ZoneInfo

import httpx
from sqlalchemy import select

from athena.config import Settings
from athena.crawl_job import CrawlResult, record_crawl
from athena.db.models import Event, File, Item, ItemKind
from athena.extract import ExtractReport, extract_pending
from athena.indexer import IndexReport, index_files
from athena.semester import Semester
from athena.status_page import create_status_app, highlight, render_crawl
from athena.sync import sync_semesters

TZ = ZoneInfo("Europe/Berlin")

SEMESTER = Semester.model_validate(
    {
        "id": "ws26",
        "label": "WS26/27",
        "start": "2026-10-19",
        "end": "2027-02-13",
        "modules": [{"id": "os", "name": "Betriebssysteme"}],
    }
)


async def populate(sessions, tmp_path, pdf):
    os_dir = tmp_path / "ws26" / "os"
    os_dir.mkdir(parents=True)
    (os_dir / "VL03_Speicher.pdf").write_bytes(pdf(["Einleitung", "Seitentabellen und TLB"]))
    (os_dir / "Blatt02.pdf").write_bytes(pdf(["Aufgabe 1: Deadlocks"]))
    (os_dir / "Blatt03.pdf").write_bytes(pdf(["Aufgabe 1: Scheduling"]))  # no ILIAS deadline
    (os_dir / "Scan.pdf").write_bytes(pdf([""]))
    (os_dir / "Kaputt.pdf").write_bytes(b"not a pdf")
    async with sessions() as session:
        await sync_semesters(session, [SEMESTER], TZ)
        await index_files(session, tmp_path)
        await extract_pending(session, tmp_path)
        sheet = await session.scalar(
            select(Item).where(Item.kind == ItemKind.EXERCISE_SHEET, Item.number == 2)
        )
        sheet.due_at, sheet.due_source = dt.datetime.now(TZ) + dt.timedelta(days=3), "ilias"
        session.add(
            Event(
                source="crawler",
                action="crawl",
                entity="crawl",
                data={
                    "status": "ok",
                    "download_ok": True,
                    "added": ["ws26/os/Blatt02.pdf"],
                    "added_count": 1,
                    "changed_count": 0,
                    "extracted_count": 4,
                },
            )
        )
        await session.commit()


def client(sessions, tmp_path) -> httpx.AsyncClient:
    app = create_status_app(sessions, tmp_path, TZ)
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")


async def test_page_shows_open_sheets_crawl_and_problems(sessions, tmp_path, pdf):
    await populate(sessions, tmp_path, pdf)
    async with client(sessions, tmp_path) as c:
        r = await c.get("/")
    assert r.status_code == 200
    html = r.text
    assert "WS26/27" in html
    assert "<b>Betriebssysteme</b> Blatt 2: Abgabe" in html
    assert "in 3 Tagen" in html
    assert '<b>Betriebssysteme</b> Blatt 3: <span class="muted">Abgabe unbekannt</span>' in html
    assert "Letzter Crawl" in html and ">ok<" in html
    assert "ws26/os/Blatt02.pdf" in html
    assert "1 mit Extraktionsfehler" in html and "ws26/os/Kaputt.pdf" in html
    assert "1 ohne Text" in html and "ws26/os/Scan.pdf" in html
    assert "Version " in html
    assert "<script" not in html


async def test_search_links_to_the_pdf_page(sessions, tmp_path, pdf):
    await populate(sessions, tmp_path, pdf)
    async with sessions() as session:
        lecture = await session.scalar(select(File).where(File.path.like("%VL03%")))
    async with client(sessions, tmp_path) as c:
        r = await c.get("/", params={"q": "Seitentabellen"})
        assert f'href="/files/{lecture.id}#page=2"' in r.text
        assert "S. 2" in r.text

        r = await c.get(f"/files/{lecture.id}")
        assert r.status_code == 200
        assert r.headers["content-type"] == "application/pdf"
        assert r.headers["content-disposition"].startswith("inline")
        assert r.content.startswith(b"%PDF")

        r = await c.get("/", params={"q": "gibtsnicht"})
        assert "Keine Treffer" in r.text


async def test_query_is_escaped(sessions, tmp_path, pdf):
    await populate(sessions, tmp_path, pdf)
    async with client(sessions, tmp_path) as c:
        r = await c.get("/", params={"q": '"><script>alert(1)</script>'})
    assert "<script>" not in r.text
    assert "&lt;script&gt;" in r.text


async def test_files_outside_the_data_dir_are_not_served(sessions, tmp_path, pdf):
    data = tmp_path / "data"
    data.mkdir()
    (tmp_path / "secret.pdf").write_bytes(pdf(["geheim"]))
    async with sessions() as session:
        outside = File(path="../secret.pdf", sha256="x" * 64, size_bytes=1)
        missing = File(path="ws26/os/gone.pdf", sha256="y" * 64, size_bytes=1)
        session.add_all([outside, missing])
        await session.commit()
    async with client(sessions, data) as c:
        assert (await c.get(f"/files/{outside.id}")).status_code == 404
        assert (await c.get(f"/files/{missing.id}")).status_code == 404
        assert (await c.get("/files/999")).status_code == 404
        assert (await c.get("/files/abc")).status_code == 404


async def test_empty_database(sessions, tmp_path):
    app = create_status_app(sessions, tmp_path, TZ)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.get("/")
        assert r.status_code == 200
        assert "Kein Semester" in r.text
        assert "Noch kein Crawl" in r.text
        assert (await c.get("/health")).json() == {"status": "ok"}


async def test_record_crawl(sessions, migrated_db):
    settings = Settings(database_url=migrated_db)
    started = dt.datetime.now(dt.UTC)
    result = CrawlResult(
        index=IndexReport(added=[f"f{i}.pdf" for i in range(60)], changed=["c.pdf"]),
        download_ok=False,
        extract=ExtractReport(extracted=["a"], failed={"b.pdf": "boom"}, without_text=["s.pdf"]),
    )
    await record_crawl(settings, started, result)
    await record_crawl(settings, started, None, "ConnectError")
    async with sessions() as session:
        events = (await session.scalars(select(Event).order_by(Event.id))).all()
    ok, error = (e.data for e in events)
    assert ok["status"] == "failed"
    assert ok["added_count"] == 60 and len(ok["added"]) == 50
    assert ok["failed"] == {"b.pdf": "boom"} and ok["without_text"] == ["s.pdf"]
    assert error["status"] == "error" and error["error"] == "ConnectError"


def test_render_crawl_states():
    now = dt.datetime(2026, 11, 11, 12, 0, tzinfo=TZ)
    at = now - dt.timedelta(hours=2)
    failed = Event(created_at=at, data={"status": "failed", "download_ok": False})
    assert "ILIAS-Download fehlgeschlagen" in render_crawl(failed, now, TZ)
    assert "vor 2 h" in render_crawl(failed, now, TZ)
    error = Event(created_at=at, data={"status": "error", "error": "<Timeout>"})
    assert "Fehler (&lt;Timeout&gt;)" in render_crawl(error, now, TZ)
    index_only = Event(created_at=at, data={"status": "ok", "download_ok": None})
    assert "ohne ILIAS-Download" in render_crawl(index_only, now, TZ)


def test_highlight_escapes_and_bolds():
    assert highlight("die **TLB** <b>x</b>") == "die <b>TLB</b> &lt;b&gt;x&lt;/b&gt;"
