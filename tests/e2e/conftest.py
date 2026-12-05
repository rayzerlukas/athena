"""End-to-end test stack: real images via docker compose, fixture data.

Run:  uv run pytest tests/e2e          (needs Docker; builds the images)
Env:  E2E_NO_BUILD=1   use existing images (ATHENA_IMAGE, default athena:local)
      E2E_KEEP=1       leave the stack running after the tests (inspect, then
                       `docker compose -p athena-e2e down -v`)

The stack runs as compose project `athena-e2e` on port 18080 (`athena-web`: status page
at /, connector at /mcp), so it never touches a local athena stack.
"""

import asyncio
import datetime as dt
import json
import os
import subprocess
import time
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from pathlib import Path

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
MCP_TOKEN = "e2e-token"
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
    for path in [workdir / "data", *(workdir / "data").rglob("*")]:
        path.chmod(0o777 if path.is_dir() else 0o666)  # container user is uid 1000


def compose(*args: str, env: dict, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(
        [*COMPOSE, *args], env=env, cwd=ROOT, check=check, text=True, capture_output=True
    )


def athena_cli(*args: str, env: dict, run: bool = False) -> subprocess.CompletedProcess:
    """`athena <args>` in the worker container (`run`: a one-off container, before `up`)."""
    how = ["run", "--rm", "--no-deps"] if run else ["exec"]
    return compose(*how, "-T", "athena-worker", "athena", *args, env=env, check=False)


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
        yield {"workdir": workdir, "env": env}
    finally:
        log_file = workdir / "compose.log"
        log_file.write_text(compose("logs", "--no-color", env=env, check=False).stdout)
        print(f"\ncompose logs: {log_file}")
        if not os.environ.get("E2E_KEEP"):
            compose("down", "-v", "--remove-orphans", env=env, check=False)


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
