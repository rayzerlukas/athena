from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy.ext.asyncio import create_async_engine

from athena.app import build_parser
from athena.db import migrate
from athena.db.models import Base


async def test_migrations_match_models(migrated_db):
    """Fails if a model changed without a matching Alembic migration."""
    engine = create_async_engine(migrated_db)

    def diff(conn):
        ctx = MigrationContext.configure(conn, opts={"compare_type": True})
        return compare_metadata(ctx, Base.metadata)

    async with engine.connect() as conn:
        changes = await conn.run_sync(diff)
    await engine.dispose()
    assert changes == [], f"models and migrations differ, create a migration: {changes}"


def test_cli_commands():
    parser = build_parser()
    assert parser.parse_args([]).command is None
    assert parser.parse_args(["sync-semesters"]).command == "sync-semesters"


def test_migrations_downgrade_and_upgrade_again(migrated_db):
    """Every migration can be rolled back (deploy.md: rollback) and applied again."""
    command.downgrade(migrate.alembic_config(migrated_db), "base")
    migrate.upgrade(migrated_db)
