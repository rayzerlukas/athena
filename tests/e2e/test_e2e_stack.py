"""End-to-end: worker and web process (web app, connector) from the real images."""

import datetime as dt
import http.client
import json
import subprocess
import time
from zoneinfo import ZoneInfo

import httpx
from conftest import (
    ILIAS_DUE,
    MCP_TOKEN,
    ROOT,
    WEB_PORT,
    WEB_URL,
    athena_cli,
    compose,
    mcp_client,
    result,
    sql,
)


def test_services_are_running(stack):
    """The stack started from an env file with empty values (regression: crash on `KEY=`)."""
    ps = compose("ps", "--format", "json", env=stack["env"]).stdout
    entries = [json.loads(line) for line in ps.splitlines() if line.strip()]
    states = {e["Service"]: e["State"] for e in entries}
    services = ["postgres", "athena-worker", "athena-web", "athena-backup", "fake-ilias"]
    for service in services:
        assert states.get(service) == "running", states
    assert set(states) == set(services), states  # no bot any more
    # heartbeat-based health check (athena health worker)
    health = {e["Service"]: e.get("Health") for e in entries}
    assert health["athena-worker"] == "healthy", health
    assert health["athena-web"] == "healthy", health  # Docker health check on /health


def test_connector_requires_token(stack):
    """One port: /health and / open, everything under /mcp only with the token."""
    assert httpx.get(f"{WEB_URL}/health").json() == {"status": "ok"}
    assert httpx.get(f"{WEB_URL}/").status_code == 200
    for path in ("/mcp", "/mcp/", "/mcpx"):
        response = httpx.post(WEB_URL + path, json={}, headers={"Accept": "application/json"})
        assert response.status_code == 401, path


INITIALIZE = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-06-18",
        "capabilities": {},
        "clientInfo": {"name": "e2e", "version": "0"},
    },
}


def raw_request(method: str, path: str, token: str | None = None) -> int:
    """Send `path` byte for byte (httpx and TestClient normalise paths); return the status."""
    conn = http.client.HTTPConnection("127.0.0.1", WEB_PORT, timeout=30)
    headers = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    try:
        conn.request(method, path, body=json.dumps(INITIALIZE), headers=headers)
        return conn.getresponse().status
    finally:
        conn.close()


def test_raw_paths_cannot_bypass_the_token(stack):
    """Review of #86: percent-encoded and doubled slashes must not dodge the /mcp check."""
    assert raw_request("POST", "/%6dcp") == 401  # uvicorn decodes it to /mcp
    assert raw_request("POST", "/%6Dcp/") == 401
    # //mcp is not /mcp: the web app answers 404, MCP is never reached
    assert raw_request("POST", "//mcp") == 404
    assert raw_request("POST", "//mcp", token=MCP_TOKEN) == 404
    assert raw_request("POST", "/mcp", token=MCP_TOKEN) == 200


async def test_worker_indexed_and_connector_searches(indexed):
    async with mcp_client() as client:
        tools = {t.name for t in (await client.list_tools()).tools}
        assert {"search_documents", "read_document", "open_assignments"} <= tools

        (hit,) = result(await client.call_tool("search_documents", {"query": "Seitentabelle"}))
        assert hit["path"] == "os/VL01_Speicher.pdf"
        assert hit["page"] == 2 and hit["module"] == "os"

        doc = result(await client.call_tool("read_document", {"file_id": hit["file_id"]}))
        assert [p["page"] for p in doc["pages"]] == [1, 2, 3]
        assert "TLB" in doc["pages"][1]["text"]


async def test_sheet_deadline_only_from_ilias(indexed):
    async with mcp_client() as client:
        found = result(await client.call_tool("open_assignments", {}))
    sheets = [a for a in found["assignments"] if a["kind"] == "exercise_sheet"]
    assert [(s["module"], s["number"]) for s in sheets] == [("os", 1), ("os", 2)]
    # the ILIAS exercise page gives the deadline, not "Abgabe bis ..." in the sheet text;
    # returned in local time with its offset, not in UTC
    due = dt.datetime.fromisoformat(sheets[0]["due_at"])
    expected = dt.datetime.combine(ILIAS_DUE, dt.time(9, 0), tzinfo=ZoneInfo("Europe/Berlin"))
    assert due == expected and due.utcoffset() == expected.utcoffset()
    assert sheets[1]["due_at"] is None  # no deadline in ILIAS: deadline unknown
    # crawl health (#76): the worker's fixture crawl succeeded (no ILIAS download) and the
    # connector reads it from the shared database. `stale` is not asserted: with the 1-minute
    # E2E interval it depends on timing.
    crawl = found["crawl"]
    assert crawl["enabled"] is True and crawl["last_error"] is None, crawl
    assert crawl["last_success_at"] is not None, crawl
    assert crawl["last_success_at"][-6:] in ("+01:00", "+02:00")  # local time


async def test_modules_cli(indexed):
    """`athena modules list|add|remove` in the container; the connector sees the modules."""
    env = indexed["env"]
    listed = athena_cli("modules", "list", env=env)
    assert listed.returncode == 0, listed.stderr
    assert "os\tBetriebssysteme\tILIAS 12345\t3 files" in listed.stdout
    assert "la\tLineare Algebra\tILIAS 23456" in listed.stdout

    folder = indexed["workdir"] / "data" / "tmp-e2e"
    added = athena_cli("modules", "add", "tmp-e2e", "1", "2", env=env)
    assert added.returncode == 0, added.stdout + added.stderr
    assert "tmp-e2e\ttmp-e2e\tILIAS 1, 2" in athena_cli("modules", "list", env=env).stdout
    assert athena_cli("modules", "add", "Bad/Key", "1", env=env).returncode == 1
    async with mcp_client() as client:
        modules = result(await client.call_tool("list_modules", {}))["modules"]
    assert [m["id"] for m in modules] == ["la", "os", "tmp-e2e"]

    folder.mkdir()
    (folder / "notes.txt").write_text("x")
    folder.chmod(0o777)
    aborted = athena_cli("modules", "remove", "tmp-e2e", env=env)  # no terminal: no
    assert aborted.returncode == 1 and "aborted" in aborted.stdout
    assert folder.is_dir()
    removed = athena_cli("modules", "remove", "tmp-e2e", "--yes", env=env)
    assert removed.returncode == 0, removed.stdout + removed.stderr
    assert not folder.exists()
    assert "tmp-e2e" not in athena_cli("modules", "list", env=env).stdout


def test_dashboard(indexed):
    """The dashboard renders the fixture data; `/files/<id>` serves an indexed PDF."""
    env = indexed["env"]
    deadline = time.monotonic() + 90
    while "Noch kein Crawl" in (page := httpx.get(WEB_URL + "/").text):
        assert time.monotonic() < deadline, "worker did not record its crawl"
        time.sleep(2)
    assert "<b>Betriebssysteme</b> Blatt 1" in page and "Abgabe " in page
    assert "<b>Betriebssysteme</b> Blatt 2" in page and "Abgabe unbekannt" in page
    assert '<span class="ok">ok</span>' in page and "ohne ILIAS-Download" in page
    assert "Version " in page

    file_id = sql("SELECT id FROM files WHERE path = 'os/VL01_Speicher.pdf'", env)
    pdf = httpx.get(f"{WEB_URL}/files/{file_id}")
    assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF")
    assert httpx.get(WEB_URL + "/static/app.css").status_code == 200  # in the image


def test_mcp_with_trailing_slash(stack):
    """`/mcp/` answers like `/mcp` instead of redirecting (a redirect can drop the token)."""
    body = INITIALIZE
    headers = {
        "Accept": "application/json, text/event-stream",
        "Authorization": f"Bearer {MCP_TOKEN}",
    }
    for path in ("/mcp", "/mcp/"):
        response = httpx.post(WEB_URL + path, json=body, headers=headers)
        assert response.status_code == 200, (path, response.text)


def test_web_app_only_published_locally(stack):
    """docker-compose.yml publishes the web process (unauthenticated `/`) on localhost only."""
    config = subprocess.run(
        ["docker", "compose", "-f", str(ROOT / "docker-compose.yml"), "config", "--format", "json"],
        cwd=ROOT,
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    ports = json.loads(config)["services"]["athena-web"]["ports"]
    assert ports and all(p["host_ip"] == "127.0.0.1" for p in ports), ports


def test_dashboard_shows_processes(indexed):
    page = httpx.get(WEB_URL + "/").text
    assert 'Worker</span><span><span class="ok">läuft</span>' in page
    assert "Telegram" not in page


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

    page = httpx.get(WEB_URL + "/").text
    assert 'Backup</span><span><span class="ok">ok</span>' in page
