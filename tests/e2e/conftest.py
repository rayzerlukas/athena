"""End-to-end test stack: real images via docker compose, fake Telegram, fixture data.

Run:  uv run pytest tests/e2e          (needs Docker; builds the images)
Env:  E2E_NO_BUILD=1   use existing images (ATHENA_IMAGE, default olymp-athena:local)
      E2E_KEEP=1       leave the stack running after the tests (inspect, then
                       `docker compose -p olymp-e2e down -v`)

The stack runs as compose project `olymp-e2e` on ports 18080 (connector), 18081
(fake Telegram) and 18082 (status page), so it never touches a local athena stack.
"""

import asyncio
import datetime as dt
import os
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
MCP_URL = "http://127.0.0.1:18080"
TELEGRAM_URL = "http://127.0.0.1:18081"
STATUS_URL = "http://127.0.0.1:18082"
MCP_TOKEN = "e2e-token"
OWNER_CHAT = 4242
WEEKDAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
TODAY = dt.date.today()


def write_fixtures(workdir: Path) -> None:
    """Semester relative to today and a few PDFs, as if the crawler had downloaded them."""
    released = TODAY - dt.timedelta(days=2)
    semesters = workdir / "semesters"
    semesters.mkdir()
    (semesters / "e2e.yaml").write_text(
        f"""label: E2E
start: {TODAY - dt.timedelta(days=21)}
end: {TODAY + dt.timedelta(days=120)}
modules:
  - id: os
    name: Betriebssysteme
    ects: 6
    sheets:
      release_weekday: {WEEKDAYS[released.weekday()]}
      first_release: {released}
      due_weekday: {WEEKDAYS[released.weekday()]}
      due_weeks_after: 1
    admission:
      min_points_percent: 50
    exam:
      date: {TODAY + dt.timedelta(days=10)}T10:00
  - id: la
    name: Lineare Algebra
"""
    )
    os_dir = workdir / "data" / "e2e" / "os"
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
    due = TODAY + dt.timedelta(days=4)
    (os_dir / "Blatt01.pdf").write_bytes(
        make_pdf(
            [f"Abgabe bis {due:%d.%m.%Y}, 12:00 Uhr\nAufgabe 1: Implementieren Sie einen Scheduler"]
        )
    )
    (workdir / "data" / "e2e" / "la").mkdir()
    for path in [workdir / "data", *(workdir / "data").rglob("*")]:
        path.chmod(0o777 if path.is_dir() else 0o666)  # container user is uid 1000


def compose(*args: str, env: dict, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(
        [*COMPOSE, *args], env=env, cwd=ROOT, check=check, text=True, capture_output=True
    )


@pytest.fixture(scope="session")
def stack(tmp_path_factory) -> Iterator[dict]:
    workdir = tmp_path_factory.mktemp("e2e")
    workdir.chmod(0o755)
    write_fixtures(workdir)
    env = {**os.environ, "E2E_WORKDIR": str(workdir)}
    build = [] if os.environ.get("E2E_NO_BUILD") else ["--build"]
    up = compose("up", "-d", *build, "--wait", "--wait-timeout", "300", env=env, check=False)
    try:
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
        Client(streamable_http_client(f"{MCP_URL}/mcp", http_client=http)) as client,
    ):
        yield client


def result(call) -> object:
    assert not call.is_error, call.content
    data = call.structured_content
    return data["result"] if isinstance(data, dict) and set(data) == {"result"} else data


async def _worker_done() -> bool:
    async with mcp_client() as client:
        modules = result(await client.call_tool("list_modules", {}))
        hits = result(await client.call_tool("search_documents", {"query": "Scheduler"}))
    os_module = next((m for m in modules if m["id"] == "os"), None)
    return bool(os_module and os_module["files"] == 2 and hits)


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


class FakeTelegram:
    def __init__(self) -> None:
        self.http = httpx.Client(base_url=TELEGRAM_URL, timeout=10)

    def reset(self) -> None:
        self.http.delete("/_test")

    def send(self, text: str, chat_id: int = OWNER_CHAT) -> None:
        self.http.post("/_test/updates", json={"chat_id": chat_id, "text": text})

    def messages(self, chat_id: int | None = None) -> list[dict]:
        found = self.http.get("/_test/messages").json()
        return [m for m in found if chat_id is None or m["chat_id"] == chat_id]

    def calls(self) -> list[str]:
        return self.http.get("/_test/calls").json()

    def wait_for_reply(self, after: int, timeout: float = 30) -> dict:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            found = self.messages(OWNER_CHAT)
            if len(found) > after:
                return found[after]
            time.sleep(0.5)
        raise AssertionError(f"no bot reply within {timeout}s; messages: {self.messages()}")


@pytest.fixture(scope="session")
def telegram(stack) -> FakeTelegram:
    return FakeTelegram()
