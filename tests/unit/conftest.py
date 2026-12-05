"""Fixtures for athena tests.

Database tests need a Postgres instance; set ATHENA_TEST_DATABASE_URL, e.g.
    postgresql+asyncpg://athena:athena@localhost:5432/athena_test
(`docker compose -f docker-compose.dev.yml up -d` provides one). It is read from the
environment or, failing that, from the `.env` file in the repository root. Without it,
database tests are skipped (pytest lists skips because of `-rs` in the addopts). The
database is wiped at the start of the run.
"""

import os
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from dotenv import dotenv_values
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool
from starlette.testclient import TestClient

from athena import env_file, live_config
from athena.db import migrate
from athena.db.models import Base
from athena.db.session import create_sessionmaker
from athena.modules import add_module
from athena.webapp import create_site

REPO_ROOT = Path(__file__).resolve().parents[2]


def resolve_test_database_url(environ: dict[str, str], env_file: Path) -> str | None:
    """ATHENA_TEST_DATABASE_URL from the environment, else from the `.env` file."""
    if url := environ.get("ATHENA_TEST_DATABASE_URL"):
        return url
    if env_file.is_file():
        return dotenv_values(env_file).get("ATHENA_TEST_DATABASE_URL") or None
    return None


TEST_DB_URL = resolve_test_database_url(dict(os.environ), REPO_ROOT / ".env")


@pytest.fixture(scope="session")
def database_url() -> str:
    if not TEST_DB_URL:
        pytest.skip("ATHENA_TEST_DATABASE_URL not set (environment or .env)")
    return TEST_DB_URL


@pytest.fixture(scope="session")
def migrated_db(database_url: str) -> str:
    """Reset the schema once per test run and apply all migrations."""
    import asyncio

    async def reset() -> None:
        engine = create_async_engine(database_url)
        async with engine.begin() as conn:
            await conn.execute(text("DROP SCHEMA public CASCADE"))
            await conn.execute(text("CREATE SCHEMA public"))
        await engine.dispose()

    asyncio.run(reset())
    migrate.upgrade(database_url)
    return database_url


@pytest.fixture
async def sessions(migrated_db: str) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    """A session factory on a clean database (all tables truncated before the test)."""
    engine = create_async_engine(migrated_db)
    tables = ", ".join(t.name for t in Base.metadata.sorted_tables)
    async with engine.begin() as conn:
        await conn.execute(text(f"TRUNCATE {tables} RESTART IDENTITY CASCADE"))
    yield create_sessionmaker(engine)
    await engine.dispose()


@pytest.fixture
async def session(sessions: async_sessionmaker[AsyncSession]) -> AsyncIterator[AsyncSession]:
    """A session on a clean database."""
    async with sessions() as s:
        yield s


AddModules = Callable[..., Awaitable[None]]


@pytest.fixture
def add_modules() -> AddModules:
    """`await add_modules(session, {"os": "Betriebssysteme", ...})`: add modules (key ->
    name) as `athena modules add` does; ILIAS refs 1, 2, ... in that order."""

    async def add(session: AsyncSession, modules: dict[str, str]) -> None:
        for ref, (key, name) in enumerate(modules.items(), start=1):
            await add_module(session, key, [ref], name)

    return add


def make_pdf(pages: list[str]) -> bytes:
    """A minimal valid PDF with one text page per entry (Helvetica, WinAnsi)."""

    def esc(line: str) -> bytes:
        raw = line.encode("cp1252")
        return raw.replace(b"\\", b"\\\\").replace(b"(", b"\\(").replace(b")", b"\\)")

    font_id = 3 + 2 * len(pages)
    objects: list[bytes] = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids ["
        + b" ".join(f"{3 + 2 * i} 0 R".encode() for i in range(len(pages)))
        + f"] /Count {len(pages)} >>".encode(),
    ]
    for i, page_text in enumerate(pages):
        lines = b" T* ".join(b"(" + esc(line) + b") Tj" for line in page_text.split("\n"))
        stream = b"BT /F1 12 Tf 14 TL 72 720 Td " + lines + b" ET"
        objects.append(
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            f"/Resources << /Font << /F1 {font_id} 0 R >> >> /Contents {4 + 2 * i} 0 R >>".encode()
        )
        objects.append(f"<< /Length {len(stream)} >>\nstream\n".encode() + stream + b"\nendstream")
    objects.append(
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>"
    )

    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{number} 0 obj\n".encode() + body + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    out += b"".join(f"{o:010d} 00000 n \n".encode() for o in offsets)
    out += (
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    )
    return bytes(out)


@pytest.fixture
def pdf():
    """Factory: `pdf(["page 1 text", "page 2 text"])` -> PDF bytes."""
    return make_pdf


# --- web app (test_athena_webapp*.py) ------------------------------------------------

TZ = ZoneInfo("Europe/Berlin")
WEB_ORIGIN = "http://testserver"
USERNAME = "uabcd"
SECRET = "geheimes-passwort-0815"
TOKEN = "connector-token-0123456789abcdefghijklmnop"


@pytest.fixture
def env(tmp_path, monkeypatch) -> Path:
    """An env file as `ATHENA_ENV_FILE` with an ILIAS login (no TOTP secret) and a
    connector token; no live keys in the environment, no `.env`."""
    for key in [*live_config.LIVE_KEYS, "ATHENA_ENV_FILE"]:
        monkeypatch.delenv(key, raising=False)
    monkeypatch.chdir(tmp_path)
    file = tmp_path / "config" / "athena.env"
    monkeypatch.setenv("ATHENA_ENV_FILE", str(file))
    env_file.update(
        {
            "ATHENA_ILIAS_USERNAME": USERNAME,
            "ATHENA_ILIAS_PASSWORD": SECRET,
            "ATHENA_MCP_TOKEN": TOKEN,
        },
        file,
        allowed=live_config.LIVE_KEYS,
    )
    return file


@pytest.fixture
def data_dir(tmp_path) -> Path:
    path = tmp_path / "data"
    path.mkdir()
    return path


@pytest.fixture
def web_sessions(sessions, migrated_db) -> async_sessionmaker[AsyncSession]:
    """Sessions for the app under TestClient, which runs it on its own event loop: no
    pooled connections shared with the test's loop. `sessions` cleans the database."""
    return create_sessionmaker(create_async_engine(migrated_db, poolclass=NullPool))


Client = Callable[..., TestClient]


@pytest.fixture
def client(web_sessions, data_dir, env) -> Iterator[Client]:
    opened: list[TestClient] = []

    def make(**kwargs) -> TestClient:
        app = create_site(web_sessions, data_dir, TZ, **kwargs)
        test_client = TestClient(app, base_url=WEB_ORIGIN, follow_redirects=False)
        opened.append(test_client)
        return test_client

    yield make
    for test_client in opened:
        test_client.close()
