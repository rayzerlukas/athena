"""One crawl cycle over the modules in the database."""

import datetime as dt
import json
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import select

from athena import crawl_job
from athena.config import Settings
from athena.db.models import Item
from athena.ilias.exercises import DUMP_DIR
from athena.modules import add_module

TZ = ZoneInfo("Europe/Berlin")
PAGE = """<html><body><div id="ilContentContainer"><div class="il-item">
  <div class="il-item-title"><a href="x?ass_id=1">Übungsblatt 1</a></div>
  <div class="il-item-property-name">Abgabetermin</div>
  <div class="il-item-property-value">16.11.2099, 09:00</div>
</div></div></body></html>"""


@pytest.fixture
def settings(migrated_db, tmp_path) -> Settings:
    return Settings(
        _env_file=None,
        database_url=migrated_db,
        data_dir=tmp_path / "data",
        ilias_username="uabcd",
        ilias_password="pw",
    )


async def test_crawl_downloads_modules_from_the_database(session, settings, pdf, monkeypatch):
    await add_module(session, "os", [11], "Betriebssysteme")
    await add_module(session, "ti", [1, 2], "TI")
    data = settings.data_dir
    (data / "os").mkdir(parents=True)
    (data / "os" / "Blatt01.pdf").write_bytes(pdf(["Übungsblatt 1"]))
    (data / "os" / "Blatt02.pdf").write_bytes(pdf(["Abgabe: 23.11.2099, 09:00 Uhr"]))
    (data / "unknown").mkdir()
    url = "https://ilias.invalid/ilias.php?ass_id=1"
    for crawler in ("os", "gone"):  # `gone`: pages of a removed module, ignored
        run = data / DUMP_DIR / crawler / "2099-01-01_00-00-00"
        run.mkdir(parents=True, exist_ok=True)
        (run / "0001.html").write_text(PAGE, encoding="utf-8")
        (run / "index.jsonl").write_text(json.dumps({"file": "0001.html", "url": url}) + "\n")

    crawled = []

    async def fake_pferd(_settings, targets):
        crawled.extend((t.name, t.ilias_ref, t.output_dir) for t in targets)
        return True

    monkeypatch.setattr(crawl_job, "run_pferd", fake_pferd)
    result = await crawl_job.crawl_once(settings, {"os"})

    assert crawled == [("os", 11, data.resolve() / "os")]
    assert result.download_ok is True and result.status == "ok"
    assert result.index.added == ["os/Blatt01.pdf", "os/Blatt02.pdf"]
    assert result.index.unknown_dirs == ["unknown"]
    sheet = await session.scalar(select(Item).where(Item.number == 1))
    assert sheet.due_at == dt.datetime(2099, 11, 16, 9, 0, tzinfo=TZ)
    second = await session.scalar(select(Item).where(Item.number == 2))  # not in ILIAS
    assert (second.due_at, second.due_source) == (
        dt.datetime(2099, 11, 23, 9, 0, tzinfo=TZ),
        "sheet",
    )

    crawled.clear()
    await crawl_job.crawl_once(settings)
    assert [name for name, _, _ in crawled] == ["os", "ti.1", "ti.2"]


async def test_crawl_without_modules_or_credentials(sessions, settings, monkeypatch):
    async def fail(*_args):
        raise AssertionError("must not run PFERD")

    monkeypatch.setattr(crawl_job, "run_pferd", fail)
    result = await crawl_job.crawl_once(settings)  # no modules
    assert result.download_ok is None
    async with sessions() as session:
        await add_module(session, "os", [11])
    no_login = settings.model_copy(update={"ilias_password": None})
    assert (await crawl_job.crawl_once(no_login)).download_ok is None


async def test_record_crawl(sessions, migrated_db):
    from athena.crawl_job import CrawlResult, record_crawl
    from athena.db.models import Event
    from athena.extract import ExtractReport
    from athena.indexer import IndexReport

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
