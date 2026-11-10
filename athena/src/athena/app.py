import argparse
import asyncio
from zoneinfo import ZoneInfo

from olymp_shared.logging import configure_logging, get_logger
from olymp_shared.version import app_version

from athena.config import Settings
from athena.db import migrate
from athena.db.session import create_engine, create_sessionmaker
from athena.semester import load_semesters
from athena.sync import SyncReport, sync_semesters

log = get_logger("athena")


async def _sync(settings: Settings) -> SyncReport:
    semesters = load_semesters(settings.semesters_dir)
    engine = create_engine(settings.database_url)
    try:
        async with create_sessionmaker(engine)() as session:
            report = await sync_semesters(session, semesters, ZoneInfo(settings.timezone))
    finally:
        await engine.dispose()
    log.info("semesters synced", **vars(report))
    for orphan in report.orphaned_modules:
        log.warning("module no longer in YAML, kept in database", module=orphan)
    return report


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="athena", description="Study tracker.")
    sub = parser.add_subparsers(dest="command")
    sub.add_parser("run", help="migrate, sync semesters and start the worker (default)")
    sub.add_parser("migrate", help="apply database migrations")
    sub.add_parser("sync-semesters", help="import semester YAML files into the database")
    return parser


def main(argv: list[str] | None = None) -> None:
    args = build_parser().parse_args(argv)
    settings = Settings()
    configure_logging(settings.log_level, json=settings.log_json)
    command = args.command or "run"
    log.info("starting", version=app_version(), command=command)

    if command in ("run", "migrate"):
        migrate.upgrade(settings.database_url)
        log.info("database migrated")
    if command in ("run", "sync-semesters"):
        asyncio.run(_sync(settings))
    if command == "run":
        # TODO(milestone 2+): scheduler with crawler, reminders and Telegram bot.
        log.info("worker has no jobs yet, exiting")
