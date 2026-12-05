"""Data migration of #73: sheet deadlines that did not come from ILIAS are reset."""

import asyncio

from alembic import command
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from athena.db import migrate

BEFORE = "60e54644c4ab"
AFTER = "b7d3a91e4c25"


async def _execute(url: str, *statements: str) -> list[list[tuple]]:
    engine = create_async_engine(url)
    results: list[list[tuple]] = []
    async with engine.begin() as conn:
        for statement in statements:
            result = await conn.execute(text(statement))
            results.append([tuple(r) for r in result] if result.returns_rows else [])
    await engine.dispose()
    return results


def test_migration_keeps_only_ilias_deadlines(migrated_db):
    """Sync on purpose: alembic starts its own event loop."""
    url = migrated_db
    asyncio.run(_execute(url, "TRUNCATE modules RESTART IDENTITY CASCADE"))
    try:
        command.downgrade(migrate.alembic_config(url), BEFORE)
        asyncio.run(
            _execute(
                url,
                "INSERT INTO semesters (id, label, start_date, end_date) "
                "VALUES ('ws26', 'WS26/27', '2026-10-19', '2027-02-12')",
                "INSERT INTO modules (semester_id, key, name, config) "
                "VALUES ('ws26', 'os', 'OS', '{}')",
                "INSERT INTO items (module_id, kind, number, source, cancelled, "
                "starts_at, due_at, due_source) VALUES "
                "(1, 'exercise_sheet', 1, 'crawler', false, "
                " '2026-10-20 00:00+02', '2026-10-28 12:00+01', 'text'), "
                "(1, 'exercise_sheet', 2, 'crawler', false, "
                " '2026-10-27 00:00+01', '2026-11-04 23:59+01', 'rhythm'), "
                "(1, 'exercise_sheet', 3, 'crawler', false, "
                " '2026-11-03 00:00+01', '2026-11-12 09:00+01', 'ilias'), "
                "(1, 'exercise_sheet', 4, 'crawler', false, NULL, '2026-11-18 23:59+01', NULL), "
                "(1, 'exam', 1, 'schedule', false, '2027-02-20 10:00+01', '2027-01-31 23:59+01', "
                " NULL)",
            )
        )
        command.upgrade(migrate.alembic_config(url), AFTER)
        (items,) = asyncio.run(
            _execute(
                url,
                "SELECT kind, number, starts_at IS NOT NULL, due_at IS NOT NULL, due_source "
                "FROM items ORDER BY kind, number",
            )
        )
        assert items == [
            ("exam", 1, True, True, None),  # exams keep their dates
            ("exercise_sheet", 1, False, False, None),
            ("exercise_sheet", 2, False, False, None),
            ("exercise_sheet", 3, False, True, "ilias"),
            ("exercise_sheet", 4, False, False, None),
        ]
    finally:
        migrate.upgrade(url)
        asyncio.run(_execute(url, "TRUNCATE modules RESTART IDENTITY CASCADE"))
