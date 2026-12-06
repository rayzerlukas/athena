"""Data migration from semesters to modules: semesters go away, modules stay (one per
key), paths lose the semester, only exercise sheets and their `submitted` state remain."""

import asyncio

from alembic import command
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from athena.db import migrate

BEFORE = "b7d3a91e4c25"


async def _execute(url: str, *statements: str) -> list[list[tuple]]:
    engine = create_async_engine(url)
    results: list[list[tuple]] = []
    async with engine.begin() as conn:
        for statement in statements:
            result = await conn.execute(text(statement))
            results.append([tuple(r) for r in result] if result.returns_rows else [])
    await engine.dispose()
    return results


def test_migration_keeps_modules_without_semesters(migrated_db):
    """Sync on purpose: alembic starts its own event loop."""
    url = migrated_db
    asyncio.run(_execute(url, "TRUNCATE modules, files, events RESTART IDENTITY CASCADE"))
    try:
        command.downgrade(migrate.alembic_config(url), BEFORE)
        asyncio.run(
            _execute(
                url,
                "INSERT INTO semesters (id, label, start_date, end_date) VALUES "
                "('ss25', 'SS25', '2025-04-22', '2025-07-25'), "
                "('ws25', 'WS25/26', '2025-10-13', '2026-02-13')",
                # os exists in both semesters: the newer one stays
                "INSERT INTO modules (semester_id, key, name, ects, ilias_ref, config) VALUES "
                "('ss25', 'os', 'OS (old)', 6, 10, '{\"ilias_ref\": 10}'), "
                "('ws25', 'os', 'Betriebssysteme', 6, 11, '{\"ilias_ref\": 11}'), "
                "('ws25', 'ti', 'TI', NULL, 1, "
                '\'{"ilias_ref": [{"ref": 1, "folder": "DT"}, 2]}\'), '
                "('ws25', 'la', 'Lineare Algebra', NULL, 3, '{}'), "
                "('ws25', 'sem', 'Seminar', NULL, NULL, '{}')",
                "INSERT INTO items (module_id, kind, number, source, cancelled, starts_at, "
                "submitted, points, notes) VALUES "
                "(2, 'exercise_sheet', 1, 'crawler', false, NULL, true, 18, 'gut'), "
                "(2, 'exercise_sheet', 2, 'crawler', false, NULL, NULL, NULL, NULL), "
                "(2, 'lecture', 1, 'schedule', false, '2025-10-13 10:00+02', NULL, NULL, NULL), "
                "(2, 'tutorial', 1, 'schedule', false, '2025-10-16 14:00+02', true, NULL, NULL), "
                "(2, 'exam', 1, 'schedule', false, '2026-02-20 10:00+01', NULL, NULL, NULL), "
                "(1, 'exercise_sheet', 1, 'crawler', false, NULL, true, NULL, NULL)",
                "INSERT INTO files (module_id, item_id, path, sha256, size_bytes) VALUES "
                "(1, 6, 'ss25/os/Blatt01.pdf', 'a', 1), "
                "(2, 1, 'ws25/os/Blatt01.pdf', 'b', 1), "
                "(2, NULL, 'ws25/os/Vorlesung/VL01.pdf', 'c', 1), "
                "(3, NULL, 'ws25/ti/DT/x.pdf', 'd', 1), "
                "(3, NULL, 'ws25/ti/2/y.pdf', 'e', 1), "
                "(3, NULL, 'ws25/ti/Info.pdf', 'f', 1)",
                "INSERT INTO document_pages (file_id, page, text) VALUES "
                "(1, 1, 'alt'), (3, 1, 'Prozesse')",
                "INSERT INTO events (source, action, data) VALUES "
                "('schedule', 'semesters_synced', '{}')",
            )
        )
        migrate.upgrade(url)
        modules, items, files, pages, events, tables = asyncio.run(
            _execute(
                url,
                "SELECT id, key, name, ilias_refs FROM modules ORDER BY key",
                "SELECT module_id, kind, number, submitted FROM items ORDER BY module_id, number",
                "SELECT module_id, item_id, path FROM files ORDER BY path",
                "SELECT file_id, text FROM document_pages ORDER BY file_id",
                "SELECT action FROM events",
                "SELECT table_name FROM information_schema.tables "
                "WHERE table_schema = 'public' AND table_name = 'semesters'",
            )
        )
        assert modules == [
            (4, "la", "Lineare Algebra", [3]),
            (2, "os", "Betriebssysteme", [11]),
            (5, "sem", "Seminar", []),
            (3, "ti", "TI", [1, 2]),
        ]
        assert items == [
            (2, "exercise_sheet", 1, True),  # personal state other than `submitted` is gone
            (2, "exercise_sheet", 2, None),
        ]
        assert files == [
            (2, 1, "os/Blatt01.pdf"),
            (2, None, "os/Vorlesung/VL01.pdf"),
            (3, None, "ti/1/x.pdf"),  # course folders are named by their ref
            (3, None, "ti/2/y.pdf"),
            (3, None, "ti/Info.pdf"),
        ]
        assert pages == [(3, "Prozesse")]
        assert events == [("semesters_synced",)]  # the log stays
        assert tables == []

        # the downgrade restores the schema without modules and items
        command.downgrade(migrate.alembic_config(url), BEFORE)
        (counts,) = asyncio.run(
            _execute(
                url,
                "SELECT (SELECT count(*) FROM modules), (SELECT count(*) FROM items), "
                "(SELECT count(*) FROM semesters), (SELECT count(*) FROM files)",
            )
        )
        assert counts == [(0, 0, 0, 5)]
    finally:
        migrate.upgrade(url)
        asyncio.run(_execute(url, "TRUNCATE modules, files, events RESTART IDENTITY CASCADE"))
