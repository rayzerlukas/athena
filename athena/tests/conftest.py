"""Fixtures for athena tests.

Database tests need a Postgres instance; set ATHENA_TEST_DATABASE_URL, e.g.
    postgresql+asyncpg://athena:athena@localhost:5432/athena_test
(`docker compose -f docker-compose.dev.yml up -d` provides one). Without it,
database tests are skipped. The database is wiped at the start of the run.
"""

import os
from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from athena.db import migrate
from athena.db.models import Base
from athena.db.session import create_sessionmaker
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

SEMESTERS_DIR = Path(__file__).parents[1] / "semesters"
TEST_DB_URL = os.environ.get("ATHENA_TEST_DATABASE_URL")


@pytest.fixture(scope="session")
def database_url() -> str:
    if not TEST_DB_URL:
        pytest.skip("ATHENA_TEST_DATABASE_URL not set")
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
async def session(migrated_db: str) -> AsyncIterator[AsyncSession]:
    """A session on a clean database (all tables truncated before the test)."""
    engine = create_async_engine(migrated_db)
    tables = ", ".join(t.name for t in Base.metadata.sorted_tables)
    async with engine.begin() as conn:
        await conn.execute(text(f"TRUNCATE {tables} RESTART IDENTITY CASCADE"))
    async with create_sessionmaker(engine)() as s:
        yield s
    await engine.dispose()
