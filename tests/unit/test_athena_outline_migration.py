"""Data migration of #75: guessed outlines are dropped, PDFs that had one are re-extracted."""

import asyncio

from alembic import command
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from athena.db import migrate

BEFORE = "8d2f61a0c3e7"
AFTER = "60e54644c4ab"


async def _execute(url: str, *statements: str) -> list[list[tuple]]:
    engine = create_async_engine(url)
    results: list[list[tuple]] = []
    async with engine.begin() as conn:
        for statement in statements:
            result = await conn.execute(text(statement))
            results.append([tuple(r) for r in result] if result.returns_rows else [])
    await engine.dispose()
    return results


def test_migration_drops_guessed_outlines(migrated_db):
    """Sync on purpose: alembic starts its own event loop."""
    url = migrated_db
    asyncio.run(_execute(url, "TRUNCATE files RESTART IDENTITY CASCADE"))
    try:
        command.downgrade(migrate.alembic_config(url), BEFORE)
        asyncio.run(
            _execute(
                url,
                "INSERT INTO files (path, sha256, size_bytes, text_sha256) VALUES "
                "('os/VL01.PDF', 'a', 1, 'a'), ('os/VL02.pdf', 'b', 1, 'b'), "
                "('os/notes.md', 'c', 1, 'c')",
                "INSERT INTO document_pages (file_id, page, text) VALUES "
                "(1, 1, 'Prozesse'), (2, 1, 'Threads'), (3, 1, '# Notizen')",
                "INSERT INTO outline_entries "
                "(file_id, position, level, title, first_page, last_page) VALUES "
                "(1, 0, 1, 'Prozesse', 1, 1), (3, 0, 1, 'Notizen', 1, 1)",
            )
        )
        command.upgrade(migrate.alembic_config(url), AFTER)
        files, outline, pages = asyncio.run(
            _execute(
                url,
                "SELECT path, text_sha256 FROM files ORDER BY id",
                "SELECT count(*) FROM outline_entries",
                "SELECT count(*) FROM document_pages",
            )
        )
        assert files == [("os/VL01.PDF", None), ("os/VL02.pdf", "b"), ("os/notes.md", "c")]
        assert outline == [(0,)]
        assert pages == [(3,)]
    finally:
        migrate.upgrade(url)
        asyncio.run(_execute(url, "TRUNCATE files RESTART IDENTITY CASCADE"))
