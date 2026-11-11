"""End-to-end: worker, connector and bot from the real images, talking to each other."""

import datetime as dt
import json
import re
import subprocess
import time
from zoneinfo import ZoneInfo

import httpx
from conftest import MCP_URL, OWNER_CHAT, ROOT, STATUS_URL, TODAY, compose, mcp_client, result


def test_services_are_running(stack):
    """The stack started from an env file with empty values (regression: crash on `KEY=`)."""
    ps = compose("ps", "--format", "json", env=stack["env"]).stdout
    entries = [json.loads(line) for line in ps.splitlines() if line.strip()]
    states = {e["Service"]: e["State"] for e in entries}
    services = ["postgres", "athena-worker", "athena-mcp", "athena-status", "athena-bot"]
    services += ["athena-backup"]
    for service in [*services, "fake-telegram"]:
        assert states.get(service) == "running", states
    # heartbeat-based health checks (athena health worker / bot)
    health = {e["Service"]: e.get("Health") for e in entries}
    assert health["athena-worker"] == "healthy", health
    assert health["athena-bot"] == "healthy", health


def test_connector_requires_token(stack):
    assert httpx.get(f"{MCP_URL}/health").json() == {"status": "ok"}
    response = httpx.post(f"{MCP_URL}/mcp", json={}, headers={"Accept": "application/json"})
    assert response.status_code == 401


async def test_worker_indexed_and_connector_searches(indexed):
    async with mcp_client() as client:
        tools = {t.name for t in (await client.list_tools()).tools}
        assert {"search_documents", "read_document", "open_assignments"} <= tools

        (hit,) = result(await client.call_tool("search_documents", {"query": "Seitentabelle"}))
        assert hit["path"] == "e2e/os/VL01_Speicher.pdf"
        assert hit["page"] == 2 and hit["module"] == "os"

        doc = result(await client.call_tool("read_document", {"file_id": hit["file_id"]}))
        assert [p["page"] for p in doc["pages"]] == [1, 2, 3]
        assert "TLB" in doc["pages"][1]["text"]


async def test_sheet_deadline_from_sheet_text(indexed):
    async with mcp_client() as client:
        items = result(await client.call_tool("open_assignments", {}))
    sheet = next(a for a in items if a["kind"] == "exercise_sheet")
    assert (sheet["module"], sheet["number"]) == ("os", 1)
    # "Abgabe bis <date>, 12:00 Uhr" in the sheet wins over the semester-file rhythm
    assert sheet["due_source"] == "text"
    due = dt.datetime.fromisoformat(sheet["due_at"]).astimezone(ZoneInfo("Europe/Berlin"))
    assert (due.date(), due.hour) == (TODAY + dt.timedelta(days=4), 12)
    assert any(a["kind"] == "exam" for a in items)


async def test_bot_commands_change_what_the_connector_sees(indexed, telegram):
    assert "setMyCommands" in telegram.calls()
    telegram.reset()

    telegram.send("/start")
    assert "/offen" in telegram.wait_for_reply(0)["text"]

    telegram.send("/offen")
    offen = telegram.wait_for_reply(1)["text"]
    assert "Betriebssysteme</b> Blatt 1: Abgabe" in offen
    assert "Blatt 2: erscheint" in offen  # next sheet from the rhythm
    assert "Klausur" in offen

    telegram.send("/abgabe os 1 18/20")
    assert "abgegeben" in telegram.wait_for_reply(2)["text"]

    telegram.send("/semester")
    assert "Punkte 18/20 (90 %) ✅" in telegram.wait_for_reply(3)["text"]

    async with mcp_client() as client:  # the bot's change is visible to Claude
        items = result(await client.call_tool("open_assignments", {}))
    assert not [a for a in items if a["kind"] == "exercise_sheet" and a["number"] == 1]


def test_bot_ignores_other_chats(indexed, telegram):
    telegram.reset()
    telegram.send("/offen", chat_id=999)
    telegram.send("/hilfe")  # owner message after it, to know the bot processed both
    telegram.wait_for_reply(0)
    assert telegram.messages(999) == []
    assert all(m["chat_id"] == OWNER_CHAT for m in telegram.messages())


def test_bot_token_never_logged(indexed, telegram):
    """Regression: httpx logged Bot API URLs including the token."""
    telegram.reset()
    telegram.send("/hilfe")
    telegram.wait_for_reply(0)
    logs = compose("logs", "--no-color", "athena-bot", "athena-worker", env=indexed["env"]).stdout
    assert "123456:E2E-TEST" not in logs


def test_status_page(indexed):
    """Status page renders the fixture data and links search hits to the PDF page."""
    deadline = time.monotonic() + 90
    while "Noch kein Crawl" in (page := httpx.get(STATUS_URL + "/").text):
        assert time.monotonic() < deadline, "worker did not record its crawl"
        time.sleep(2)
    # sheet 1 may already be submitted by the bot test; the exam is always within 14 days
    assert "Betriebssysteme: Klausur" in page
    assert ">ok<" in page and "ohne ILIAS-Download" in page
    assert "Version " in page

    page = httpx.get(STATUS_URL + "/", params={"q": "Seitentabelle"}).text
    match = re.search(r'href="(/files/\d+)#page=2"', page)
    assert match, page
    pdf = httpx.get(STATUS_URL + match.group(1))
    assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF")


def test_status_page_not_on_the_connector(stack):
    """The connector port (the one behind Funnel) never serves the status page or files."""
    assert httpx.get(MCP_URL + "/").status_code == 401
    assert httpx.get(MCP_URL + "/files/1").status_code == 401
    auth = {"Authorization": "Bearer e2e-token"}
    assert httpx.get(MCP_URL + "/", headers=auth).status_code == 404
    assert httpx.get(MCP_URL + "/files/1", headers=auth).status_code == 404


def test_status_page_only_published_locally(stack):
    """docker-compose.yml publishes the unauthenticated status page on localhost only."""
    config = subprocess.run(
        ["docker", "compose", "-f", str(ROOT / "docker-compose.yml"), "config", "--format", "json"],
        cwd=ROOT,
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    ports = json.loads(config)["services"]["athena-status"]["ports"]
    assert ports and all(p["host_ip"] == "127.0.0.1" for p in ports), ports


def test_status_page_shows_processes(indexed):
    page = httpx.get(STATUS_URL + "/").text
    assert "Worker: <span class='ok'>läuft</span>" in page
    assert "Telegram-Bot: <span class='ok'>läuft</span>" in page


def test_backup_and_restore(indexed):
    """A backup taken now restores into an empty database with the same data."""
    env = indexed["env"]

    def backup_sh(*args: str, extra_env: dict[str, str] | None = None) -> str:
        flags = [f"-e{k}={v}" for k, v in (extra_env or {}).items()]
        return compose("exec", "-T", *flags, "athena-backup", *args, env=env).stdout

    backup_sh("sh", "/backup/backup.sh", "once")
    (dump,) = [f for f in backup_sh("ls", "/backups").split() if f.endswith(".dump")]
    count = "SELECT count(*) FROM files"
    original = backup_sh("psql", "-tAc", count).strip()
    assert int(original) >= 2

    backup_sh("createdb", "athena_restore", extra_env={"PGDATABASE": "postgres"})
    backup_sh("pg_restore", "--no-owner", "--dbname=athena_restore", f"/backups/{dump}")
    restored = backup_sh("psql", "-tAc", count, extra_env={"PGDATABASE": "athena_restore"})
    assert restored.strip() == original

    page = httpx.get(STATUS_URL + "/").text
    assert "Backup: <span class='ok'>ok</span>" in page
