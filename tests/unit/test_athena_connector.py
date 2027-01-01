import datetime as dt
from zoneinfo import ZoneInfo

from mcp import Client
from sqlalchemy import select

from athena import health
from athena.connector.server import build_server
from athena.db.models import Event, Item, ItemKind
from athena.extract import extract_pending
from athena.indexer import index_files

TZ = ZoneInfo("Europe/Berlin")


async def populate(sessions, tmp_path, pdf, add_modules):
    os_dir = tmp_path / "os"
    os_dir.mkdir(parents=True)
    (os_dir / "VL03_Speicher.pdf").write_bytes(
        pdf(
            [f"Seite {i}: Seitentabellen und TLB" if i == 2 else f"Seite {i}" for i in range(1, 26)]
        )
    )
    (os_dir / "Blatt01.pdf").write_bytes(pdf(["Aufgabe 1: Implementieren Sie einen Scheduler"]))
    (os_dir / "Blatt02.pdf").write_bytes(pdf(["Aufgabe 1: Deadlocks"]))
    (os_dir / "Blatt03.pdf").write_bytes(pdf(["Abgabe bis 2.1.2099"]))  # no ILIAS deadline
    async with sessions() as session:
        await add_modules(session, {"os": "Betriebssysteme", "la": "Lineare Algebra"})
        await index_files(session, tmp_path)
        await extract_pending(session, tmp_path)
        sheet1 = await session.scalar(
            select(Item).where(Item.kind == ItemKind.EXERCISE_SHEET, Item.number == 1)
        )
        sheet1.submitted = True
        sheet2 = await session.scalar(
            select(Item).where(Item.kind == ItemKind.EXERCISE_SHEET, Item.number == 2)
        )
        sheet2.due_at, sheet2.due_source = dt.datetime(2099, 1, 1, 22, 59, tzinfo=dt.UTC), "ilias"
        await session.commit()


def structured(result):
    assert not result.is_error, result.content
    data = result.structured_content
    return data["result"] if isinstance(data, dict) and set(data) == {"result"} else data


async def test_tools_are_listed_and_read_only(sessions):
    async with Client(build_server(sessions)) as client:
        tools = (await client.list_tools()).tools
    assert {t.name for t in tools} == {
        "search_documents",
        "read_document",
        "view_page",
        "outline",
        "list_modules",
        "list_files",
        "open_assignments",
    }
    assert all(t.annotations.read_only_hint for t in tools)


async def test_search_and_read(sessions, tmp_path, pdf, add_modules):
    await populate(sessions, tmp_path, pdf, add_modules)
    async with Client(build_server(sessions, max_pages=20)) as client:
        hits = structured(await client.call_tool("search_documents", {"query": "Seitentabelle"}))
        assert len(hits) == 1
        hit = hits[0]
        assert (hit["path"], hit["page"], hit["module"]) == ("os/VL03_Speicher.pdf", 2, "os")
        assert "**Seitentabellen**" in hit["snippet"]
        assert hit["other_pages"] == []

        doc = structured(await client.call_tool("read_document", {"file_id": hit["file_id"]}))
        assert doc["page_count"] == 25
        assert [p["page"] for p in doc["pages"]] == list(range(1, 21))  # capped at max_pages
        assert "first_page=21" in doc["note"]

        rest = structured(
            await client.call_tool("read_document", {"file_id": hit["file_id"], "first_page": 21})
        )
        assert [p["page"] for p in rest["pages"]] == [21, 22, 23, 24, 25]
        assert rest["note"] is None

        missing = await client.call_tool("read_document", {"file_id": 999999})
        assert missing.is_error
        assert "No document with file_id 999999" in missing.content[0].text
        assert "list_files" in missing.content[0].text


async def test_unknown_filters_name_the_valid_ids(sessions, tmp_path, pdf, add_modules):
    """Found in real use: a typo in a filter returned an empty list instead of an error."""
    await populate(sessions, tmp_path, pdf, add_modules)
    async with Client(build_server(sessions)) as client:
        calls = [
            ("search_documents", {"query": "TLB", "module": "dt"}),
            ("list_files", {"module": "dt"}),
        ]
        for tool, args in calls:
            result = await client.call_tool(tool, args)
            assert result.is_error, tool
            assert "Unknown module 'dt'" in result.content[0].text
            assert "valid module ids: la, os" in result.content[0].text

        # semesters are gone: the parameter is unknown to the tools
        tools = {t.name: t for t in (await client.list_tools()).tools}
        assert not any("semester" in t.input_schema.get("properties", {}) for t in tools.values())

        # Part of a module name still works for search; a valid module without hits is no error.
        by_name = await client.call_tool("search_documents", {"query": "TLB", "module": "Betrieb"})
        assert len(structured(by_name)) == 1
        assert (
            structured(await client.call_tool("search_documents", {"query": "TLB", "module": "la"}))
            == []
        )


async def test_modules_files_and_assignments(sessions, tmp_path, pdf, add_modules):
    await populate(sessions, tmp_path, pdf, add_modules)
    async with Client(build_server(sessions)) as client:
        modules = structured(await client.call_tool("list_modules", {}))["modules"]
        by_id = {m["id"]: m for m in modules}
        assert by_id["os"]["files"] == 4
        assert by_id["os"]["open_sheets"] == 2
        assert by_id["os"]["ilias_refs"] == [1]
        assert "semester" not in by_id["os"]
        assert by_id["la"]["files"] == 0

        files = structured(await client.call_tool("list_files", {"module": "os"}))
        assert {f["path"].split("/")[-1]: f["exercise_sheet"] for f in files} == {
            "VL03_Speicher.pdf": None,
            "Blatt01.pdf": 1,
            "Blatt02.pdf": 2,
            "Blatt03.pdf": 3,
        }
        blatt = structured(
            await client.call_tool("list_files", {"module": "os", "path_contains": "blatt"})
        )
        assert len(blatt) == 3
        assert all(f["downloaded_at"][-6:] in ("+01:00", "+02:00") for f in files)

        open_items = structured(await client.call_tool("open_assignments", {}))["assignments"]
        assert [(a["module"], a["kind"], a["number"]) for a in open_items] == [
            ("os", "exercise_sheet", 2),  # sheet 1 is submitted
            ("os", "exercise_sheet", 3),  # no deadline in ILIAS: deadline unknown, last
        ]
        assert open_items[0]["file_ids"]
        # times are local with their UTC offset, not UTC ("Z")
        assert open_items[0]["due_at"] == "2099-01-01T23:59:00+01:00"
        assert "due_source" not in open_items[0]
        assert open_items[1]["due_at"] is None  # the sheet text is not read
        assert "starts_at" not in open_items[0]

    # times follow the configured timezone
    async with Client(build_server(sessions, tz=ZoneInfo("UTC"))) as client:
        open_items = structured(await client.call_tool("open_assignments", {}))["assignments"]
        assert open_items[0]["due_at"] == "2099-01-01T22:59:00Z"


async def add_crawl(sessions, status: str, minutes_ago: float, error: str | None = None):
    at = dt.datetime.now(dt.UTC) - dt.timedelta(minutes=minutes_ago)
    async with sessions() as session:
        data = {"status": status, "error": error}
        session.add(
            Event(source="crawler", action="crawl", entity="crawl", data=data, created_at=at)
        )
        await session.commit()


async def crawl_of(client, tool: str) -> dict:
    return structured(await client.call_tool(tool, {}))["crawl"]


async def test_crawl_health_in_open_assignments_and_modules(sessions):
    """Claude must notice stale data; there are no notifications."""
    async with sessions() as session:
        await health.beat(session, "worker", {"started_at": "2026-01-01T00:00:00+00:00"})
    server = build_server(sessions, crawl_interval_minutes=60)
    async with Client(server) as client:
        # no crawl yet
        crawl = await crawl_of(client, "open_assignments")
        assert crawl == {
            "last_success_at": None,
            "last_error": None,
            "stale": True,
            "enabled": True,
        }

        # fresh: a successful crawl within two intervals, in local time
        await add_crawl(sessions, "ok", 90)
        for tool in ("open_assignments", "list_modules"):
            crawl = await crawl_of(client, tool)
            assert crawl["stale"] is False and crawl["last_error"] is None, tool
            assert crawl["last_success_at"][-6:] in ("+01:00", "+02:00")

        # the last crawl failed: stale, even though the last success is recent
        await add_crawl(sessions, "failed", 30)
        crawl = await crawl_of(client, "list_modules")
        assert crawl["stale"] is True
        assert "ILIAS download failed" in crawl["last_error"]
        await add_crawl(sessions, "error", 20, error="ConnectTimeout")
        crawl = await crawl_of(client, "open_assignments")
        assert crawl["stale"] is True and "ConnectTimeout" in crawl["last_error"]

        # recovered, then the last success is older than two intervals
        await add_crawl(sessions, "ok", 121)
        crawl = await crawl_of(client, "open_assignments")
        assert crawl["stale"] is True and crawl["last_error"] is None

    # crawling disabled: never stale
    async with Client(build_server(sessions, crawl_interval_minutes=0)) as client:
        crawl = await crawl_of(client, "open_assignments")
        assert crawl["enabled"] is False and crawl["stale"] is False
        assert crawl["last_success_at"] is not None


async def test_crawl_health_worker_down(sessions):
    await add_crawl(sessions, "ok", 5)
    async with Client(build_server(sessions, crawl_interval_minutes=60)) as client:
        crawl = await crawl_of(client, "open_assignments")  # no heartbeat at all
    assert crawl["stale"] is True and crawl["last_error"].startswith("worker not running")


async def test_a_passed_deadline_finishes_a_sheet(sessions, tmp_path, pdf, add_modules):
    """The same rule in both tools: list_modules used to count every sheet not submitted."""
    await populate(sessions, tmp_path, pdf, add_modules)
    async with sessions() as session:
        sheet = await session.scalar(select(Item).where(Item.number == 2))
        sheet.due_at = dt.datetime.now(dt.UTC) - dt.timedelta(minutes=1)
        await session.commit()
    async with Client(build_server(sessions)) as client:
        modules = structured(await client.call_tool("list_modules", {}))["modules"]
        assert {m["id"]: m["open_sheets"] for m in modules} == {"os": 1, "la": 0}
        found = structured(await client.call_tool("open_assignments", {}))["assignments"]
    assert [a["number"] for a in found] == [3]
