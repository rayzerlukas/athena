"""End-to-end test stack: real images via docker compose, fixture data.

Run:  uv run pytest tests/e2e          (needs Docker; builds the images)
Env:  E2E_NO_BUILD=1   use existing images (ATHENA_IMAGE, default athena:local)
      E2E_KEEP=1       leave the stack running after the tests (inspect, then
                       `docker compose -p athena-e2e down -v`)

The stack runs as compose project `athena-e2e` on port 18080 (`athena-web`: web app
at /, connector at /mcp), so it never touches a local athena stack. The browser tests
(test_e2e_webapp_browser.py, marker `browser`) use the same stack.
"""

import asyncio
import datetime as dt
import http.client
import json
import os
import re
import subprocess
import time
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
import pytest
from pdfgen import make_pdf

ROOT = Path(__file__).resolve().parents[2]
COMPOSE = [
    "docker",
    "compose",
    "-f",
    str(ROOT / "docker-compose.yml"),
    "-f",
    str(ROOT / "tests/e2e/docker-compose.e2e.yml"),
]
WEB_PORT = 18080
WEB_URL = f"http://127.0.0.1:{WEB_PORT}"
MCP_TOKEN = "e2e-token-0123456789abcdefghijklmnop"
TODAY = dt.date.today()
SHEET_TEXT_DUE = TODAY + dt.timedelta(days=4)
"""Deadline announced in the text of sheet 1; athena must not use it (#73)."""
ILIAS_DUE = TODAY + dt.timedelta(days=5)
"""Deadline of sheet 1 in the (fake) ILIAS exercise page, 09:00 local."""

ILIAS_EXERCISE_PAGE = """<html><body><div id="ilContentContainer">
  <div class="il-item">
    <div class="il-item-title"><a href="x?ass_id=1">Übungsblatt 1</a></div>
    <div class="il-item-property-name">Abgabetermin</div>
    <div class="il-item-property-value">{due:%d.%m.%Y}, 09:00</div>
  </div>
</div></body></html>
"""


ENV_FILE = """# live settings, changed by the tests as the web app would (#87)
ATHENA_CRAWL_INTERVAL_MINUTES=1
"""
"""`data/config/athena.env` of the stack (`ATHENA_ENV_FILE`). No connector token: the
stack starts as on a first start (#89); `first_start` generates one in the web app,
then sets `MCP_TOKEN` for the other tests."""
ILIAS_USER = "e2e-user"
ILIAS_PASSWORD = "e2e p@ss'word #1"
ILIAS_TOTP_SECRET = "JBSWY3DPEHPK3PXPJBSWY3DPEHPK3PXP"
"""Credentials the fake ILIAS accepts (docker-compose.e2e.yml)."""


MODULES = [
    ("os", "12345", "Betriebssysteme"),
    ("la", "23456", "Lineare Algebra"),
]
"""Added with `athena modules add` before the worker starts."""


def write_fixtures(workdir: Path) -> None:
    """A few PDFs and an ILIAS exercise page, as if the crawler had downloaded them."""
    os_dir = workdir / "data" / "os"
    os_dir.mkdir(parents=True)
    (os_dir / "VL01_Speicher.pdf").write_bytes(
        make_pdf(
            [
                "Kapitel 1: Speicherverwaltung",
                "Seitentabellen bilden virtuelle auf physische Adressen ab.\nDer TLB cached sie.",
                "Page replacement: LRU and FIFO",
            ]
        )
    )
    (os_dir / "Blatt01.pdf").write_bytes(
        make_pdf(
            [
                f"Abgabe bis {SHEET_TEXT_DUE:%d.%m.%Y}, 12:00 Uhr\n"
                "Aufgabe 1: Implementieren Sie einen Scheduler"
            ]
        )
    )
    # no deadline in ILIAS: "deadline unknown"
    (os_dir / "Blatt02.pdf").write_bytes(make_pdf(["Aufgabe 1: Deadlocks"]))
    # the page PFERD's dump_pages would have saved for the exercise object
    run = workdir / "data" / ".pferd-pages" / "os" / "2026-01-01_00-00-00"
    run.mkdir(parents=True)
    (run / "0001.html").write_text(ILIAS_EXERCISE_PAGE.format(due=ILIAS_DUE), encoding="utf-8")
    url = "https://ilias.invalid/ilias.php?ref_id=12345&ass_id=1"
    (run / "index.jsonl").write_text(
        json.dumps({"file": "0001.html", "url": url, "final_url": url}) + "\n"
    )
    (workdir / "data" / "la").mkdir()
    config = workdir / "config"
    config.mkdir()
    (config / "athena.env").write_text(ENV_FILE)
    for path in [workdir / "data", *(workdir / "data").rglob("*"), *config.rglob("*"), config]:
        path.chmod(0o777 if path.is_dir() else 0o666)  # container user is uid 1000


def compose(*args: str, env: dict, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(
        [*COMPOSE, *args], env=env, cwd=ROOT, check=check, text=True, capture_output=True
    )


def athena_cli(*args: str, env: dict, run: bool = False) -> subprocess.CompletedProcess:
    """`athena <args>` in the worker container (`run`: a one-off container, before `up`)."""
    how = ["run", "--rm", "--no-deps"] if run else ["exec"]
    return compose(*how, "-T", "athena-worker", "athena", *args, env=env, check=False)


SAVE_CONFIG = """
import asyncio, json, sys
from athena import live_config
from athena.config import Settings
from athena.db.session import create_engine, create_sessionmaker

async def main():
    engine = create_engine(Settings.load().database_url)
    async with create_sessionmaker(engine)() as session:
        await live_config.save(session, json.loads(sys.argv[1]))
    await engine.dispose()

asyncio.run(main())
"""

REQUEST_JOB = """
import asyncio, sys
from athena import jobs
from athena.config import Settings
from athena.db.session import create_engine, create_sessionmaker

async def main():
    engine = create_engine(Settings.load().database_url)
    async with create_sessionmaker(engine)() as session:
        print((await jobs.request_job(session, sys.argv[1])).id)
    await engine.dispose()

asyncio.run(main())
"""


REMOVE_TOKEN = """
from athena import env_file
env_file.update({"ATHENA_MCP_TOKEN": None}, allowed={"ATHENA_MCP_TOKEN"})
"""
"""Removes the connector token from the env file, as by hand: `live_config.save` (the web
app) refuses to, it would lock Claude out."""


def web_python(code: str, *args: str, env: dict) -> str:
    """Run `code` with the web process's helpers (`live_config.save`, `jobs.request_job`)
    in the web container, as the web app will."""
    done = compose("exec", "-T", "athena-web", "python", "-c", code, *args, env=env, check=False)
    assert done.returncode == 0, done.stdout + done.stderr
    return done.stdout


def save_config(changes: dict[str, str | None], env: dict) -> None:
    web_python(SAVE_CONFIG, json.dumps(changes), env=env)


def remove_token(env: dict) -> None:
    """Back to no connector token, as on a first start."""
    web_python(REMOVE_TOKEN, env=env)


def request_job(kind: str, env: dict) -> int:
    return int(web_python(REQUEST_JOB, kind, env=env).strip())


def sql(query: str, env: dict) -> str:
    """Run SQL in the stack's database (psql in the backup container)."""
    done = compose("exec", "-T", "athena-backup", "psql", "-qtAc", query, env=env, check=False)
    assert done.returncode == 0, done.stdout + done.stderr
    return done.stdout.strip()


def wait_for_job(job_id: int, env: dict, timeout: float = 120) -> dict:
    """Poll until the worker finished the job; returns its row."""
    deadline = time.monotonic() + timeout
    while True:
        row = json.loads(sql(f"SELECT row_to_json(j) FROM jobs j WHERE id = {job_id}", env))
        if row["state"] in ("done", "failed"):
            return row
        assert time.monotonic() < deadline, f"job {job_id} not finished: {row}"
        time.sleep(1)


def wait_for_interval(env: dict, value: str) -> None:
    """Wait until the worker has taken up the crawl interval `value` (minutes) from the
    env file; it publishes it in its heartbeat."""
    query = "SELECT data->>'crawl_interval_minutes' FROM heartbeats WHERE component = 'worker'"
    deadline = time.monotonic() + 30
    while sql(query, env) != value:
        assert time.monotonic() < deadline, f"worker did not take up the interval {value}"
        time.sleep(0.5)


@pytest.fixture(scope="session")
def stack(tmp_path_factory) -> Iterator[dict]:
    workdir = tmp_path_factory.mktemp("e2e")
    workdir.chmod(0o755)
    write_fixtures(workdir)
    env = {**os.environ, "E2E_WORKDIR": str(workdir)}
    try:
        if not os.environ.get("E2E_NO_BUILD"):
            compose("build", env=env)
        # modules first (CLI in the image), so the worker's first crawl indexes them
        compose("up", "-d", "--wait", "postgres", env=env)
        for key, ref, name in MODULES:
            added = athena_cli("modules", "add", key, ref, "--name", name, env=env, run=True)
            assert added.returncode == 0, added.stdout + added.stderr
        up = compose("up", "-d", "--wait", "--wait-timeout", "300", env=env, check=False)
        if up.returncode != 0:
            logs = compose("logs", "--no-color", env=env, check=False).stdout
            pytest.fail(f"stack did not start:\n{up.stderr}\n--- logs ---\n{logs[-6000:]}")
        observed = first_start()
        save_config({"ATHENA_MCP_TOKEN": MCP_TOKEN}, env)  # known token for the other tests
        yield {"workdir": workdir, "env": env, "first_start": observed}
    finally:
        log_file = workdir / "compose.log"
        log_file.write_text(compose("logs", "--no-color", env=env, check=False).stdout)
        print(f"\ncompose logs: {log_file}")
        if not os.environ.get("E2E_KEEP"):
            compose("down", "-v", "--remove-orphans", env=env, check=False)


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
NO_TOKEN_HEADERS = {
    "no header": None,
    "empty": "",
    "Bearer": "Bearer",
    "Bearer + space": "Bearer ",
    "some token": f"Bearer {MCP_TOKEN}",
}


def mcp_status(authorization: str | None) -> int:
    """POST an MCP `initialize` to `/mcp` with this `Authorization` header (None: none),
    sent byte for byte (httpx refuses a header value with a trailing space)."""
    conn = http.client.HTTPConnection("127.0.0.1", WEB_PORT, timeout=30)
    headers = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}
    if authorization is not None:
        headers["Authorization"] = authorization
    try:
        conn.request("POST", "/mcp", body=json.dumps(INITIALIZE), headers=headers)
        return conn.getresponse().status
    finally:
        conn.close()


def csrf_token(http: httpx.Client, path: str = "/") -> str:
    match = re.search(r'name="csrf_token" value="([0-9a-f]+)"', http.get(path).text)
    assert match, path
    return match.group(1)


def new_token_on(page: str) -> str | None:
    match = re.search(r'<code id="new-token" class="token"[^>]*>([A-Za-z0-9_-]+)</code>', page)
    return match.group(1) if match else None


def first_start() -> dict:
    """What a first start looks like, right after `up` (asserted in
    test_e2e_first_start.py): `/mcp` without a token, then a token generated through
    the web app's form (CSRF cookie and token, same-origin `Origin`)."""
    observed: dict = {"before": {k: mcp_status(v) for k, v in NO_TOKEN_HEADERS.items()}}
    with httpx.Client(base_url=WEB_URL) as browser:
        observed["dashboard"] = browser.get("/").text
        response = browser.post(
            "/connector/token",
            data={"csrf_token": csrf_token(browser, "/connector")},
            headers={"Origin": WEB_URL},
        )
    observed["status"] = response.status_code
    token = new_token_on(response.text)
    observed["token"] = token
    observed["with_token"] = mcp_status(f"Bearer {token}") if token else None
    observed["after"] = {k: mcp_status(v) for k, v in NO_TOKEN_HEADERS.items()}
    return observed


@asynccontextmanager
async def mcp_client() -> AsyncIterator:
    import httpx2
    from mcp import Client
    from mcp.client.streamable_http import streamable_http_client

    headers = {"Authorization": f"Bearer {MCP_TOKEN}"}
    async with (
        httpx2.AsyncClient(headers=headers, timeout=30) as http,
        Client(streamable_http_client(f"{WEB_URL}/mcp", http_client=http)) as client,
    ):
        yield client


def result(call) -> object:
    assert not call.is_error, call.content
    data = call.structured_content
    return data["result"] if isinstance(data, dict) and set(data) == {"result"} else data


async def _worker_done() -> bool:
    async with mcp_client() as client:
        modules = result(await client.call_tool("list_modules", {}))["modules"]
        hits = result(await client.call_tool("search_documents", {"query": "Scheduler"}))
    os_module = next((m for m in modules if m["id"] == "os"), None)
    return bool(os_module and os_module["files"] == 3 and hits)


@pytest.fixture(scope="session")
def indexed(stack) -> dict:
    """Wait until the worker's first cycle indexed and extracted the fixture files."""
    deadline = time.monotonic() + 180
    while True:
        try:
            if asyncio.run(_worker_done()):
                return stack
        except Exception:
            pass
        if time.monotonic() > deadline:
            pytest.fail("worker did not index the fixture files in time")
        time.sleep(3)
