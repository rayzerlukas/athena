import datetime as dt
from zoneinfo import ZoneInfo

import pytest
from mcp import Client
from sqlalchemy import select
from starlette.testclient import TestClient

from athena.connector.app import create_app
from athena.connector.server import build_server
from athena.db.models import Item, ItemKind
from athena.extract import extract_pending
from athena.indexer import index_files
from athena.semester import Semester
from athena.sync import sync_semesters

TZ = ZoneInfo("Europe/Berlin")
TOKEN = "test-token-123"


async def populate(sessions, tmp_path, pdf):
    sem = Semester.model_validate(
        {
            "id": "ws25",
            "label": "WS25/26",
            "start": "2025-10-13",
            "end": "2025-10-14",
            "modules": [
                {
                    "id": "os",
                    "name": "Betriebssysteme",
                    "ects": 6,
                    "exam": {"date": "2099-02-20T10:00:00"},
                },
                {"id": "la", "name": "Lineare Algebra", "exam": {"date": "2099-03-08"}},
            ],
        }
    )
    os_dir = tmp_path / "ws25" / "os"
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
        await sync_semesters(session, [sem], TZ)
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
        "outline",
        "list_modules",
        "list_files",
        "open_assignments",
    }
    assert all(t.annotations.read_only_hint for t in tools)


async def test_search_and_read(sessions, tmp_path, pdf):
    await populate(sessions, tmp_path, pdf)
    async with Client(build_server(sessions, max_pages=20)) as client:
        hits = structured(await client.call_tool("search_documents", {"query": "Seitentabelle"}))
        assert len(hits) == 1
        hit = hits[0]
        assert (hit["path"], hit["page"], hit["module"]) == ("ws25/os/VL03_Speicher.pdf", 2, "os")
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


async def test_unknown_filters_name_the_valid_ids(sessions, tmp_path, pdf):
    """Found in real use: a typo in a filter returned an empty list instead of an error."""
    await populate(sessions, tmp_path, pdf)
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

        for tool in ("list_modules", "open_assignments"):
            result = await client.call_tool(tool, {"semester": "ss99"})
            assert result.is_error, tool
            assert "Unknown semester 'ss99'. Valid semester ids: ws25." in result.content[0].text

        wrong_semester = await client.call_tool(
            "search_documents", {"query": "TLB", "module": "os", "semester": "ss99"}
        )
        assert "Unknown semester" in wrong_semester.content[0].text

        # Part of a module name still works for search; a valid module without hits is no error.
        by_name = await client.call_tool("search_documents", {"query": "TLB", "module": "Betrieb"})
        assert len(structured(by_name)) == 1
        assert (
            structured(await client.call_tool("search_documents", {"query": "TLB", "module": "la"}))
            == []
        )


async def test_modules_files_and_assignments(sessions, tmp_path, pdf):
    await populate(sessions, tmp_path, pdf)
    async with Client(build_server(sessions)) as client:
        modules = structured(await client.call_tool("list_modules", {}))
        by_id = {m["id"]: m for m in modules}
        assert by_id["os"]["files"] == 4
        assert by_id["os"]["open_sheets"] == 2
        assert by_id["os"]["ects"] == 6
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

        open_items = structured(await client.call_tool("open_assignments", {}))
        assert all(not a["overdue"] for a in open_items)
        assert [(a["module"], a["kind"], a["number"]) for a in open_items] == [
            ("os", "exercise_sheet", 2),  # sheet 1 is submitted
            ("os", "exercise_sheet", 3),  # no deadline in ILIAS: deadline unknown, last
            ("os", "exam", 1),
            ("la", "exam", 1),
        ]
        assert open_items[0]["file_ids"]
        # Found in real use (#73): times in UTC ("Z") were passed on as UTC; now local
        assert open_items[0]["due_at"] == "2099-01-01T23:59:00+01:00"
        assert "due_source" not in open_items[0]
        assert open_items[1]["due_at"] is None  # the sheet text is not read
        assert open_items[1]["starts_at"] is None
        assert open_items[2]["starts_at"] == "2099-02-20T10:00:00+01:00"
        # Found in real use: a date without time came back as the previous day 23:00Z.
        assert open_items[3]["starts_at"] == "2099-03-08"

    # times follow the configured timezone
    async with Client(build_server(sessions, tz=ZoneInfo("UTC"))) as client:
        open_items = structured(await client.call_tool("open_assignments", {}))
        assert open_items[0]["due_at"] == "2099-01-01T22:59:00Z"


def test_http_requires_bearer_token(sessions):
    app = create_app(sessions, token=TOKEN)
    body = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": "2025-06-18",
            "capabilities": {},
            "clientInfo": {"name": "test", "version": "0"},
        },
    }
    headers = {"Accept": "application/json, text/event-stream"}
    with TestClient(app) as http:
        assert http.get("/health").json() == {"status": "ok"}
        assert http.post("/mcp", json=body, headers=headers).status_code == 401
        wrong = {**headers, "Authorization": "Bearer nope"}
        assert http.post("/mcp", json=body, headers=wrong).status_code == 401
        ok = http.post("/mcp", json=body, headers={**headers, "Authorization": f"Bearer {TOKEN}"})
        assert ok.status_code == 200, ok.text
        assert ok.json()["result"]["serverInfo"]["name"] == "athena"


def test_token_required_for_public_binding(sessions):
    with pytest.raises(ValueError, match="ATHENA_MCP_TOKEN"):
        create_app(sessions, token=None, host="0.0.0.0")
    create_app(sessions, token=None, host="127.0.0.1")  # local development is fine


async def test_date_only_exam_stays_open_on_its_day(sessions):
    """Found in review: an exam with only a date is stored at local midnight and dropped
    out of open_assignments on the exam day itself."""
    today = dt.datetime.now(TZ).date()
    yesterday = today - dt.timedelta(days=1)
    sem = Semester.model_validate(
        {
            "id": "ws25",
            "label": "WS25/26",
            "start": str(today - dt.timedelta(days=30)),
            "end": str(today + dt.timedelta(days=30)),
            "modules": [
                {"id": "la", "name": "Lineare Algebra", "exam": {"date": str(today)}},
                # a time was given and it has passed: no longer upcoming
                {"id": "os", "name": "Betriebssysteme", "exam": {"date": f"{today}T00:01:00"}},
                {"id": "dt", "name": "Digitaltechnik", "exam": {"date": str(yesterday)}},
            ],
        }
    )
    async with sessions() as session:
        await sync_semesters(session, [sem], TZ)
    async with Client(build_server(sessions)) as client:
        items = structured(await client.call_tool("open_assignments", {}))
    assert [(a["module"], a["starts_at"]) for a in items] == [("la", str(today))]
